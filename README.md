# Rank-Ups

**Transparent, zero-budget weekly leaderboard for early-stage AI & indie startups—powered strictly by observable public web signals.**

[![Weekly Startup Grade](../../actions/workflows/weekly-grade.yml/badge.svg)](../../actions/workflows/weekly-grade.yml)
[![Deploy to GitHub Pages](../../actions/workflows/deploy-pages.yml/badge.svg)](../../actions/workflows/deploy-pages.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## Why Rank-Ups?

Most startup rankings rely on opaque hype or guessed private revenue. **Rank-Ups** takes an open-source, auditable approach:

- **100% Observable Public Signals:** Inspects public pages (`/pricing`, `/careers`, `/jobs`, `/about`, `/blog`), headings, metadata, and social/dev ecosystem links.
- **Public Signal Estimate Only:** Never invents private ARR or internal traction numbers.
- **Resilient & Ethical:** Polite `RankUpsBot/1.0` User-Agent, 10s request timeout, 1.5s delay between domains, and automatic `cached_retry` fallback if a site blocks or times out (never drops a score to `0`).
- **Auto-Discovery Capped at 25:** Automatically discovers up to 5 new AI/indie startups per week from public Show HN & GitHub feeds while capping the active leaderboard at **25 startups**.
- **Zero Infrastructure Cost:** Runs on free GitHub Actions (`cron: "0 6 * * 1"`) and deploys statically to **GitHub Pages** with zero build step.

---

## Architecture

```text
.
├── .github/workflows/
│   ├── weekly-grade.yml      # Runs Mondays 06:00 UTC: discover -> grade -> commit
│   └── deploy-pages.yml      # Deploys site/ to public GitHub Pages automatically
├── data/
│   ├── startups.csv          # Tracked startups (id,name,website,niche,notes) [cap: 25]
│   └── snapshots/            # Dated weekly JSON snapshots (YYYY-MM-DD.json)
├── scripts/
│   ├── discover_startups.py  # Free Show HN + GitHub AI discovery (capped at 25)
│   ├── fetch_and_grade.py    # Ethical scraper, weekly diff detector & scorer
│   └── requirements.txt      # httpx, beautifulsoup4, pydantic
├── site/
│   ├── index.html            # Responsive 3D podium + notched leaderboard UI
│   ├── styles.css            # Dark/Light theme styling
│   ├── app.js                # Search, niche filter, sorting, detail & rubric drawers
│   └── data/leaderboard.json # Published dataset consumed by the frontend
├── tests/                    # Mocked unit tests for discovery, scoring, diffs & retries
└── README.md
```

---

## Transparent 0–100 Scoring Rubric

| Category | Max Points | Observable Public Signals |
| --- | :---: | --- |
| **Traction & Market Signals** | **40** | Active `/careers` or `/jobs` (12), `/blog` or `/changelog` updates (10), GitHub & community links (10), clear title/description/H1 value proposition (8) |
| **Monetization Proxy** *(Public Signal Estimate)* | **35** | Public `/pricing` page (15), multi-tier & enterprise cues (10), self-serve signup/trial/API billing CTAs (10) |
| **Outreach Readiness** | **25** | Accessible `/about` or `/contact` or email/demo CTA (8), founder/team visibility (6), active X/LinkedIn/GitHub channels (6), fresh weekly change triggers (5) |

---

## Quick Start (Local Development)

### 1. Create Virtual Environment & Install Dependencies
```powershell
# Using uv (recommended) or standard python -m venv .venv
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r scripts/requirements.txt
```

### 2. Run Unit Tests
```powershell
python -m unittest discover -s tests -v
```

### 3. Run Discovery & Weekly Grader Manually
```powershell
python scripts/discover_startups.py
python scripts/fetch_and_grade.py
```

### 4. Preview Locally
```powershell
python -m http.server 8000 --directory site --bind 127.0.0.1
```
Open **http://127.0.0.1:8000** in your browser.

---

## Deploy Publicly on GitHub Pages (Free)

1. Push this repository to a **public** GitHub repository on branch `main`.
2. In GitHub, open **Settings → Pages**:
   - Set **Build and deployment → Source** to **GitHub Actions**.
3. Open **Settings → Actions → General → Workflow permissions**:
   - Enable **Read and write permissions** so `weekly-grade.yml` can commit weekly snapshots back to `main`.
4. Trigger your first deploy or wait for the scheduled Monday **06:00 UTC** run (`weekly-grade.yml` automatically triggers `deploy-pages.yml` upon completion).

---

## Customize & Optional AI Enrichment

- **Add or curate startups:** Edit [data/startups.csv](data/startups.csv) (`id,name,website,niche,notes`). Up to **25** startups are tracked at a time; new entries appear automatically with a `NEW` rank badge.
- **Optional free-tier LLM outreach angle (`USE_LLM=false` by default):**
  - Set Repository Variable `USE_LLM` = `true` and Repository Secret `GEMINI_API_KEY` or `GROQ_API_KEY` to generate concise JSON outreach angles from extracted public text.

---

## Contributing

Contributions are welcome! Feel free to open an issue or pull request to:
- Propose startups in `data/startups.csv`
- Refine deterministic signal extractors in `scripts/fetch_and_grade.py`
- Add unit tests under `tests/`

Please ensure `python -m unittest discover -s tests -v` passes before submitting a PR.

---

## License

Released under the [MIT License](LICENSE).
