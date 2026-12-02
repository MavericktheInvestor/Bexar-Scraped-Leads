# Bexar County Motivated Seller Lead Scraper

Automated daily scraper for Bexar County, San Antonio TX public records.
Collects motivated seller signals from the County Clerk portal and enriches
them with BCAD parcel/address data.

---

## File Structure

```
.github/
  workflows/
    main.yml            ← GitHub Actions (existing 12:00 UTC schedule + manual)
scraper/
  fetch.py              ← Main scraper (Playwright + requests)
  requirements.txt      ← Python dependencies
dashboard/
  index.html            ← Live intelligence dashboard (GitHub Pages)
  records.json          ← Latest run data (auto-updated)
data/
  records.json          ← Mirror of dashboard/records.json
  leads.csv             ← GHL-ready CSV export
```

---

## Lead Types Scraped

| Code | Label |
|------|-------|
| AFFH | Affidavit of Heirship |
| SUBTRST | Substitute Trustee |
| NOFC | Notice of Foreclosure |
| TAXDEED | Tax Deed |
| LNCORPTX | Corp Tax Lien |
| LNIRS | IRS Lien |
| LNFED | Federal Lien |
| PRO | Probate |
| LP | Lis Pendens |

These are the user-approved focus types. LP is not collapsed into NOFC, and
the three tax-lien codes remain distinct. Historical records are preserved;
nonfocus legacy categories remain explicitly distinguishable on the dashboard.
Generic AFFIDAVIT/APPOINTMENT labels require subtype review, not automatic
heirship/substitute-trustee classification. Releases are not active liens.
See [the approved focus specification](docs/scraper-focus-spec.md).

---

## Seller Score (0–100)

| Component | Points |
|-----------|--------|
| Base score | 30 |
| Per distinct supported flag | +10 |
| LP + Foreclosure combo | +20 |
| Amount > $100k | +15 |
| Amount > $50k | +10 |
| Filed within 7 days | +5 |
| Has property address | +5 |

**Flags:** Lis pendens · Pre-foreclosure · Tax lien · Probate / estate ·
Affidavit of heirship · Substitute trustee · Tax deed · LLC / corp owner ·
New this week. Amount tiers do not stack. The separately specified recency
bonus is in addition to the New this week flag increment. LP + NOFC is scored
once after owner merging, not repeatedly according to input order. Missing
amounts or unusable addresses do not earn those bonuses.

---

## Setup

### 1. Fork / clone this repo

### 2. Enable GitHub Pages
- Settings → Pages → Source: **GitHub Actions**

### 3. Enable Actions
- Actions tab → enable workflows

### 4. Run manually
- Actions → "Scrape Bexar County Leads" → Run workflow

The existing hosted schedule is 12:00 UTC. It is not changed by this focus
update. Successful processing pushes JSON/CSV and triggers dashboard
publication; county access denial, unresolved archive conflicts, or other
validation failures still block acceptance. A configured schedule is not proof
of successful unattended collection.

---

## Local Development

```bash
pip install -r scraper/requirements.txt
python -m playwright install --with-deps chromium
python scraper/fetch.py
```

Output files: `dashboard/records.json`, `data/records.json`, `data/leads.csv`

---

## GHL Import

Use `data/leads.csv` — columns match GoHighLevel contact import format:

- First Name, Last Name
- Mailing Address / City / State / Zip
- Property Address / City / State / Zip
- Lead Type, Document Type, Date Filed, Document Number
- Amount/Debt Owed, Seller Score, Motivated Seller Flags
- Source, Public Records URL

---

## Data Sources

| Source | URL |
|--------|-----|
| Bexar County Clerk | https://bexar.tx.publicsearch.us/ |
| BCAD Bulk Parcel Data | https://www.bcad.org/ |

---

## Notes

- The scraper uses Playwright (Chromium) to navigate the clerk portal's
  JavaScript-heavy search UI.
