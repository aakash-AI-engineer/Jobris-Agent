# Jobris v1.0 · Agent Ambo for Wellfound

A local, CPU-friendly **Python + Playwright + SQLite** auto-apply agent for [Wellfound](https://wellfound.com/jobs) paired with **Gemini 3.x** (OpenAI-compatible endpoint) and a glassmorphic **Netlify** control/showcase frontend (`web/index.html`).

## Architecture

- `config.py` — Sanitized candidate profile, tagged `EXPERIENCE_MODULES`, target AI/ML role keywords, location preferences, daily/per-company caps (`25` / `2`), and Gemini 3.x / OpenRouter / Ollama configuration.
- `db.py` — SQLite persistence (`applications.db`) tracking `applied_jobs` (`pitch_used`, `screening_answers_json`, `status`) and `manual_review` (grouped by `location_blocked`, `llm_unavailable`, `external_ats`, `submit_unconfirmed`, `form_blocked`).
- `pitch_generator.py` — Grounded cover-note & screening-answer generator with:
  - Gemini 3.x breaking-change-safe payloads (omits `temperature` / `top_p` / `top_k`; uses `reasoning_effort="minimal"` for `gemini-3.5-flash-lite` and `"low"` for `gemini-3.8-flash` / `gemini-4-hydrogen`).
  - Exponential backoff (up to 3 retries on HTTP `429` / `503`).
  - Post-generation guardrail rejecting confidential terms and generic clichés.
- `wellfound_agent.py` — Persistent Chromium automation (`./playwright_profile`) supporting both `wellfound.com/jobs` (`JobListingSlideIn`) and `/role/l/...` (`JobDetail` -> `JobApplication-Modal`), multi-textarea inspection, external ATS detection, and 8-second live submission verification (`./debug_shots/` on unconfirmed submissions).
- `dashboard.py` — Local Agent Ambo HTTP control server (`http://127.0.0.1:8765`, CORS-enabled for Netlify).
- `web/index.html` & `netlify.toml` — Static dark-mode glassmorphic frontend published via Netlify (`publish = "web"`), supporting both live connection to `http://127.0.0.1:8765` and offline Demo / Overview mode.
- `main.py` — CLI entry point (`--ui`, `--login`, `--dry-run`, `--run`, `--stats`, `--test-llm`).
- `start_jobris.bat` — Windows launcher that clears stale Chromium profile locks and starts `--ui`.

## Local Setup (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\playwright.exe install chromium
copy .env.example .env
```

### Configure Gemini 3.x (Recommended)
1. Sign in to [Google AI Studio](https://aistudio.google.com) and create a `GEMINI_API_KEY`.
2. Add it to `.env`:
   ```env
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your_key_here
   LLM_MODEL=gemini-3.5-flash-lite
   ```
   Supported Gemini presets: `gemini-3.5-flash-lite` (default), `gemini-3.8-flash`, `gemini-4-hydrogen`.

## Usage

### Launch Web Dashboard
```powershell
start_jobris.bat
# or
.\.venv\Scripts\python.exe main.py --ui
```

### CLI Commands
```powershell
# 1. Log in manually once (saves session to ./playwright_profile)
.\.venv\Scripts\python.exe main.py --login

# 2. Test Gemini 3.x connectivity
.\.venv\Scripts\python.exe main.py --test-llm

# 3. Dry run (scrapes roles & prints full cover notes without submitting)
.\.venv\Scripts\python.exe main.py --dry-run

# 4. Live run (submits up to daily cap of 25, max 2 per company)
.\.venv\Scripts\python.exe main.py --run

# 5. View SQLite stats
.\.venv\Scripts\python.exe main.py --stats
```

## Netlify Frontend Deployment

`netlify.toml` is configured with:
```toml
[build]
  publish = "web"
```
Connect this GitHub repository in Netlify to publish `web/index.html`. When your local engine is running (`start_jobris.bat`), the Netlify page connects directly to `http://127.0.0.1:8765`; when offline, it displays Demo / Overview Mode.

## Verification

```powershell
.\.venv\Scripts\python.exe verify_refactor.py
```
