# Local valuation workspace

## Discovery and input preflight

`validate --input CSV` checks the same strict schema used by evaluation, without
fitting or networking. It reports row/player/club counts, seasons and zero minutes.
A successful validation means the CSV is structurally usable; it does not verify
its supplier, rights, historical eligibility or candidate acquisition coverage.

`players --input CSV` returns stable IDs and seasons. `--name` is a case-insensitive
substring; `--club` is a case-insensitive exact match; `--position` and `--season`
are exact filters. Filters combine. Duplicate names remain separate choices by
ID/season. No match is a successful empty list. Source order does not change order.

Input failures return exit 2, empty stdout and an actionable stderr message.
Dates use ISO calendar dates and seasons use `YYYY/YY`. Blank/malformed fields,
duplicate keys, nonfinite amounts and unsafe control characters are rejected.
Zero goals/assists are valid. Zero minutes remain visible but are not scored.

## Saved results and integrity

Add `--save-run NEW_DIRECTORY` to `evaluate`; combine `--compare` with the
optional model extra to save both estimators. Output JSON keeps the selected
legacy/versioned contract. The directory contains exactly `manifest.json`,
`result.json` and `input.json`; schema version 1 uses canonical sorted JSON,
ISO dates and EUR decimal strings. The manifest records:

- Raw-file and canonical input SHA-256, canonical result digest and manifest digest.
- Training, holdout and common paired player-season keys.
- Requested estimator/settings, fixed Ridge alpha, training-only preprocessing,
  unrounded metric arithmetic and cent half-up formatting.
- Package/module identity, Python/platform and optional numerical package versions.
- UTC creation time and numerical tolerance; no absolute source paths or credentials.

`lookup-run --run DIRECTORY --season YYYY/YY --player-id ID [--model median|ridge]`
reads an existing prediction by stable key without fitting.

`verify-run --run DIRECTORY` validates schemas, digests, keys, predictions and
metric consistency without fitting or networking. Full-precision saved predictions
supply metrics; visible cent values are formatted only at presentation. Timestamps
can differ across repeated runs while canonical numerical result digests agree.
No arbitrary pickle/joblib files are accepted.

A digest detects accidental changes and internal inconsistency. It is not a
signature or proof that a supplier, identity or model implementation is authentic.
Only open inputs and generated reports from sources you trust. Run directories
are immutable by convention: writers stage a complete new directory and refuse
an existing destination. Interrupted staging does not publish a partial run.
Retain your original CSV if you need to verify its raw-file digest independently.

## Browser workflow

`report --run DIRECTORY --output NEW_DIRECTORY` verifies saved results, then
writes `index.html` with local presentation assets. It never fits an estimator,
changes predictions or calls an API. Open the file directly in a modern browser.
Search and filters select stable player-season identities; a model switch reads
the saved predictions. A model not saved is unavailable and needs a new run.

The main comparison is the selected estimator's estimate, its dated published
market reference, and signed gap **estimate minus reference**. A positive gap
means a larger model estimate, not a bargain or an investment recommendation.
Position median is labelled as a historical median, not a different learned AI.

Evaluation separates available single-model predictions from common paired rows.
MAE, median absolute error, mean signed error, largest misses and club/position/
age/minutes denominators use the indicated cohort. Zero scored denominators yield
null metrics. Unseen-to-fit sensitivity excludes overlapping training identities
from saved predictions without fitting again.

CSV coverage describes only the supplied rows. It cannot infer missing provider
players or exclusions. Optional acquisition metadata separately distinguishes
pending acquisition, source unavailable, excluded and eligible candidates. A
position unsupported by the fitted estimator remains a model state, even when
its source row is eligible. Candidate coverage and scored coverage have separate
labels and counts.

## Optional portraits and transfer context

Pass `--context CONTEXT_JSON` for independently verified supplementary metadata.
This metadata does not change the input CSV, model features, training labels,
predictions or error metrics. See [the fictional context](../examples/fictional_context.json).

