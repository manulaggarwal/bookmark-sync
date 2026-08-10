#!/usr/bin/env python3
# ─────────────────────────────────────────────────────────────────────────────
# MIT License
#
# Copyright (c) 2026 manulaggarwal
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# ─────────────────────────────────────────────────────────────────────────────
"""
Bookmark Sync — X bookmarks → categorized knowledge base.
Keyword categorization (zero LLM tokens) + Obsidian vault integration.

Version: 2.1.1
License: MIT (full text in the comment block above)

Usage:
  python3 bookmark-sync.py                 # Normal sync (fetch + categorize + report)
  python3 bookmark-sync.py --dry-run       # Test without writing anything
  python3 bookmark-sync.py --enrich        # Backfill content fields on existing bookmarks
  python3 bookmark-sync.py --stats         # Show dashboard stats only
  python3 bookmark-sync.py --list-stale    # List stale bookmarks, including acknowledged ones
  python3 bookmark-sync.py --ack-stale ID  # Acknowledge stale bookmarks (or: --ack-stale all)
  python3 bookmark-sync.py --help          # Show help

Notes on cost: categorization and enrichment run entirely locally and consume
zero LLM tokens. Fetching still costs one X API bookmarks request per sync,
which counts against your X API quota.

Features:
1. Fetches latest bookmarks via xurl (one bookmarks request per sync)
2. Keyword-categorizes with confidence scoring (zero LLM tokens)
3. Extracts full content: title, description, URL, author, text snippet
4. Finds related bookmarks by shared categories + keyword overlap
5. Runs staleness checks with an acknowledgment mechanism (no repeat nagging)
6. Auto-generates Obsidian notes for every new bookmark, before state is saved
7. Silent when nothing changes (empty stdout = no notification)

Known limitations:
- No lockfile around load_state()/save_state(). Two overlapping runs (a slow
  cron sync plus a manual --ack-stale) both read the same state and the later
  writer wins, which can drop stale_ack / stale_notified stamps and cause a
  bookmark to be re-reported once.
- If vault_path does not exist (typo, unmounted iCloud), notes are skipped
  (with a one-time warning per run) but bookmarks are still committed to
  state. They will not be retried once the vault appears. Create the vault
  directory before syncing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlparse

# ── Paths ──
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.yaml")

# Same limit is used for note filenames AND for the [[wikilinks]] that point at
# them. Changing one without the other produces dead links in the vault.
NOTE_TITLE_MAX = 80


# ── Default Keyword Rules (generic; override in config.yaml) ──
DEFAULT_KEYWORD_RULES: list[tuple[list[str], list[str], bool]] = [
    # (keywords_to_match, [categories], search_in_title_and_text)
    (["artificial intelligence", "machine learning", "llm", "large language model",
      "neural network", "transformer", "embedding", "fine-tune", "fine-tuning",
      "inference", "prompt", "agent", "agentic", "rag"],
     ["AI & Machine Learning"], True),
    (["python", "javascript", "typescript", "rust", "golang", "react", "api",
      "programming", "developer", "open source", "open-source", "repository",
      "refactor", "compiler", "database", "sql"],
     ["Programming & Development"], True),
    (["productivity", "workflow", "automation", "note-taking", "second brain",
      "zettelkasten", "knowledge management", "obsidian", "notion", "todo"],
     ["Productivity & Knowledge Management"], True),
    (["course", "lecture", "tutorial", "roadmap", "curriculum", "textbook",
      "learn", "learning", "study", "guide"],
     ["Learning & Courses"], True),
    (["startup", "founder", "entrepreneur", "saas", "revenue", "pricing",
      "go-to-market", "marketing", "business model", "fundraising"],
     ["Business & Startups"], True),
    (["career", "salary", "hiring", "interview", "resume", "promotion",
      "investing", "personal finance", "budgeting", "retirement"],
     ["Career & Finance"], True),
    (["design", "user interface", "user experience", "typography", "figma",
      "css", "accessibility", "design system"],
     ["Design & UX"], True),
    (["security", "privacy", "encryption", "vulnerability", "exploit",
      "authentication", "hardening", "threat model", "zero trust"],
     ["Security & Privacy"], True),
    (["hardware", "gpu", "cpu", "raspberry pi", "microcontroller", "laptop",
      "keyboard", "peripheral", "benchmark"],
     ["Hardware & Devices"], True),
    (["health", "fitness", "sleep", "nutrition", "exercise", "meditation",
      "habit", "focus", "burnout"],
     ["Health & Habits"], True),
    (["film", "movie", "television", "podcast", "music", "gaming",
      "video game", "documentary"],
     ["Entertainment & Media"], True),
]

# Config global (loaded at startup)
CFG: dict | None = None


# ── Config ──
def _resolve_path(path: str) -> str:
    """Expand ``~`` and resolve relative paths against the script directory.

    Relative paths must NOT depend on the caller's working directory — a cron
    job running from ``/`` would otherwise create a brand new empty state file.
    """
    if not path:
        return ""
    expanded = os.path.expanduser(path)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(os.path.join(SCRIPT_DIR, expanded))


def _one_line(text: str) -> str:
    """Replace newlines with spaces and strip surrounding whitespace."""
    return str(text or "").replace("\n", " ").replace("\r", " ").strip()


def _as_str_list(value, field: str, rule=None) -> list[str]:
    """Coerce a YAML scalar or sequence into a list of non-empty strings.

    A bare ``keywords: python`` parses as a *string*, and iterating a string
    yields characters — six one-letter keywords, or categories named "A" and
    "I" that then get created as vault directories. Wrap scalars in a list
    instead of iterating them.
    """
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    elif not isinstance(value, (list, tuple, set)):
        context = " in a keyword rule" if rule is not None else ""
        raise SystemExit(
            f"ERROR: {field}{context} in {CONFIG_PATH} must be a string or "
            f"a list of strings, got {type(value).__name__}."
        )
    return [str(v).strip() for v in value if str(v).strip()]


def _normalize_keyword_rules(rules) -> list[tuple[list[str], list[str], bool]]:
    """Normalize YAML dict rules and tuple rules into a single tuple format."""
    normalized: list[tuple[list[str], list[str], bool]] = []
    if not isinstance(rules, (list, tuple)):
        raise SystemExit(
            f"ERROR: keyword_rules in {CONFIG_PATH} must be a list, "
            f"got {type(rules).__name__}."
        )
    for rule in rules:
        if isinstance(rule, dict):
            raw_keywords = rule.get("keywords")
            raw_categories = rule.get("categories")
            search_text = bool(rule.get("search_text", True))
        elif isinstance(rule, (list, tuple)) and len(rule) == 3:
            raw_keywords, raw_categories, search_text = rule
            search_text = bool(search_text)
        else:
            raise SystemExit(f"ERROR: malformed keyword rule in {CONFIG_PATH}: {rule!r}")

        keywords = _as_str_list(raw_keywords, "keywords", rule)
        categories = _as_str_list(raw_categories, "categories", rule)
        if keywords and categories:
            normalized.append((keywords, categories, search_text))
    return normalized


def load_config() -> dict:
    """Load config from YAML file, falling back to defaults.

    Returns:
        dict: Configuration dictionary with all settings.

    Raises:
        SystemExit: On a missing PyYAML, unparseable YAML, or malformed rules.
    """
    defaults: dict = {
        "xurl_app": "",  # User must set this
        "vault_path": "",  # Optional — empty disables note generation
        "state_file": "bookmark-state.json",
        "bookmarks_subdir": "Bookmarks",
        "fetch_count": 100,
        "stale_after_months": 6,
        "timeless_categories": ["Miscellaneous", "Reference"],
        "keyword_rules": DEFAULT_KEYWORD_RULES,
    }

    rules_from_config = False
    if os.path.exists(CONFIG_PATH):
        try:
            import yaml
        except ImportError:
            raise SystemExit(
                f"ERROR: {CONFIG_PATH} exists but PyYAML is not installed, so your "
                "configuration would be silently ignored.\n"
                "Install it with: pip install pyyaml"
            )
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_config = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise SystemExit(f"ERROR: could not parse {CONFIG_PATH}: {e}")
        except OSError as e:
            raise SystemExit(f"ERROR: could not read {CONFIG_PATH}: {e}")

        if user_config is None:
            user_config = {}
        if not isinstance(user_config, dict):
            raise SystemExit(
                f"ERROR: {CONFIG_PATH} must contain a YAML mapping, "
                f"got {type(user_config).__name__}."
            )
        rules_from_config = "keyword_rules" in user_config
        defaults.update(user_config)

    normalized = _normalize_keyword_rules(defaults.get("keyword_rules") or [])
    if not normalized:
        if rules_from_config:
            raise SystemExit(
                f"ERROR: keyword_rules in {CONFIG_PATH} is empty or contains no "
                "usable rules. Remove the key to use the built-in defaults."
            )
        normalized = _normalize_keyword_rules(DEFAULT_KEYWORD_RULES)
    defaults["keyword_rules"] = normalized

    # timeless_categories has the same scalar-iteration trap as keyword rules:
    # a bare `timeless_categories: Reference` would become {"R","e","f","n","c"}.
    defaults["timeless_categories"] = _as_str_list(
        defaults.get("timeless_categories"), "timeless_categories", None
    )

    # Path resolution (relative → script directory, never the CWD)
    defaults["vault_path"] = _resolve_path(str(defaults.get("vault_path") or ""))
    defaults["state_file"] = _resolve_path(
        str(defaults.get("state_file") or "bookmark-state.json")
    )

    # Security check: warn (to stderr, not blocking) if config.yaml is readable
    # by group or others. We don't store secrets by default, so this is a
    # courtesy note rather than an error.
    if os.path.exists(CONFIG_PATH):
        try:
            mode = os.stat(CONFIG_PATH).st_mode
            if mode & 0o044:  # Group or world-readable
                print(f"NOTE: {CONFIG_PATH} is readable by group/others. "
                      f"Run: chmod 600 {CONFIG_PATH} to suppress this.",
                      file=sys.stderr)
        except OSError:
            pass

    try:
        defaults["fetch_count"] = max(1, min(100, int(defaults.get("fetch_count", 100))))
    except (TypeError, ValueError):
        raise SystemExit(f"ERROR: fetch_count in {CONFIG_PATH} must be an integer.")
    try:
        defaults["stale_after_months"] = float(defaults.get("stale_after_months", 6))
    except (TypeError, ValueError):
        raise SystemExit(f"ERROR: stale_after_months in {CONFIG_PATH} must be a number.")

    return defaults


def init_config() -> dict:
    global CFG
    if CFG is None:
        CFG = load_config()
    return CFG


def _configure_stdio() -> None:
    """Force UTF-8 on stdout/stderr.

    Under cron, LANG is frequently unset, so Python defaults to ASCII and the
    first emoji or non-English title raises UnicodeEncodeError.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


