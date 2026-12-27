#!/usr/bin/env python3
"""Validate data/, shards, repos.ndjson.gz, and the docs/data/ mirror."""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DOCS_DATA_DIR = ROOT_DIR / "docs" / "data"
META_PATH = DATA_DIR / "meta.json"
TOP_PATH = DATA_DIR / "repos-top.json"
NDJSON_GZ_PATH = DATA_DIR / "repos.ndjson.gz"
BY_LANG_DIR = DATA_DIR / "shards" / "by-lang"

META_REQUIRED_KEYS = ("updated_at", "total_repos", "top_count", "languages")
LANGUAGE_REQUIRED_KEYS = ("name", "slug", "count")
REPO_REQUIRED_KEYS = (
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


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size:,} bytes"
    if size < 1024 * 1024:
        return f"{size:,} bytes ({size / 1024:,.1f} KiB)"
    return f"{size:,} bytes ({size / (1024 * 1024):,.2f} MiB)"


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_json(path: Path, label: str, errors: list[str]) -> Any:
    if not path.is_file():
        errors.append(f"{label}: file not found at {path}")
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError as exc:
        errors.append(f"{label}: invalid JSON ({exc})")
    except (OSError, UnicodeError) as exc:
        errors.append(f"{label}: could not be read ({exc})")
    return None


def validate_meta(meta: Any, errors: list[str]) -> None:
    label = "data/meta.json"
    if not isinstance(meta, dict):
        errors.append(f"{label}: top-level value must be a JSON object")
        return

    missing = [key for key in META_REQUIRED_KEYS if key not in meta]
    if missing:
        errors.append(f"{label}: missing required keys: {', '.join(missing)}")

    if "updated_at" in meta:
        value = meta["updated_at"]
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{label}: 'updated_at' must be a non-empty string")

    for key in ("total_repos", "top_count"):
        if key in meta:
            value = meta[key]
            if not is_int(value) or value < 0:
                errors.append(f"{label}: '{key}' must be a non-negative integer")

    if "languages" in meta:
        languages = meta["languages"]
        if not isinstance(languages, list):
            errors.append(f"{label}: 'languages' must be a JSON array")
        else:
            seen_slugs: set[str] = set()
            for index, entry in enumerate(languages):
                entry_label = f"{label}: languages[{index}]"
                if not isinstance(entry, dict):
                    errors.append(f"{entry_label} must be an object")
                    continue
                entry_missing = [
                    key for key in LANGUAGE_REQUIRED_KEYS if key not in entry
                ]
                if entry_missing:
                    errors.append(
                        f"{entry_label} missing required keys: "
                        f"{', '.join(entry_missing)}"
                    )
                for key in ("name", "slug"):
                    if key in entry and (
                        not isinstance(entry[key], str) or not entry[key].strip()
                    ):
                        errors.append(
                            f"{entry_label} '{key}' must be a non-empty string"
                        )
                if "count" in entry and (
                    not is_int(entry["count"]) or entry["count"] < 0
                ):
                    errors.append(
                        f"{entry_label} 'count' must be a non-negative integer"
                    )
                slug = entry.get("slug")
                if isinstance(slug, str):
                    if slug in seen_slugs:
                        errors.append(f"{entry_label} duplicates slug {slug!r}")
                    seen_slugs.add(slug)


def validate_repo(repo: Any, source_label: str, index: int, errors: list[str]) -> Any:
    label = f"{source_label}: repos[{index}]"
    if not isinstance(repo, dict):
        errors.append(f"{label} must be an object")
        return None

    missing = [key for key in REPO_REQUIRED_KEYS if key not in repo]
    if missing:
        errors.append(f"{label} missing required keys: {', '.join(missing)}")

    if "id" in repo:
        repo_id = repo["id"]
        if not is_int(repo_id) or repo_id <= 0:
            errors.append(f"{label} 'id' must be a positive integer")
    for key in ("full_name", "html_url"):
        if key in repo and (
            not isinstance(repo[key], str) or not repo[key].strip()
        ):
            errors.append(f"{label} '{key}' must be a non-empty string")
    if "description" in repo and not isinstance(repo["description"], str):
        errors.append(f"{label} 'description' must be a string")
    for key in ("stars", "forks"):
        if key in repo and (not is_int(repo[key]) or repo[key] < 0):
            errors.append(f"{label} '{key}' must be a non-negative integer")
    for key in ("language", "license", "pushed_at"):
        if key in repo and repo[key] is not None and not isinstance(repo[key], str):
            errors.append(f"{label} '{key}' must be a string or null")
    if "topics" in repo:
        topics = repo["topics"]
        if not isinstance(topics, list) or not all(
            isinstance(topic, str) for topic in topics
        ):
            errors.append(f"{label} 'topics' must be an array of strings")
    for key in ("archived", "fork"):
        if key in repo and not isinstance(repo[key], bool):
            errors.append(f"{label} '{key}' must be a boolean")
    return repo.get("id")


def validate_top(top: Any, errors: list[str]) -> None:
    label = "data/repos-top.json"
    if not isinstance(top, list):
        errors.append(f"{label}: top-level value must be a JSON array")
        return

    seen_ids: dict[Any, int] = {}
    for index, repo in enumerate(top):
        repo_id = validate_repo(repo, label, index, errors)
        if repo_id is None:
            continue
        if repo_id in seen_ids:
            errors.append(
                f"{label}: duplicate id {repo_id} at indexes "
                f"{seen_ids[repo_id]} and {index}"
            )
        else:
            seen_ids[repo_id] = index
        if len(errors) > 50:
            errors.append(f"{label}: aborting validation after 50 errors")
            break


