#!/usr/bin/env python3
"""
discover.py — resolves a company's ATS endpoint and caches it in the registry.

The agent supplies a candidate slug (found via web_search, e.g. searching
"<company> greenhouse boards" or site:jobs.lever.co <company>). This script
verifies the candidate against the real JSON APIs and, on success, writes the
working entry back into endpoints.json so future runs are instant.

Probe a slug across the three JSON ATSs:
  python3 discover.py probe --company "Ramp" --slug ramp
  python3 discover.py probe --company "Ramp" --slug ramp --registry ../references/endpoints.json --write

Probe a Workday careers URL (agent gets the URL from web_search):
  python3 discover.py workday --company "Citi" --url "https://citi.wd5.myworkdayjobs.com/en-US/2" --write

If nothing verifies, mark the company 'manual' so it's reported as a hand-check link:
  python3 discover.py mark-manual --company "Jane Street" --write
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = 30


def _open(url, method="GET", body=None):
    h = {"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "identity"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    return urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=h, method=method), timeout=TIMEOUT)


def _get(url):
    with _open(url) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _post(url, body):
    with _open(url, "POST", body) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def try_greenhouse(slug):
    d = _get("https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % slug)
    return len(d.get("jobs", []))


def try_lever(slug):
    d = _get("https://api.lever.co/v0/postings/%s?mode=json" % slug)
    return len(d) if isinstance(d, list) else 0


def try_ashby(slug):
    d = _get("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % slug)
    return len(d.get("jobs", []))


def parse_workday(url):
    m = re.match(r"https://([^.]+)\.(wd\d+)\.myworkdayjobs\.com/(?:([a-z]{2}-[A-Z]{2})/)?([^/?#]+)", url)
    if not m:
        return None
    tenant, dc, locale, site = m.group(1), m.group(2), m.group(3) or "en-US", m.group(4)
    return {"tenant": tenant, "dc": dc, "locale": locale, "site": site}


def try_workday(cfg):
    host = "%s.%s.myworkdayjobs.com" % (cfg["tenant"], cfg["dc"])
    api = "https://%s/wday/cxs/%s/%s/jobs" % (host, cfg["tenant"], cfg["site"])
    d = _post(api, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": "intern"})
    return d.get("total", 0)


def write_registry(path, company, entry):
    with open(path, "r", encoding="utf-8") as f:
        reg = json.load(f)
    existing = reg.get(company, {})
    # preserve careers_url / cohort if already present
    for k in ("careers_url", "cohort"):
        if k in existing and k not in entry:
            entry[k] = existing[k]
    reg[company] = entry
    with open(path, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2, ensure_ascii=False)
    print("registry updated: %s -> %s" % (company, entry))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe")
    p.add_argument("--company", required=True)
    p.add_argument("--slug", required=True)
    p.add_argument("--registry", default="../references/endpoints.json")
    p.add_argument("--write", action="store_true")

    w = sub.add_parser("workday")
    w.add_argument("--company", required=True)
    w.add_argument("--url", required=True)
    w.add_argument("--registry", default="../references/endpoints.json")
    w.add_argument("--write", action="store_true")

    m = sub.add_parser("mark-manual")
    m.add_argument("--company", required=True)
    m.add_argument("--registry", default="../references/endpoints.json")
    m.add_argument("--write", action="store_true")

    args = ap.parse_args()

    if args.cmd == "probe":
        results = {}
        for name, fn in (("greenhouse", try_greenhouse), ("lever", try_lever), ("ashby", try_ashby)):
            try:
                results[name] = fn(args.slug)
            except urllib.error.HTTPError as e:
                results[name] = "HTTP %d" % e.code
            except Exception as e:
                results[name] = "err: %s" % e
        print("probe %s (slug=%s): %s" % (args.company, args.slug, results))
        winners = [(k, v) for k, v in results.items() if isinstance(v, int) and v > 0]
        if winners:
            ats, count = max(winners, key=lambda kv: kv[1])
            print("  -> best: %s (%d jobs)" % (ats, count))
            if args.write:
                write_registry(args.registry, args.company, {"ats": ats, "slug": args.slug})
        else:
            print("  -> nothing verified; try another slug or mark-manual")

    elif args.cmd == "workday":
        cfg = parse_workday(args.url)
        if not cfg:
            print("could not parse Workday URL: %s" % args.url)
            sys.exit(1)
        try:
            total = try_workday(cfg)
            print("workday %s %s -> total=%s" % (args.company, cfg, total))
            if total and args.write:
                entry = {"ats": "workday"}
                entry.update(cfg)
                write_registry(args.registry, args.company, entry)
        except urllib.error.HTTPError as e:
            print("workday probe failed: HTTP %d (likely browser-locked) -> mark-manual" % e.code)
        except Exception as e:
            print("workday probe failed: %s -> mark-manual" % e)

    elif args.cmd == "mark-manual":
        if args.write:
            write_registry(args.registry, args.company, {"ats": "manual"})
        else:
            print("(dry run) would mark %s as manual" % args.company)


if __name__ == "__main__":
    main()
