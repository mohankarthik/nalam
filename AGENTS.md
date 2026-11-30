# AGENTS.md

Guidance for AI coding agents working in this repository.

## What nalam is

Family health record pipeline for a family. Scanned documents (labs, scans, consults,
prescriptions, discharge summaries, insurance) land in Google Drive; nalam files them into
Paperless-ngx, extracts structured observations into SQLite, answers questions over them, and pushes
follow-up reminders to Todoist.

Sibling service to **gajana** (personal finance, `~/gajana`). Same shape on purpose: supercronic in
a long-running container, `secrets/` bind-mount, config-driven parsing, Uptime-Kuma push, ansible
deploy. **When in doubt about how to do something here, look at how gajana does it.**

## Commands

**Always use the venv** (`./venv/bin/python`, or activate it). Like gajana, nalam has its own
`venv/`; do not `pip install` into the system interpreter.

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt   # first time

# --- Phase 0: Drive -> Paperless ---
./venv/bin/python run_sync.py --dry-run     # plan; uploads nothing
./venv/bin/python run_sync.py               # idempotent; safe to re-run
./venv/bin/python run_sync.py --report      # what Paperless refused to consume

# --- Phase 1: PDFs -> health.db ---
./venv/bin/python run_extract.py --limit 5  # extract 5 lab reports
./venv/bin/python run_extract.py            # all lab reports
./venv/bin/python run_extract.py --discharge  # discharge summaries
./venv/bin/python run_extract.py --review   # what is not trusted, and why
./venv/bin/python run_extract.py --reclassify  # re-resolve unnamed analytes (FREE, no LLM)

# --- Telegram on-demand extraction (docs/telegram_ingest_queue.md) ---
./venv/bin/python run_extract_queue.py  # drain the queue Telegram filing adds to; cron, 1 min

# --- Medicines ---
./venv/bin/python run_meds.py --list --person dad
./venv/bin/python run_meds.py --reconcile
./venv/bin/python run_meds.py --decide dad "FARONEM" stopped 2023-03-04

# --- Tests ---
./venv/bin/python -m pytest              # 550+ regressions, offline and free
./venv/bin/python -m tools.reresolve_drugs --dry-run --db path/to/health.db  # backfill drug generics (offline)
./venv/bin/python -m tools.extract_golden      # regenerate golden cache (slow, costs money)
./venv/bin/python -m tools.import_master_sheet # DISABLED: seeded the codebook once; refuses to run (writes the old pre-consolidation schema)
./venv/bin/python -m tools.export_analytes     # codebook -> ~/nalam-analytes-review.md
./venv/bin/python -m tools.loinc_coverage      # codebook vs licensed LOINC table -> docs/loinc-coverage-review.md
./venv/bin/python -m tools.conditions_coverage # conditions buckets vs ICD-10-CM table -> docs/conditions-coverage-review.md
./venv/bin/python -m tools.migrate_icd_codes ~/docker-stacks/nalam/config/health.db  # add+backfill encounters.icd_codes
./venv/bin/python -m tools.migrate_encounter_key ~/docker-stacks/nalam/config/health.db  # re-key encounters + add doctor/speciality (rebuild)

