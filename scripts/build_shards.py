#!/usr/bin/env python3
"""Build the static data files served by the stars-1k-index website.

Input:  data/repos.db (SQLite, written by collect_repos.py)
Output: data/repos-top.json
        data/repos.ndjson.gz
        data/shards/by-lang/<slug>.json
        data/meta.json

The same generated files are mirrored into docs/data/ because GitHub Pages
serves the site from /docs, where the sibling ../data/ directory is outside
the published site root.

If data/repos.db is missing, unreadable, or empty, this script exits non-zero
without touching any existing output files.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "repos.db"
TOP_PATH = DATA_DIR / "repos-top.json"
NDJSON_GZ_PATH = DATA_DIR / "repos.ndjson.gz"
META_PATH = DATA_DIR / "meta.json"
SHARDS_DIR = DATA_DIR / "shards"
BY_LANG_DIR = SHARDS_DIR / "by-lang"

# GitHub Pages (main -> /docs) only publishes files under docs/.
DOCS_DATA_DIR = ROOT_DIR / "docs" / "data"
DOCS_TOP_PATH = DOCS_DATA_DIR / "repos-top.json"
DOCS_NDJSON_GZ_PATH = DOCS_DATA_DIR / "repos.ndjson.gz"
DOCS_META_PATH = DOCS_DATA_DIR / "meta.json"
DOCS_BY_LANG_DIR = DOCS_DATA_DIR / "shards" / "by-lang"

TOP_LIMIT = 5000
MIN_LANGUAGE_COUNT = 25

REPO_COLUMNS = (
    "id",
    "full_name",
    "html_url",
    "description",
    "stars",
    "forks",
    "language",
    "license",
    "topics",
    "pushed_at",
    "archived",
    "fork",
)

SELECT_SQL = f"""
SELECT {", ".join(REPO_COLUMNS)}
FROM repos
ORDER BY stars DESC, id ASC
"""

LANGUAGE_SLUG_OVERRIDES = {
    "c++": "cpp",
    "c#": "csharp",
    "f#": "fsharp",
    "objective-c": "objective-c",
    "objective-c++": "objective-cpp",
}
NON_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Star tiers ordered highest-first for UI stats & tree breakdown.
STAR_TIERS: tuple[tuple[str, int, int | None], ...] = (
    ("100k+", 100_000, None),
    ("50k–99k", 50_000, 99_999),
    ("20k–49k", 20_000, 49_999),
    ("10k–19k", 10_000, 19_999),
    ("5k–9k", 5_000, 9_999),
    ("2k–4k", 2_000, 4_999),
    ("1k–1.9k", 1_000, 1_999),
)

# Official GitHub Linguist colors for popular languages.
LINGUIST_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "Java": "#b07219",
    "C": "#6b7280",
    "C++": "#f34b7d",
    "C#": "#178600",
    "Go": "#00ADD8",
    "Rust": "#dea584",
    "Ruby": "#cc342d",
    "PHP": "#4F5D95",
    "Swift": "#F05138",
    "Kotlin": "#A97BFF",
    "Dart": "#00B4AB",
    "Scala": "#c22d40",
    "Shell": "#89e051",
    "PowerShell": "#012456",
    "HTML": "#e34c26",
    "CSS": "#663399",
    "SCSS": "#c6538c",
    "Vue": "#41b883",
    "Svelte": "#ff3e00",
    "Astro": "#ff5a03",
    "Jupyter Notebook": "#DA5B0B",
    "Markdown": "#60a5fa",
    "MDX": "#fcb32c",
    "Lua": "#5e72e4",
    "Perl": "#0298c3",
    "R": "#198CE7",
    "Julia": "#a270ba",
    "Elixir": "#6e4a7e",
    "Erlang": "#B83998",
    "Clojure": "#db5855",
    "Haskell": "#5e5086",
    "OCaml": "#ef7a08",
    "F#": "#b845fc",
    "Zig": "#ec915c",
    "Nim": "#ffc200",
    "Crystal": "#94a3b8",
    "Objective-C": "#438eff",
    "Objective-C++": "#6866fb",
    "Assembly": "#94a3b8",
    "CUDA": "#3A4E3A",
    "ShaderLab": "#222c37",
    "GLSL": "#5686a5",
    "HLSL": "#aace60",
    "Solidity": "#AA6746",
    "Nix": "#7e7eff",
    "HCL": "#844FBA",
    "Dockerfile": "#384d54",
    "Makefile": "#427819",
    "CMake": "#DA3434",
    "TeX": "#3D6117",
    "Emacs Lisp": "#c065db",
    "Vim Script": "#199f4b",
    "Groovy": "#4298b8",
    "CoffeeScript": "#244776",
    "MATLAB": "#e16737",
    "Roff": "#ecdebe",
    "GraphQL": "#e10098",
    "Prisma": "#0c344b",
    "JSON": "#94a3b8",
    "YAML": "#cb171e",
    "TOML": "#9c4221",
    "Unknown": "#64748b",
}


class DataError(RuntimeError):
    """Raised when the source database cannot be used."""


def log(message: str) -> None:
    print(f"[build] {message}", flush=True)


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def slugify_language(name: str | None) -> str:
    """Return a URL/file-safe lowercase slug for a GitHub language name."""
    if name is None:
        return "unknown"
    text = name.strip().lower()
    if not text:
        return "unknown"
    if text in LANGUAGE_SLUG_OVERRIDES:
        return LANGUAGE_SLUG_OVERRIDES[text]
    text = text.replace("++", "pp").replace("#", "sharp")
    slug = NON_SLUG_RE.sub("-", text).strip("-")
    return slug or "unknown"


def parse_topics(value: Any) -> list[str]:
    if not isinstance(value, str) or not value:
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    topics: list[str] = []
    for item in parsed:
        if isinstance(item, str) and item:
            topics.append(item)
        if len(topics) == 5:
            break
    return topics


def row_to_repo(row: sqlite3.Row) -> dict[str, Any]:
    language = row["language"]
    if not isinstance(language, str) or not language.strip():
        language = None
    license_value = row["license"]
    if not isinstance(license_value, str) or not license_value.strip():
        license_value = None
    pushed_at = row["pushed_at"]
    if not isinstance(pushed_at, str) or not pushed_at.strip():
        pushed_at = None
    return {
        "id": int(row["id"]),
        "full_name": str(row["full_name"]),
        "html_url": str(row["html_url"]),
        "description": str(row["description"] or ""),
        "stars": int(row["stars"]),
        "forks": int(row["forks"]),
        "language": language.strip() if isinstance(language, str) else None,
        "license": license_value,
        "topics": parse_topics(row["topics"]),
        "pushed_at": pushed_at,
        "archived": bool(row["archived"]),
        "fork": bool(row["fork"]),
    }


def load_repos() -> list[dict[str, Any]]:
    if not DB_PATH.is_file():
        raise DataError(
            f"{DB_PATH} was not found. Run scripts/collect_repos.py first."
        )
    conn: sqlite3.Connection | None = None
    try:
        uri = f"{DB_PATH.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(SELECT_SQL).fetchall()
    except sqlite3.Error as exc:
        raise DataError(f"could not read {DB_PATH}: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()

    if not rows:
        raise DataError(
            f"{DB_PATH} has 0 repos; refusing to overwrite existing output files."
        )
    return [row_to_repo(row) for row in rows]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def ndjson_gz_bytes(repos: list[dict[str, Any]]) -> bytes:
    """Return deterministic, gzip-compressed newline-delimited JSON bytes."""
    buffer = io.BytesIO()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        fileobj=buffer,
        compresslevel=9,
        mtime=0,
    ) as gz_file:
        for repo in repos:
            line = (compact_json(repo) + "\n").encode("utf-8")
            gz_file.write(line)
    return buffer.getvalue()


def build_language_groups(
    repos: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group repos by language slug, keep groups with >= MIN_LANGUAGE_COUNT repos."""
    groups: dict[str, dict[str, Any]] = {}
    for repo in repos:
        raw_language = repo["language"]
        if raw_language is None or not raw_language.strip():
            name = "Unknown"
            slug = "unknown"
        else:
            name = raw_language.strip()
            slug = slugify_language(name)
        group = groups.get(slug)
        if group is None:
            group = {"name": name, "slug": slug, "count": 0, "repos": []}
            groups[slug] = group
        group["count"] += 1
        group["repos"].append(repo)

    selected = [
        group for group in groups.values() if group["count"] >= MIN_LANGUAGE_COUNT
    ]
    selected.sort(key=lambda group: (-group["count"], group["name"].lower(), group["slug"]))
    return selected