# ── Fetch ──
def fetch_bookmarks() -> dict | None:
    """Fetch latest bookmarks via xurl.

    Returns:
        dict | None: Bookmark payload from the X API, or None on error.
    """
    cfg = init_config()
    try:
        result = subprocess.run(
            ["xurl", "--app", cfg["xurl_app"], "bookmarks",
             "-n", str(cfg.get("fetch_count", 100))],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
        )
    except FileNotFoundError:
        print("ERROR: xurl not found on PATH. See https://github.com/xdevplatform/xurl",
              file=sys.stderr)
        return None
    except subprocess.TimeoutExpired:
        print("ERROR: xurl timed out after 30s", file=sys.stderr)
        return None
    except OSError as e:
        print(f"ERROR: could not run xurl: {e}", file=sys.stderr)
        return None

    if result.returncode != 0:
        err = (result.stderr or '').strip()[:200]
        hint = ""
        if "401" in err or "unauthorized" in err.lower() or "token" in err.lower():
            hint = "\n  Hint: your X API token may have expired. Re-authenticate with: xurl auth"
        print(f"ERROR: xurl failed: {err}{hint}", file=sys.stderr)
        return None

    try:
        data = json.loads(result.stdout or "")
    except json.JSONDecodeError as e:
        print(f"ERROR: xurl returned invalid JSON: {e}", file=sys.stderr)
        return None

    if not isinstance(data, dict):
        print("ERROR: unexpected xurl response shape (expected a JSON object)", file=sys.stderr)
        return None

    # An expired token or revoked scope shows up here. Do not fail silently.
    # `errors` is normally a list, but never index it blindly — an object-shaped
    # payload would otherwise hand cron an uncaught KeyError.
    errors = data.get("errors") or []
    if errors:
        first = errors[0] if isinstance(errors, list) else errors
        detail = first if isinstance(first, dict) else {"detail": str(first)}
        message = detail.get("detail") or detail.get("message") or json.dumps(detail)[:200]
        if not data.get("data"):
            print(f"ERROR: X API returned an error: {message}", file=sys.stderr)
            return None
        print(f"WARNING: X API returned a partial error: {message}", file=sys.stderr)

    return data


