#!/usr/bin/env python3
"""Shared logic for the Rocher monitor (fetch / parse / telegram / format / history).

Imported by monaco_rocher.py (poller, every 60s) and monaco_bot.py (command listener).
stdlib-only.

Note: user-facing strings sent to Telegram are intentionally kept in Spanish,
since that is the product's UX language. Code, comments and dev logs are English.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

AJAX_URL = (
    "https://monaco-grandprix.com/wp-content/themes/monaco-grandprix/"
    "part/part-billets/ajax-v5/load_table_infos.php"
)
BUY_URL = (
    "https://monaco-grandprix.com/edition/"
    "formula-1-grand-prix-de-monaco-2026/billets/acheter-des-billets/"
)
ROCHER_EVENTS = {
    "4": "Rocher (pack 75€)",
    "5": "Rocher (pack 130€)",
    "7": "Rocher (pack 45€)",
}
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

TELEGRAM_BOT_TOKEN = os.environ.get("MONACO_TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("MONACO_TELEGRAM_CHAT_ID", "")
DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

HISTORY_PATH = Path(__file__).resolve().parent.parent / "state" / "history.jsonl"


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def parse_ts(s: str):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Fetch + parse
# --------------------------------------------------------------------------- #
def fetch_table(event_id: str) -> str:
    """Simple text fetch. For direct use / tests."""
    data = f"event_id={event_id}&lang=fr".encode()
    req = urllib.request.Request(
        AJAX_URL, data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest", "User-Agent": UA, "Accept": "*/*",
        }, method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_rocher(html: str):
    """Return {'price','occupancy','color'} for the Rocher row, or None if it can't parse."""
    for chunk in html.split("<tr>"):
        if not re.search(r'class="tribune">\s*Rocher\s*<', chunk):
            continue
        price = re.search(r'class="prices">.*?<p>\s*([^<]*?)\s*</p>', chunk, re.S)
        pct = re.search(r'percent-text">\s*(\d+)\s*%', chunk)
        color = re.search(r"progress-bar\s+(\w+)", chunk)
        if pct is None:
            return None
        return {
            "price": price.group(1).strip() if price else "?",
            "occupancy": int(pct.group(1)),
            "color": color.group(1) if color else "?",
        }
    return None


