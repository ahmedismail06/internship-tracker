---
name: internship-tracker
description: >-
  Check company career pages for new Summer 2027 software-engineering / technology
  internship postings, persist results in Supabase, and email a daily summary via Gmail.
  Use this whenever the user asks to run the internship tracker, check for new internships,
  do the morning internship check, or run the scheduled internship routine — and use it
  for any request about tracking, diffing, or reporting on internship/summer-analyst postings
  across the tracked finance and fintech companies, even if they don't name the skill.
---

# Internship Tracker

Finds new **Summer 2027 SWE / technology internship** postings across a fixed company
list, stores state in Supabase, and emails a four-section summary to **ismail9@wisc.edu**.

## The one rule that matters most
**Never emit a posting URL that didn't come verbatim from `fetch_ats.py`'s output.**
The script only outputs links pulled straight from ATS API fields. Do not construct,
guess, or lift links from web-search snippets — that is what produced the dead links before.
For companies in the `manual_check` list, report their `careers_url` labeled "check by hand";
never invent a deep link for them.

## Architecture (why it's split this way)
- `scripts/fetch_ats.py` does the deterministic work: fetch ATS JSON, filter matches,
  validate links. Same code every run → no flaky re-derivation. **Stdlib only, no pip.**
- `references/endpoints.json` is the company→endpoint cache. `discover.py` writes to it;
  `fetch_ats.py` reads it. It self-heals: unresolved companies get discovered once and cached.
- **You** (the agent) handle Supabase and Gmail through their MCP servers, because the
  new-vs-seen diff needs stored history and sending mail is a tool call.

Assume the skill lives at `~/.claude/skills/internship-tracker`. Run scripts from there:
`cd ~/.claude/skills/internship-tracker/scripts`.

---

## Run procedure

### 1. Resolve any unknown endpoints (mostly first run only)
Look at `references/endpoints.json`. For each in-scope company with `"ats": "unknown"`:

- Read its `hint`. If the hint is `likely_custom` or `*_browser_locked`, do a quick check
  but expect to fall back to manual.
- `web_search` for a candidate slug, e.g. `"<company> greenhouse boards"`,
  `site:jobs.lever.co <company>`, `site:jobs.ashbyhq.com <company>`, or for banks
  `"<company> myworkdayjobs"`.
- Verify and cache:
  - JSON ATS: `python3 discover.py probe --company "<C>" --slug <slug> --write`
  - Workday: `python3 discover.py workday --company "<C>" --url "<myworkdayjobs URL>" --write`
- If nothing verifies after a reasonable try:
  `python3 discover.py mark-manual --company "<C>" --write`

Skip companies already resolved (`greenhouse`/`lever`/`ashby`/`workday`/`manual`). Only
re-discover a resolved company if it shows up in `failed` on a later run (it may have migrated ATS).

### 2. Fetch the current snapshot
```
python3 fetch_ats.py --registry ../references/endpoints.json --out /tmp/snapshot.json
```
(`fetch_ats.py` auto-applies the Mon/Thu cohort gating by today's weekday. Use `--all`
only for a manual full sweep.) The snapshot contains: `postings` (current live matches),
`counts_by_company`, `zero_match_companies`, `manual_check`, `failed`.

### 3. Diff against Supabase (via the Supabase MCP)
First run only: ensure the table exists.
```sql
create table if not exists internship_postings (
  id bigint generated always as identity primary key,
  company text not null,
  role_title text not null,
  posting_url text not null unique,
  location text,
  date_first_seen date not null default current_date,
  date_last_seen  date not null default current_date,
  is_active boolean not null default true
);
```
Then reconcile, keyed on `posting_url`:
- **In snapshot, not in DB** → INSERT (`date_first_seen` = today, `is_active` = true). These are **NEW**.
- **In snapshot and in DB** → UPDATE `date_last_seen` = today, `is_active` = true. (STILL OPEN.)
- **In DB, active, not in snapshot today** → UPDATE `is_active` = false.
  *Only do this for companies that were actually fetched today* — never deactivate a company
  that landed in `manual_check` or `failed`, or you'll churn rows on a transient outage.

### 4. Validate the NEW links only
For each NEW posting (from step 3), confirm the link is live:
```
python3 fetch_ats.py --check-url "<posting_url>"
```
- `OK 2xx` or `BLOCKED 401/403/429` → keep (403 = bot-block in our fetcher, not a dead link;
  it opens fine in a browser).
- `DEAD 404/410` → drop it from the NEW list and delete the row you just inserted.

### 5. Build the summary (chat output + email body, identical)
```
🚨 NEW TODAY — <N>
  • <Company> — <Role title>
    <direct URL>
  (or: "No new postings today.")

✅ STILL OPEN
  • <Company>: <count>     ← from counts_by_company / active DB rows

📋 NOT OPEN YET
  • <companies fetched with zero matches, from zero_match_companies>

⚠️ NEEDS MANUAL CHECK / FAILED
  • <Company> — check by hand: <careers_url>     ← manual_check
  • <Company> — <reason>                          ← failed (and re-discover next run)
```

### 6. Email via the Gmail MCP
Send to **ismail9@wisc.edu**, even when N = 0.
- Subject: `🎯 Internship Tracker — <N> New Roles | <YYYY-MM-DD>`
- Body: the exact four sections from step 5.

Print the same summary in chat so a manual run is visible too.

---

## Notes & known limits (state honestly in the ⚠️ section when relevant)
- **Goldman Sachs** runs a browser-locked Workday tenant; expect it to land in manual.
- **Workday** postings are matched on **title + location only** (the list endpoint has no
  description), so a Workday role whose title omits both "2027" and "summer" won't match.
- **Block** is on SmartRecruiters (not one of the four supported feeds) → manual unless you
  later add a fetcher.
- The US-location filter keeps ambiguous/remote locations and drops only clearly non-US ones.
- This skill never creates accounts, never submits applications, and only ever reads public
  job data and writes to the user's own Supabase + sends the user's own summary email.
