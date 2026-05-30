# Internship Tracker

Automated daily tracker for **Summer 2027 SWE / technology internship** postings across ~35 finance, fintech, and quant firms. Detects new postings, persists state in Supabase, and emails a formatted digest.

---

## How it works

1. **Fetch** — `fetch_ats.py` hits each company's ATS JSON API (Greenhouse, Lever, Ashby, Workday), applies a match filter, and outputs a clean JSON snapshot.
2. **Diff** — The Claude Code skill compares the snapshot against the Supabase `internship_postings` table to find what's new, still open, or closed.
3. **Email** — A four-section summary is sent via the Gmail MCP to **ismail9@wisc.edu**.

The fetch script uses stdlib only (no pip). The agent (Claude Code skill) handles Supabase and Gmail through MCP servers.

---

## Tracked companies

**Quant / HFT**
SIG, D.E. Shaw, Jane Street, Citadel, Citadel Securities, Two Sigma, Hudson River Trading, Jump Trading, Five Rings, DRW, IMC Trading, Optiver, Akuna Capital

**Fintech**
Stripe, Robinhood, Plaid, Ramp, Brex, Affirm, Coinbase, Block, SoFi, Mercury

**Finance / Banks**
Goldman Sachs, JPMorgan, Morgan Stanley, Bloomberg, Citi, Capital One, Point72, Millennium, FactSet, Broadridge, Fiserv, FIS

---

## Files

| File | Purpose |
|------|---------|
| `fetch_ats.py` | Fetches and filters live postings from ATS APIs |
| `discover.py` | Probes and caches ATS endpoints for unknown companies |
| `endpoints.json` | Company → ATS endpoint registry (read by fetch, written by discover) |
| `SKILL.md` | Claude Code skill definition (run procedure, architecture, rules) |

---

## Match filter

A posting is included only if it matches **all** of:

- **Role term**: `intern`, `internship`, or `summer analyst`
- **Time term**: `2027` or `summer`
- **Field term**: `software`, `engineering`, `technology`, `data`, or `quant`
- **Location**: US or ambiguous (clearly non-US locations are dropped)
- **Not excluded**: PhD-required roles are filtered out

---

## Supported ATS platforms

| Platform | How it's fetched |
|----------|-----------------|
| **Greenhouse** | `boards-api.greenhouse.io/v1/boards/{slug}/jobs` |
| **Lever** | `api.lever.co/v0/postings/{slug}` |
| **Ashby** | `api.ashbyhq.com/posting-api/job-board/{slug}` |
| **Workday** | `{tenant}.{dc}.myworkdayjobs.com` GraphQL search API |
| **manual** | Reported as a careers page link to check by hand |

---

## Running manually

### Fetch today's snapshot
```bash
python3 fetch_ats.py --registry endpoints.json --out /tmp/snapshot.json
```

Add `--all` to ignore the Mon/Thu cohort gating and fetch every company.  
Add `--only "Stripe"` to debug a single company.

### Validate a specific link
```bash
python3 fetch_ats.py --check-url "https://boards.greenhouse.io/..."
```
Returns `OK 200`, `BLOCKED 403` (bot-block, link is live), or `DEAD 404`.

### Resolve an unknown ATS endpoint
```bash
# Probe Greenhouse / Lever / Ashby by slug
python3 discover.py probe --company "Ramp" --slug ramp --write

# Probe a Workday URL
python3 discover.py workday --company "Citi" --url "https://citi.wd5.myworkdayjobs.com/en-US/ExternalCareerSite" --write

# Mark as manual check
python3 discover.py mark-manual --company "Jane Street" --write
```
Omit `--write` for a dry run. Results are cached in `endpoints.json`.

---

## Email digest format

**Subject**: `🎯 Internship Tracker — N New Roles | YYYY-MM-DD`

```
🚨 NEW TODAY — N
  • Company — Role Title
    https://direct-link-from-ats-api/

✅ STILL OPEN
  • Company: N open roles

📋 NOT OPEN YET
  • Company (fetched, zero matches)

⚠️ NEEDS MANUAL CHECK / FAILED
  • Company — check by hand: https://careers.company.com
  • Company — HTTP 500 from workday endpoint
```

---

## Supabase schema

```sql
create table if not exists internship_postings (
  id              bigint generated always as identity primary key,
  company         text not null,
  role_title      text not null,
  posting_url     text not null unique,
  location        text,
  date_first_seen date not null default current_date,
  date_last_seen  date not null default current_date,
  is_active       boolean not null default true
);
```

Keyed on `posting_url`. The agent inserts new rows, updates `date_last_seen` for still-open ones, and marks rows `is_active = false` only for companies that were actually fetched that run (not for `manual` or `failed` companies).

---

## Cohort gating

Large-bank companies (Goldman Sachs, JPMorgan, Morgan Stanley, Bloomberg, Citi, Capital One, Point72, Millennium, FactSet, Broadridge, Fiserv, FIS) are tagged `"cohort": "mon_thu"` and only fetched on Mondays and Thursdays to reduce noise. Use `--all` to override.

---

## Known limits

- **Goldman Sachs** — browser-locked Workday tenant; lands in manual check.
- **Block** — uses SmartRecruiters (not supported); lands in manual check.
- **Workday** — matched on title + location only (no description in the list endpoint).
- Never constructs or guesses posting URLs — all links come verbatim from ATS API fields.

---

## Running via Claude Code skill

The `internship-tracker` Claude Code skill wraps the full run procedure: endpoint discovery, fetch, Supabase diff, link validation, and email. Trigger it with:

> "Run the internship tracker" / "Check for new internships" / "Do the morning internship check"