# ── State ──
def load_state() -> dict:
    """Load the state file.

    A missing file means "first run". A *corrupt* file is fatal: silently
    starting from an empty state would re-import every bookmark as new and
    permanently drop everything older than the last fetch window.

    Raises:
        SystemExit: If the state file exists but cannot be parsed.
    """
    cfg = init_config()
    state_path = cfg["state_file"]
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"version": 1, "last_sync": "", "total_bookmarks": 0, "bookmarks": {}}
    except json.JSONDecodeError as e:
        raise SystemExit(
            f"ERROR: state file {state_path} is corrupt: {e}\n"
            "Refusing to continue — starting from an empty state would treat every "
            "bookmark as new and overwrite existing notes.\n"
            "Inspect or restore the file, then re-run. To start over deliberately, "
            "move it aside first."
        )
    except OSError as e:
        raise SystemExit(f"ERROR: could not read state file {state_path}: {e}")

    if not isinstance(state, dict) or not isinstance(state.get("bookmarks"), dict):
        raise SystemExit(
            f"ERROR: state file {state_path} has an unexpected shape "
            "(expected an object with a 'bookmarks' object)."
        )
    state.setdefault("version", 1)
    state.setdefault("last_sync", "")
    state.setdefault("total_bookmarks", len(state["bookmarks"]))
    return state


def save_state(state: dict) -> None:
    """Write the state file atomically.

    Writes to a temp file in the same directory, fsyncs, then os.replace()s it
    into position, so an interrupted write can never truncate the real file.
    """
    cfg = init_config()
    state_path = cfg["state_file"]
    state_dir = os.path.dirname(state_path) or "."
    os.makedirs(state_dir, exist_ok=True)

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=state_dir,
            prefix=".bookmark-state-", suffix=".tmp", delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(state, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, state_path)
        tmp_path = ""
        # Restrict state file to owner-only (0600) — it contains bookmark content
        # that may include sensitive text snippets from private bookmarks.
        try:
            os.chmod(state_path, 0o600)
        except OSError:
            pass  # Best-effort; don't fail the sync if chmod fails
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ── Extraction ──
def _build_user_index(api_data: dict | None) -> dict:
    """Build {author_id: user_dict} from the includes.users side-channel.

    X API v2 never embeds user objects on tweets — they live in a separate
    ``includes.users`` array. extract_content needs this lookup to resolve
    authors; without it, every note ships with an empty author field.
    """
    if not api_data or not isinstance(api_data, dict):
        return {}
    includes = api_data.get("includes") or {}
    users = (includes.get("users") or []) if isinstance(includes, dict) else []
    index: dict[str, dict] = {}
    for u in users:
        if isinstance(u, dict) and u.get("id"):
            index[str(u["id"])] = u
    return index


def extract_title(bookmark: dict) -> str:
    """Extract the best available title from a bookmark."""
    article = bookmark.get("article") or {}
    if isinstance(article, dict) and (article.get("title") or ""):
        return str(article["title"]).strip()
    text = bookmark.get("text") or ""
    first_line = _one_line(str(text))
    return first_line[:100] if first_line else "(No title)"


