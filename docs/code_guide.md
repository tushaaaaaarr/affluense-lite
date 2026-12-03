# Affluense-lite — Code Guide

A complete map of the code, the data flow, and the reasons behind each design choice. Written so that
someone (or an AI assistant) who has not seen the repo can answer questions about any part of it.

---

## 1. What the system does

**Input:** an Indian "money event" (IPO, buyback, acquisition) as a name plus 1–8 public source links
(SEBI filings, exchange/company announcements, news).

**Output:** a ranked call list for wealth-firm relationship managers (RMs). For each person:

| Field | Where it comes from |
|---|---|
| Name and role | Copied from a word-for-word source quote (role kept only if it is inside the quote) |
| Why they got money | `link`: `sold_in_offer`, `tendered_in_buyback`, `sold_to_acquirer`, `esop`, `early_investor`, `other` |
| Rough amount | A ₹ **range** with a `working` string, computed in plain code |
| Timing | `now` / `later` / `unknown` with an explanation and the source of the date |
| Confidence | "Is this the right person?", kept separate from the amount |
| Evidence | Source URL + page number + exact quote for every fact |
| RM brief | 3–4 lines written by the model, then fact-checked in code |

Organisations (funds, trusts, companies) go into a separate **institutions** list, because an RM cannot
call "Tiger Global".

**Core rule:** the model never produces a number. It copies words ("up to 1,32,000 Equity Shares",
"Rs 120 crore"); code checks those words are inside a real quote from the source, then converts them.
Anything that fails a check is dropped and listed in the run notes.

---

## 2. Repository layout

```
affluense-lite/
  README.md                 setup, agent diagram, example inputs, costs
  pytest.ini                test config (run from repo root)
  docs/
    part_a.md               reverse-engineering of the Affluense product (Observed/Inferred/Guess)
    part_c.md               client questions, demo script, pilot plan, compliance answer
    decision_log.md         20 decisions: options / choice + why / what would change it
    whats_broken.md         honest failures, what didn't work, AI-tool notes, 2-week plan
    code_guide.md           this file
  backend/
    app.py                  FastAPI web API (used by the frontend)
    run.py                  command-line entry point
    evaluate.py             scores saved reports against answer keys
    render.yaml             Render deployment config
    requirements.txt
    .env.example            model + log credentials template (.env itself is gitignored)
    events/*.json           saved event specs (name + sources)
    benchmarks/*.json       hand-checked answer keys (SEDEMAC, FDC)
    outputs/<slug>/         report.json + report.md per event; cost_log.csv, runs.csv
    cache/                  (gitignored) fetched text, LLM cache, ledger, reviews, uploads
    engine/
      pipeline.py           the orchestrator: runs every step in order
      shared/
        config.py           all constants, .env loading, folders
        llm.py              the only place that calls a model: cache + cost log + budget
        costlog.py          per-call and per-run CSV logs, $2 budget check
        report.py           writes report.md / report.json
        reviews.py          SQLite store for RM accept/reject decisions
        benchmark.py        scores a result against an answer key
      steps/
        fetcher.py          download, robots.txt, PDF/HTML -> text, SEBI page expansion
        extractor.py        pick relevant pages, ask the model for JSON, verify it
        verify.py           the anti-hallucination checks (plain code)
        resolver.py         same-person matching across spellings; org detection
        estimator.py        ₹ ranges and timing (plain code)
        ranker.py           confidence + rank score (plain code)
        followon.py         earlier-deal ledger (free) + optional web search
        briefer.py          RM briefs (model) + number check + template fallback
    tests/                  50+ offline tests with a fake model
  frontend/
    index.html              sets the light/dark theme before first paint
    vercel.json             SPA rewrite for Vercel
    package.json            react, react-dom, lucide-react, xlsx; vite
    src/main.jsx            mounts <App/>
    src/App.jsx             the whole UI (single component + helpers)
    src/styles.css          design tokens, light/dark themes, layout
```

---

## 3. Architecture and data flow

```mermaid
flowchart LR
  UI[React UI on Vercel] -- JSON / NDJSON stream --> API[FastAPI app.py on Render]
  CLI[run.py] --> P
  API --> P[pipeline.run_event]
  P --> F[fetcher<br/>code] --> X[extractor<br/>LLM + verify code]
  X --> R[resolver<br/>code] --> E[estimator<br/>code] --> FO[followon<br/>ledger code / optional web LLM]
  FO --> RK[ranker<br/>code] --> B[briefer<br/>LLM + check code]
  B --> OUT[report.json / report.md<br/>cost_log.csv / runs.csv]
  X -. every model call .-> LLM[llm.ask: cache, budget, cost log]
  B -.-> LLM
```