def build_shard_payloads(
    groups: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    languages: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}
    for group in groups:
        filename = f"{group['slug']}.json"
        payloads[filename] = (compact_json(group["repos"]) + "\n").encode("utf-8")
        languages.append(
            {
                "name": group["name"],
                "slug": group["slug"],
                "count": group["count"],
            }
        )
    return languages, payloads


def compute_stats(
    repos: list[dict[str, Any]],
    *,
    top_bytes: int,
    ndjson_bytes: int,
) -> dict[str, Any]:
    total_stars = 0
    total_forks = 0
    archived_count = 0
    fork_count = 0
    tier_counts = {label: 0 for label, _, _ in STAR_TIERS}
    topic_counts: Counter[str] = Counter()
    owner_counts: Counter[str] = Counter()
    license_counts: Counter[str] = Counter()

    for repo in repos:
        stars = repo["stars"]
        total_stars += stars
        total_forks += repo["forks"]
        if repo["archived"]:
            archived_count += 1
        if repo["fork"]:
            fork_count += 1
        for label, low, high in STAR_TIERS:
            if stars >= low and (high is None or stars <= high):
                tier_counts[label] += 1
                break
        owner = repo["full_name"].split("/", 1)[0]
        if owner:
            owner_counts[owner] += 1
        for topic in repo["topics"]:
            topic_counts[topic] += 1
        lic = repo["license"]
        if lic and lic != "NOASSERTION":
            license_counts[lic] += 1

    return {
        "total_stars": total_stars,
        "total_forks": total_forks,
        "archived_count": archived_count,
        "fork_count": fork_count,
        "top_file_bytes": top_bytes,
        "all_file_bytes": ndjson_bytes,
        "star_tiers": [
            {"label": label, "min": low, "max": high, "count": tier_counts[label]}
            for label, low, high in STAR_TIERS
        ],
        "top_topics": [
            {"name": name, "count": count} for name, count in topic_counts.most_common(40)
        ],
        "top_owners": [
            {"name": name, "count": count} for name, count in owner_counts.most_common(40)
        ],
        "top_licenses": [
            {"name": name, "count": count} for name, count in license_counts.most_common(25)
        ],
        "language_colors": LINGUIST_COLORS,
    }


