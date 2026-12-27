#!/usr/bin/env python3
"""Collect GitHub repositories with 1,000+ stars into data/repos.db.

Supports two backends using only the Python standard library:

* ``graphql`` (default when authenticated): GitHub GraphQL Search API
  (5,000 points/hour, concurrent workers, cursor pagination). Pass
  ``--use-gh`` to invoke the authenticated ``gh api graphql`` CLI directly
  without handling tokens in Python.
* ``rest``: GitHub REST Search API (30 req/min authenticated, 10 unauth).

GitHub returns at most 1,000 results per search query (10 pages of 100).
To collect every repository with 1,000+ stars:

1. Initial star bands tile ``[1000, +inf)`` with zero gaps and zero overlaps,
   sized close to the 1,000-result cap to minimize wasted probe requests.
2. Any band reporting more than 1,000 matches is bisected (while still saving
   the 100 repositories returned on page 1).
3. If a single exact star count exceeds 1,000 matches, it is recursively
   partitioned by ``created:YYYY-MM-DD..YYYY-MM-DD`` windows.
4. Completed ranges are checkpointed in a ``completed_ranges`` SQLite table
   so interrupted runs resume seamlessly.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "repos.db"

REST_API_URL = "https://api.github.com/search/repositories"
GRAPHQL_API_URL = "https://api.github.com/graphql"
USER_AGENT = "stars-1k-index"
PER_PAGE = 100
MAX_PAGES = 10
MAX_RESULTS_PER_QUERY = PER_PAGE * MAX_PAGES
# Slight safety margin in GraphQL/REST probing so live star drift does not
# silently push a 998-result band past 1,000 between page 1 and page 10.
SPLIT_THRESHOLD = 980
MAX_RETRIES = 6
REQUEST_TIMEOUT_SECONDS = 45
EARLIEST_CREATED = date(2008, 1, 1)
MIN_STARS = 1000
MAX_DESCRIPTION_CHARS = 240
MAX_TOPICS = 5

GRAPHQL_SEARCH_QUERY = """
query($q: String!, $first: Int!, $after: String) {
  rateLimit {
    remaining
    resetAt
    cost
  }
  search(query: $q, type: REPOSITORY, first: $first, after: $after) {
    repositoryCount
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on Repository {
        databaseId
        nameWithOwner
        url
        description
        stargazerCount
        forkCount
        primaryLanguage {
          name
        }
        licenseInfo {
          spdxId
        }
        repositoryTopics(first: 5) {
          nodes {
            topic {
              name
            }
          }
        }
        pushedAt
        isArchived
        isFork
      }
    }
  }
}
"""

CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
WHITESPACE_RE = re.compile(r"\s+")


def _build_star_bands() -> list[tuple[int, int | None]]:
    """Build contiguous, non-overlapping bands covering [1000, +inf).

    Bands are ordered highest-stars-first and sized to stay comfortably under
    GitHub's 1,000-result cap (typically 400-850 repos per band) based on the
    empirical power-law star distribution. Any band that still exceeds
    SPLIT_THRESHOLD is automatically bisected at runtime.
    """
    bands: list[tuple[int, int | None]] = [
        (50000, None),
        (30000, 49999),
        (20000, 29999),
    ]

    def add_tiled(low: int, high: int, step: int) -> None:
        # Walk downward from high so highest-star bands run first.
        cur_high = high
        while cur_high >= low:
            cur_low = max(low, cur_high - step + 1)
            bands.append((cur_low, cur_high))
            cur_high = cur_low - 1

    # 10,000..19,999 (~3,503 repos -> ~6 bands)
    add_tiled(10000, 19999, 1750)
    # 5,000..9,999 (~7,313 repos -> ~11 bands)
    add_tiled(7000, 9999, 600)
    add_tiled(5000, 6999, 360)
    # 2,000..4,999 (~21,568 repos -> ~32 bands)
    add_tiled(3500, 4999, 140)
    add_tiled(2500, 3499, 85)
    add_tiled(2000, 2499, 55)
    # 1,000..1,999 (~32,899 repos -> ~48 bands)
    add_tiled(1600, 1999, 32)
    add_tiled(1300, 1599, 22)
    add_tiled(1000, 1299, 14)

    return bands


STAR_BANDS: list[tuple[int, int | None]] = _build_star_bands()


class ApiError(RuntimeError):
    """A non-recoverable GitHub API error."""


class BudgetExhausted(Exception):
    """Raised when the --max-requests budget has been used up."""


_log_lock = threading.Lock()


def log(message: str) -> None:
    with _log_lock:
        print(f"[collect] {message}", flush=True)


def get_header(headers: Any, name: str) -> str | None:
    """Read a header from an HTTPMessage or a plain dict, case-insensitively."""
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if getter is not None:
        value = getter(name)
        if value is not None:
            return str(value)
    items = getattr(headers, "items", None)
    if items is not None:
        wanted = name.lower()
        for key, value in items():
            if str(key).lower() == wanted:
                return str(value)
    return None


def as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def build_search_url(query: str, page: int) -> str:
    """Build a REST Search API URL for one page (pages are 1..10)."""
    params = [
        ("q", query),
        ("sort", "stars"),
        ("order", "desc"),
        ("per_page", str(PER_PAGE)),
        ("page", str(page)),
    ]
    return f"{REST_API_URL}?{urlencode(params)}"


def star_query(low: int, high: int | None) -> str:
    if high is None:
        return f"stars:>={low}"
    if low == high:
        return f"stars:{low}..{low}"
    return f"stars:{low}..{high}"


def created_query(stars: int, start: date, end: date) -> str:
    return (
        f"stars:{stars}..{stars} "
        f"created:{start.isoformat()}..{end.isoformat()}"
    )


def clean_description(value: Any) -> str:
    """Strip control characters, normalize whitespace, and cap at 240 chars."""
    if not isinstance(value, str):
        return ""
    text = CONTROL_CHARS_RE.sub(" ", value)
    text = WHITESPACE_RE.sub(" ", text).strip()
    return text[:MAX_DESCRIPTION_CHARS].rstrip()


def clean_topics(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    topics: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        topic = CONTROL_CHARS_RE.sub("", item).strip().lower()
        if not topic or topic in seen:
            continue
        seen.add(topic)
        topics.append(topic)
        if len(topics) == MAX_TOPICS:
            break
    return topics


def clean_language(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = CONTROL_CHARS_RE.sub("", value).strip()
    return text or None


def summarize_body(body: str, limit: int = 300) -> str:
    compact = WHITESPACE_RE.sub(" ", body).strip()
    if len(compact) > limit:
        return compact[:limit] + "..."
    return compact


def normalize_repo(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a REST repository object into the 12 stored fields."""
    repo_id = raw.get("id")
    if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id <= 0:
        return None
    full_name = raw.get("full_name")
    html_url = raw.get("html_url")
    if not isinstance(full_name, str) or not full_name.strip():
        return None
    if not isinstance(html_url, str) or not html_url.strip():
        return None

    stars = as_int(raw.get("stargazers_count"))
    if stars < MIN_STARS:
        return None

    license_info = raw.get("license")
    spdx_id: str | None = None
    if isinstance(license_info, dict):
        candidate = license_info.get("spdx_id")
        if isinstance(candidate, str) and candidate.strip():
            spdx_id = candidate.strip()

    pushed_at = raw.get("pushed_at")
    if not isinstance(pushed_at, str) or not pushed_at.strip():
        pushed_at = None

    return {
        "id": repo_id,
        "full_name": full_name.strip(),
        "html_url": html_url.strip(),
        "description": clean_description(raw.get("description")),
        "stars": stars,
        "forks": as_int(raw.get("forks_count")),
        "language": clean_language(raw.get("language")),
        "license": spdx_id,
        "topics": clean_topics(raw.get("topics")),
        "pushed_at": pushed_at,
        "archived": bool(raw.get("archived", False)),
        "fork": bool(raw.get("fork", False)),
    }