# --- Condition review (triage unmapped encounter diagnoses) ---
./venv/bin/python -m tools.conditions_review ~/docker-stacks/nalam/config/health.db        # worksheet -> ~/nalam-conditions-review.md
./venv/bin/python -m tools.conditions_review_apply ~/docker-stacks/nalam/config/health.db  # apply filled worksheet
#   ACTION column:  = Correct Text (fix OCR)   @bucket (map)   +key : CODE [: aliases] (new)   ignore: term   - (drop)
```

**LLM calls go through the host CLI gateway** (`/run/agentic/llm.sock`) via `src/llm_client.py`
(with `gemini` primary and `claude` fallback), so zero LLM API keys live inside the container.
In production, `homelab/services/nalam/docker-compose.yml` (`deploy_nalam.yml`) bind-mounts
`/root/.local/state/agentic/gateway:/run/agentic:ro`, and the host `llm-gateway.service` stages
PDF attachments in `0700` ephemeral temp dirs wiped in `finally:` blocks after each call.

**Bot chat events and replies go through the host unified chat bridge** (`/run/agentic/chat.sock`,
channel `"medical"`) via `src/chat_client.py`. Bot credentials (`secrets/telegram.json` /
`TELEGRAM_BOT_TOKEN`), `allowed_chat_id`, `allowed_users`, and attachment spooling live on the
host bridge, not inside the container; `plugins/telegram_bot/settings.json` only holds optional
`transport` (`"telegram"` or `"matrix"`, default `"telegram"`) and `enabled` settings.

**`pytest` is offline and costs nothing** — it reads cached extractions from
`tests/fixtures/extracted/`. Only regenerate that cache when the prompt or the model
changes, and when you do, **clear it first**: a cache half-built from two different
prompts is a silent correctness trap.

## The one rule that matters

**The correspondent is the patient.** A document filed against the wrong family member is the worst
failure this system can have — worse than not ingesting it at all. So:

- Each person in `data/people.json` names the **full path** to their own folder (`directory`) and a
  Paperless correspondent. The sync walks exactly those folders and nothing else — there is no shared
  root, none is assumed, and a folder belonging to no listed person is simply never looked at (not
  guessed, not aborted on). A document's identity (`documents.source_path`, the sync state key) is the
  person's people.json **key**, not the folder's on-disk name — so renaming a Drive folder never re-keys a document or re-triggers extraction. A new family member is added by editing `people.json`.
- `Paperless.correspondent_id()` defaults to `create=False`. An unexpected person name means the map
  is wrong, not that a new patient appeared.
- Nothing infers a patient from document *content* while the folder path is authoritative.
- `validator.check_document()` cross-checks the name **printed on the report** against the folder it
  came from. Mismatch → the whole document is quarantined. This catches a misfiled scan.

## The four traps (all of them cost real bugs; all have regression tests)

The golden test caught every one of these. **Gemini transcribed correctly every single time** — each
bug was in *our* post-processing. That is what the verbatim-copy prompt buys you: when something is
wrong, you know where to look.

1. **A qualifier is identity, not noise.** `serum`, `direct`, `total`, `fasting` must NEVER go in
   `normalize.NOISE`. Stripping `direct` once reduced `Direct Bilirubin` to `{bilirubin}`, which then
   also matched *Total* and *Indirect* Bilirubin — putting one test's value under another's name.

2. **An MHC report is five examinations stapled together**, not a lab report. Test names collide
   across sections and mean different things: `RBC` under `URINE ROUTINE` is a dipstick finding
   (`Negative`), under `COMPLETE BLOOD COUNT` it's a cell count (`5.83`). `Impression` exists in both
   the eye exam and the abdominal USG. The model reports the **section heading** and
   `normalize._domain_compatible()` refuses cross-section matches.

3. **Units are never assumed.** A 2021 report printed Vitamin D as `31.29 nmol/L`; the codebook keeps
   it in ng/mL with a 30–80 range. Unconverted, it looks normal against a scale it doesn't belong to.
   `src/units.py` converts to the codebook's unit, and an **unknown unit refuses** rather than
   guessing. Guessing is how a value ends up 10× wrong while looking plausible.

4. **Two results claiming one analyte are both untrusted.** If a report yields two `HbA1c` rows, one
   is silently overwriting the other and we can't know which is real. `normalize.resolve()` refuses
   both and sends them to review.

The through-line: **refusing is safe, guessing is not.** Every ambiguity in this codebase resolves to
the review queue, never to a coin flip.

## Ground truth (`tests/fixtures/golden.json`)

824 values the user typed by hand from the original reports, 2010–2025; 481 have a source PDF still
in Drive. This is the only thing that can tell us whether the LLM is lying, and most projects like
this have nothing equivalent.

`tests/test_golden.py` distinguishes two failures, and **they are not the same severity**:

- **MISMATCH** — we produced a different value than the human. A wrong number in a medical record.
  Fails the build.
- **UNCOVERED** — the human has a value we didn't produce. A missing alias, or a value quarantined
  for good reason. Reported, does not fail. *A gap is not a lie*, and conflating the two would train
  us to paper over real errors.

Adjudicated disagreements — cases where the DOCUMENT is right and the SHEET is wrong, each proven
against the PDF's own text layer — live in `tests/fixtures/sheet_errors.json` (gitignored: they
contain real values). The golden test excludes them but still prints them, so they stay visible
facts rather than folklore.

## Nothing personal in this repository

Real names, real paths, real values, real health records: **none of it is committed.** The code holds
the shape of the problem; the config holds the family.

| Committed (generic) | Gitignored (personal) |
|---|---|
| `data/settings.example.json`, `data/people.example.json` | `data/settings.json`, `data/people.json` |
| `data/analytes.json` (the codebook), `data/ignored_analytes.json`, `data/units.json`, `data/drugs.json` — medical knowledge, no identities | `data/settings.json`, `data/people.json`, `data/promoted.json` |
| `src/`, `tests/`, `tools/` | `data/health.db`, `data/state/`, `secrets/`, `data/loinc.csv` (licensed) |
| | `tests/fixtures/` — golden values, raw extractions, adjudicated errors |

**Relationships are config, not code.** `data/people.json` carries each person's own aliases
("dad", "appa"); `src/people.resolve()` just looks them up. Every family names itself differently and
the software should have no opinion about it.

If you add an example to a docstring, invent one. Do not paste a real name, a real value, or a real
file path into anything that gets committed.

## Data flow

```
{medical_root}/{Person}/{Specialty}/{YYYY-MM-DD} - {Title}.pdf
        │            │              │
        │            │              └─ title + document date
        │            └───────────────── tag   (data/specialties.json)
        └────────────────────────────── correspondent = patient (data/people.json)
        │
        ▼  src/drive_sync.py