def extract_content(bookmark: dict, users_by_id: dict | None = None) -> dict:
    """Extract all available content from a bookmark — zero LLM tokens.

    Every field is read with ``or ""`` because the X API returns explicit
    ``null`` values, which ``dict.get(key, default)`` does not protect against.

    Args:
        bookmark: Raw bookmark dict from the X API.
        users_by_id: Optional lookup {author_id: user_dict} built from the
            includes.users array. The X API v2 does not embed user objects
            on tweets — they live in a side-channel the caller must supply.

    Returns:
        dict: title, description, url, author, text_snippet, is_article.
    """
    content: dict = {
        "title": "", "description": "", "url": "",
        "author": "", "text_snippet": "", "is_article": False,
    }

    article = bookmark.get("article") or {}
    if not isinstance(article, dict):
        article = {}
    if article:
        content["title"] = _one_line(str(article.get("title") or ""))
        content["description"] = str(article.get("description") or "")[:500]
        content["url"] = str(article.get("url") or "")

    # Expanded URL from entities (unwraps t.co links — no extra API call)
    entities = bookmark.get("entities") or {}
    urls = (entities.get("urls") or []) if isinstance(entities, dict) else []
    if not content["url"]:
        for u in urls:
            if not isinstance(u, dict):
                continue
            exp = str(u.get("expanded_url") or "")
            if not exp:
                continue
            # Parse the host properly — "t.co" as substring also matches
            # reddit.com, microsoft.com, pinterest.com, etc.
            try:
                host = urlparse(exp).hostname or ""
                if host.lower() != "t.co":
                    content["url"] = exp
                    break
            except Exception:
                # If parsing fails, be conservative and keep the URL
                content["url"] = exp
                break

    # X API v2 keeps user objects in includes.users, not on the tweet.
    # Fall back to author/user fields for v1.1 compatibility.
    author_id = str(bookmark.get("author_id") or "")
    user = {}
    if users_by_id and author_id and author_id in users_by_id:
        user = users_by_id[author_id]
    elif isinstance(bookmark.get("author"), dict):
        user = bookmark["author"]
    elif isinstance(bookmark.get("user"), dict):
        user = bookmark["user"]
    if isinstance(user, dict):
        handle = str(user.get("username") or user.get("screen_name") or "").strip()
        content["author"] = f"@{handle}" if handle else ""

    raw_text = str(bookmark.get("text") or "")
    if raw_text:
        clean = re.sub(r"https?://\S+", "", raw_text).strip()
        content["text_snippet"] = clean[:500]

    content["is_article"] = bool(article)
    return content


# ── Categorization ──
_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _keyword_pattern(keyword: str) -> re.Pattern[str] | None:
    """Compile a keyword into a word-boundary-anchored pattern.

    Plain substring matching makes short keywords fire constantly — "ai" hits
    inside *email*, *detail*, *again*; "ml" hits inside *html*. Boundaries are
    only applied on sides that actually end in a word character, so a keyword
    like ``glm-`` still matches ``glm-4.6``.
    """
    kw = (keyword or "").strip().lower()
    if not kw:
        return None
    cached = _PATTERN_CACHE.get(kw)
    if cached is not None:
        return cached

    body = r"\s+".join(re.escape(part) for part in kw.split())
    prefix = r"(?<!\w)" if (kw[0].isalnum() or kw[0] == "_") else ""
    suffix = r"(?!\w)" if (kw[-1].isalnum() or kw[-1] == "_") else ""
    pattern = re.compile(prefix + body + suffix)
    _PATTERN_CACHE[kw] = pattern
    return pattern


def categorize_by_keywords(title: str, text: str = "") -> tuple[list[str], dict[str, int]]:
    """Categorize a bookmark using keyword rules.

    Both the haystack and every keyword are lowercased, so a capitalized
    keyword in config.yaml still matches instead of silently never firing.

    Args:
        title: Bookmark title.
        text: Additional text to search (used when a rule sets search_text).

    Returns:
        tuple: (ordered list of category names, dict of category → match count).
    """
    cfg = init_config()
    title = (title or "").lower()
    text = (text or "").lower()
    title_only = title
    combined = f"{title} {text}".strip()

    cats: list[str] = []
    cat_scores: dict[str, int] = {}
    for keywords, categories, search_text in cfg.get("keyword_rules", DEFAULT_KEYWORD_RULES):
        haystack = combined if search_text else title_only
        matches = 0
        for kw in keywords:
            pattern = _keyword_pattern(kw)
            if pattern is not None and pattern.search(haystack):
                matches += 1
        if matches:
            for cat in categories:
                if cat not in cats:
                    cats.append(cat)
                cat_scores[cat] = cat_scores.get(cat, 0) + matches
    # Sort categories by score (descending) so the strongest match is primary,
    # not whichever rule happened to be first in the config.
    cats.sort(key=lambda c: -cat_scores.get(c, 0))
    return cats, cat_scores


# ── Relations ──
_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "of", "to", "in", "on", "for",
    "with", "is", "are", "was", "were", "be", "this", "that", "it", "as", "at",
    "by", "from", "how", "what", "why", "you", "your", "i", "we", "my",
}