def fetch_one(event_id: str, label: str) -> dict:
    """Fetch with telemetry: HTTP status, latency (ms), bytes, info|error."""
    rec = {"event_id": event_id, "label": label, "status": None,
           "ms": None, "bytes": None, "info": None, "error": None}
    data = f"event_id={event_id}&lang=fr".encode()
    req = urllib.request.Request(
        AJAX_URL, data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest", "User-Agent": UA, "Accept": "*/*",
        }, method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            rec["status"] = getattr(resp, "status", None) or resp.getcode()
            rec["bytes"] = len(body)
            rec["ms"] = round((time.perf_counter() - t0) * 1000)
            info = parse_rocher(body)
            # error strings stay in Spanish: they surface to the user via format_status
            if info is None:
                rec["error"] = "sin fila Rocher (¿HTML cambió / challenge Cloudflare?)"
            else:
                rec["info"] = info
    except urllib.error.HTTPError as e:
        rec["status"] = e.code
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
        # distinguir error de servidor (5xx, casi siempre transitorio) de bloqueo/rate-limit
        if e.code >= 500:
            rec["error"] = f"HTTP {e.code} (error del servidor, normalmente transitorio)"
        elif e.code in (403, 429, 503):
            rec["error"] = f"HTTP {e.code} (posible bloqueo / rate-limit de Cloudflare)"
        else:
            rec["error"] = f"HTTP {e.code}"
    except Exception as e:
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
        rec["error"] = f"fetch falló: {e}"
    return rec


def fetch_all():
    """Return [rec, rec, rec] (one per Rocher event) with telemetry. See fetch_one."""
    return [fetch_one(eid, lbl) for eid, lbl in ROCHER_EVENTS.items()]


# --------------------------------------------------------------------------- #
# History (append-only JSONL) — Cloudflare / fetch observability
# --------------------------------------------------------------------------- #
def append_history(results, src: str = "poll") -> None:
    ev, errs, ok = {}, [], True
    for r in results:
        ev[r["event_id"]] = {
            "occ": r["info"]["occupancy"] if r["info"] else None,
            "status": r["status"], "ms": r["ms"], "bytes": r["bytes"],
        }
        if r["info"] is None:
            ok = False
            errs.append(f"{r['event_id']}:{r['error']}")
    line = {"ts": now_utc(), "src": src, "ok": ok,
            "cf": "ok" if ok else "suspect", "events": ev, "errors": errs}
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(HISTORY_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"  history append failed: {e}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Format (Telegram-facing text — Spanish on purpose)
# --------------------------------------------------------------------------- #
def format_status(results, header="📊 <b>Estado Rocher — Mónaco GP 2026</b>") -> str:
    lines, any_err = [header, ""], False
    for r in results:
        if r["info"] is None:
            any_err = True
            lines.append(f"⚠️ {r['label']}: <i>{r['error']}</i>")
        else:
            emoji = "🟢" if r["info"]["occupancy"] < 100 else "🔴"
            lines.append(f"{emoji} {r['label']}: {r['info']['price']} · {r['info']['occupancy']}% ocupado")
    lines.append("")
    if any_err:
        lines.append("❌ <b>Hubo errores leyendo la web</b> — posible bloqueo de Cloudflare o cambio de endpoint.")
    else:
        # max latency as a quick health signal
        max_ms = max((r["ms"] or 0) for r in results) if results else 0
        lines.append(f"✅ Cloudflare OK · web respondiendo normal ({max_ms}ms).")
    lines.append(f"⏱ {now_utc()}")
    return "\n".join(lines)


def format_logs(n: int = 10) -> str:
    """Readable digest of the last n JSONL runs + a 24h health summary."""
    if not HISTORY_PATH.exists():
        return "📄 Todavía no hay logs (el archivo aún no se creó)."
    recs = []
    for l in HISTORY_PATH.read_text(encoding="utf-8").splitlines():
        try:
            recs.append(json.loads(l))
        except Exception:
            pass
    if not recs:
        return "📄 No hay corridas registradas todavía."

    show = recs[-n:]
    out = [f"📄 <b>/logs — últimas {len(show)} corridas</b>", ""]
    for r in show:
        t = r["ts"][11:16]  # HH:MM
        emoji = "✅" if r.get("ok") else "⚠️"
        occ = "/".join(str(r.get("events", {}).get(k, {}).get("occ", "?")) for k in ("4", "5", "7"))
        ms = max((v.get("ms") or 0 for v in r.get("events", {}).values()), default=0)
        src = "" if r.get("src") == "poll" else f" ({r.get('src')})"
        out.append(f"{emoji} {t}  {occ}  {ms}ms{src}")

    # 24h summary window
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    win = [r for r in recs if (parse_ts(r.get("ts", "")) or cutoff) >= cutoff]
    tot = len(win)
    ok = sum(1 for r in win if r.get("ok"))
    lat = [v["ms"] for r in win for v in r.get("events", {}).values() if v.get("ms")]
    cf = "siempre OK" if ok == tot else f"{tot - ok} con problemas ⚠️"
    out.append("")
    out.append("<i>occ = 75€ / 130€ / 45€</i>")
    base = f"📊 24h: {tot} corridas · {100 * ok // max(tot, 1)}% ok · Cloudflare {cf}"
    if lat:
        base += f" · lat avg {sum(lat) // len(lat)}/max {max(lat)} ms"
    out.append(base)
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Telegram send
# --------------------------------------------------------------------------- #
def send_telegram(text: str, chat_id: str = None) -> bool:
    chat = chat_id or TELEGRAM_CHAT_ID
    if DRY_RUN or not TELEGRAM_BOT_TOKEN or not chat:
        print("--- TELEGRAM (dry) ---")
        print(text)
        return True
    endpoint = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": chat, "text": text,
               "parse_mode": "HTML", "disable_web_page_preview": True}
    req = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read()).get("ok", False)
    except Exception as e:
        print(f"  Telegram send failed: {e}", file=sys.stderr)
        return False
