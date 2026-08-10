# Bookmark Sync

**X (Twitter) bookmarks → categorized Obsidian knowledge base. Zero LLM tokens, one X API request per sync.**

Automatically sync your X bookmarks to an organized Obsidian vault with keyword categorization, confidence scoring, and related bookmark discovery — all without LLM API calls.

> **⚠️ Bookmark limit:** The X API returns bookmarks newest-first, max 100 per request. This tool fetches the latest 100 on each sync. Bookmarks beyond the newest 100 in your account are not fetched (no pagination support yet).

## Features

- 🔄 **Daily auto-sync** — fetch new bookmarks via [xurl](https://github.com/xdevplatform/xurl)
- 🏷️ **Smart categorization** — keyword-based with confidence scoring (🟢🟡🔴)
- 🔗 **Related bookmarks** — auto-discover connections between saved content
- 📝 **Obsidian integration** — auto-generates markdown notes with full metadata
- 📊 **Dashboard stats** — category distribution, enrichment status, review queue
- ⚠️ **Staleness detection** — flags old bookmarks for review (configurable)
- 🧹 **Content enrichment** — extracts title, description, author, source URL
- 🔒 **Silent by default** — no output = no notification (perfect for cron)

## Quick Start

### 1. Prerequisites

- **Python 3.8+**
- **[xurl](https://github.com/xdevplatform/xurl) CLI** — a command-line tool for the X (Twitter) API
  - Install: see the [xurl repo](https://github.com/xdevplatform/xurl)
  - Authenticate: run `xurl auth` to set up OAuth
  - Get your app name: run `xurl app list`
  - The X bookmarks endpoint requires a developer account with `bookmark.read` scope (see [X Developer Portal](https://developer.x.com))
- **Obsidian vault** (optional — leave `vault_path` empty to skip note generation)
- **PyYAML**: `pip install pyyaml` (or use `requirements.txt`)

### 2. Install

```bash
git clone https://github.com/manulaggarwal/bookmark-sync.git
cd bookmark-sync
pip install -r requirements.txt  # Only dependency: pyyaml
```

### 3. Configure

```bash
cp config.example.yaml config.yaml
chmod 600 config.yaml
```

Edit `config.yaml`:
```yaml
xurl_app: "your-xurl-app-name"           # Required
vault_path: "~/path/to/your/vault"       # Optional (for Obsidian notes)
bookmarks_subdir: "Bookmarks"            # Where notes are saved
state_file: "./bookmark-state.json"      # Local state tracking
fetch_count: 100                         # Bookmarks per sync
stale_after_months: 6                    # When to flag as stale
```

### 4. Run

```bash
# Normal sync (fetch, categorize, generate notes)
python3 bookmark-sync.py

# Test without writing anything
python3 bookmark-sync.py --dry-run

# Show dashboard stats
python3 bookmark-sync.py --stats

# Enrich existing bookmarks with content fields
python3 bookmark-sync.py --enrich

# List stale bookmarks (including acknowledged)
python3 bookmark-sync.py --list-stale

# Acknowledge stale bookmarks (stop re-flagging them)
python3 bookmark-sync.py --ack-stale <bookmark-id>
python3 bookmark-sync.py --ack-stale all

# Check version
python3 bookmark-sync.py --version
```

> ⚠️ **`--enrich` overwrites existing notes.** If you've hand-edited notes in
> Obsidian, back up your vault before running `--enrich`. It regenerates the
> note body from scratch, which destroys any annotations you've added.

### 5. Automate (Cron)

Add to crontab for daily sync at 7am:
```bash
# Cron has a minimal PATH — include xurl and python3 locations
0 7 * * * /usr/local/bin/python3 /path/to/bookmark-sync/bookmark-sync.py
```

> **Note:** Cron's `PATH` is typically `/usr/bin:/bin`, so `xurl` won't be
> found unless you either add a `PATH=` line to your crontab or use the
> absolute path above. Verify xurl's location with `which xurl`.

Silent when nothing changes — no spam notifications.

## How It Works

```
┌─────────────┐     ┌──────────────┐     ┌─────────────┐
│   X API     │────▶│  bookmark    │────▶│  Obsidian   │
│  (via xurl) │     │    sync      │     │    Vault    │
└─────────────┘     └──────────────┘     └─────────────┘
                           │
                           ▼
                    ┌──────────────┐
                    │  State File  │
                    │ (JSON local) │
                    └──────────────┘
```

1. **Fetch** — pulls latest bookmarks via xurl (metadata only, no content API calls)
2. **Categorize** — keyword matching with confidence scoring (zero LLM tokens)
3. **Enrich** — extracts title, description, author, source URL from bookmark metadata
4. **Relate** — finds related bookmarks by shared categories + keyword overlap
5. **Generate** — creates Obsidian markdown notes with full frontmatter
6. **Report** — outputs summary (silent if nothing new)

## Output Example

```
+------------------------------------------+
|          BOOKMARK SYNC REPORT            |
+------------------------------------------+

🆕 NEW BOOKMARKS AUTO-CATEGORIZED (2):
  📄 [How to Build an Agent Harness]
     → AI & Machine Learning 🟢(5 matches)
     📝 Complete guide to building model-agnostic...
     → https://x.com/i/status/1234567890
     🔗 Related: [[Context Engineering (456789)]] | [[Quality Gates (123456)]]

❓ NEEDS MANUAL CATEGORIZATION (1):
  🐦 [Some interesting thread without matching keywords]
     text: This post doesn't match any configured keyword rules...
     → https://x.com/i/status/1122334455

⚠️ STALE BOOKMARKS (1 — review, do NOT auto-delete):
  📅 [Old Article Title]
     id: 0987654321 | age: 7 months | cats: Programming & Development
     → https://x.com/i/status/0987654321

     Reported once. Silence permanently with: --ack-stale <ID> [<ID> ...]

📊 Total tracked bookmarks: 105
📅 Last sync: 2026-08-10
```

## Configuration Reference

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `xurl_app` | string | — | **Required.** Your xurl app name |
| `vault_path` | string | `""` | Path to Obsidian vault (empty = skip notes) |
| `bookmarks_subdir` | string | `"Bookmarks"` | Subdirectory in vault for notes |
| `state_file` | string | `"bookmark-state.json"` | Local state file path |
| `fetch_count` | int | `100` | Max bookmarks to fetch per sync |
| `stale_after_months` | number | `6` | Months before flagging as stale (supports fractions) |
| `timeless_categories` | list | `["Miscellaneous", "Reference"]` | Never flag as stale |
| `keyword_rules` | list | See config | Categorization rules |

## Keyword Rules Format

Define your own categories in `config.yaml`:

```yaml
keyword_rules:
  - keywords: ["ai", "agent", "llm", "gpt"]
    categories: ["AI & Machine Learning"]
    search_text: true
  
  - keywords: ["react", "typescript", "javascript"]
    categories: ["Web Development"]
    search_text: true
```

**Confidence scoring:**
- 🔴 1 match = weak, consider manual review
- 🟡 2-3 matches = decent
- 🟢 4+ matches = strong

**Keyword matching notes:**
- Matching is case-insensitive and uses word boundaries, so `"ai"` matches "AI" but not "email"
- Plurals are NOT matched automatically — add both forms (`"course"`, `"courses"`) if needed
- Multi-word keywords match as phrases (`"machine learning"` must appear together)

## Obsidian Note Structure

Each bookmark generates a note like:

```markdown
---
url: "https://x.com/i/status/1234567890"
source_url: "https://example.com/article"
author: "@username"
date_saved: "2026-08-10"
created_at: "2026-01-15T10:30:00.000Z"
category: "AI & Machine Learning"
type: "article"
confidence: 5
status: bookmarked
---

# Article Title

**Article description from X metadata...**

## Excerpt
> First 300 characters of the post...

## Links
- [X Post](https://x.com/i/status/1234567890)
- [Source](https://example.com/article)

## Related
- [[Related Article 1 (abc123)]] (shared: AI & Machine Learning)

*Auto-generated by bookmark-sync on 2026-08-10*
```

## Security Notes

- **No secrets in config**: This tool does not store API keys or tokens in `config.yaml`. The `xurl_app` setting is just an app name, not a credential.
- **State file permissions**: The state file (`bookmark-state.json`) is automatically restricted to owner-only (0600) since it contains bookmark content.
- **Config file permissions**: If you add sensitive data to `config.yaml` in the future, restrict it: `chmod 600 config.yaml`
- **No network exposure**: This tool makes no outbound network connections except through `xurl` (which handles X API authentication separately).
- **Safe YAML**: Uses `yaml.safe_load` — no arbitrary code execution from config files.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `xurl not found on PATH` | Install xurl: see the [xurl repo](https://github.com/xdevplatform/xurl) |
| `xurl failed: ... 401 / unauthorized` | Your X API token expired. Run `xurl auth` to re-authenticate |
| `xurl_app not configured` | Run `cp config.example.yaml config.yaml`, then set `xurl_app` (find it with `xurl app list`) |
| `state file is corrupt` | Back up the file, then delete it. Next sync re-imports everything as new |
| `vault_path does not exist` | Check the path is correct and the directory exists (e.g. iCloud has synced) |
| No output after sync | Normal — no new bookmarks since last sync. Run `--stats` to verify |
| Keywords not matching | Check spelling, add plurals separately, verify `search_text: true` in config |
| Cron runs but nothing happens | Add `PATH=/usr/local/bin:/usr/bin:/bin` to your crontab so `xurl` is found |

## FAQ

**Q: I ran it and got no output — did it work?**
A: Yes! Empty output means no new bookmarks since last sync. The tool is silent by design — it only prints when there's something new, stale, or wrong. Run `--stats` to verify your bookmarks are tracked.

**Q: Do I need a paid X developer account?**
A: You need an X API developer account with access to the bookmarks endpoint (`bookmark.read` scope). This requires at minimum the Basic tier. See [X Developer Portal](https://developer.x.com).

**Q: What happens when I unbookmark something on X?**
A: Nothing — the bookmark stays in the local state file and its Obsidian note remains. This tool only adds, never removes. Delete notes manually if needed.

**Q: Does this use the X API?**  
A: Yes, one bookmarks request per sync via xurl. But **zero LLM tokens** — categorization is pure keyword matching, no AI model calls.

**Q: Do I need Obsidian?**  
A: No. Leave `vault_path` empty and it just maintains the state file. Obsidian notes are optional.

**Q: Can I use this without xurl?**  
A: Currently xurl is the only supported source. PRs welcome for other sources!

**Q: How do I add custom categories?**  
A: Edit `keyword_rules` in `config.yaml`. No code changes needed. **Note:** new rules apply to *future* bookmarks only. Existing bookmarks are not re-categorized (there is no `--recategorize` mode yet).

**Q: Does staleness measure tweet age or how long I've had the bookmark?**  
A: Tweet age (based on the post's `created_at` timestamp). A freshly-bookmarked 2-year-old tweet will be flagged stale immediately.

**Q: What if a bookmark doesn't match any keywords?**  
A: It goes to "Miscellaneous" and is flagged with `needs_review: true` in the state file.

## Known Limitations

- **100-bookmark ceiling:** The X API returns bookmarks newest-first, max 100 per request. This tool fetches the latest 100 on each sync. Bookmarks beyond the newest 100 in your account are not fetched (no pagination support yet).
- **No `--recategorize`:** Editing `keyword_rules` affects *future* bookmarks only. Existing bookmarks keep their categories.
- **`--enrich` only works for recent bookmarks:** Enrichment re-fetches from the API, so only bookmarks within the latest 100 fetch window can be enriched. Older entries are skipped.
- **Missing vault = no retry:** If `vault_path` doesn't exist (typo, unmounted iCloud), bookmarks are committed to state without notes and cannot be retried later. Always verify the vault path exists before syncing.
- **No lockfile:** Two overlapping runs (cron + manual command) can silently overwrite each other's state changes. Avoid running commands simultaneously.
- **No unbookmark handling:** Removing a bookmark on X does not remove it from local state or the vault. Clean up manually.
- **State corruption recovery:** If `bookmark-state.json` is deleted, all tracking is lost and bookmarks older than the newest 100 are permanently unreachable.

## Contributing

1. Fork the repo
2. Create a feature branch
3. Make your changes
4. Test with `--dry-run`
5. Submit a PR

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for version history.

## License

MIT — see [LICENSE](LICENSE).

## Acknowledgments

- Built for the [Hermes Agent](https://hermes-agent.nousresearch.com) ecosystem
- Uses [xurl](https://github.com/xdevplatform/xurl) for X API access
- Inspired by the need for a *smart* bookmark system, not just a link dump
