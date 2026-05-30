#!/usr/bin/env python3
"""
fetch_ats.py — the deterministic half of the internship tracker.

It does the parts that must behave identically every run:
  - fetch jobs from each company's ATS JSON API (Greenhouse / Lever / Ashby / Workday)
  - apply the match filter and the US-location filter
  - emit a clean JSON snapshot of the CURRENT live matched postings

It does NOT touch Supabase or Gmail or decide what's "new" — that's the agent's job
(via MCP), because "new vs. seen before" requires the stored history.

Usage:
  python3 fetch_ats.py --registry ../references/endpoints.json            # daily cohort
  python3 fetch_ats.py --registry ../references/endpoints.json --all      # all companies
  python3 fetch_ats.py --registry ../references/endpoints.json --out /tmp/snapshot.json
  python3 fetch_ats.py --only "Stripe" --registry ../references/endpoints.json
  python3 fetch_ats.py --check-url "https://..."   # link validity probe (200/403/404)

Link rule baked in: every posting_url here comes verbatim from an API field
(absolute_url / hostedUrl / jobUrl / Workday externalPath). Nothing is constructed
from a guess or a search snippet.
"""

import argparse
import datetime as dt
import html
import json
import re
import sys
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = 30

# ---------- match rules (the spec, as code) ----------
ROLE_TERMS  = ["intern", "internship", "summer analyst"]
TIME_TERMS  = ["2027", "summer"]
FIELD_TERMS = ["software", "engineering", "technology", "data", "quant"]
HARD_EXCLUDE = ["phd required", "ph.d. required", "phd-only", "phd only",
                "doctorate required", "doctoral required",
                "masters required", "master's required", "ms required",
                "msc required", "graduate degree required"]

# Applied to the role TITLE only (not description) so a general undergrad posting
# whose description incidentally mentions PhD/Masters as optional isn't dropped.
TITLE_EXCLUDE = [
    "phd", "ph.d.", "doctoral", "doctorate",
    "master's", "masters", "msc", "m.s.",
    "graduate research",
]

# Clear non-US markers. If a location matches one of these and has no US hint,
# the posting is dropped.
NON_US = [
    "united kingdom", "u.k.", " uk", "london", "amsterdam", "netherlands",
    "sydney", "australia", "singapore", "hong kong", "shanghai", "china",
    "tokyo", "japan", "toronto", "vancouver", "canada", "dublin", "ireland",
    "mumbai", "bangalore", "bengaluru", "gurgaon", "india", "tel aviv",
    "israel", "zug", "zurich", "switzerland", "paris", "france", "berlin",
    "munich", "germany", "madrid", "spain", "milan", "italy", "remote - emea",
    "remote - apac", "remote - uk", "remote - europe", "emea", "apac",
]
# US hints win over non-US (covers "New York / London" dual postings).
US_STATES = ["al","ak","az","ar","ca","co","ct","de","fl","ga","hi","id","il",
             "in","ia","ks","ky","la","me","md","ma","mi","mn","ms","mo","mt",
             "ne","nv","nh","nj","nm","ny","nc","nd","oh","ok","or","pa","ri",
             "sc","sd","tn","tx","ut","vt","va","wa","wv","wi","wy"]
US_HINTS = ["united states", "usa", "u.s.", "u.s.a", "remote - us", "remote, us",
            "new york", "chicago", "san francisco", "austin", "boston", "seattle",
            "los angeles", "washington", "jersey city", "houston", "dallas",
            "atlanta", "miami", "denver", "philadelphia", "san jose", "palo alto",
            "mountain view", "menlo park", "charlotte", "tampa", "phoenix",
            "salt lake", "minneapolis", "raleigh", "durham", "remote - united states"]


def _contains_any(blob, terms):
    return any(t in blob for t in terms)


def is_us_location(loc):
    """True if US or ambiguous; False only if clearly non-US."""
    if not loc:
        return True  # ambiguous -> keep, let a human eyeball
    s = loc.lower()
    if _contains_any(s, US_HINTS):
        return True
    # state abbreviations like ", NY" / ", CA"
    for st in US_STATES:
        if re.search(r"[,\s]" + st + r"\b", s):
            return True
    if _contains_any(s, NON_US):
        return False
    return True  # nothing recognized -> keep, flag for review


def matches(title, text, loc):
    blob = (title + " " + text).lower()
    title_lower = title.lower()
    if _contains_any(blob, HARD_EXCLUDE):
        return False
    # Exclude PhD/Masters roles by title — checked on title only so a general
    # undergrad role whose description mentions grad degrees as optional isn't dropped.
    if _contains_any(title_lower, TITLE_EXCLUDE):
        return False
    if not _contains_any(blob, ROLE_TERMS):
        return False
    if not _contains_any(blob, TIME_TERMS):
        return False
    if not _contains_any(blob, FIELD_TERMS):
        return False
    if not is_us_location(loc):
        return False
    return True


# ---------- http (stdlib) ----------
def _open(url, method="GET", body=None):
    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
               "Accept-Encoding": "identity"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def get_json(url):
    with _open(url) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def post_json(url, body):
    with _open(url, method="POST", body=body) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def strip_html(s):
    if not s:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", " ", s))


def check_url(url):
    """Return a verdict string for link validation."""
    try:
        with _open(url) as r:
            return "OK %d" % getattr(r, "status", 200)
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return "DEAD %d" % e.code      # drop it
        if e.code in (401, 403, 429):
            return "BLOCKED %d" % e.code   # keep it: bot-block, not a dead link
        return "KEEP %d" % e.code
    except Exception as e:
        return "KEEP error:%s" % e


