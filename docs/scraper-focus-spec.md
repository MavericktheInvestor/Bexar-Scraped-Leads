# Approved scraper focus specification

## Authority and scope

Baseline: the user-provided **Scraper Bot Python developer.docx**, especially its lead-type, capture, scoring, output, and GitHub sections. The user's subsequent explicit focus selection overrides its broader lead-type list.

This change updates classification, scoring, normal lookback defaults, dashboard filters, and export representation. It does not overwrite historical records, resolve archive owner conflicts, launch processing, publish datasets, change CRM records, or remove collection/security/freshness guards.

## Exact focus codes

| Code | Label |
|---|---|
| AFFH | Affidavit of Heirship |
| SUBTRST | Substitute Trustee |
| NOFC | Notice of Foreclosure |
| TAXDEED | Tax Deed |
| LNCORPTX | Corp Tax Lien |
| LNIRS | IRS Lien |
| LNFED | Federal Lien |
| PRO | Probate |
| LP | Lis Pendens |

LP and NOFC remain distinct. The three tax-lien codes remain distinct. New leads outside these focus types are not included in the focused export; existing historical records are not deleted or relabeled.

Use exact normalized type-code/full-label aliases, not reciprocal prefix matching. Generic AFFIDAVIT does not prove heirship; generic APPOINTMENT does not prove a substitute-trustee filing. Retain their raw evidence and report classification-review counts rather than inventing subtypes. Releases are not active liens or active lis pendens. A generic STATE TAX LIEN does not prove a corporation tax lien, and a federal label without IRS evidence does not prove an IRS-specific classification.

## Lookback and scoring

- Normal lookback: **7 days**, through the existing validated available-index end-date mechanism. Keep the actual date range visible. This retains the established start=end-minus-lookback convention; it is not a promise of seven complete calendar dates ending today when the county's certified index is delayed.
- Explicit backfills remain possible up to the existing 90-day limit; no hidden 90-day default in local collection/publication.
- Base score: **30**; **+10 per distinct supported flag**.
- **+20 once** for LP plus NOFC evidence belonging to the same merged owner.
- Amount bonus uses the highest applicable tier: **+15 above $100,000**, otherwise **+10 above $50,000**. Unknown amounts receive no amount bonus; do not invent debts or sum overlapping filings.
- **+5** for new-this-week evidence and **+5** for a usable property address; cap the score at **100**.
- Interpret the original flag list literally: New this week can contribute its distinct-flag increment plus the separately specified recency bonus. Use an actual UTC seven-day recency boundary, independently from a backfill or delayed published-index window.
- Add neutral flags for the requested AFFH, SUBTRST, and TAXDEED types. Do not retain the later type-specific +35/+30/etc. weights or repeated generic stacking bonuses.
- Preserve exact document identities and all merged type evidence. Merged scores must not depend on input order; export all member type codes without collapsing LP/NOFC or tax subtypes.

## Outputs and retained protections

Retain JSON outputs in `dashboard/records.json` and `data/records.json`, the original GHL-compatible CSV headers, and Google Sheet field layout. Dashboard filters show all nine focus types, including zero counts, with legacy types explicitly distinguishable. Filtering/counting/CSV must account for secondary types on merged owners.

Preserve existing institution/contact protections, coherent address groups, pre-merge raw SUBTRST capture, archive conflict checks, TLS, fixed endpoints, completeness validation, literal identifiers, capture freshness, and source hash/date pins.

## Unresolved operational matters

- Publishing remains paused for the separately documented legacy SUBTRST owner conflict. Excluding an ambiguous label is not evidence that the historical conflict has been resolved.
- The Word document does not contain Python source or a resolved bulk DBF URL. Do not restore obsolete parcel download URLs or discard the validated current provider merely to match the old prompt literally.
- Its cron expression is malformed. No schedule/time-zone change is authorized or inferred here.
- A broad county index label alone cannot confirm AFFH/SUBTRST subtypes. Missing amounts and unverified direct-document links require genuine source evidence; this change does not fabricate them or authorize document purchases.