Only **two steps call a model**: extraction (one call per source document) and briefs (one call per
10 people). Everything else is plain Python, because it is arithmetic, string matching or rules that
must be explainable and deterministic.

### "Agents" — who is given what, returns what, runs on what

| Step | Given | Returns | Runs on |
|---|---|---|---|
| Fetch | URL or saved file | Plain text with `[[page N]]` markers | Code |
| Extract | Up to 40,000 chars of the most relevant pages | JSON people + event facts, each with a quote | LLM, then code verification |
| Verify | Model JSON + the exact text that was sent | Cleaned people, dropped facts with reasons | Code |
| Match | All verified mentions | Merged people, aliases, "possible matches" | Code |
| Estimate | Person facts + event price/date/size/ratio | ₹ range + working; timing + text | Code |
| Follow-on | People | Earlier events from the ledger; optional web URLs | Code (ledger) / LLM web search (optional) |
| Rank | People with amounts, timing, confidence | Score + score parts, sorted lists | Code |
| Brief | Each person's verified facts only | 3–4 line note, or a safe template | LLM, then code check |

Control flow is a straight line with a few `if`s in `pipeline.run_event`; no agent framework.
Decision log #1 explains why (LangGraph/CrewAI would add nothing a 200-line function doesn't give).

---

## 4. Backend, file by file

### 4.1 `engine/pipeline.py` — the orchestrator

`run_event(spec, follow_web=False, on_progress=None)`:

1. **Setup:** `costlog.new_run()` (new 8-char `run_id`), timer, `notes`, `funnel` counters, and an
   inner `progress(stage, message, **data)` that forwards to `on_progress` (used for UI streaming).
2. **Fetch + extract, per source:**
   - Sources starting with `TODO` are skipped (noted).
   - `{"url": ..., "file": ...}` sources read the local file but cite the public URL.
   - Other URLs go through `fetcher.expand(url)` (a thin SEBI filing page becomes its linked PDFs).
   - Each document: `fetcher.get_text` → `extractor.extract(url, text, event_name)`.
   - **Event facts merge:** the first source that provides a field wins, and its URL is stored
     (`price_url`, `date_url`, `size_url`, `ratio_url`) so every figure has a link.
   - Failures are counted (`sources_failed`) and noted; a `BudgetError` stops the loop.
3. **Match:** `resolver.merge(all_people)`, then `is_org` for each.
4. **Estimate:** `estimator.estimate_amount`, `estimate_timing`, `ranker.confidence`,
   `ranker.confidence_dimensions` (number of sources = unique evidence URLs).
5. **Follow-on:** `followon.ledger_hits` for everyone (free). If `follow_web`: top 3 non-org people
   by amount get web search → each URL is extracted and verified the same way; matches go into
   `follow_on`, kept apart from `evidence`. Then `followon.remember` saves this event to the ledger.
6. **Rank:** split into persons/orgs, `score` + `score_parts`, sort descending.
7. **Brief:** `briefer.write_briefs(persons, event)`.
8. **Done:** `costlog.log_run`, status, funnel totals, return.