def normalize_graphql_repo(node: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a GraphQL Repository node into the 12 stored fields."""
    if not isinstance(node, dict):
        return None
    repo_id = node.get("databaseId")
    if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id <= 0:
        return None
    full_name = node.get("nameWithOwner")
    html_url = node.get("url")
    if not isinstance(full_name, str) or not full_name.strip():
        return None
    if not isinstance(html_url, str) or not html_url.strip():
        return None

    stars = as_int(node.get("stargazerCount"))
    if stars < MIN_STARS:
        return None

    lang_obj = node.get("primaryLanguage")
    language = clean_language(lang_obj.get("name")) if isinstance(lang_obj, dict) else None

    lic_obj = node.get("licenseInfo")
    spdx_id: str | None = None
    if isinstance(lic_obj, dict):
        candidate = lic_obj.get("spdxId")
        if isinstance(candidate, str) and candidate.strip():
            spdx_id = candidate.strip()

    raw_topics: list[str] = []
    topics_conn = node.get("repositoryTopics")
    if isinstance(topics_conn, dict):
        topic_nodes = topics_conn.get("nodes")
        if isinstance(topic_nodes, list):
            for tnode in topic_nodes:
                if isinstance(tnode, dict) and isinstance(tnode.get("topic"), dict):
                    tname = tnode["topic"].get("name")
                    if isinstance(tname, str):
                        raw_topics.append(tname)

    pushed_at = node.get("pushedAt")
    if not isinstance(pushed_at, str) or not pushed_at.strip():
        pushed_at = None

    return {
        "id": repo_id,
        "full_name": full_name.strip(),
        "html_url": html_url.strip(),
        "description": clean_description(node.get("description")),
        "stars": stars,
        "forks": as_int(node.get("forkCount")),
        "language": language,
        "license": spdx_id,
        "topics": clean_topics(raw_topics),
        "pushed_at": pushed_at,
        "archived": bool(node.get("isArchived", False)),
        "fork": bool(node.get("isFork", False)),
    }


def parse_iso_timestamp(value: str | None) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


class RequestBudget:
    """Thread-safe counter enforcing --max-requests."""

    def __init__(self, max_requests: int = 0) -> None:
        self.max_requests = max_requests
        self._count = 0
        self._lock = threading.Lock()

    @property
    def count(self) -> int:
        with self._lock:
            return self._count

    def consume(self) -> None:
        with self._lock:
            if self.max_requests > 0 and self._count >= self.max_requests:
                raise BudgetExhausted(
                    f"request budget of {self.max_requests} exhausted"
                )
            self._count += 1

    def has_remaining(self) -> bool:
        with self._lock:
            return self.max_requests <= 0 or self._count < self.max_requests


class GitHubRestClient:
    """Stdlib-only GitHub REST Search API client with rate-limit handling."""

    def __init__(
        self,
        token: str = "",
        budget: RequestBudget | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.time,
        opener: Callable[..., Any] = urlopen,
        log_fn: Callable[[str], None] = log,
    ) -> None:
        self.token = token
        self.budget = budget or RequestBudget(0)
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self.opener = opener
        self.log_fn = log_fn

    @property
    def request_count(self) -> int:
        return self.budget.count

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _retry_delay(self, status: int, headers: Any, body: str) -> float | None:
        if status not in (403, 429):
            return None
        now = self.clock_fn()
        retry_after = get_header(headers, "Retry-After")
        if retry_after is not None and retry_after.strip():
            text = retry_after.strip()
            try:
                seconds = float(text)
            except ValueError:
                try:
                    when = parsedate_to_datetime(text)
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    seconds = when.timestamp() - now
                except (TypeError, ValueError, OverflowError):
                    seconds = None
            if seconds is not None and seconds == seconds and abs(seconds) != float("inf"):
                return max(0.0, seconds)

        remaining = get_header(headers, "X-RateLimit-Remaining")
        reset = get_header(headers, "X-RateLimit-Reset")
        is_rate_limit_403 = status == 403 and (
            remaining == "0" or "rate limit" in body.lower()
        )
        if status == 429 or is_rate_limit_403:
            if reset is not None and reset.strip():
                try:
                    reset_at = float(reset.strip())
                    if reset_at == reset_at and abs(reset_at) != float("inf"):
                        return max(0.0, reset_at - now) + 2.0
                except ValueError:
                    pass
            return 60.0
        return None

    def _throttle_after_success(self, headers: Any) -> None:
        remaining_raw = get_header(headers, "X-RateLimit-Remaining")
        if remaining_raw is None:
            return
        try:
            remaining = int(remaining_raw)
        except (TypeError, ValueError):
            return
        if remaining > 1 or not self.budget.has_remaining():
            return

        now = self.clock_fn()
        reset_raw = get_header(headers, "X-RateLimit-Reset")
        try:
            reset_at = float(reset_raw) if reset_raw is not None else now + 60.0
        except (TypeError, ValueError):
            reset_at = now + 60.0
        wait = max(0.0, reset_at + 2.0 - now)
        self.log_fn(
            f"Rate limit nearly exhausted (remaining={remaining}); "
            f"sleeping {wait:.1f}s until reset + 2s."
        )
        if wait > 0:
            self.sleep_fn(wait)

    def fetch_page(self, query: str, page: int) -> dict[str, Any]:
        url = build_search_url(query, page)
        retries = 0
        while True:
            self.budget.consume()
            request = Request(url, headers=self._headers(), method="GET")
            try:
                with self.opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    headers = response.headers
                    raw = response.read()
            except HTTPError as exc:
                status = exc.code
                headers = exc.headers
                try:
                    body_bytes = exc.read()
                    body = (
                        body_bytes.decode("utf-8", errors="replace")
                        if isinstance(body_bytes, (bytes, bytearray))
                        else str(body_bytes)
                    )
                except Exception:
                    body = ""
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass

                delay = self._retry_delay(status, headers, body)
                if delay is None and 500 <= status < 600:
                    delay = min(30.0, float(2 ** (retries + 1)))
                if delay is None:
                    detail = summarize_body(body)
                    raise ApiError(
                        f"GitHub API returned HTTP {status} for {query!r} page {page}"
                        + (f": {detail}" if detail else "")
                    ) from exc
                if retries >= MAX_RETRIES:
                    raise ApiError(
                        f"GitHub API returned HTTP {status} for {query!r} page {page} "
                        f"after {MAX_RETRIES} retries"
                    ) from exc
                if not self.budget.has_remaining():
                    raise BudgetExhausted(
                        f"request budget of {self.budget.max_requests} exhausted"
                    ) from exc
                retries += 1
                self.log_fn(
                    f"HTTP {status} for {query!r} page {page}; retry "
                    f"{retries}/{MAX_RETRIES} in {delay:.1f}s."
                )
                if delay > 0:
                    self.sleep_fn(delay)
                continue
            except (URLError, TimeoutError, OSError) as exc:
                if retries >= MAX_RETRIES:
                    raise ApiError(
                        f"Network error for {query!r} page {page} after "
                        f"{MAX_RETRIES} retries: {exc}"
                    ) from exc
                if not self.budget.has_remaining():
                    raise BudgetExhausted(
                        f"request budget of {self.budget.max_requests} exhausted"
                    ) from exc
                retries += 1
                delay = min(30.0, float(2 ** retries))
                self.log_fn(
                    f"Network error for {query!r} page {page}; retry "
                    f"{retries}/{MAX_RETRIES} in {delay:.1f}s ({exc})."
                )
                self.sleep_fn(delay)
                continue

            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(
                    f"GitHub API returned invalid JSON for {query!r} page {page}"
                ) from exc
            if not isinstance(payload, dict):
                raise ApiError(
                    f"GitHub API returned an unexpected payload for {query!r} page {page}"
                )
            self._throttle_after_success(headers)
            return payload


class GitHubGraphQLClient:
    """Thread-safe GitHub GraphQL Search API client (via urllib or gh CLI)."""

    def __init__(
        self,
        token: str = "",
        use_gh: bool = False,
        budget: RequestBudget | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.time,
        log_fn: Callable[[str], None] = log,
    ) -> None:
        self.token = token
        self.use_gh = use_gh
        self.budget = budget or RequestBudget(0)
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self.log_fn = log_fn
        self._throttle_lock = threading.Lock()
        self._pause_until = 0.0

    @property
    def request_count(self) -> int:
        return self.budget.count

    def _wait_if_paused(self) -> None:
        while True:
            with self._throttle_lock:
                wait = self._pause_until - self.clock_fn()
            if wait <= 0:
                return
            self.sleep_fn(min(wait, 5.0))

    def _pause_for(self, seconds: float, reason: str) -> None:
        if seconds <= 0:
            return
        with self._throttle_lock:
            target = self.clock_fn() + seconds
            if target > self._pause_until:
                self._pause_until = target
                self.log_fn(f"{reason}; pausing workers for {seconds:.1f}s.")

    def _execute_raw(self, payload_bytes: bytes) -> dict[str, Any]:
        if self.use_gh:
            proc = subprocess.run(
                ["gh", "api", "graphql", "--input", "-"],
                input=payload_bytes,
                capture_output=True,
                timeout=REQUEST_TIMEOUT_SECONDS + 15,
                check=False,
            )
            if proc.returncode != 0:
                stderr = proc.stderr.decode("utf-8", errors="replace").strip()
                stdout = proc.stdout.decode("utf-8", errors="replace").strip()
                detail = summarize_body(stderr or stdout)
                raise OSError(f"gh api graphql failed (rc={proc.returncode}): {detail}")
            return json.loads(proc.stdout.decode("utf-8"))

        headers = {
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(
            GRAPHQL_API_URL,
            data=payload_bytes,
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            raw = response.read()
        return json.loads(raw.decode("utf-8"))

    def search_page(
        self,
        query: str,
        *,
        first: int = PER_PAGE,
        after: str | None = None,
    ) -> dict[str, Any]:
        full_query = f"{query} sort:stars-desc"
        variables: dict[str, Any] = {
            "q": full_query,
            "first": first,
            "after": after,
        }
        payload_bytes = json.dumps(
            {"query": GRAPHQL_SEARCH_QUERY, "variables": variables}
        ).encode("utf-8")

        retries = 0
        while True:
            self._wait_if_paused()
            self.budget.consume()
            try:
                data = self._execute_raw(payload_bytes)
            except HTTPError as exc:
                status = exc.code
                try:
                    body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
                retryable = status in (403, 429, 500, 502, 503, 504)
                if not retryable or retries >= MAX_RETRIES:
                    raise ApiError(
                        f"GraphQL HTTP {status} for {query!r}: {summarize_body(body)}"
                    ) from exc
                retries += 1
                delay = 60.0 if status in (403, 429) else min(30.0, float(2 ** retries))
                if status in (403, 429):
                    self._pause_for(delay, f"GraphQL HTTP {status} rate limit")
                else:
                    self.log_fn(
                        f"GraphQL HTTP {status} for {query!r}; retry "
                        f"{retries}/{MAX_RETRIES} in {delay:.1f}s."
                    )
                    self.sleep_fn(delay)
                continue
            except (subprocess.TimeoutExpired, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                msg = str(exc)
                lower = msg.lower()
                is_rate = "rate limit" in lower or "secondary rate" in lower or "http 429" in lower or "http 403" in lower
                if retries >= MAX_RETRIES:
                    raise ApiError(
                        f"GraphQL error for {query!r} after {MAX_RETRIES} retries: {msg}"
                    ) from exc
                retries += 1
                if is_rate:
                    delay = min(120.0, 20.0 * retries)
                    self._pause_for(delay, f"GraphQL rate limit ({summarize_body(msg, 120)})")
                else:
                    delay = min(30.0, float(2 ** retries))
                    self.log_fn(
                        f"GraphQL transient error for {query!r}; retry "
                        f"{retries}/{MAX_RETRIES} in {delay:.1f}s ({summarize_body(msg, 140)})."
                    )
                    self.sleep_fn(delay)
                continue

            if not isinstance(data, dict):
                raise ApiError(f"GraphQL returned unexpected payload for {query!r}")

            errors = data.get("errors")
            if errors:
                err_text = summarize_body(json.dumps(errors), 250)
                lower = err_text.lower()
                is_transient = any(
                    tok in lower
                    for tok in (
                        "rate limit",
                        "secondary",
                        "something went wrong",
                        "timeout",
                        "temporarily",
                        "502",
                        "503",
                        "504",
                    )
                )
                if is_transient and retries < MAX_RETRIES:
                    retries += 1
                    delay = 45.0 if "rate" in lower else min(30.0, float(2 ** retries))
                    if "rate" in lower:
                        self._pause_for(delay, f"GraphQL rate limit error: {err_text}")
                    else:
                        self.log_fn(
                            f"GraphQL transient error for {query!r}; retry "
                            f"{retries}/{MAX_RETRIES} in {delay:.1f}s: {err_text}"
                        )
                        self.sleep_fn(delay)
                    continue
                raise ApiError(f"GraphQL returned errors for {query!r}: {err_text}")

            body = data.get("data")
            if not isinstance(body, dict) or not isinstance(body.get("search"), dict):
                raise ApiError(f"GraphQL missing data.search for {query!r}")

            rl = body.get("rateLimit")
            if isinstance(rl, dict):
                remaining = as_int(rl.get("remaining"), 5000)
                if remaining <= 40 and self.budget.has_remaining():
                    reset_ts = parse_iso_timestamp(rl.get("resetAt"))
                    now = self.clock_fn()
                    wait = max(5.0, (reset_ts - now) + 2.0) if reset_ts else 60.0
                    self._pause_for(wait, f"GraphQL rate limit low (remaining={remaining})")

            return body["search"]


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    html_url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    stars INTEGER NOT NULL,
    forks INTEGER NOT NULL,
    language TEXT,
    license TEXT,
    topics TEXT NOT NULL DEFAULT '[]',
    pushed_at TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    fork INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS completed_ranges (
    range_key TEXT PRIMARY KEY,
    total_count INTEGER NOT NULL,
    fetched_at TEXT NOT NULL
);
"""

UPSERT_SQL = """
INSERT INTO repos (
    id, full_name, html_url, description, stars, forks,
    language, license, topics, pushed_at, archived, fork
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET
    full_name = excluded.full_name,
    html_url = excluded.html_url,
    description = excluded.description,
    stars = excluded.stars,
    forks = excluded.forks,
    language = excluded.language,
    license = excluded.license,
    topics = excluded.topics,
    pushed_at = excluded.pushed_at,
    archived = excluded.archived,
    fork = excluded.fork
"""


class RepoStore:
    """Thread-safe SQLite store with checkpoint tracking."""

    def __init__(self, conn: sqlite3.Connection, *, reset_progress: bool = False) -> None:
        self.conn = conn
        self._lock = threading.Lock()
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA_SQL)
            if reset_progress:
                self.conn.execute("DELETE FROM completed_ranges")
            self.conn.commit()
            rows = self.conn.execute("SELECT range_key FROM completed_ranges").fetchall()
            self._completed = {row[0] for row in rows}

    def is_completed(self, range_key: str) -> bool:
        with self._lock:
            return range_key in self._completed

    def mark_completed(self, range_key: str, total_count: int) -> None:
        ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO completed_ranges (range_key, total_count, fetched_at) "
                "VALUES (?, ?, ?)",
                (range_key, total_count, ts),
            )
            self.conn.commit()
            self._completed.add(range_key)

    def upsert_repos(self, repos: list[dict[str, Any]]) -> int:
        if not repos:
            return 0
        rows = [
            (
                repo["id"],
                repo["full_name"],
                repo["html_url"],
                repo["description"],
                repo["stars"],
                repo["forks"],
                repo["language"],
                repo["license"],
                json.dumps(repo["topics"], ensure_ascii=False, separators=(",", ":")),
                repo["pushed_at"],
                int(repo["archived"]),
                int(repo["fork"]),
            )
            for repo in repos
        ]
        with self._lock:
            self.conn.executemany(UPSERT_SQL, rows)
            self.conn.commit()
        return len(rows)

    def count_repos(self) -> int:
        with self._lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0])

    def count_completed(self) -> int:
        with self._lock:
            return len(self._completed)

    def commit(self) -> None:
        with self._lock:
            self.conn.commit()


