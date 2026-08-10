# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.1.1] - 2026-08-10

### Fixed
- `timeless_categories` string iteration bug (same class as keyword rules)
- `notes_written` increment order (now after unlink, not before)
- Both note write sites catch `(OSError, ValueError)` for Unicode issues

## [2.1.0] - 2026-08-10

### Fixed
- Double-escaped regex in `_safe_category()` that mangled category names
- `--enrich --dry-run` no longer deletes or writes files
- Unguarded I/O in enrich path (now best-effort with failure tracking)
- Notes regenerate for every enriched entry, not just category changes
- String iteration bug in keyword rules (`keywords: python` → 6 single letters)
- `errors[0]` no longer assumes list shape from X API
- `_safe_category()` strips leading/trailing dots (prevents `..` traversal)
- `urllib.parse` import moved to top of file
- CLI flags now mutually exclusive (`--stats --enrich` errors instead of silent precedence)

### Added
- `_safe_category()` helper as single source of truth for category→directory
- `note_path_for()` helper shared by note creation and cleanup
- `_as_str_list()` for scalar-to-list coercion
- Known limitation documented: no lockfile for concurrent runs
- `notes_written` counter in enrich output
- `note_failures` list with summary

## [2.0.0] - 2026-08-10

### Added
- Config file system (config.yaml)
- `--dry-run`, `--stats`, `--enrich` modes
- Full content extraction (title, description, URL, author, text snippet)
- Confidence scoring (🟢4+/🟡2-3/🔴1 keyword matches)
- Related-bookmarks discovery
- Richer sync reports
- MIT license
- Type hints throughout

### Changed
- Complete rewrite with production-quality code
- Atomic state writes (temp + os.replace)
- UTF-8 encoding everywhere
- Word-boundary regex matching
- Notes generated before state save

## [1.0.0] - 2026-08-09

### Added
- Initial release
- Basic bookmark sync via xurl
- Keyword categorization
- Obsidian note generation
- Staleness detection with `--list-stale` and `--ack-stale` commands
- Stale acknowledgment system (`stale_ack` / `stale_notified` fields)