Paperless-ngx  (OCR, dedupe, full-text search, viewer — pre-existing, not ours)
        │
        ▼
data/health.db  →  web UI / MCP server / Telegram bot / Todoist reminders
```

## Key facts about the source data

Established by survey; don't re-derive:

- **Extension is unreliable.** Some real PDFs have no extension at all. `sniff()` reads magic bytes,
  but only for the unlabelled ones — this walks an rclone mount that fetches the whole object on
  open, so opening every file to read 8 bytes downloads the entire folder.
- **Office files cannot be consumed.** Paperless without a Tika/Gotenberg container skips xlsx/docx.
  They are reported, never silently dropped.
- **Most filenames start with `YYYY-MM-DD`**, so the document date is usually free.
- Image files are mostly *not* handwriting — many are DICOM exports. Real handwriting lives inside
  scanned PDFs.

## Paperless conventions (pre-existing — follow them, don't invent)

Paperless already held 140 documents before nalam. Its taxonomy:

- **correspondent** = the person (`Patient A`, `Patient B`, `Family`, …)
- **document_type** = top-level category (`Medical`, `Work`, `Identity`, …)
- **tag** = `Category/Subcategory` (`Medical/Insurance`, `Work/Payslip`, …)

Insurance is filed against the `Family` correspondent, not a person. 11 insurance PDFs were already
imported by hand; Paperless rejects them on re-upload by checksum, which is the intended behaviour.

## Uploads go through the REST API, not the consume folder

The consume directory cannot set correspondent, tags or document date. `src/paperless.py` posts to
`/api/documents/post_document/` instead. Requires an API token in `secrets/paperless.json`
(`{"token": "..."}`) — mint it in the Paperless UI under the user menu → My Profile → API Auth Token.

## Planned (not yet built)

Phase 1+ is specified in `/root/health_records/PLAN.md`. The load-bearing decisions:

- **Verbatim extraction.** The LLM copies values exactly as printed and never reformats, converts, or
  computes. Deterministic code does all parsing. Copied from gajana's `_EXTRACTION_PROMPT`.
- **The PDF text layer is the token oracle.** A value not literally present in the text layer is
  quarantined, not committed. Copied from gajana's `StatementValidator`.
- **Documents check themselves.** Cross-check the patient name printed on the report against the
  folder it came from. Mismatch → quarantine. (gajana's `reconcile_summary` trick.)
- **`data/analytes.json` is the codebook**: one file, **keyed by LOINC id**, ~92 analytes, each with
  its canonical `name`, `official_name` (LOINC long common name), `equivalents`, `aliases`, `segment`,
  `ucum`, and per-sex `ranges`. Committed — it holds no identities, only generic medical knowledge.
  It was consolidated from four earlier files (`analytes.json` + `analytes_extra.json` + `aliases.json`
  + `loinc.json`) by `tools/merge_codebook.py`; codes were reviewed by hand against the licensed
  `data/loinc.csv` (see `docs/loinc-coverage-review.md`, `tools/loinc_coverage.py`). `load_codebook()`
  re-indexes it **by name** in memory — every consumer (the DB's `observations.analyte`, range
  lookup, `match()`, the web UI) identifies an analyte by name, not by code, so nothing was re-keyed.
- **`data/conditions.json` is the condition codebook** (Phase C, ICD-10). 77 buckets, each a colloquial
  <-> clinical alias set given a standard **ICD-10-CM** identity (`icd10` 3-char category list +
  `icd10_title`). Exactly like the analytes codebook, the **bucket KEY stays the runtime identity**
  (`meds.for_condition`, `qa`, the webapp encounters filter key on it — never on the code, never
  stored in `health.db`); the code is an added FIELD, no re-keying. Buckets are 1:1 with a category;
  a colloquial umbrella that spans several (`heart disease`, `stomach bug`, `kidney problem`) is
  repeated as an alias across its clinical children so `expand()` still widens across all of them.
  Matching stays WHOLE-WORD token containment (a raw-substring bug once made `RA` match `library`) —
  guarded by `tests/test_conditions.py`, do not regress it. Codes verified against the licensed
  `data/icd10cm.csv` (gitignored) by `tools/conditions_coverage.py`. Discharge summaries that PRINT
  an ICD-10 code land it in `encounters.icd_codes`, parsed at ingest and validated against the baked
  `data/icd10_categories.json` (committed, generic) so a nutrition token like `B12` is refused, not
  captured; a printed code that contradicts its diagnosis's bucket is logged (`conditions.reconcile`).
- **A diagnosis that maps to no bucket is REVIEWED, not left raw forever.** `conditions.is_undecided`
  (unmapped AND not in `data/conditions_ignore.json`) drives an amber badge on the encounters page and
  `tools/conditions_review.py`'s worksheet (grouped by document, links to each Paperless scan). Settle
  each with `tools/conditions_review_apply.py`: **`= text`** fixes the OCR in the DB (a human reading
  handwriting beats re-running the model; `encounters` is `INSERT OR IGNORE` so re-ingest never clobbers
  the fix; old→new logged to stderr; the Paperless scan + prod backups are the provenance),
  **`@bucket`** maps, **`+key : CODE`** creates a
  bucket, **`ignore: term`** adds a GENERIC term to `conditions_ignore.json` (committed, no PII —
  the condition analogue of `ignored_analytes.json`), **`-`** drops unreadable garbage from the DB
  (matched by value; better than hoarding junk in an ignore list). New buckets add an alias only when
  the key doesn't already match AND it's digit-free, so a dated/record-specific string never reaches the
  committed codebook. Prod is fully triaged: every diagnosis maps, is ignored, or was dropped.
- **Analytes we chose not to track live in `data/ignored_analytes.json`** (echo measurements — now
  radiology; derived ratios; CPAP device metrics; qualitative urine; imaging buckets). A printed name
  that matches one is dropped **silently** at ingest (`normalize.is_ignored`, domain-gated like the
  matcher) instead of flooding the review queue. Baked into the image; the codebook is bind-mounted.
- **The codebook is edited directly** (and via the web UI's promote/reject path). Promotions land in
  `data/promoted.json` (name-keyed, machine-written, gitignored) **without a LOINC code** — a fast
  allowlist. They **graduate** into `analytes.json` with a real code via the same review pass
  (`tools/loinc_coverage.py` → assign against `loinc.csv` → fold in; see `tools/fold_promotions.py`
  for the last batch). Do not re-import from the old master Sheet — its historical values are already
  ingested into `health.db` and preserved as the extractor's golden test.
- **`health.db` is the source of truth.** Opposite of gajana, where Sheets is primary. Corrections go
  through the chat-bot review cards and the web review UI, not a spreadsheet.

## Architecture boundaries (target modular monolith)

Enforce downward-only dependencies across layers:

```text
adapters (plugins/, src/webapp/, run_*.py, future MCP/Todoist)
   └─▶ services (src/meds.py, src/qa.py, future clinical/filing)
          └─▶ pipeline (src/extractor.py, src/ingest.py, src/validator.py, src/oracle.py)
                 └─▶ codebooks & entities (src/normalize.py, src/units.py, src/drugs.py, src/conditions.py, src/radiology.py)
                        └─▶ storage & infra (src/db.py, src/paperless.py, src/drive_sync.py, src/llm.py, src/cache.py, src/extract_queue.py, src/monitor.py)
                               └─▶ core (src/config.py, src/constants.py, src/people.py)