# ---------- per-ATS fetchers -> normalized [{title, location, url, text}] ----------
def fetch_greenhouse(entry):
    url = "https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % entry["slug"]
    data = get_json(url)
    out = []
    for j in data.get("jobs", []):
        out.append({
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
            "text": strip_html(j.get("content", "")),
        })
    return out


def fetch_lever(entry):
    url = "https://api.lever.co/v0/postings/%s?mode=json" % entry["slug"]
    data = get_json(url)
    out = []
    for p in data:
        cats = p.get("categories", {}) or {}
        extra = " ".join(str(v) for v in cats.values() if v)
        out.append({
            "title": p.get("text", ""),
            "location": cats.get("location", ""),
            "url": p.get("hostedUrl", ""),
            "text": (p.get("descriptionPlain", "") or "") + " " + extra,
        })
    return out


def fetch_ashby(entry):
    url = "https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % entry["slug"]
    data = get_json(url)
    out = []
    for j in data.get("jobs", []):
        out.append({
            "title": j.get("title", ""),
            "location": j.get("location", "") or "",
            "url": j.get("jobUrl", "") or j.get("applyUrl", ""),
            "text": " ".join(str(j.get(k, "")) for k in
                             ("department", "team", "employmentType", "descriptionPlain")),
        })
    return out


def fetch_workday(entry):
    tenant, dc, site = entry["tenant"], entry["dc"], entry["site"]
    locale = entry.get("locale", "en-US")
    host = "%s.%s.myworkdayjobs.com" % (tenant, dc)
    api = "https://%s/wday/cxs/%s/%s/jobs" % (host, tenant, site)
    out, offset, limit, pages = [], 0, 20, 0
    while pages < 8:  # safety cap
        body = {"appliedFacets": {}, "limit": limit, "offset": offset,
                "searchText": "intern"}
        data = post_json(api, body)
        posts = data.get("jobPostings", [])
        if not posts:
            break
        for p in posts:
            path = p.get("externalPath", "")
            out.append({
                "title": p.get("title", ""),
                "location": p.get("locationsText", "") or "",
                "url": "https://%s/%s/%s%s" % (host, locale, site, path) if path else "",
                # list endpoint has no description; match on title + location only
                "text": p.get("locationsText", "") or "",
            })
        offset += limit
        pages += 1
        if offset >= data.get("total", 0):
            break
    return out


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever,
            "ashby": fetch_ashby, "workday": fetch_workday}


# ---------- orchestration ----------
def in_scope(company, entry, run_date, all_companies):
    if all_companies:
        return True
    if entry.get("cohort") == "mon_thu":
        return run_date.weekday() in (0, 3)  # Mon, Thu
    return True


def run(registry, run_date, all_companies=False, only=None):
    postings, manual_check, failed, zero_match = [], [], [], []
    for company, entry in registry.items():
        if company.startswith("_"):
            continue
        if only and company != only:
            continue
        if not in_scope(company, entry, run_date, all_companies):
            continue

        ats = entry.get("ats", "unknown")
        if ats in ("unknown", "manual") or ats not in FETCHERS:
            manual_check.append({
                "company": company,
                "careers_url": entry.get("careers_url", ""),
                "reason": "no resolved endpoint (ats=%s)" % ats,
                "hint": entry.get("hint", ""),
            })
            continue

        try:
            jobs = FETCHERS[ats](entry)
        except urllib.error.HTTPError as e:
            failed.append({"company": company, "reason": "HTTP %d from %s endpoint" % (e.code, ats)})
            continue
        except Exception as e:
            failed.append({"company": company, "reason": "%s: %s" % (ats, e)})
            continue

        hits = [j for j in jobs if matches(j["title"], j.get("text", ""), j.get("location", ""))]
        if not hits:
            zero_match.append(company)
            continue
        for j in hits:
            if not j["url"]:
                continue  # never emit a posting without a real API-provided link
            postings.append({
                "company": company,
                "role_title": j["title"].strip(),
                "posting_url": j["url"],
                "location": j["location"].strip(),
            })

    counts = {}
    for p in postings:
        counts[p["company"]] = counts.get(p["company"], 0) + 1

    return {
        "run_date": run_date.isoformat(),
        "weekday": run_date.strftime("%A"),
        "postings": postings,            # current live matched set -> agent diffs vs Supabase
        "counts_by_company": counts,     # for the STILL OPEN section
        "zero_match_companies": zero_match,  # fetched OK, 0 matches -> NOT OPEN YET
        "manual_check": manual_check,    # report careers_url, never fabricate a deep link
        "failed": failed,                # endpoint errors -> candidates for re-discovery
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--registry", default="../references/endpoints.json")
    ap.add_argument("--out", default=None, help="write JSON here; else stdout")
    ap.add_argument("--all", action="store_true", help="ignore Mon/Thu cohort gating")
    ap.add_argument("--only", default=None, help="single company (debug)")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD override (testing)")
    ap.add_argument("--check-url", default=None, help="validate one URL and exit")
    args = ap.parse_args()

    if args.check_url:
        print(check_url(args.check_url))
        return

    run_date = (dt.date.fromisoformat(args.date) if args.date else dt.date.today())
    with open(args.registry, "r", encoding="utf-8") as f:
        registry = json.load(f)

    result = run(registry, run_date, all_companies=args.all, only=args.only)
    payload = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(payload)
        print("wrote %d postings to %s" % (len(result["postings"]), args.out))
    else:
        print(payload)


if __name__ == "__main__":
    main()