Context version 1 contains `photos`, optional `coverage`, and `fees`, with an ISO
`snapshot_date`. Each photo maps a stable `player_id` to a safe relative PNG/JPEG
path below the context directory, SHA-256, source, permission, explicit
`identity_verified: true`, and kind `authentic` or `fictional`. File bytes, type,
size and dimensions are checked before copying. The report never follows an
image URL. Keep source/permission/identity evidence with your private asset
manifest. Public URLs alone do not grant rights. Current kit imagery identifies
the person; historical club identity comes from cutoff evidence.

A labelled missing/broken portrait is an honest fallback, not completed authentic
headshot coverage. Fictional portraits must be labelled. Do not generate real
player faces, guess identities from names or hide missing portraits from counts.

Each fee entry identifies `player_id`, `season` and normalized `transfers`.
Records specify stable player identity, ISO `date`, `type`, exact `origin` and
`destination`, `fee_status`, `currency`, `amount_eur`, `basis`, `source`, and
explicit `identity_verified`/`record_verified` flags. These flags represent an
external evidence review; the tool cannot establish their truth itself.

Only the first uniquely verified permanent outgoing transfer from the exact
cutoff club, strictly after cutoff and no later than the snapshot, qualifies.
Loans are excluded. EUR units and guaranteed versus total-including-add-ons basis
must be evidenced. No FX conversion, fuzzy club alias, rumour or current-club
inference is applied. Missing/undisclosed is not zero; an explicit verified free
transfer is distinct. A later known fee cannot replace an earlier missing fee.
Conflicts, unknown currency or ambiguous basis remain unavailable with a reason.
Reported fees are context only: they are never the market-reference training
target or an additional accuracy score.

## Methodology and limits

The model predicts retrospective published market-value references. They are
estimates, not observed sale prices or independent ground truth. Dates do not
verify first publication or revision timing. Historical supplier qualification
must precede real fitting; a general-purpose CSV parser cannot prove that a
particular source reference is the first matching-club EUR value in a chosen
window. Keep source-specific rules and provenance in a separate reviewed adapter.

Training uses eligible earlier seasons with labels available by the earliest
holdout cutoff. The optional fixed Ridge model fits log EUR references using
age, minutes, goals, assists and broad position, with preprocessing fitted on
training only. Median remains default. No tuning, clamping, confidence score,
guaranteed fair price or prospective/league-wide accuracy claim is provided.
Observed cohorts used to guide development are development evidence. A genuinely
fresh validation needs an untouched, independently specified cohort. A final-day
participant pool also omits absent players; it is not every league player.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| CSV line/field error | Correct the named row using the CSV contract; do not replace missing values with zero. |
| No holdout/training rows | Check season and chronology; validation alone does not guarantee a fit. |
| Missing model extra | Install `.[model]` in a separate environment and make a new run with `--compare`. |
| Output already exists | Choose a new destination; the tool never overwrites a run/report. |
| Digest/schema mismatch | Restore the original complete saved run. Do not edit hashes to bypass verification. |
| Empty search | Clear filters or choose another ID/season from the input. |
| Unsupported position or zero minutes | Review the explicit status; no substitute estimate is invented. |
| Missing or rejected portrait | Check stable ID, permission, identity verification, digest and safe relative PNG/JPEG path. |
| Fee unavailable | Read its reason. Missing basis, currency, chronology or identity requires evidence, not inference. |
| Browser script blocked or assets missing | Keep the complete report directory together and use a modern browser. Regenerate from a verified run. |

## Local assets

The display typeface is Barlow Condensed Bold, distributed under SIL Open Font
License 1.1. The bundled `OFL.txt` retains attribution/license; the original font
source is [Google Fonts](https://github.com/google/fonts/tree/cffbc424fcb5505f068e47bd9e0ee9c20e0d183b/ofl/barlowcondensed).
No remote fonts, tracking pixels, analytics or image hotlinks are required.
