# ResetRadar · AI 订阅重置雷达

A minimalist, privacy-first local monitor and **native macOS Menu Bar app** that tracks weekly/cycle quota resets and PM global reset announcements across **Codex, Antigravity, Gemini Web, Cursor, and Grok Bot** — with zero credential scraping and zero quota consumption.

[中文文档 (README.zh-CN.md)](./README.zh-CN.md)

## Features

- **Native macOS Menu Bar App (`ResetRadar.app`)**: Always-on status indicator showing your soonest weekly reset or active PM reset news, frosted-glass popover, standalone window, and non-intrusive top-right floating alert banners.
- **Minimalist Single-Screen UI**: Focuses strictly on what matters — **Reset News + Weekly/Cycle Quotas** (5-hour rolling windows excluded by default; toggleable in `config.json`). Click any row to expand full timestamps, original timezone, quota delta, and raw scrubbed evidence.
- **Zero-Key Community PM Reset Trackers** (works out of the box without X API keys or cookies):
  - **NextReset API** (`nextreset.org/api/v1/events.json` + GitHub fallback `Ibunao/codex-reset-data`) — Codex / `@thsottiaux` resets with lifecycle (`scheduled` / `confirmed`).
  - **ResetBeacon API** (`resetbeacon.com/api/history`) — Second independent Codex reset tracker.
  - **AGYResets API** (`agyresets.com/api/v1/status`) — Antigravity / `@_mohansolo` global resets + live elevated reset watch after new model launches.
  - **ResetGemini RSS** (`resetgemini.com/rss.xml`) — Antigravity & Gemini global reset feed.
  - **T Salon Reset Radar RSS** (`tsalon.tech/whenreset/rss.xml`) — Multi-platform reset feed.
  - **Google News RSS (`site:x.com/<handle>`)** & **OpenAI Status RSS** (`status.openai.com/history.rss`).
- **Optional Local Official CLI Quotas** (auto-detected via `PATH`):
  - `agy usage --json` (single or multiple Antigravity accounts)
  - `magpie quota <provider> --json` (Codex, Cursor, Grok Bot, Gemini Web)
- **Smart Reset Lifecycle & Reliability**:
  - **Never merges distinct pools**: Global manual X resets and personal weekly/cycle windows are kept separate; time discrepancies surface in purple with both windows side-by-side.
  - **Auto-cleanup of completed resets**: Once a PM posts a completion confirmation (e.g. `"Back to 100%"` / `lifecycle: confirmed`) or official quota recovers, earlier lead-up posts and stale conflicts are automatically archived off the UI while preserved in SQLite for deduplication.
  - **Strict UTC internally**, configurable local display timezone (`Asia/Shanghai` by default), explicit distinction between relative phrases (`"tomorrow"`) and absolute times.
  - **Deduplicated OS notifications**: Alerts at 24h / 6h / 1h, high-credibility announcements, actual reset confirmation, unconfirmed anomalies, and conflicts — deduplicated via SQLite `UNIQUE(dedup_key)`.
- **Security & Privacy First**:
  - **Zero credentials touched**: Never reads passwords, cookies, API keys, tokens, or raw chat sessions.
  - **Zero quota consumed**: Monitor & notify only; never calls model inference APIs.
  - **Localhost only** (`127.0.0.1:18790`) with automatic email masking and path/secret redaction in all logs and SQLite evidence.

## Quick Start

### macOS (Menu Bar App + Background Services + Web UI)

Requires Python 3.10+ and Xcode Command Line Tools (`swiftc`) for the native Menu Bar app.

```bash
git clone https://github.com/sexymonk/reset-radar.git
cd reset-radar
./install.sh
```

This will:
1. Create a local `.venv` and install `httpx` (the only Python dependency).
2. Copy `config.example.json` → `config.json`.
3. Compile `~/Applications/ResetRadar.app` natively with SwiftUI/AppKit.
4. Register & start macOS `LaunchAgents` (`com.resetradar.server`, `com.resetradar.monitor`, `com.resetradar.app`).

Open the Web UI at `http://127.0.0.1:18790` or click the **ResetRadar** dot in your macOS Menu Bar.

### Linux / Manual CLI Usage

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
cp config.example.json config.json

.venv/bin/reset-radar check      # Run one collection & notification pass
.venv/bin/reset-radar status     # Print windows & summary in terminal
.venv/bin/reset-radar serve      # Start local Web UI on http://127.0.0.1:18790
.venv/bin/reset-radar cleanup    # Archive completed resets
```

## Configuration (`config.json`)

`config.json` is git-ignored so your local aliases and preferences never leak to Git.

```json
{
  "panel": {
    "host": "127.0.0.1",
    "port": 18790,
    "display_timezone": "Asia/Shanghai",
    "refresh_interval_seconds": 720,
    "exclude_5h_windows": true
  },
  "excluded_keywords": [],
  "account_aliases": {
    "alice@example.com": "Work"
  },
  "local_sources": {
    "magpie_bin": "auto",
    "agy_bin": "auto",
    "antigravity_auto_default_home": true,
    "antigravity_accounts": [
      {
        "alias": "Main",
        "email": "alice@example.com",
        "home_dir": "~/.local/state/my-agy-main",
        "fallback_default_home": true
      }
    ]
  }
}
```

- **Display timezone**: Set `panel.display_timezone` to any IANA timezone (e.g. `Asia/Shanghai`, `America/Los_Angeles`, `UTC`, `Europe/London`).
- **Include 5-hour windows**: Set `panel.exclude_5h_windows` to `false`.
- **Exclude specific tools/products**: Add names to `excluded_keywords`.
- **Add more X accounts or RSS trackers**: Append entries to `community_trackers`, `official_x_accounts`, or `google_news_queries`.

## Operations & Uninstall (macOS)

```bash
./scripts/service-ctl.sh status    # Check launchd & HTTP health
./scripts/service-ctl.sh restart   # Reload services after editing config.json
./scripts/service-ctl.sh logs      # Tail monitor, server, and app logs
./scripts/service-ctl.sh stop      # Stop all background services
./uninstall.sh                     # Remove LaunchAgents and ResetRadar.app
```

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## License

[MIT](./LICENSE)
