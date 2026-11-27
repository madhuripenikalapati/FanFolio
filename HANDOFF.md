# FanZFolio — Session Handoff

_Last updated: 2026-11-27. Written to hand this work to another Claude Code account / developer with zero loss of context._

---

## 0. TL;DR — do these to pick up cleanly

1. **Get repo access** to both GitHub repos (below) — clone or be added as collaborator.
2. **Get the secrets** (API keys + Render + Google/Gmail) — these are **NOT in this file** on purpose. Transfer them securely (see §5). You cannot run or deploy without them.
3. **Read this file top to bottom**, then `backend/app/services/credit/engine.py` (the heart).
4. The product is **live and demo-ready**. The one real open workstream is **income estimation** (see §9 #1).

---

## 1. What FanZFolio is

An **alternative credit-underwriting engine for the creator economy** — "a CIBIL score for creators." A real startup (not a hackathon project).

**Core thesis:** creators default from income *fragility*, not a bad past. So the model predicts the **sustainable income floor** a creator can hold through the loan term and lends against *that*, not headline earnings. Scoring is **deterministic and auditable** (no LLM in the score path — the LLM only estimates *inputs*). Built for RBI digital-lending reality (explainable reason codes, FOIR, Account Aggregator, DPDP).

---

## 2. Repos, structure, stack

| | Repo | Local path | Branch |
|---|---|---|---|
| Backend | `github.com/madhuripenikalapati/FanFolio` | `/Users/vidyachetan/Codebase/FanZFolio/backend` | `fanzfolio-live` |
| UI | `github.com/madhuripenikalapati/FanFolio-UI` | `/Users/vidyachetan/Codebase/FanZFolio/FanFolio-UI` | `fanzfolio-live` |

- **Backend:** FastAPI, async SQLAlchemy + SQLite. Python **3.9** local (`backend/venv`), **3.11.9** on Render. Entry: `server:app` → `app/main.py`.
- **UI:** React + Vite + TypeScript.
- **Credit engine lives in** `backend/app/services/credit/`.

Key files in `app/services/credit/`:
- `engine.py` — **the deterministic scorecard** (`score_creditworthiness`). Model `creditscore-v0.3.1-floor`. 11 weighted pillars (sum to 1.0, asserted), income-durability block weighted 0.42. Pipeline: forecast floor → affordability → risk score → gates → decision/band/PD/limit/APR.
- `income_forecast.py` — `predict_income_floor`: PSMI = bad-month income × 0.85 (if unverified) × trajectory × engagement × consistency, capped at a typical month.
- `income_estimate.py` — **LLM** (OpenAI + Serper) income estimator. Classification-aware (creator_type), scenarios (conservative/base/strong), marks unquantified streams, excludes company money, considers affiliates, regional-language RPM anchor, bottom-up-ish cost deduction. ⚠️ **Known flaw** — the LLM freehands the final numbers, so they don't always reconcile (see §9).
- `income_model.py` — **DRAFT, not wired in.** A *deterministic* bottom-up income model (AdSense = views × RPM × FX, sponsorship = integrations × views-based rate, bottom-up opex). This is the intended replacement for the LLM freehand. See §9 #1 for how to wire it.
- `multi_platform.py` — `features_from_creator`: parallel multi-platform fetch (YouTube + IG/TikTok/X via Apify), real cross-platform concentration & health, calls the income estimator (override at ~lines 143–149 — this is what to remove when wiring `income_model.py`).
- `youtube_signals.py` — `features_from_youtube`: live YouTube fetch + controversy + sentiment + brand deals (parallel), builds `CreditFeatures`.
- Others: `features.py` (CreditFeatures schema), `brand_deals.py` (+`transcripts.py`), `sentiment.py`, `controversy.py`, `handle_discovery.py`, `creator_analysis.py`, `serper_keys.py`, `bank_statement.py`/`aa_samples.py` (AA sandbox sim).
- Collectors: `app/services/collectors/` (`youtube.py`, `apify.py`, key pools `yt_keys.py`, etc.). Deterministic revenue proxy: `compute_revenue_proxy` in `app/services/llm.py`.
- Routes: `app/routers/credit.py` → `/api/v1/credit/score`, `/score/from-youtube`, `/score/from-creator`, `/discover-handles`, `/aa/*`.

---

## 3. How the engine works (so you don't have to reverse-engineer it)

1. **Forecast the floor** (`income_forecast`): conservative "bad month" income, adjusted by how the channel is actually performing. Never above a typical month. Confidence = 0.45·data-coverage + 0.30·verified + 0.25·income-steadiness.
2. **Affordability gate** (`engine._affordability`): max EMI = 30% of the floor; affordable principal = **reducing-balance PV** at the indicative APR (fixed from the old EMI×months bug).
3. **Risk score**: 11 pillars → 300–900, band A–E, indicative PD. Income *size* is NOT scored here (it's in steps 1–2). **Missing data is neutral (50), never a penalty** — it lowers confidence and tightens the limit instead.
4. **Decide**: knockouts (fraud/KYC/bureau-default/FOIR) + band → APPROVE/REFER/DECLINE, limit (band multiple × PSMI × confidence factor, capped), risk-based APR, reason codes.
- Output also carries `assessment_basis`/`provisional` when identity+bureau+bank are all absent (public-data pre-screen).

**Calibration caveat baked into every response:** weights, PD curve, FOIR caps and PSMI factors are an **expert prior, not fitted on real repayments**. Only `_PD_*`, `_BAND_*`, `_WEIGHTS` and the income-model constants change to recalibrate.

---

## 4. Deployment (Render — both live)

| | URL | Service ID | Notes |
|---|---|---|---|
| Backend | `https://fanzfolio-api.onrender.com` | `srv-dc000brm8hqs7395qjm0` | Web service, free tier, Python 3.11.9, `uvicorn server:app`, auto-deploys on push to `fanzfolio-live`. `render.yaml` + `runtime.txt` in `backend/`. |
| UI (public) | `https://fanzfolio-ui.onrender.com/credit-score` and `/roadmap` | `srv-dc000gt9fdbs73c6t950` | Static site, built with `VITE_API_BASE_URL=https://fanzfolio-api.onrender.com/api/v1`. No login (AuthGuard PUBLIC_PATHS). |

- **Render account:** workspace **fanzfoliox** (login `fanzfoliox@gmail.com`). **Password is transferred separately — not in this file.**
- **CORS:** `app/main.py` has `allow_origin_regex=r"https://.*\.onrender\.com"`.

### ⚠️ Render gotchas (learned the hard way)
1. **Editing a masked secret in-place corrupts it.** The stored value ends up garbage even though the UI looks right and the key tests valid, and the integration silently fails. **Fix: delete the env-var row and ADD a fresh one** (type into an empty value field). Always re-add, never edit in place, when rotating keys.
2. **`youtube-transcript-api` is blocked from Render's datacenter IP** (transcripts return 0). Brand detection still works because the web/Serper search compensates. Verbal-sponsor-from-transcript only works locally.
3. **Free tier:** ~50s cold start after idle + ~56–70s for a full multi-platform pre-screen. **Warm the service** (hit any endpoint) right before a demo, or upgrade to the **$7/mo Starter** plan for demo day.

---

## 5. Secrets & access (transfer these SEPARATELY, securely)

**Do not paste real keys/passwords into this repo.** The new account/owner needs:

- **API keys** (in local `backend/.env` and as Render env vars): `OPENAI_API_KEY`, `SERPER_API_KEY` (+ `SERPER_API_KEYS` pool), `APIFY_API_KEY`, `YOUTUBE_API_KEY` / `YOUTUBE_API_KEYS` (a ~14-key rotation pool), plus unused extras (`ANTHROPIC_`, `GEMINI_`, `GROK_`, `GROQ_`, `NEWS_`, `TAVILY_`, etc.). Config schema: `app/core/config.py`.
- **Render login** (fanzfoliox@gmail.com + password).
- **GitHub access** to both repos (add collaborator, or they fork).
- **Google Drive link** to the sample report (if used) and the **Gmail** that sent the Keshav email (`madhuripenikalapati@gmail.com`).

> **Hygiene:** these keys and the Render password were handled during active development and should be **rotated** as part of the transfer.

---

## 6. Current state (what works)

- **Both services deployed and live.** Model `creditscore-v0.3.1-floor`.
- **All signals verified working deployed:** deterministic score + floor, controversy (Serper), sentiment (OpenAI), brand deals (OpenAI + web), personal-income estimate, cross-platform health (Apify/IG), analyst note.
- Latest commits: **backend** `311cf34` (income estimator) on `fanzfolio-live` (+ the `income_model.py` draft committed alongside this handoff); **UI** `96327fe`.
- Deterministic scoring is solid. **Income estimation is the known weak link** (see §9 #1).

---

## 7. Deliverables / artifacts

- **Sample underwriting report — "Creator A"** (anonymized, illustrative, reviewer-approved ~9.3/10, demo-ready). Lives as a Claude artifact and as a PDF (`FanZFolio – Sample Creator Underwriting Report.pdf`, 8 pages, on Madhuri's Desktop). This is the file to send partners. Generated from `scratchpad/creator_a_sample.html` via headless Chrome `--print-to-pdf` (has a print stylesheet so it paginates cleanly).
- Earlier real-creator memos (Varun Mayya, Raw Talks With VK) were iteration steps — **superseded by Creator A** for external use (anonymized avoids claims about real people's finances).

---

## 8. Outreach context (Keshav / Equal)

- **Keshav Reddy**, founder of **Equal** (equal.in) — identity + KYC + Account Aggregator infrastructure. Strategic fit: Equal's rails are exactly FanZFolio's **verification layer** (the "conditions precedent" in the report).
- He asked for a demo call + feedback (`keshav@equal.in`). An email + the Creator A report has been sent. **Goal:** demo call → explore collaboration. (Founder's private ambition: Keshav as a co-founder — **do not state this directly**; let the strategic fit make the case.)
- Also a second market: the same score helps **brands** find/vet niche creators to back.

---

## 9. Pending work (prioritised)

1. **[TOP] Finish the deterministic income model** (`income_model.py`). The current LLM estimator (`income_estimate.py`) doesn't reliably reconcile (stated RPM vs computed AdSense diverge) — an expert reviewer flagged this across several rounds. `income_model.py` is the fix (pure arithmetic; LLM supplies only inputs). **To wire it:** in `youtube_signals.features_from_youtube`, call `estimate_personal_income(data, niche, brands)` and set `monthly_income_usd_p10/p50/p90` from its scenarios + attach to `summary["income_estimate"]`; then **remove the LLM override in `multi_platform.py` (~lines 143–149).** It separates Shorts vs long-form views, uses geo/regional-language RPM, sponsorship = integrations × views-based rate, bottom-up opex. **Then calibrate the constants and re-run Prasad Tech in Telugu / Varun Mayya / Raw Talks With VK for consistency.**
2. **Validate RPM / sponsor / cost constants** against real creator earnings (the constants are an expert prior).
3. **Tenure parsing bug:** channel age comes out wrong (e.g. 224 months for a ~13-yr channel). Caps at 100 so it doesn't move the score, but the displayed tenure is wrong — fix `_tenure_months` / `published_at` handling in `youtube_signals.py`.
4. **Calibrate PD/score** against real repayment outcomes once a loan book exists (currently `uncalibrated_prior`).
5. **Rotate** the exposed API keys + Render password (transfer hygiene).
6. **Keshav demo prep:** call script + anticipated-questions sheet (RPM accuracy, validation, unit economics, DPDP/regulatory, "why not revenue-based finance").

---

## 10. Run locally

```bash
cd /Users/vidyachetan/Codebase/FanZFolio/backend
# ensure .env has the API keys (see §5); venv is Python 3.9
PYTHONPATH="$PWD" ./venv/bin/python -m uvicorn server:app --reload
# score a creator end-to-end (pattern used during dev):
#   features_from_creator("<youtube_handle>", auto_discover=True) -> score_creditworthiness(...)
```

- Tests: `backend/tests/test_credit_engine.py`.
- Deploy = push to `fanzfolio-live` (Render auto-deploys). Remember the **secret re-add gotcha** (§4) when changing keys.

---

## 11. Deeper history

Detailed, dated build history (every bug, fix, review round and decision) is in this session's working memory file: `project_fanzfolio.md` (under the Claude Code memory directory). If continuing on another account, copy or summarise it for continuity — it has context this file compresses.