```

Hard rules:
- `src/db.py` never imports codebooks (`src/normalize.py`, `src/units.py`) or pipeline logic (moving `reclassify()` out in Phase 1).
- `src/` never imports from `plugins/`.
- Codebooks (`src/drugs.py`, `src/conditions.py`, `src/normalize.py`) never import `src/db.py`.
- Drug brand lookup (`src/drugs.py`) strips only dosage-form/pack prefixes — **never release modifiers** (`SR`, `XR`, `ER`, `CR`, `MR`, `LA`, `DR`, `XL`, `RETARD`) — and validates trailing remainders strictly on a non-letter boundary `^K(?![A-Z])` so multi-ingredient suffixes and conjunctions are never silently dropped.
- Offline backfills must pass `cache_only=True` to `call_with_pdf()` / `extract_lab()` / `ingest_lab()` so cache misses fail loudly instead of calling the live gateway.
- `crontab` runs `--classify`, labs, `--discharge`, `--prescriptions`, and `--radiology` (`;`-separated), and every batch pass checks `SELECT source_path FROM documents` across all `doc_type`s so cross-claimed documents never re-trigger nightly.

## Where the work stands (2026-11-30)

Prod `health.db` (`/root/docker-stacks/nalam/config/health.db`): 454 documents · 3,214 observations ·
785 medication events · 148 encounters · 79 radiology reports, 8 people, 2013–2026.
Labs, discharges, prescriptions, and radiology reports are extracted automatically; Phase Zero adds
release-modifier-safe drug matching, `course_ends()` `<= 14d` silent-expiry protection, fixed
`meds.reconcile()` pre-document diffs, lab neonatal reconciliation fixes, expanded Indian unit
folding, non-trackable section ignores, and nightly cron fixes.

**Radiology is stored as ONE verbatim text record per study, not per-parameter rows.** An imaging
report is narrative (MRI/USG/CT prose, **and echo — the 2D-Echo measurements were dropped from the
codebook in the 2026-07 consolidation and are now radiology too**), and forcing it into
the analyte-shaped `observations` table produced junk — one `IVS` analyte holding a septum finding,
a septum:wall ratio and a thickening percent at once. Nobody trends a single radiology number over
years; they read the report, and Paperless already full-text-searches the PDF. So `ingest_radiology`
now writes one row to `radiology_reports` (`study_type` bucket via `src/radiology.py:study_bucket`,
verbatim `report_text`, the radiologist's `impression`), keeping the patient-misfile guard. Browse
it with `run_radiology_browse.py`, the web UI's Radiology tab, or the bot's `get_radiology`. Labs
stay structured in `observations`; that split is the point.

**Codebook consolidated (2026-07-23).** The four codebook files became one LOINC-keyed
`data/analytes.json` (see the codebook bullet above and `tools/merge_codebook.py`). 53 analytes were
dropped to `data/ignored_analytes.json` (echo, ratios, CPAP metrics, qualitative urine, imaging
buckets) and their orphan rows purged; the 9 prod UI-promotions were graduated (7 folded with codes,
`BP` split into BP High/Low, `LDL:HDL Ratio` dropped), leaving `promoted.json` empty. Prod `health.db`
is authoritative (the repo `data/health.db` is a throwaway experiment copy, currently larger).

**Conditions → ICD-10 (Phase C, 2026-07-24).** `data/conditions.json` split from 21 colloquial
buckets to 38, each with an ICD-10-CM identity (see the condition-codebook bullet above). New
`encounters.icd_codes` column captures printed codes; backfill `tools/migrate_icd_codes.py` must be
run against the prod db (additive, self-backing-up) before restarting the container. See the
"Standard Vocabularies" design doc; Phase C is done, Phase A′ (UCUM) and Phase B (drugs → RxNorm)
remain. **`conditions.json`, `conditions_ignore.json` and `icd10_categories.json` are all COPYed in
the Dockerfile (baked, not bind-mounted) — a new committed data file must be added to that COPY line
or it is silently absent in the image** (this bit us: the printed-code path crashed in-container until
`icd10_categories.json` was added).

**Condition review complete (2026-07-27, landed in `91d7323`).** Every encounter
diagnosis in prod is triaged — **116 distinct undecided → 0**. `data/conditions.json` grew 38 → **77
buckets** across five passes (batch A, group C findings, group D cancer/deficiency/infertility/
obstetric); measurement/marker noise and 17 unreadable OCR strings were dropped; 7 handwriting prints
were OCR-fixed. Tooling is `tools/conditions_review.py` + `tools/conditions_review_apply.py` (see the
review bullet above and the Commands section). Prod db backups from this work: `health.db.pre-icd.bak`,
`health.db.pre-drop.bak`.

**Encounters re-keyed + doctor/speciality (2026-08-03).** Two consultations on the same day at the
same hospital (a urology + a cardiology clinic visit) used to collapse into one: `encounters` was
`UNIQUE (subject, admitted, hospital)` and every ingest path inserts `INSERT OR IGNORE`, so the
second consult's encounter was silently dropped (its meds ingested, but no encounter — the bug that
surfaced this). The key is now `UNIQUE (subject, admitted, hospital, document_id)` — a document, not
the (person, day, hospital) triple, is the encounter identity, and re-ingesting the same document
still dedups. Two new columns `encounters.doctor` and `encounters.speciality` are captured by BOTH
ingest paths (the prescription and discharge prompts each print a `doctor`/`speciality` field) and
shown in the web UI. Migration `tools/migrate_encounter_key.py` (a table REBUILD, not additive —
SQLite can't ALTER a UNIQUE constraint) must run against prod before restarting the container; it
self-backs-up to `health.db.pre-enckey.bak`. Prod was backfilled: 10 previously-dropped encounters
recovered, and doctor/speciality re-extracted onto the historical consultation rows. **`INSERT OR
IGNORE` never UPDATEs an existing encounter**, so a changed doctor/speciality on re-ingest needs the
row cleared first (as the backfill did) — the same caveat the icd_codes column has.

A Telegram-filed document now extracts on-demand instead of waiting for the nightly pass — see
`docs/telegram_ingest_queue.md`. Filing enqueues (`src/extract_queue.py`); `run_extract_queue.py`
(new 1-min cron tick) drains it, watching Paperless's own health (`src/monitor.py` → Uptime-Kuma)
so an outage skips the tick entirely rather than extracting without a chance at independent
corroboration. Needs `NALAM_PAPERLESS_PUSH_URL` wired at deploy time.

### Medication review — resume here

Uncorroborated drug names are reviewed with the user, **one person at a time, batched**: propose
a reading for each, flag confidence, they correct what's wrong.

```bash
./venv/bin/python -m tools.export_review          # worksheet, links to each scan
./venv/bin/python -m tools.apply_review 47=Cilostazol 151='Telekast-F||Allegra' 461=-
#   id=Name  correct it     id=  accept as read     id=-  not a drug     id=A||B  split
```

| person | state |
|---|---|
| father, mother | done |
| wife | 6 left, honestly unknown |
| self | ~10 uncertain left |
| **mother-in-law** | **deceased — leave as-is, do not clean up** |
| son (b. 2024-07-23), daughter (b. 2025-11-13), father-in-law | 39 to do |

### Not started

MCP agent · Todoist reminders · HL7 FHIR MedicationRequest + MedicationStatement Pillbox
reconciliation (Phase 4) · personal entity configs (`institutions.json`, `doctors.json`) &
`specialities_codebook.json` (Phase 3).

(Shipped: LAN web UI, unified chat-bridge Telegram/Matrix bot with ingest, Q&A, `/advise`
appointment prep, and voice-note routing over `/run/agentic/chat.sock`; supercronic container on a
shared `cron-base` image with gajana; radiology extraction.)