def validate_ndjson_gz(expected_total: int | None, errors: list[str]) -> int:
    label = "data/repos.ndjson.gz"
    if not NDJSON_GZ_PATH.is_file():
        errors.append(f"{label}: file not found at {NDJSON_GZ_PATH}")
        return 0
    seen_ids: set[int] = set()
    count = 0
    try:
        with gzip.open(NDJSON_GZ_PATH, "rt", encoding="utf-8") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    repo = json.loads(line)
                except json.JSONDecodeError as exc:
                    errors.append(f"{label}: invalid JSON on line {line_no} ({exc})")
                    break
                repo_id = validate_repo(repo, label, line_no - 1, errors)
                if is_int(repo_id):
                    if repo_id in seen_ids:
                        errors.append(f"{label}: duplicate id {repo_id} on line {line_no}")
                    else:
                        seen_ids.add(repo_id)
                count += 1
                if len(errors) > 50:
                    errors.append(f"{label}: aborting validation after 50 errors")
                    break
    except (OSError, gzip.BadGzipFile, UnicodeError) as exc:
        errors.append(f"{label}: could not decompress ({exc})")
        return count

    if expected_total is not None and count != expected_total:
        errors.append(
            f"{label}: contains {count:,} repos, but meta.json says total_repos={expected_total:,}"
        )
    return count


def validate_shards(meta: dict[str, Any], errors: list[str]) -> int:
    languages = meta.get("languages")
    if not isinstance(languages, list):
        return 0
    expected_files: set[str] = set()
    for entry in languages:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        count = entry.get("count")
        if not isinstance(slug, str) or not slug:
            continue
        filename = f"{slug}.json"
        expected_files.add(filename)
        shard_path = BY_LANG_DIR / filename
        if not shard_path.is_file():
            errors.append(f"data/shards/by-lang/{filename}: missing shard file")
            continue
        payload = load_json(shard_path, f"data/shards/by-lang/{filename}", errors)
        if not isinstance(payload, list):
            errors.append(f"data/shards/by-lang/{filename}: expected a JSON array")
        elif is_int(count) and len(payload) != count:
            errors.append(
                f"data/shards/by-lang/{filename}: has {len(payload):,} repos, "
                f"expected {count:,}"
            )
    return len(expected_files)


def validate_mirror(errors: list[str]) -> None:
    if not DOCS_DATA_DIR.is_dir():
        errors.append(f"docs/data/: mirror directory missing at {DOCS_DATA_DIR}")
        return
    for name in ("meta.json", "repos-top.json", "repos.ndjson.gz"):
        src = DATA_DIR / name
        dst = DOCS_DATA_DIR / name
        if not src.is_file():
            continue
        if not dst.is_file():
            errors.append(f"docs/data/{name}: missing mirrored file")
            continue
        if src.stat().st_size != dst.stat().st_size or src.read_bytes() != dst.read_bytes():
            errors.append(f"docs/data/{name}: differs from data/{name}")

    if BY_LANG_DIR.is_dir():
        docs_lang_dir = DOCS_DATA_DIR / "shards" / "by-lang"
        src_shards = sorted(p.name for p in BY_LANG_DIR.glob("*.json"))
        dst_shards = (
            sorted(p.name for p in docs_lang_dir.glob("*.json"))
            if docs_lang_dir.is_dir()
            else []
        )
        if src_shards != dst_shards:
            errors.append(
                f"docs/data/shards/by-lang/: shard list mismatch "
                f"(data={len(src_shards)}, docs={len(dst_shards)})"
            )


def validate_consistency(meta: dict[str, Any], top: list[Any], errors: list[str]) -> None:
    total_repos = meta.get("total_repos")
    top_count = meta.get("top_count")
    if is_int(top_count) and top_count != len(top):
        errors.append(
            f"data/meta.json: 'top_count' is {top_count}, but "
            f"data/repos-top.json contains {len(top)} repos"
        )
    if is_int(total_repos) and is_int(top_count) and total_repos < top_count:
        errors.append(
            f"data/meta.json: 'total_repos' ({total_repos}) is smaller than "
            f"'top_count' ({top_count})"
        )


def main() -> int:
    errors: list[str] = []
    meta = load_json(META_PATH, "data/meta.json", errors)
    top = load_json(TOP_PATH, "data/repos-top.json", errors)

    if meta is not None:
        validate_meta(meta, errors)
    if top is not None:
        validate_top(top, errors)

    expected_total = (
        meta.get("total_repos")
        if isinstance(meta, dict) and is_int(meta.get("total_repos"))
        else None
    )
    ndjson_count = validate_ndjson_gz(expected_total, errors)
    shard_count = validate_shards(meta, errors) if isinstance(meta, dict) else 0
    if isinstance(meta, dict) and isinstance(top, list):
        validate_consistency(meta, top, errors)
    validate_mirror(errors)

    if errors:
        print("Validation failed:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    assert isinstance(meta, dict) and isinstance(top, list)
    print("Validation passed.")
    print(
        f"  data/meta.json: total_repos={meta['total_repos']:,}, "
        f"top_count={meta['top_count']:,}, "
        f"languages={len(meta['languages'])}, "
        f"size={format_size(META_PATH.stat().st_size)}"
    )
    print(
        f"  data/repos-top.json: repos={len(top):,}, "
        f"size={format_size(TOP_PATH.stat().st_size)}"
    )
    print(
        f"  data/repos.ndjson.gz: repos={ndjson_count:,}, "
        f"size={format_size(NDJSON_GZ_PATH.stat().st_size)}"
    )
    print(f"  data/shards/by-lang/: {shard_count} shards verified; docs/data/ mirror matches.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