- BCAD enrichment uses the official `maps.bcad.org` ArcGIS property table (MapServer/9).
  It queries small, ordered batches of complete owner-name variants only after
  county collection succeeds; it does not download the entire appraisal roll.
  The latest valuation year among each matching property's returned rows is
  retained internally (not independently verified as the county's current year);
  no appraisal value is used to change the seller-scoring formula.
- Enrichment rejects API errors, incomplete/repeated pages, and changing counts.
  Any failed batch discards all enrichment for that run. Multiple properties
  for the same name are left unmatched; surname-only matches are not accepted.
  Existing filing addresses are preserved and only missing fields are filled.
- A county-portal security verification or access denial remains a collection
  blocker. The scraper does not bypass that protection; restore a supported,
  authorized county/vendor access route before expecting fresh filings.
  Passing regression tests or working BCAD enrichment alone is not proof of
  a successful live county collection. Failed collection preserves accepted
  dashboard data and does not request parcel enrichment.
- All records are stored as JSON; no database required.
- Nonfocus types are excluded from focused exports, while ambiguous type labels
  retain their raw evidence for review. Invalid/incomplete source identities,
  counts, coverage, or capture freshness fail closed rather than being skipped.
- Retry logic: 3 attempts per document type with 3-second backoff.

## Local public-browser collection → GitHub processing

The optional local handoff keeps GitHub responsible for enrichment, scoring,
owner merging, SUBTRST archival, exports, Sheets updates, and dashboard publication.
It does not transfer browser sessions, cookies, credentials, or account tokens.
The existing scheduled county collection is unchanged (the active `main.yml`
schedule is 12:00 UTC); local processing must be explicitly dispatched.

1. Install the Windows-only collector dependency with
   `python -m pip install -r scraper/requirements-local.txt`. An isolated local
   dependency directory is also supported when the host Python has no pip.
   Run `python scraper/local_edge_collector.py --help` for the collector CLI.
   Use an already open county window with `--window-handle`, or allow the
   collector to open its own normal Edge window. `--activate-window` explicitly
   permits brief activation of that new window for initial rendering, then
   restores the previous focus unless the user has switched to another window.
   Windows must be awake, unlocked, and signed in. The county's ordinary public
   search currently serves results without an application sign-in; an existing
   signed-in Edge session is also supported. The collector never completes orders
   or interacts with login/security verification controls. It does not install
   or enable a daily schedule on its own.

   Collect **all raw public filings**, not only target leads, through the authorized
   local Windows browser. Pin the end date to the county's latest certified
   published-index date; future/unpublished dates can be silently rejected by the
   portal even when their text appears in the fields. The range is that available
   end date minus the requested lookback (90 days produces 91 inclusive calendar
   days), partitioned into contiguous windows of at most seven days. Keep the complete JSON outside
   the repository until ready to publish. Never publish browser/profile data.
   `--checkpoint-dir` can retain only fully verified individual windows for a
   same-range retry. Each cached window is revalidated against its SHA256,
   schema, counts, date bounds, and 24-hour freshness limit before reuse. These
   working files are not a publishable partial full-range source; final output
   is written only when all requested windows are complete.

   To discover the available date from the normal Quick Search footer instead
   of assuming the current calendar date:

   ```bash
   python -m scraper.local_edge_collector --latest-published --lookback-days 7 --activate-window --checkpoint-dir "C:/path/working-windows" --output "C:/path/complete-source.json"
   ```

   Explicit `--start-date` and `--end-date` remain available together; do not
   combine them with `--latest-published`. Missing, invalid, or conflicting
   certified dates stop collection. A published end date must not be future
   dated or more than 31 days behind UTC today. This availability guard does
   not extend the separate 24-hour capture freshness limit.
2. Deploy the local-handoff code and workflow to `main` before using the publisher.
   With the existing authenticated GitHub CLI, explicitly run:

   ```bash
   python -m scraper.local_source_handoff "C:/path/to/complete-source.json"
   ```

   **This command performs external writes:** it validates the full source,
   creates deterministic gzip bytes (`mtime=0`), updates only
   `data/local_county_source.json.gz` on `main` in the allowlisted repository
   `MavericktheInvestor/Bexar-Scraped-Leads`, reads those bytes back and verifies
   SHA256, then dispatches `main.yml` with `source_mode=local`,
   `local_source_sha256=<verified digest>`, `lookback_days=<validated manifest lookback>`, and
   `local_source_end_date=<the validated manifest end date>`.
   An existing-file SHA is included in the atomic Contents API update; conflicts
   fail rather than overwrite silently. Run this only when publishing is authorized.
3. Inspect the dispatched Actions run and downstream Sheets/dashboard results.
   Dispatch acceptance is **not** proof that processing or deployment succeeded.
   A changed source file after dispatch will fail the pinned hash check.
   UTC midnight does not silently change the explicitly pinned date range;
   capture freshness is still rechecked at processing time.

Manual Actions dispatch is also supported: select `source_mode=local`, use
the normal `lookback_days=7` default (or an explicit backfill up to 90), and supply
SHA256 of the exact committed gzip file plus `local_source_end_date` matching
the manifest. The end-date pin is required for local mode; missing or invalid
pins fail before source loading, enrichment, or exports. Local lookback must be
1 through 90 days. The workflow uses only the fixed path
above, skips Chromium installation, and the scraper skips county proxy/browser
collection. Other enrichment and Sheets authentication are unchanged.

The validator rejects mismatched bounds, invalid literal identifiers, malformed
schemas, duplicate identities, incomplete/gapped/overlapping/oversized windows,
count discrepancies, and captures older than 24 hours or more than five minutes
in the future. Limits: 25 MiB source file, 128 MiB decompressed JSON, and 150,000
raw records. All rows are validated before enrichment or any export/Sheets write.
Document numbers must remain exactly 11 ASCII digits; no identifier repair occurs.
Clerk links use the public portal landing page, not a guessed document URL.
No local source environment variable means the original county path is used.