**Progress stage ids** (match the UI's `STAGES`): `fetch`, `extract`, `match`, `estimate`, `follow`,
`rank`, `brief`, `done`.

**`analysis_status`:** `failed` (no source succeeded), `partial` (some failed), `no_leads`, `complete`.

**Result keys:** `event`, `event_info`, `people`, `institutions`, `notes`, `cost`, `per_person`,
`wall_seconds`, `analysis_status`, `funnel`, `run_id`, `source_counts`.

**Funnel** (shown in the UI): mentions extracted → passed quote check → unique names →
people/institutions; plus rejected mentions and "unsupported fields removed".

### 4.2 `engine/steps/fetcher.py` — getting text

- **Blocked domains** (`config.BLOCKED_DOMAINS`): linkedin, facebook, instagram, x, twitter → `BlockedSource`.
- **robots.txt:** fetched manually with our own User-Agent (Python's built-in reader treated a 403 as
  "whole site forbidden" — decision #14). Disallowed → `BlockedSource`; unreachable robots → allowed.
- **Download:** `requests.get`, timeout (10 s connect, 30 s read). A timeout → `BlockedSource` telling
  the user to upload a saved copy. Connection errors retried 3 times. 401/403 → `BlockedSource`.
- **PDF → text:** `pypdf`, each page prefixed `[[page N]]` so evidence can cite a page.
- **HTML → text:** BeautifulSoup, removes script/style/nav/footer. Parses raw bytes so the page's own
  charset is used.
- **SEBI filing pages:** `expand()` — a thin HTML page (< 3,000 chars) that links PDFs is replaced by
  up to 4 linked PDFs (e.g. FDC page → Letter of Offer + Public Announcement).
- **Cache:** `cache/fetch/<sha1(url)>.txt` and `.links.json`. Second run reads from disk. Never expires.
- 1-second polite delay before each live download.

### 4.3 `engine/steps/extractor.py` — what the model is asked

**Page picking (code):** a long document is split per page; each page is scored:
- `KEYWORDS` with weights, e.g. `selling shareholder` 4, `offer for sale` 3, `buyback` 3,
  `intention of the promoter` 8, `intended to tender` 6, `ratio of buyback` 6, `schedule of activities` 4.
  **Each keyword counts at most 3 times per page** (decision #20: buyback letters say "buyback" on
  every page, so boilerplate used to win).
- `PATTERNS`: `up to N equity shares` +10 each (seller tables), `N equity shares` +3,
  `equity shares for every N equity shares` +8 (buyback ratio).
- Highest-scoring pages are taken until 40,000 characters (`MAX_CHARS_TO_LLM`, ~10k tokens).
  Short news articles are sent whole.

**Prompt (`SYSTEM`):** extract only people/firms who **received** money (not acquirers, anchor
investors, advisers). Every person needs an exact `quote` (≤300 chars). `role`, `shares_text`,
`amount_text` must be **copied words**. Event fields: company, kind, price band + `price_quote`,
`date` + `date_quote` (prefer closing/settlement date), `size_text` + `size_quote`, buyback
`ratio_text` + `ratio_quote`. Trust holdings are named by the trust, not the trustee. Output JSON only.

**After the call:** `parse_json` (strips ``` fences), then `verify.check_event_price` and
`verify.check_person` against **only the text that was sent**, then `page_of(quote)` finds the page
number for the evidence link.

### 4.4 `engine/steps/verify.py` — the anti-hallucination layer (most important file)

- `norm()`: lowercase, straight quotes, `₹ 10` → `₹10`, collapse whitespace, re-join numbers that PDF
  extraction split (`30, 000` → `30,000`; a real SEDEMAC bug).
- `quote_in_source`: normalized quote (≥15 chars) must be a substring of the normalized source.
- `name_in_quote`: the longest word of the name must appear in the quote.
- **Buyback participation check:** a `tendered_in_buyback` quote must mention buyback/tender offer
  **and** a participation word (tender, sold, participate, eligible, receive, benefit…). A table row
  ("1. Mr. X 99,23,930") passes if the 1,200 characters **before** it state participation and the row
  contains a share-count-like number. This rejected the BrowserStack co-founder's press-release quote.
- **Numbers:** `shares_text` / `amount_text` must be inside the quote; code parses them
  (`parse_quantity`: first number + the next word as unit — crore/lakh/million…; `parse_money`: USD
  converted at `USD_INR = 88` with a note). Bare numbers from the model must appear literally in the quote.
- Buyback/"other" mentions with **no share count or amount** are dropped (e.g. a chairman who signs the
  filing but holds no shares).
- `role` must be inside the quote, otherwise it is removed (person kept).
- `check_event_price`: price band numbers must be in `price_quote` (both ends or neither); date must be
  in `date_quote`; deal size words must be in `size_quote`; ratio "A equity shares for every B" parsed
  into A/B.

### 4.5 `engine/steps/resolver.py` — same person, different names

`compare(a, b)` → `same` / `maybe` / `different`:
- Titles (Mr, Mrs, Dr, Shri…) removed; identical sorted tokens → `same`.
- Org vs person → `different`. Different first names (similarity < 0.8) → `different`
  ("Atul Hiralal Shah" ≠ "Bakul Hiralal Shah").
- Overall similarity ≥ 0.93 and same surname → `same`.
- Initials compatible ("R K Sharma" vs "Rajesh Kumar Sharma") → `maybe`; similarity ≥ 0.8 → `maybe`.

`merge()`: only `same` merges (evidence lists combined, aliases recorded). `maybe` pairs stay separate
and each gets `possible_matches` → confidence −0.20. A wrong merge is worse than a duplicate (decision #4).

`is_org`: word list (limited, llp, fund, trust, capital, bank, huf, society, private…).

### 4.6 `engine/steps/estimator.py` — amounts and timing (no LLM)

`estimate_amount(person, event)`:
1. **Source states the amount:** exact filing figure → `low = high`, kind `stated`. Rounded figure
   (≤3 significant digits, e.g. "120 crore") or USD → ±10% (`ROUNDED_BAND`), labelled my assumption.
2. **Buyback (`tendered_in_buyback`) with shares + price** → `_buyback_amount` (decision #19):
   - high = shares offered × price, **capped at the whole buyback size**;
   - low = entitlement ratio × shares × price (the shares the company must accept if they tender);
   - if no ratio: low = 50% of high, labelled as an assumption.
3. **Shares + price band** → shares × low price to shares × high price. If the quote says "up to",
   low end uses 50% of shares (`UP_TO_FACTOR`, my assumption). ESOP: "value of shares held, not cash".
4. Otherwise `kind: "none"` → UI shows **Not estimable**. We never guess.

Every result has a `working` string, e.g.
`132,000 shares x ₹1,287-₹1,352 = ₹8.5 cr to ₹17.8 cr (gross…; 'up to' → 50%…) [price from <url>]`.

`estimate_timing`: no verified date → `unknown`; ESOP → `unknown` (vesting rules); a **record date** →
`later` ("payment follows the closing date"); date ≤ today → `now`; else `later`. Date ranges use the
last day ("4 to 6 Mar" → 6 Mar).

### 4.7 `engine/steps/ranker.py` — confidence and ranking

**Identity confidence** (`confidence`): start 0.50 (verified quote); +0.20 if 2+ sources; +0.10 role
stated; −0.05 matched across spellings; −0.20 possible look-alike; organisations capped at 0.40;
clamped to 0.05–0.95. Reasons are returned as `confidence_why`.

**Dimensions** (`confidence_dimensions`, shown in the UI breakdown):
- transaction: 0.62 for a known link type (0.35 otherwise) +0.05 role +0.15 for 2+ sources, max 0.95;
- amount: 0.95 stated, 0.75 calculated from source, 0.55 with an assumption, `None` not estimable;
- corroboration: count of unique source URLs.
All labelled "heuristic indicators, not calibrated probabilities".

**Rank score:** `0.5 × amount part + 0.3 × confidence + 0.2 × timing`, where amount part =
`min(log10(high/1e6 + 1) / 4, 1)` (log scale so ₹500 cr doesn't drown ₹5 cr) and timing
now = 1.0, later = 0.6, unknown = 0.3. `rank_parts` returns each part for the "Why this rank" bars.

### 4.8 `engine/steps/followon.py` — follow-on leads and the stop rule

- **Ledger** (`cache/ledger.sqlite`): every run stores its people. Each new run checks every person
  against earlier events with `resolver.compare` (free). Re-running an event replaces its rows.
- **Web (optional, `--follow-web`, Anthropic only):** top **3** people, **2** URLs each, depth **1**,
  web search results cached, cost charged to the parent event and stopped by the **$2 cap**. Found
  URLs go through the same fetch → extract → verify path. This is the stopping rule the brief asks for.

### 4.9 `engine/steps/briefer.py` — RM briefs

- Batches of **10 people per call** (decision #15: one call per person hit the free-tier quota).
- Prompt: use only the given facts, 3–4 lines, say how sure we are, no contact details, JSON output.
- **Check:** any number in the brief that is not in that person's facts → replaced by a template
  ("model added a number"). Empty/cut-off reply → template. Budget hit → template for the rest.
- `brief_by` records `llm` or the template reason.

### 4.10 `engine/shared/llm.py` — every model call

`ask(system, prompt, stage, event, person="", max_tokens=2500, model=None)`:
1. **Cache:** key = SHA-256 of `model|system|prompt` in `cache/llm_cache.sqlite`. Hit → logged as a
   cached $0 row and returned. This is why a repeat run is free and takes under a second.
2. `costlog.check_budget(event)` → `BudgetError` at $2.
3. `_call`: provider switch (`AFF_PROVIDER` = `openai`-compatible, used for Gemini, or `anthropic`).
   OpenAI client with `max_retries=5`, timeout 180 s (Gemini returns 503 "high demand").
   Daily-quota 429 → `BudgetError`. Output tokens = `total − prompt` because Gemini hides thinking
   tokens from `completion_tokens` but bills them (decision #16). A reply cut off at `max_tokens` → `""`.
4. Non-empty answers are cached; every call is logged with tokens, cost and seconds.

### 4.11 `engine/shared/costlog.py`, `report.py`, `reviews.py`, `benchmark.py`, `config.py`

- **costlog:** `outputs/cost_log.csv` (one row per model call: run_id, time, event, stage, person,
  model, tokens, cost, seconds, cached) and `outputs/runs.csv` (one row per run: calls, cached calls,
  cost, wall seconds, people, cost per person). `spent`, `check_budget`, `summary`, `per_person`.
- **report:** folder = slug of the event name (`"FDC Limited buyback (Nov 2026)"` →
  `fdc-limited-buyback-nov-2026`). `report.md` has a summary table, a section per person (working,
  evidence with pages, confidence reasons, cost per person, brief), institutions, run notes.
- **reviews:** `cache/reviews.sqlite`, table `reviews(run_id, event, person, decision, note,
  updated_at)`, primary key `(run_id, person)`, upsert.
- **benchmark:** finds the answer key whose `source_url` appears in the result's evidence; scores
  recall, precision (false positives), routing (person vs institution), exact share counts.
  `evaluate.py` prints this for every saved report.
- **config:** loads `backend/.env` (shell values win). Key constants: `MAX_COST_PER_EVENT = 2.00`,
  `MAX_CHARS_TO_LLM = 40000`, `MAX_LINKED_DOCS = 4`, `EXTRACT_MAX_OUT_TOKENS = 8000`,
  `BRIEF_BATCH = 10`, `USD_INR = 88`, `ROUNDED_BAND = 0.10`, `UP_TO_FACTOR = 0.5`,
  `FOLLOW_MAX_DEPTH = 1`, `FOLLOW_MAX_PEOPLE = 3`, `FOLLOW_MAX_URLS_EACH = 2`, model `PRICES`.

### 4.12 `app.py` — the web API

| Method / path | Auth | Purpose |
|---|---|---|
| GET `/api/health` | — | `{"status":"ok"}` |
| POST `/api/events/analyze` | — | JSON `{name, urls[1..8], follow_web, stream}` |
| POST `/api/events/analyze-upload` | — | multipart: same + `source_file` (PDF/HTML ≤ 25 MB) + `source_file_url` |
| GET `/api/runs` | — | saved analyses from `outputs/*/report.json` |
| GET `/api/runs/{id}` | — | one saved report, re-scored against benchmarks |
| GET `/api/logs/{costs|runs}` | Basic | last 100 rows |
| GET `/api/logs/csv/{costs|runs}` | Basic | full CSV download |
| POST/GET `/api/reviews` | Basic | save / list RM decisions |

- **Streaming:** NDJSON (`application/x-ndjson`), one JSON object per line:
  `{"type":"progress","stage","message","data"}` … then `{"type":"result","result":{…}}` or
  `{"type":"error","detail":…}`. The pipeline runs in a worker thread; progress is passed back with
  `loop.call_soon_threadsafe`.
- **One analysis at a time:** `asyncio.Lock`; a waiting request gets a "queue" progress message.
- **Security:**
  - URL validation (SSRF guard): http/https only, no credentials in URL, no `localhost`/`.local`,
    every resolved IP must be public (`ip_address(...).is_global`).
  - Basic auth compared with `hmac.compare_digest` (constant time); 503 if credentials not configured.
  - Saved-run ids must match `[a-z0-9][a-z0-9-]{0,119}` → no path traversal.
  - Uploads: extension + content sniffing (`%PDF-` or HTML tags), size limit, saved under a random
    name, deleted after the run.
  - Excel/CSV exports escape cells starting with `= + - @` (formula injection).
  - CORS restricted to `FRONTEND_ORIGINS`; errors returned to users are generic.
- Known gap: the fetcher follows redirects and follow-on URLs are not re-validated against private IPs.

### 4.13 `run.py` — CLI

```
python backend/run.py backend/events/sedemac_ipo.json
python backend/run.py --name "Some Co buyback" --url https://... --url https://...
python backend/run.py backend/events/sedemac_ipo.json --follow-web
python backend/evaluate.py
```

---

## 5. Frontend (`frontend/src/App.jsx`, `styles.css`)

Single React component, no router, no state library. `API_URL = VITE_API_URL || http://localhost:8000`.

**Helpers:** `amountLabel` (₹ crore range), `reasonLabel` (link → text), `evidenceHref` (adds
`#page=N` to PDF links so the evidence opens on the right page), `readAnalysisStream` (reads NDJSON
lines), `downloadWorkbook` (Excel: Summary, Leads, Evidence, Institutions sheets), `safeSpreadsheetText`
/ `csvCell` (formula-injection guard), `basicAuthHeader`, `errorDetail` / `apiError`.

**Main state:** form (`name`, `sourceText`, `followWeb`, `sourceFile`, `sourceFileUrl`), run
(`loading`, `progress`, `result`, `error`), view (`leadView` people/institutions, `expandedRows`),
saved runs (`runs`, `openingRun`), reviews (`reviewDecisions`, `reviewNotes`, `reviewStatuses`),
logs modal (credentials, `logKind`, `logData`), `theme`.

**Flows:**
- `analyze` → validates input → POST with `stream: true` → live progress list (`STAGES`) →
  `showResult` → refreshes saved runs.
- `openRun` → GET `/api/runs/{id}` → `showResult`.
- `showResult` / `closeResult` + `popstate`: each result is a browser-history entry (`#run=<id>` or
  `#result`), so Back/Forward and shareable links work.
- `saveReview` → POST `/api/reviews` with Basic auth (asks to sign in via the logs modal if needed).
- Theme: `index.html` sets `data-theme` before paint (saved choice or system preference); the toggle
  updates `localStorage`.

**Layout (top to bottom):** top bar (logo, beta badge, theme toggle, Review & logs, Project link) →
page title → left: New analysis form + saved analyses → right: results panel:
- live progress (7 stages) while running;
- result: Back, title, Export to Excel, status tag; warnings; metric strip (people, top estimate,
  model cost); **verification funnel**; **accuracy check** card (when an answer key exists);
  People/Institutions tabs; leads table (rank, name/role, transaction, est. proceeds, timing,
  confidence bar, sources, expand) with a detail row (RM brief, estimate working, timing, confidence
  breakdown, why this rank, evidence quotes with page links, RM review form); run notes;
- empty state with feature cards and saved-run shortcuts.
Logs modal: sign-in, tabs (Run history / Model calls / RM reviews), CSV download.

**Styling:** CSS variables in `:root` (`--ink`, `--surface`, `--green`, `--line`, …) and
`:root[data-theme="dark"]` overrides; Inter font; page scrolls, form is sticky on wide screens;
breakpoints at 1080 px (single column) and 760 px (mobile).

---

## 6. Events, results and costs

| Event | Type | Sources | Result |
|---|---|---|---|
| SEDEMAC Mechatronics IPO (Mar 2026) | IPO, named sellers | tradejini blog (price band) + SEBI RHP | ~17 people + 13 institutions; benchmark 22–23/23 found, 100% precision, exact shares; ~$0.02 |
| FDC Limited buyback (Nov 2026) | Tender-offer buyback | SEBI filing page → Letter of Offer + Public Announcement | 4 people + 3 trusts; benchmark 7/7, exact shares; ~$0.011 |
| Info Edge / Coding Ninjas (Jul 2026) | Acquisition of founder stake | Info Edge filing + news | Correctly **no individual split** (filing doesn't name founders) |
| BrowserStack ESOP buyback (Jan 2026), extra | Company announcement | Press release | Correctly no named recipients; caught a spokesperson false positive |
| Jio Platforms IPO (Oct 2026), extra | Fresh issue | SEBI document | Correctly no sellers |

Repeat runs: all model answers cached → $0 and < 1 s (see `cached_calls` in `runs.csv`).
Cap: $2 per event; real runs are 100–1000× under it.

**Why SEDEMAC sometimes shows "Not estimable":** the prospectus prints prices as `₹[●]` (price not
fixed when filed). Amounts need a second source with the price band (the tradejini blog). With only
the PDF, the system refuses to guess.

---

## 7. Deployment

- **Backend → Render** (free web service). Build `pip install -r backend/requirements.txt`, start
  `uvicorn app:app --app-dir backend --host 0.0.0.0 --port $PORT`, health check `/api/health`.
  Env: `PYTHON_VERSION`, `AFF_PROVIDER`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `AFF_MODEL`,
  `LOGS_USERNAME`, `LOGS_PASSWORD`, `FRONTEND_ORIGINS` (exact Vercel URL).
- **Frontend → Vercel**, root directory `frontend`, env `VITE_API_URL` (type Config; it's public by
  design and baked in at build time → redeploy after changes).
- Free-tier caveats: Render sleeps after ~15 min idle (30–60 s wake-up); its disk is temporary, so
  cache, reviews and new logs reset on restart (committed `outputs/` survive). Backend on Vercel was
  rejected: read-only filesystem, time limits, no persistent cache.

---

## 8. Tests (`python -m pytest -q` from the repo root, no API key needed)

- `test_units.py` — name matching traps, split PDF numbers, date ranges, invented numbers dropped,
  fake quotes rejected, copied words → numbers, role must be in quote, buyback spokesperson rejected,
  rounded vs exact amounts, seller-table page beats boilerplate, SEBI wrapper page → PDF.
- `test_evaluation.py` — grounding cases (incl. buyback table row kept, promoter with no shares
  dropped), cross-source corroboration, ambiguous names kept apart.
- `test_pipeline_fake_llm.py` — full pipeline with a fake model; TODO sources, all/partial source
  failures, valid "no leads".
- `test_api.py` — health, SSRF rejection, streaming, saved runs, path traversal, log auth, reviews,
  PDF/HTML uploads.
- `test_benchmark.py` — scoring logic and the saved SEDEMAC report meets the benchmark.
- `test_cache.py` — second identical call costs nothing.

---

## 9. Known weaknesses (say these before the reviewer finds them)

- PDF tables are read as text, not as tables → occasional misses (e.g. Rahul Bahri, the last SEDEMAC
  row, is sometimes missed; Capri Global once dropped); split-number bug fixed but layout-dependent.
- Model output varies between fresh runs; verification keeps it safe (drops, never invents) but recall
  can move a few points. Cached runs are stable.
- Organisation detection is a word list ("Inspira Global" can look like a person).
- Timing is coarse: record/closing date, not actual settlement or lock-in expiry.
- Buyback ranges are wide (entitlement → full acceptance capped at the buyback size).
- Confidence weights are hand-set heuristics, not calibrated.
- Fetch cache never expires; Render free disk is temporary.
- SSRF guard covers submitted URLs only, not redirects or follow-on URLs.

---

## 10. Likely reviewer questions — short answers

- **Why not an agent framework?** The flow is linear; a framework adds abstraction without retries,
  pauses or parallel branches I need. Plain Python is easier to explain line by line.
- **Where is the LLM used and why only there?** Reading messy filings (extraction) and writing prose
  (briefs). Arithmetic, matching, ranking, timing are deterministic code so they can be checked.
- **How do you prevent invented numbers?** Model copies words + quote; code checks the quote is in the
  source and the words are in the quote, then converts. Briefs: any new number → template.
- **How do repeat runs get cheaper?** Download cache + LLM cache keyed by the exact prompt → $0.
- **How do you match names?** `resolver.compare`: exact tokens → same; different first names →
  different; initials/close spelling → maybe (kept separate, lower confidence).
- **How far do follow-on leads go?** Ledger of past runs always (free). Web: top 3 people, 2 URLs,
  depth 1, inside the $2 cap.
- **Why ranges?** Filings say "up to"; final allotment isn't known. Each assumption (50% "up to",
  ±10% rounded, entitlement ratio) is written in the working.
- **Why "Not estimable"?** No verified price in any source. We say so instead of guessing.
- **How do you know it works?** Hand-checked answer keys: SEDEMAC 22–23/23 sellers with exact share
  counts, FDC 7/7; `evaluate.py` and the UI's accuracy card show it.
- **What if a site blocks you?** Upload a saved PDF/HTML copy in the UI; the report still cites the
  public URL.
- **Personal data / compliance?** Only public roles, holdings and transactions; no contact details
  (prompt rule + nothing collected); LinkedIn and social sites blocked; robots.txt respected.

---

## 11. How to use this guide with ChatGPT

Paste this file first, then (optionally) the specific source file the question is about. Prompt:

> You are helping me prepare for a technical interview about this project. Use the code guide above as
> the source of truth. When I ask about a feature, UI element or code line, explain what it does, why
> it was designed that way, the trade-offs, and what I would change. If the guide doesn't cover
> something, say so instead of guessing, and ask me to paste the relevant file.
