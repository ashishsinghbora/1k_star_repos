# 1k Star Repos (`stars-1k-index`)

A zero-backend, color-coded **interactive tree explorer** and static dataset for **every GitHub repository with 1,000+ stars**.

- **Live site**: `https://ashishsinghbora.github.io/1k_star_repos/` *(enable GitHub Pages: `Settings -> Pages -> Deploy from a branch -> main /docs`)*
- **Interactive Tree UI** (`docs/`): vanilla HTML, CSS, and JavaScript with zero build step and zero external dependencies.
  - **Color-coded Tree Explorer** (default view) with switchable **Cards** and **Table** views.
  - **4 Tree Grouping Modes**: `Language → Star Tier`, `Star Tier → Language`, `Owner / Organization`, and `Topic`.
  - **Complete dataset loaded automatically**: instant first paint from `repos-top.json` (top 5,000), then streams & decompresses `repos.ndjson.gz` in the browser via `DecompressionStream('gzip')` so **all 1,000+ star repos** populate the tree live.
  - **Authentic Linguist language colors**, **star-tier gradients** (`100k+` to `1k–1.9k`), **activity freshness dots**, and illuminated CSS tree connector lines.
  - **Power-user tools**: instant highlighted search, interactive distribution bar & tier pills, license & activity filters, hide archived/forks toggles, bookmarks (`localStorage`), detail inspector drawer (`git clone` / `gh repo clone` / URL copy), **export filtered results as JSON / CSV / Markdown**, **shareable URL query state**, keyboard shortcuts (`/`, `E`, `C`, `Esc`), and **Dark / Light theme toggle**.
- **Collector** (`scripts/collect_repos.py`, Python stdlib only): supports both **GraphQL** (default when authenticated — 5,000 points/hour, concurrent workers, cursor pagination, checkpoint resume) and **REST Search API**. Uses contiguous star bands plus recursive bisection and created-date partitioning to bypass GitHub's 1,000-results-per-query limit.
- **Builder** (`scripts/build_shards.py`): sorts repos by stars, computes summary stats (`star_tiers`, `top_topics`, `top_owners`, `top_licenses`, `language_colors`), writes `data/`, and mirrors everything into `docs/data/`.
- **Validator** (`scripts/validate_data.py`): verifies `meta.json`, `repos-top.json`, `repos.ndjson.gz` integrity & uniqueness, all language shards, and byte-for-byte parity between `data/` and `docs/data/`.
- **Automation** (`.github/workflows/update-index.yml`): refreshes and commits updated data every Sunday at 03:00 UTC and on manual dispatch.

## Project layout

```text
├── .github/workflows/update-index.yml
├── .gitignore
├── scripts/
│   ├── collect_repos.py         # GraphQL & REST collector with checkpoints
│   ├── build_shards.py          # Static builder + stats + Linguist colors
│   └── validate_data.py         # Full integrity & mirror validator
├── data/
│   ├── meta.json                # Counts, languages, and summary stats
│   ├── repos-top.json           # Top 5,000 repositories (instant first paint)
│   ├── repos.ndjson.gz          # All 1k+ star repos (deterministic gzip)
│   ├── repos.db                 # Local SQLite cache (gitignored)
│   └── shards/by-lang/*.json    # Per-language shards (>= 25 repos)
├── docs/
│   ├── index.html
│   ├── .nojekyll
│   ├── assets/styles.css
│   ├── assets/app.js
│   └── data/                    # Exact mirror of data/ for GitHub Pages
└── README.md
```

## Local usage

Python 3.10+ (3.12+ recommended) with zero third-party packages:

```bash
# Preview the contiguous star bands (no network calls)
python3 scripts/collect_repos.py --dry-run

# Collect via GraphQL with GITHUB_TOKEN (fast, resumable checkpoints)
export GITHUB_TOKEN=ghp_your_token_here
python3 scripts/collect_repos.py --backend graphql --workers 4

# Or collect using the authenticated GitHub CLI (`gh`)
python3 scripts/collect_repos.py --backend graphql --use-gh --workers 4

# Build static files + docs/data/ mirror, then validate
python3 scripts/build_shards.py
python3 scripts/validate_data.py
```

Useful collector flags:
- `--backend {auto,graphql,rest}`: defaults to `graphql` when `GITHUB_TOKEN` or `--use-gh` is provided, otherwise `rest`.
- `--workers N`: concurrent GraphQL workers (default `4`).
- `--max-requests N`: stop after `N` requests and keep partial data + checkpoints.
- `--reset-progress`: clear saved `completed_ranges` checkpoints and re-scan from scratch (existing rows are preserved and updated).

### Preview the site locally

Serve the repository root (browsers block `fetch()` over `file://`):

```bash
python3 -m http.server 8000
# Open http://localhost:8000/docs/
```

## Enable GitHub Pages

1. Go to **Settings → Pages** in `https://github.com/ashishsinghbora/1k_star_repos`.
2. Under **Build and deployment**, set **Source** to **Deploy from a branch**.
3. Choose branch **`main`** and folder **`/docs`**, then click **Save**.
4. Visit `https://ashishsinghbora.github.io/1k_star_repos/`.

## Stored fields

Each repository record stores 12 compact fields:
`id`, `full_name`, `html_url`, `description`, `stars`, `forks`, `language`, `license`, `topics`, `pushed_at`, `archived`, `fork`.