class RestCollector:
    """Recursively partitions GitHub REST searches with checkpointing."""

    def __init__(
        self,
        client: GitHubRestClient,
        store: RepoStore,
        today: date | None = None,
        log_fn: Callable[[str], None] = log,
    ) -> None:
        self.client = client
        self.store = store
        self.today = today or datetime.now(timezone.utc).date()
        self.log_fn = log_fn
        self.queries = 0
        self.items_seen = 0
        self.rows_saved = 0
        self.skipped_ranges = 0
        self.truncated_ranges: list[str] = []

    def run(self) -> None:
        for low, high in STAR_BANDS:
            self.walk_star_band(low, high)
        self.store.commit()

    def _save_items(self, raw_items: Any) -> int:
        items = raw_items if isinstance(raw_items, list) else []
        normalized: list[dict[str, Any]] = []
        for raw in items:
            if isinstance(raw, dict):
                repo = normalize_repo(raw)
                if repo is not None:
                    normalized.append(repo)
        self.items_seen += len(items)
        if normalized:
            self.rows_saved += self.store.upsert_repos(normalized)
        return len(items)

    def _mark_truncated(self, message: str) -> None:
        self.truncated_ranges.append(message)
        self.log_fn(f"WARNING: {message}")

    def _collect_query(
        self,
        query: str,
        first_payload: dict[str, Any],
    ) -> int:
        first_count = self._save_items(first_payload.get("items"))
        total = max(0, as_int(first_payload.get("total_count"), first_count))
        if first_count < PER_PAGE:
            return total
        page_count = (max(total, first_count) + PER_PAGE - 1) // PER_PAGE
        page_count = min(MAX_PAGES, max(1, page_count))
        for page in range(2, page_count + 1):
            payload = self.client.fetch_page(query, page)
            got = self._save_items(payload.get("items"))
            if got < PER_PAGE:
                break
        return total

    def walk_star_band(self, low: int, high: int | None) -> None:
        query = star_query(low, high)
        if self.store.is_completed(query):
            self.skipped_ranges += 1
            return

        self.queries += 1
        first = self.client.fetch_page(query, 1)
        total = max(0, as_int(first.get("total_count")))
        if first.get("incomplete_results"):
            self.log_fn(f"Note: incomplete_results=true for {query!r} (total={total:,}).")
        self.log_fn(f"Query {query!r}: {total:,} matches")

        if total <= SPLIT_THRESHOLD:
            self._collect_query(query, first)
            self.store.mark_completed(query, total)
            return

        # Save page 1 even though we are splitting — free data!
        self._save_items(first.get("items"))
        self.log_fn(f"Splitting {query!r} ({total:,} matches > {SPLIT_THRESHOLD:,}).")
        if high is None:
            upper = low * 2 - 1
            self.walk_star_band(low, upper)
            self.walk_star_band(upper + 1, None)
        elif low == high:
            if self.today <= EARLIEST_CREATED:
                self._mark_truncated(f"{query!r} has {total:,} matches with no date window left.")
                self._collect_query(query, first)
            else:
                self._split_created(low, EARLIEST_CREATED, self.today)
        else:
            mid = (low + high) // 2
            self.walk_star_band(low, mid)
            self.walk_star_band(mid + 1, high)
        self.store.mark_completed(query, total)

    def _split_created(self, stars: int, start: date, end: date) -> None:
        if start >= end:
            return
        mid = start + timedelta(days=(end - start).days // 2)
        self._walk_created_range(stars, start, mid)
        self._walk_created_range(stars, mid + timedelta(days=1), end)

    def _walk_created_range(self, stars: int, start: date, end: date) -> None:
        query = created_query(stars, start, end)
        if self.store.is_completed(query):
            self.skipped_ranges += 1
            return

        self.queries += 1
        first = self.client.fetch_page(query, 1)
        total = max(0, as_int(first.get("total_count")))
        self.log_fn(f"Query {query!r}: {total:,} matches")

        if total <= SPLIT_THRESHOLD:
            self._collect_query(query, first)
            self.store.mark_completed(query, total)
            return

        self._save_items(first.get("items"))
        if start >= end:
            self._mark_truncated(
                f"{query!r} has {total:,} matches in a single day; extra matches skipped."
            )
            self._collect_query(query, first)
            self.store.mark_completed(query, total)
            return

        self._split_created(stars, start, end)
        self.store.mark_completed(query, total)


class GraphQLCollector:
    """Concurrent GraphQL collector with recursive splitting & checkpointing."""

    def __init__(
        self,
        client: GitHubGraphQLClient,
        store: RepoStore,
        *,
        workers: int = 4,
        today: date | None = None,
        log_fn: Callable[[str], None] = log,
    ) -> None:
        self.client = client
        self.store = store
        self.workers = max(1, workers)
        self.today = today or datetime.now(timezone.utc).date()
        self.log_fn = log_fn
        self._stats_lock = threading.Lock()
        self.queries = 0
        self.items_seen = 0
        self.rows_saved = 0
        self.skipped_ranges = 0
        self.truncated_ranges: list[str] = []

    def _add_stats(self, *, queries: int = 0, items: int = 0, saved: int = 0) -> None:
        with self._stats_lock:
            self.queries += queries
            self.items_seen += items
            self.rows_saved += saved

    def _save_nodes(self, nodes: Any) -> int:
        raw_nodes = nodes if isinstance(nodes, list) else []
        normalized: list[dict[str, Any]] = []
        for node in raw_nodes:
            if isinstance(node, dict):
                repo = normalize_graphql_repo(node)
                if repo is not None:
                    normalized.append(repo)
        saved = self.store.upsert_repos(normalized) if normalized else 0
        self._add_stats(items=len(raw_nodes), saved=saved)
        return len(raw_nodes)

    def _collect_band(self, query: str, first_result: dict[str, Any]) -> None:
        got = self._save_nodes(first_result.get("nodes"))
        page_info = first_result.get("pageInfo") or {}
        has_next = bool(page_info.get("hasNextPage"))
        cursor = page_info.get("endCursor")
        page = 1

        while has_next and cursor and page < MAX_PAGES and got >= PER_PAGE:
            page += 1
            result = self.client.search_page(query, first=PER_PAGE, after=cursor)
            got = self._save_nodes(result.get("nodes"))
            page_info = result.get("pageInfo") or {}
            has_next = bool(page_info.get("hasNextPage"))
            cursor = page_info.get("endCursor")

    def _process_range(
        self,
        low: int,
        high: int | None,
        date_window: tuple[date, date] | None = None,
    ) -> list[tuple[int, int | None, tuple[date, date] | None]]:
        if date_window is not None:
            start, end = date_window
            query = created_query(low, start, end)
        else:
            query = star_query(low, high)

        if self.store.is_completed(query):
            with self._stats_lock:
                self.skipped_ranges += 1
            return []

        self._add_stats(queries=1)
        first = self.client.search_page(query, first=PER_PAGE, after=None)
        total = max(0, as_int(first.get("repositoryCount")))
        db_total = self.store.count_repos()
        self.log_fn(f"{query:28s} -> {total:5,} matches  (req={self.client.request_count}, db={db_total:,})")

        if total <= SPLIT_THRESHOLD:
            self._collect_band(query, first)
            self.store.mark_completed(query, total)
            return []

        # Save page 1 right away — free data even when splitting!
        self._save_nodes(first.get("nodes"))

        if date_window is not None:
            start, end = date_window
            if start >= end:
                msg = f"{query!r} has {total:,} matches in a single day; extra skipped."
                with self._stats_lock:
                    self.truncated_ranges.append(msg)
                self.log_fn(f"WARNING: {msg}")
                self._collect_band(query, first)
                self.store.mark_completed(query, total)
                return []
            mid = start + timedelta(days=(end - start).days // 2)
            return [(low, low, (start, mid)), (low, low, (mid + timedelta(days=1), end))]

        if high is None:
            upper = low * 2 - 1
            return [(low, upper, None), (upper + 1, None, None)]
        if low == high:
            if self.today <= EARLIEST_CREATED:
                msg = f"{query!r} has {total:,} matches with no date window left."
                with self._stats_lock:
                    self.truncated_ranges.append(msg)
                self.log_fn(f"WARNING: {msg}")
                self._collect_band(query, first)
                self.store.mark_completed(query, total)
                return []
            return [(low, low, (EARLIEST_CREATED, self.today))]

        mid = (low + high) // 2
        return [(low, mid, None), (mid + 1, high, None)]

    def run(self) -> None:
        pending: list[tuple[int, int | None, tuple[date, date] | None]] = [
            (low, high, None) for low, high in STAR_BANDS
        ]
        remaining_initial = sum(
            1 for low, high, _ in pending if not self.store.is_completed(star_query(low, high))
        )
        self.log_fn(
            f"Starting GraphQL collection with {self.workers} workers "
            f"({remaining_initial}/{len(pending)} initial bands remaining)."
        )

        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            while pending:
                futures = {
                    executor.submit(self._process_range, *item): item
                    for item in pending
                }
                pending = []
                for future in as_completed(futures):
                    sub_ranges = future.result()
                    if sub_ranges:
                        pending.extend(sub_ranges)
        self.store.commit()


def non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Collect GitHub repositories with 1,000+ stars into data/repos.db."
        )
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "graphql", "rest"),
        default="auto",
        help="API backend to use (default: auto = graphql when authenticated, else rest).",
    )
    parser.add_argument(
        "--use-gh",
        action="store_true",
        help="Use the authenticated 'gh api graphql' CLI instead of GITHUB_TOKEN.",
    )
    parser.add_argument(
        "--workers",
        type=positive_int,
        default=4,
        metavar="N",
        help="Concurrent workers for GraphQL collection (default: 4).",
    )
    parser.add_argument(
        "--max-requests",
        type=non_negative_int,
        default=0,
        metavar="N",
        help="Stop after N HTTP/GraphQL requests, including retries (0 = unlimited).",
    )
    parser.add_argument(
        "--reset-progress",
        action="store_true",
        help="Clear completed_ranges checkpoints and re-scan all bands (keeps existing rows).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the starting star bands without making network calls or writing files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    today = datetime.now(timezone.utc).date()

    if args.dry_run:
        print(f"[collect] Dry run: {len(STAR_BANDS)} contiguous initial bands covering stars >= {MIN_STARS:,}.")
        for low, high in STAR_BANDS[:10]:
            print(f"  {star_query(low, high)}")
        if len(STAR_BANDS) > 10:
            print(f"  ... ({len(STAR_BANDS) - 20} more bands) ...")
            for low, high in STAR_BANDS[-10:]:
                print(f"  {star_query(low, high)}")
        print(
            f"[collect] Bands > {SPLIT_THRESHOLD:,} matches are bisected automatically; "
            "exact star counts > cap are split by created date."
        )
        return 0

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    use_gh = bool(args.use_gh)
    backend = args.backend
    if backend == "auto":
        backend = "graphql" if (token or use_gh) else "rest"

    running_in_actions = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    if running_in_actions and not token and not use_gh:
        print(
            "[collect] ERROR: GITHUB_TOKEN is required when running in GitHub Actions.",
            file=sys.stderr,
        )
        return 1

    if backend == "graphql" and not token and not use_gh:
        print(
            "[collect] ERROR: GraphQL backend requires GITHUB_TOKEN or --use-gh.",
            file=sys.stderr,
        )
        return 1

    if backend == "graphql":
        auth_desc = "gh CLI" if use_gh else "GITHUB_TOKEN"
        log(f"Using GraphQL backend ({auth_desc}, workers={args.workers}).")
    elif token:
        log("Using authenticated REST backend (30 requests/minute).")
    else:
        log("GITHUB_TOKEN not set; using unauthenticated REST backend (10 requests/minute).")

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"[collect] ERROR: cannot create {DATA_DIR}: {exc}", file=sys.stderr)
        return 1

    started_at = time.monotonic()
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
        store = RepoStore(conn, reset_progress=args.reset_progress)
        budget = RequestBudget(args.max_requests)
        budget_hit = False

        if backend == "graphql":
            client = GitHubGraphQLClient(token=token, use_gh=use_gh, budget=budget)
            collector: GraphQLCollector | RestCollector = GraphQLCollector(
                client=client, store=store, workers=args.workers, today=today
            )
        else:
            rest_client = GitHubRestClient(token=token, budget=budget)
            collector = RestCollector(client=rest_client, store=store, today=today)

        try:
            collector.run()
        except BudgetExhausted:
            budget_hit = True
            log(
                f"Request budget reached (--max-requests {args.max_requests}); "
                "partial results and checkpoints saved."
            )
        except ApiError as exc:
            print(f"[collect] ERROR: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            store.commit()
            log("Interrupted; partial results and checkpoints saved.")
            return 130
        finally:
            store.commit()

        elapsed = time.monotonic() - started_at
        total_rows = store.count_repos()
        log(
            f"Done in {elapsed:.1f}s: requests={budget.count}, probes={collector.queries}, "
            f"skipped_ranges={collector.skipped_ranges}, api_items={collector.items_seen}, "
            f"saved_this_run={collector.rows_saved}, database_rows={total_rows:,}, "
            f"completed_ranges={store.count_completed()}, "
            f"truncated_ranges={len(collector.truncated_ranges)}"
        )
        if budget_hit:
            log("Re-run to resume from saved checkpoints.")
        for warning in collector.truncated_ranges:
            log(f"WARNING: {warning}")
        return 0
    except sqlite3.Error as exc:
        print(f"[collect] ERROR: database error: {exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