def write_shards(directory: Path, payloads: dict[str, bytes]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for filename, payload in payloads.items():
        atomic_write_bytes(directory / filename, payload)

    # Drop shards for languages that fell below the threshold or disappeared.
    for existing in directory.glob("*.json"):
        if existing.name not in payloads:
            existing.unlink()
    for leftover in directory.glob("*.tmp"):
        leftover.unlink()


def iso_utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def main() -> int:
    try:
        repos = load_repos()
    except DataError as exc:
        print(f"[build] ERROR: {exc}", file=sys.stderr)
        return 1

    top_repos = repos[:TOP_LIMIT]
    groups = build_language_groups(repos)
    languages, shard_payloads = build_shard_payloads(groups)
    top_bytes = (compact_json(top_repos) + "\n").encode("utf-8")
    ndjson_bytes = ndjson_gz_bytes(repos)

    meta = {
        "updated_at": iso_utc_now(),
        "total_repos": len(repos),
        "top_count": len(top_repos),
        "languages": languages,
        "stats": compute_stats(
            repos,
            top_bytes=len(top_bytes),
            ndjson_bytes=len(ndjson_bytes),
        ),
    }
    meta_bytes = (compact_json(meta) + "\n").encode("utf-8")

    try:
        # Canonical outputs in data/.
        write_shards(BY_LANG_DIR, shard_payloads)
        atomic_write_bytes(TOP_PATH, top_bytes)
        atomic_write_bytes(NDJSON_GZ_PATH, ndjson_bytes)
        atomic_write_bytes(META_PATH, meta_bytes)

        # Identical mirror inside the GitHub Pages publish root (docs/).
        write_shards(DOCS_BY_LANG_DIR, shard_payloads)
        atomic_write_bytes(DOCS_TOP_PATH, top_bytes)
        atomic_write_bytes(DOCS_NDJSON_GZ_PATH, ndjson_bytes)
        atomic_write_bytes(DOCS_META_PATH, meta_bytes)
    except OSError as exc:
        print(f"[build] ERROR: could not write output files: {exc}", file=sys.stderr)
        return 1

    log(f"Loaded {len(repos):,} repos from {DB_PATH}")
    log(f"Wrote {TOP_PATH} ({len(top_repos):,} repos, {len(top_bytes):,} bytes)")
    log(f"Wrote {NDJSON_GZ_PATH} ({len(ndjson_bytes):,} bytes)")
    log(
        f"Wrote {len(languages)} language shards to {BY_LANG_DIR} "
        f"(languages with >= {MIN_LANGUAGE_COUNT} repos)"
    )
    log(
        f"Wrote {META_PATH} (total_repos={meta['total_repos']:,}, "
        f"top_count={meta['top_count']:,}, updated_at={meta['updated_at']})"
    )
    log(f"Mirrored static data into {DOCS_DATA_DIR} for GitHub Pages.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
