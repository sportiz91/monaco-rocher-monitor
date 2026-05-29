# monaco-rocher-monitor

A ticket-availability monitor for the **2026 Formula 1 Monaco Grand Prix**
(*Rocher* sector) that sends a Telegram alert the moment a ticket is released.

The official site shows the sector as sold out (100% occupancy), but seats free up
when a buyer can't attend and releases theirs. This bot watches that availability
every 60 seconds and alerts instantly.

> Personal project. **stdlib-only** Python (zero dependencies), runs 24/7 on a VPS
> with systemd.

---

## How it works

The interesting part was the reconnaissance. The site's front end is highly dynamic
(JavaScript renders the grandstand table), which is why generic "page-watching" tools
like distill.io don't handle it well. But behind it there's a raw AJAX endpoint that
returns everything:

```
POST /wp-content/themes/monaco-grandprix/part/part-billets/ajax-v5/load_table_infos.php
Content-Type: application/x-www-form-urlencoded
X-Requested-With: XMLHttpRequest

event_id=5&lang=fr
```

It returns an HTML table with the **occupancy percentage** (`Taux d'occupation`) of
each grandstand. It needs **no browser, no cookies, no authentication**, and Cloudflare
lets the POST through. The Rocher sector appears under three `event_id`s (day packages)
at different prices. The monitor parses the Rocher row and alerts when occupancy drops
below 100% (or drops further -> more seats freed).

## Architecture

```
VPS (systemd)
│
├── monaco-rocher.timer ──► monaco-rocher.service   (oneshot, every 60s)
│      • queries the 3 Rocher event_ids
│      • alerts Telegram when a ticket is released
│      • heartbeat every 6h ("still alive")
│      • writes state/history.jsonl (telemetry)
│
└── monaco-rocher-bot.service   (long-running, Restart=always)
       • listens for commands via getUpdates long-polling
       • /check, /logs, /help
```

Both units share the logic in [`scripts/rocher_lib.py`](scripts/rocher_lib.py)
(fetch with telemetry, parsing, formatting, Telegram send, JSONL logging).

**Why two services:** the poller is a bulletproof *oneshot* (run, check, exit — if it
crashes, the next tick starts clean). But a oneshot can't listen for commands. `/check`
needs a live process doing long-polling, so it lives in a separate service with
`Restart=always`. If the listener goes down, **the critical alerts keep flowing anyway**.

## Telegram commands

| Command | What it does |
|---|---|
| `/check` | Queries the site now and returns the 3 Rocher rows + Cloudflare status |
| `/logs [N]` | Digest of the last N runs (default 10) + a 24h health summary |
| `/help` | Help |

Commands only respond in allowed chats (the configured group and, optionally, the admin via DM).

## Observability

Every run appends a line to `state/history.jsonl` with full telemetry:

```json
{"ts":"2026-05-29 09:30:48Z","src":"poll","ok":true,"cf":"ok",
 "events":{"5":{"occ":100,"status":200,"ms":4081,"bytes":14075}, ...},"errors":[]}
```

`status` (HTTP), `ms` (latency) and `bytes` make it possible to detect when Cloudflare
starts blocking or throwing challenges (403/503, latency spikes, or small responses that
aren't the table). It's rotated with `logrotate` (see `deploy/`).

> Telegram-facing strings are intentionally in Spanish — that's the product's UX
> language. The code, comments and dev logs are in English.

## Setup

Requirements: Python 3.8+ (stdlib, no pip install) and a Telegram bot
([@BotFather](https://t.me/BotFather)).

```bash
# 1. Configure secrets
cp monaco.env.example monaco.env
$EDITOR monaco.env   # fill in token + chat_id

# 2. Test locally (does NOT send to Telegram, prints to console)
DRY_RUN=1 python3 scripts/monaco_rocher.py
```

### Deploy to a VPS (systemd)

```bash
sudo mkdir -p /opt/monaco-rocher/{scripts,state}
sudo cp scripts/*.py /opt/monaco-rocher/scripts/
sudo cp monaco.env /opt/monaco-rocher/        # your real file, not the .example
sudo chmod 600 /opt/monaco-rocher/monaco.env

sudo cp deploy/*.service deploy/*.timer /etc/systemd/system/
sudo cp deploy/monaco-rocher.logrotate /etc/logrotate.d/monaco-rocher
sudo systemctl daemon-reload
sudo systemctl enable --now monaco-rocher.timer monaco-rocher-bot.service
```

Adjust the paths (`/opt/monaco-rocher`) and the `User=` in the unit files to match your setup.

### Logs

```bash
journalctl -fu monaco-rocher.service        # poller
journalctl -fu monaco-rocher-bot.service    # command listener
```

## License

MIT