def _title_keywords(title: str) -> set[str]:
    words = re.findall(r"\w+", (title or "").lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def find_related(bid: str, entry: dict, all_bookmarks: dict, limit: int = 3) -> list[dict]:
    """Find related bookmarks by shared categories + title keyword overlap.

    Args:
        bid: Bookmark ID to find related items for.
        entry: The bookmark entry dict.
        all_bookmarks: All known bookmarks (existing state + this run's new ones).
        limit: Max number of related items to return.

    Returns:
        list: Related bookmarks sorted by relevance score.
    """
    entry_cats = set(entry.get("cats") or [])
    entry_keywords = _title_keywords(entry.get("title") or "")

    scored: list[dict] = []
    for other_id, other in all_bookmarks.items():
        if other_id == bid or not isinstance(other, dict):
            continue
        shared_cats = entry_cats & set(other.get("cats") or [])
        # "Miscellaneous" means no keyword matched — it's not a real shared
        # interest, so don't use it for relation scoring.
        shared_cats.discard("Miscellaneous")
        if not shared_cats:
            continue

        keyword_overlap = len(entry_keywords & _title_keywords(other.get("title") or ""))
        score = len(shared_cats) * 3 + keyword_overlap
        if score > 0:
            scored.append({
                "id": other_id,
                "title": other.get("title") or "",
                "score": score,
                "shared_cats": sorted(shared_cats),
            })

    scored.sort(key=lambda x: (-x["score"], x["id"]))
    return scored[:limit]


# ── Staleness ──
def _parse_created(created: str) -> datetime | None:
    if not created:
        return None
    try:
        parsed = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def check_staleness(state: dict, include_acknowledged: bool = False) -> list[dict]:
    """Check existing bookmarks for staleness.

    Each bookmark is reported at most once. After it is reported, the entry is
    stamped with ``stale_notified`` so a daily cron job does not re-nag forever;
    ``--ack-stale`` sets ``stale_ack`` to suppress it permanently.

    Args:
        state: Full state dict.
        include_acknowledged: If True, ignore the ack/notified suppression.

    Returns:
        list: Flagged bookmark summaries.
    """
    cfg = init_config()
    now = datetime.now(timezone.utc)
    threshold_months = cfg.get("stale_after_months", 6)
    timeless_cats = set(cfg.get("timeless_categories") or [])

    flagged: list[dict] = []
    for bid, info in state.get("bookmarks", {}).items():
        if not isinstance(info, dict):
            continue
        if not include_acknowledged and (info.get("stale_ack") or info.get("stale_notified")):
            continue

        cats = info.get("cats") or []
        # Uncategorized entries have nothing to check against the timeless list;
        # anything with at least one timeless category never expires.
        if not cats or any(cat in timeless_cats for cat in cats):
            continue

        created_date = _parse_created(info.get("created_at") or "")
        if created_date is None:
            continue

        age_months = (now - created_date).days / 30.44
        if age_months >= threshold_months:
            flagged.append({
                "id": bid,
                "title": info.get("title") or "(No title)",
                "age_months": round(age_months),
                "cats": cats,
                "acknowledged": bool(info.get("stale_ack")),
                "notified_on": info.get("stale_notified") or "",
                "url": f"https://x.com/i/status/{bid}",
            })

    flagged.sort(key=lambda x: -x["age_months"])
    return flagged


def mark_stale_notified(state: dict, flagged: list[dict]) -> None:
    """Stamp reported bookmarks so they are not re-reported next run."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for item in flagged:
        entry = state.get("bookmarks", {}).get(item["id"])
        if isinstance(entry, dict):
            entry["stale_notified"] = today


def ack_stale(ids: list[str], dry_run: bool = False) -> int:
    """Permanently acknowledge stale bookmarks so they are never re-flagged."""
    state = load_state()
    books = state.get("bookmarks", {})

    if len(ids) == 1 and ids[0].lower() == "all":
        targets = [item["id"] for item in check_staleness(state, include_acknowledged=True)]
    else:
        targets = ids

    acked, missing = 0, []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for bid in targets:
        entry = books.get(bid)
        if not isinstance(entry, dict):
            missing.append(bid)
            continue
        entry["stale_ack"] = True
        entry["stale_ack_date"] = today
        acked += 1

    if not dry_run and acked:
        save_state(state)

    suffix = " (dry run — nothing written)" if dry_run else ""
    print(f"✅ Acknowledged {acked} bookmark(s){suffix}")
    if missing:
        print(f"⚠️  Unknown bookmark ID(s): {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


def list_stale() -> int:
    """Print every stale bookmark, acknowledged ones included."""
    state = load_state()
    flagged = check_staleness(state, include_acknowledged=True)
    if not flagged:
        print("No stale bookmarks.")
        return 0

    print(f"STALE BOOKMARKS ({len(flagged)}):")
    for item in flagged:
        if item["acknowledged"]:
            status = "acknowledged"
        elif item["notified_on"]:
            status = f"reported {item['notified_on']}"
        else:
            status = "new"
        print(f"  📅 [{item['title'][:80]}]  ({status})")
        print(f"     id: {item['id']} | age: {item['age_months']} months "
              f"| cats: {', '.join(item['cats'])}")
        print(f"     → {item['url']}")
    print()
    print("Acknowledge with: python3 bookmark-sync.py --ack-stale <ID> [<ID> ...]")
    return 0


# ── Obsidian notes ──
def _safe_category(name: str) -> str:
    """Sanitize a category name into one safe path component.

    THE single source of truth for category → directory. Note creation and
    enrich-time old-note lookup must agree exactly; two hand-copied copies of
    this regex is precisely how they drifted (one of them double-escaped
    ``\\x00-\\x1f``, which parses as the range ``0``–``\\`` and silently ate
    every digit and uppercase letter in the category name).

    Trailing/leading dots are stripped too, so a category literally named ".."
    cannot resolve outside the bookmarks directory.
    """
    cleaned = re.sub(r'[/\\?%*:|"<>\x00-\x1f]', "", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".").strip()
    return cleaned or "Miscellaneous"


def note_basename(bid: str, title: str) -> str:
    """Build the shared identity for a note: its filename AND its wikilink.

    Filenames and ``[[wikilinks]]`` MUST come from this one function, or every
    related-link in the vault points at a note that does not exist. The short
    ID suffix keeps two similarly-titled bookmarks from overwriting each other.

    Callers pass the raw title and let this function own the empty-title
    fallback — a caller substituting its own placeholder is how a file and the
    link pointing at it end up with different names.
    """
    cleaned = re.sub(r"\s+", " ", str(title or "")).strip()
    cleaned = re.sub(r'[/\\?%*:|"<>\[\]#^\x00-\x1f]', "", cleaned).strip(" .")
    cleaned = cleaned[:NOTE_TITLE_MAX].strip(" .")
    if not cleaned:
        # No usable title: the ID alone is the name, for every caller.
        return str(bid) if bid else "Untitled"
    return f"{cleaned} ({bid[-6:]})" if bid else cleaned


def note_path_for(cfg: dict, cats, bid: str, title: str) -> str:
    """Compute the on-disk path a note occupies, given its category and title.

    Shared by note creation and by enrichment's stale-note cleanup so the two
    can never target different paths.
    """
    vault = cfg.get("vault_path") or ""
    if not vault:
        return ""
    bookmarks_dir = os.path.join(vault, cfg.get("bookmarks_subdir") or "Bookmarks")
    cat_list = list(cats or [])
    primary_cat = cat_list[0] if cat_list else "Miscellaneous"
    cat_dir = os.path.join(bookmarks_dir, _safe_category(primary_cat))
    return os.path.join(cat_dir, f"{note_basename(bid, title)}.md")


def _yaml_scalar(value: str) -> str:
    """Quote a YAML scalar safely (json.dumps produces valid YAML strings)."""
    return json.dumps(str(value or ""), ensure_ascii=False)


def _blockquote(text: str, limit: int) -> list[str]:
    """Render text as a blockquote, prefixing EVERY line.

    Prefixing only the first line lets the remainder render as raw markdown,
    so a snippet containing '---' or '#' visibly corrupts the note.
    """
    snippet = str(text or "")[:limit]
    lines = [ln.strip() for ln in snippet.splitlines()] or [""]
    return [f"> {ln}" if ln else ">" for ln in lines]


# Module-level flag so a missing-vault warning prints once per run, not per bookmark.
_VAULT_WARNED = False


def generate_obsidian_note(bid: str, entry: dict, related: list[dict] | None = None) -> str | None:
    """Generate a full Obsidian markdown note for a bookmark.

    Args:
        bid: Bookmark ID.
        entry: The bookmark entry dict with all metadata.
        related: List of related bookmarks (optional).

    Returns:
        str | None: Path to the created note, or None if no vault is configured
        or the vault directory does not exist.

    Raises:
        OSError: If the note cannot be written (caller decides what that means).
    """
    global _VAULT_WARNED
    cfg = init_config()
    vault = cfg.get("vault_path") or ""
    if not vault:
        return None
    if not os.path.isdir(vault):
        if not _VAULT_WARNED:
            print(f"WARNING: vault_path does not exist: {vault}. "
                  f"Notes will be skipped until the vault directory is created.",
                  file=sys.stderr)
            _VAULT_WARNED = True
        return None

    content = entry.get("content") or {}
    cats = entry.get("cats") or []
    primary_cat = cats[0] if cats else "Miscellaneous"

    note_path = note_path_for(cfg, cats, bid, entry.get("title") or "")
    os.makedirs(os.path.dirname(note_path), exist_ok=True)

    total_score = sum((entry.get("cat_scores") or {}).values())

    lines = ["---"]
    lines.append(f"url: {_yaml_scalar(f'https://x.com/i/status/{bid}')}")
    if content.get("url"):
        lines.append(f"source_url: {_yaml_scalar(content['url'])}")
    lines.append(f"author: {_yaml_scalar(content.get('author', ''))}")
    lines.append(f"date_saved: {_yaml_scalar(entry.get('first_seen', ''))}")
    lines.append(f"created_at: {_yaml_scalar(entry.get('created_at', ''))}")
    lines.append(f"category: {_yaml_scalar(primary_cat)}")
    if len(cats) > 1:
        lines.append("secondary_categories:")
        for cat in cats[1:]:
            lines.append(f"  - {_yaml_scalar(cat)}")
    lines.append(f"type: {_yaml_scalar(entry.get('type', 'post'))}")
    lines.append(f"confidence: {total_score}")
    lines.append("status: bookmarked")
    lines.append("---")
    lines.append("")
    title_for_heading = _one_line(entry.get("title")) or "Untitled"
    lines.append(f"# {title_for_heading}")
    lines.append("")

    if content.get("description"):
        desc_clean = _one_line(content['description'])[:200]
        lines.append(f"**{desc_clean}**")
        lines.append("")

    if content.get("text_snippet"):
        lines.append("## Excerpt")
        lines.extend(_blockquote(content["text_snippet"], 300))
        lines.append("")

    lines.append("## Links")
    lines.append(f"- [X Post](https://x.com/i/status/{bid})")
    if content.get("url"):
        lines.append(f"- [Source]({content['url']})")
    lines.append("")

    if related:
        lines.append("## Related")
        for r in related[:3]:
            link = note_basename(r.get("id", ""), r.get("title") or "")
            shared = ", ".join(r.get("shared_cats") or [])
            lines.append(f"- [[{link}]] (shared: {shared})")
        lines.append("")

    lines.append(
        f"*Auto-generated by bookmark-sync on "
        f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}*"
    )

    with open(note_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return note_path


# ── Reporting modes ──
def show_stats() -> int:
    """Print dashboard stats."""
    state = load_state()
    books = state.get("bookmarks", {})

    print("+------------------------------------------+")
    print("|         BOOKMARK DASHBOARD               |")
    print("+------------------------------------------+")
    print()

    cat_counts: dict[str, int] = {}
    type_counts: dict[str, int] = {"article": 0, "post": 0}
    needs_review = 0
    has_content = 0

    for b in books.values():
        if not isinstance(b, dict):
            continue
        for cat in (b.get("cats") or ["Miscellaneous"]):
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
        t = b.get("type") or "post"
        type_counts[t] = type_counts.get(t, 0) + 1
        if b.get("needs_review"):
            needs_review += 1
        if b.get("content"):
            has_content += 1

    print(f"Total bookmarks: {len(books)}")
    print(f"  Articles: {type_counts.get('article', 0)}")
    print(f"  Posts: {type_counts.get('post', 0)}")
    print(f"  Needs review: {needs_review}")
    print(f"  Enriched with content: {has_content}/{len(books)}")
    print(f"Last sync: {state.get('last_sync') or 'never'}")
    print()
    print("By Category:")
    for cat, count in sorted(cat_counts.items(), key=lambda x: (-x[1], x[0])):
        bar = "#" * min(count, 30)
        print(f"  {cat:40s} {count:3d} {bar}")
    print()
    return 0


def enrich_existing(dry_run: bool = False) -> int:
    """Re-fetch and enrich existing bookmarks with content fields.

    Enrichment adds an excerpt, source URL and author to entries that predate
    those fields, so the note body is stale whenever content is added — not
    only when the category changes. Notes are therefore regenerated for every
    enriched entry, and the old file is removed only when its path moved.

    Under --dry-run nothing is written or deleted: state, notes and the vault
    are all left untouched.
    """
    cfg = init_config()
    state = load_state()
    books = state.get("bookmarks", {})
    data = fetch_bookmarks()
    if data is None:
        print("ERROR: Could not fetch bookmarks for enrichment", file=sys.stderr)
        return 1

    users_by_id = _build_user_index(data)

    fetched = {
        str(b.get("id") or ""): b
        for b in (data.get("data") or [])
        if isinstance(b, dict) and b.get("id")
    }

    vault_enabled = bool(cfg.get("vault_path"))
    enriched = 0
    skipped = 0
    notes_written = 0
    note_failures: list[str] = []

    for bid, entry in books.items():
        if not isinstance(entry, dict) or entry.get("content"):
            skipped += 1
            continue
        raw = fetched.get(bid)
        if raw is None:
            skipped += 1
            continue

        # Capture where the note lives *now*, before the entry is mutated —
        # both the category folder and the title can change below.
        old_cats = list(entry.get("cats") or [])
        old_note = note_path_for(cfg, old_cats, bid, entry.get("title") or "") if vault_enabled else ""

        content = extract_content(raw, users_by_id)
        entry["content"] = content
        title = content.get("title") or entry.get("title") or ""
        if title:
            entry["title"] = title[:120]

        cats, scores = categorize_by_keywords(title, content.get("text_snippet") or "")
        if cats:
            entry["cats"] = cats
            entry["cat_scores"] = scores
            entry.pop("needs_review", None)

        enriched += 1

        if not vault_enabled or dry_run:
            continue

        # Note I/O is best-effort: a read-only vault, a missing mount or a
        # permissions problem must not abort the run and discard every
        # enrichment done so far (the state save below is what makes them
        # durable).
        new_note = note_path_for(cfg, entry.get("cats") or [], bid, entry.get("title") or "")
        try:
            related = find_related(bid, entry, books)
            note_result = generate_obsidian_note(bid, entry, related)
            if note_result is not None:
                # Write the new note first, then drop the old one — never the
                # reverse, or a failed write leaves the bookmark with no note.
                if old_note and old_note != new_note and os.path.exists(old_note):
                    os.unlink(old_note)
                notes_written += 1
        except (OSError, ValueError) as e:
            note_failures.append(bid)
            print(f"WARNING: could not update note for {bid}: {e}", file=sys.stderr)

    if dry_run:
        print("🧪 DRY RUN — no state, notes or vault changes written")
    elif enriched:
        save_state(state)

    print(f"✅ Enriched: {enriched}")
    if vault_enabled and not dry_run:
        print(f"📝 Notes regenerated: {notes_written}")
    print(f"⏭️ Skipped (already enriched or not in recent fetch): {skipped}")
    print(f"📊 Total: {len(books)} bookmarks")
    if note_failures:
        print(f"⚠️  Note updates failed for {len(note_failures)} bookmark(s): "
              f"{', '.join(note_failures[:10])}", file=sys.stderr)
        return 1
    return 0


# ── Sync ──
def run_sync(args: argparse.Namespace) -> int:
    cfg = init_config()

    # 1. Load known state
    state = load_state()
    known_ids = set(state.get("bookmarks", {}).keys())

    # 2. Fetch bookmarks
    data = fetch_bookmarks()
    if data is None:
        return 1

    bookmarks = data.get("data") or []
    if not bookmarks:
        # Genuinely empty (real API errors already exited above) — stay silent.
        return 0

    users_by_id = _build_user_index(data)

    # 3. Find new bookmarks
    new_bookmarks = [
        b for b in bookmarks
        if isinstance(b, dict) and b.get("id") and str(b["id"]) not in known_ids
    ]

    # 4. Categorize new bookmarks
    categorized: list[tuple[str, dict, list[str]]] = []
    uncategorized: list[tuple[str, dict, str, str]] = []
    pending: dict[str, dict] = {}

    for b in new_bookmarks:
        bid = str(b["id"])
        content = extract_content(b, users_by_id)
        title = content.get("title") or extract_title(b)
        text = content.get("text_snippet") or str(b.get("text") or "")
        btype = "article" if content.get("is_article") else "post"

        cats, cat_scores = categorize_by_keywords(title, text)

        entry = {
            "title": title[:120],
            "type": btype,
            "cats": cats if cats else ["Miscellaneous"],
            "cat_scores": cat_scores,
            "first_seen": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "created_at": str(b.get("created_at") or ""),
            "content": content,
        }

        pending[bid] = entry
        if cats:
            categorized.append((bid, entry, cats))
        else:
            entry["needs_review"] = True
            uncategorized.append((bid, entry, title, text))

    # 5. Relations are computed against existing state + this run's new entries.
    lookup: dict[str, dict] = dict(state.get("bookmarks", {}))
    lookup.update(pending)
    relations = {bid: find_related(bid, entry, lookup) for bid, entry in pending.items()}

    # 6. Generate notes BEFORE committing state. A bookmark whose note fails to
    #    write is left out of the state file so the next run retries it, rather
    #    than being recorded as "known" with no note that will ever exist.
    failed: set[str] = set()
    if pending and not args.dry_run and cfg.get("vault_path"):
        for bid, entry in pending.items():
            try:
                generate_obsidian_note(bid, entry, relations.get(bid))
            except (OSError, ValueError) as e:
                failed.add(bid)
                print(f"ERROR: could not write note for {bid}: {e}", file=sys.stderr)

    # 7. Commit successfully-processed bookmarks to state
    for bid, entry in pending.items():
        if bid not in failed:
            state["bookmarks"][bid] = entry
    state["total_bookmarks"] = len(state["bookmarks"])
    state["last_sync"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # 8. Staleness (unacknowledged, not-yet-reported items only)
    stale = check_staleness(state)

    # 9. Save state atomically
    if not args.dry_run:
        mark_stale_notified(state, stale)
        save_state(state)

    # 10. Build output (empty = silent)
    if not (new_bookmarks or stale):
        return 0

    lines: list[str] = []
    lines.append("+------------------------------------------+")
    lines.append("|          BOOKMARK SYNC REPORT            |")
    lines.append("+------------------------------------------+")
    lines.append("")

    if args.dry_run:
        lines.append("🧪 DRY RUN — no state or notes written")
        lines.append("")

    if categorized:
        lines.append(f"🆕 NEW BOOKMARKS AUTO-CATEGORIZED ({len(categorized)}):")
        for bid, entry, cats in categorized:
            icon = "📄" if entry["type"] == "article" else "🐦"
            total_score = sum((entry.get("cat_scores") or {}).values())
            confidence = "🔴" if total_score <= 1 else "🟡" if total_score <= 3 else "🟢"
            lines.append(f"  {icon} [{entry['title']}]")
            lines.append(f"     → {' + '.join(cats)} {confidence}({total_score} matches)")
            content = entry.get("content") or {}
            snippet = content.get("description") or content.get("text_snippet") or ""
            if snippet:
                snippet_text = _one_line(snippet)[:120]
                ellipsis = "..." if len(_one_line(snippet)) > 120 else ""
                lines.append(f"     📝 {snippet_text}{ellipsis}")
            lines.append(f"     → https://x.com/i/status/{bid}")
            if bid in failed:
                lines.append("     ⚠️ note write failed — will retry next run")
            related = relations.get(bid) or []
            if related:
                rel_str = " | ".join(
                    f"[[{note_basename(r['id'], r['title'])}]]" for r in related[:2]
                )
                lines.append(f"     🔗 Related: {rel_str}")
            lines.append("")

    if uncategorized:
        lines.append(f"❓ NEEDS MANUAL CATEGORIZATION ({len(uncategorized)}):")
        for bid, entry, title, text in uncategorized:
            icon = "📄" if entry["type"] == "article" else "🐦"
            lines.append(f"  {icon} [{title[:80]}]")
            snippet_text = _one_line(text)[:150]
            ellipsis = "..." if len(_one_line(text)) > 150 else ""
            lines.append(f"     text: {snippet_text}{ellipsis}")
            lines.append(f"     → https://x.com/i/status/{bid}")
            if bid in failed:
                lines.append("     ⚠️ note write failed — will retry next run")
            lines.append("")

    if stale:
        lines.append(f"⚠️ STALE BOOKMARKS ({len(stale)} — review, do NOT auto-delete):")
        for s in stale:
            lines.append(f"  📅 [{s['title'][:80]}]")
            lines.append(f"     id: {s['id']} | age: {s['age_months']} months "
                         f"| cats: {', '.join(s['cats'])}")
            lines.append(f"     → {s['url']}")
        lines.append("")
        lines.append("     Reported once. Silence permanently with: "
                     "--ack-stale <ID> [<ID> ...]")
        lines.append("")

    lines.append(f"📊 Total tracked bookmarks: {state['total_bookmarks']}")
    lines.append(f"📅 Last sync: {state['last_sync']}")

    print("\n".join(lines))
    return 1 if failed else 0


def main() -> int:
    _configure_stdio()

    parser = argparse.ArgumentParser(
        description="X Bookmark Sync → Obsidian knowledge base",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Silent when nothing changes. Empty output = no notification.",
    )
    # --dry-run is a modifier, not a mode: it applies to whichever mode runs.
    parser.add_argument("--dry-run", action="store_true",
                        help="Test without writing anything (applies to every mode)")
    parser.add_argument("--version", action="version", version="bookmark-sync 2.1.1")
    # The modes below are alternatives. Without this group, `--stats --enrich`
    # silently runs stats and ignores --enrich; now argparse says so.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enrich", action="store_true",
                      help="Retroactively enrich existing bookmarks with content")
    mode.add_argument("--stats", action="store_true", help="Show dashboard stats only")
    mode.add_argument("--list-stale", action="store_true",
                      help="List stale bookmarks, including acknowledged ones")
    mode.add_argument("--ack-stale", nargs="+", metavar="ID",
                      help="Acknowledge stale bookmarks so they are never re-flagged "
                           "(use 'all' for every currently stale bookmark)")
    args = parser.parse_args()

    cfg = init_config()

    # Read-only / local modes must not require a fetch to be configured.
    if args.stats:
        return show_stats()
    if args.list_stale:
        return list_stale()
    if args.ack_stale:
        return ack_stale(args.ack_stale, dry_run=args.dry_run)

    if not cfg.get("xurl_app"):
        print(f"ERROR: xurl_app not configured.\n"
              f"  Run: cp config.example.yaml config.yaml\n"
              f"  Then set xurl_app in {CONFIG_PATH} (get your app name with: xurl app list)",
              file=sys.stderr)
        return 1

    if args.enrich:
        return enrich_existing(dry_run=args.dry_run)

    return run_sync(args)


if __name__ == "__main__":
    sys.exit(main())
