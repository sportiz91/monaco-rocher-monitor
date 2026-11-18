#!/usr/bin/env python3
"""
monaco-rocher LISTENER: long-running process (systemd Type=simple, Restart=always).

Listens for bot commands via getUpdates long-polling and replies:
  /check       -> live-query the 3 Rocher packages, return the table + Cloudflare status
  /logs [N]    -> digest of the last N runs + 24h health summary
  /start, /help -> help

Only responds in allowed chats (the group + the admin via DM).
stdlib-only. Fetch/format logic lives in rocher_lib.py.
Telegram-facing strings are kept in Spanish (product UX language).
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import rocher_lib as R

# Optional Viagogo-monitor control: that monitor lives in research/ (gitignored) and shares
# this bot's token, so we handle its /vgg command + kill-switch buttons HERE (one getUpdates
# consumer per token — a second listener would 409). Imported DEFENSIVELY: if research/ isn't
# deployed, VGG_OK stays False and this listener behaves exactly as before.
VGG_OK = False
try:
    _VGG_DIR = Path(__file__).resolve().parent.parent / "research" / "viagogo-monitor"
    if _VGG_DIR.exists():
        sys.path.insert(0, str(_VGG_DIR))
        import config as _VC        # adds viagogo-api to sys.path (schema)
        import db as _vdb
        import flags as _vflags
        import poller as _vpoll
        VGG_OK = True
except Exception as _e:
    print(f"  viagogo control unavailable: {_e}", file=sys.stderr)

OFFSET_PATH = Path(__file__).resolve().parent.parent / "state" / "bot_offset.json"
TOKEN = R.TELEGRAM_BOT_TOKEN

# allowed chats: group + admin (DM)
ALLOWED = set()
if R.TELEGRAM_CHAT_ID:
    ALLOWED.add(str(R.TELEGRAM_CHAT_ID))
_admin = os.environ.get("MONACO_ADMIN_ID", "")
if _admin:
    ALLOWED.add(str(_admin))

HELP = (
    "🏁 <b>vamos-a-hacer-plata</b> — monitor Rocher Mónaco GP 2026\n\n"
    "Te aviso automáticamente acá apenas se libere una entrada de Rocher.\n\n"
    "Comandos:\n"
    "• /check — consulto la web ahora y te tiro la tabla (sirve para ver si Cloudflare no nos bloqueó)\n"
    "• /logs — últimas corridas + resumen de salud 24h (/logs 20 para ver más)\n"
    "• /vgg — estado del monitor de reventa en Viagogo (precios Rocher + salud AWS WAF)\n"
    "• /vgg_pausar · /vgg_reanudar — kill-switch del poller de Viagogo\n"
    "• /help — esta ayuda"
)


def api(method: str, params: dict, timeout=35):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def load_offset() -> int:
    if OFFSET_PATH.exists():
        try:
            return int(json.loads(OFFSET_PATH.read_text()).get("offset", 0))
        except Exception:
            pass
    return 0


def save_offset(off: int) -> None:
    OFFSET_PATH.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_PATH.write_text(json.dumps({"offset": off}))


def handle(msg: dict):
    chat = msg.get("chat", {})
    chat_id = str(chat.get("id", ""))
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return
    # normalize /cmd@botname -> /cmd
    cmd = text.split()[0].split("@")[0].lower()

    if ALLOWED and chat_id not in ALLOWED:
        print(f"  ignored cmd {cmd} from disallowed chat {chat_id}", file=sys.stderr)
        return

    if cmd == "/check":
        R.send_telegram("🔎 Consultando la web oficial…", chat_id=chat_id)
        results = R.fetch_all()
        R.append_history(results, src="check")
        R.send_telegram(R.format_status(results), chat_id=chat_id)
        print(f"  /check answered to {chat_id}")
    elif cmd == "/logs":
        parts = text.split()
        n = 10
        if len(parts) > 1 and parts[1].isdigit():
            n = max(1, min(int(parts[1]), 30))
        R.send_telegram(R.format_logs(n), chat_id=chat_id)
        print(f"  /logs answered to {chat_id}")
    elif cmd == "/vgg" and VGG_OK:
        try:
            with _vdb.connect(_VC.DB_PATH) as conn:
                body = _vpoll.format_heartbeat(conn)
        except Exception as e:
            body = f"⚠️ no pude leer la DB de Viagogo: {e}"
        p = _vflags.read_pause()
        head = "⏸ <b>PAUSADO</b>" if p else "🟢 <b>Activo</b>"
        R.send_telegram(f"{head}\n\n{body}", chat_id=chat_id)
        print(f"  /vgg answered to {chat_id}")
    elif cmd == "/vgg_pausar" and VGG_OK:
        _vflags.set_pause("user")
        R.send_telegram("⏸ Poller de Viagogo <b>pausado</b>. /vgg_reanudar para volver.", chat_id=chat_id)
    elif cmd == "/vgg_reanudar" and VGG_OK:
        _vflags.clear_pause()
        R.send_telegram("▶️ Poller de Viagogo <b>reanudado</b>.", chat_id=chat_id)
    elif cmd in ("/start", "/help"):
        R.send_telegram(HELP, chat_id=chat_id)
        print(f"  {cmd} answered to {chat_id}")


def handle_callback(cb: dict):
    """Inline-button presses from the Viagogo kill-switch alerts (callback_data vgg_*)."""
    data = cb.get("data", "")
    chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
    if ALLOWED and chat_id and chat_id not in ALLOWED:
        return
    msg = None
    if VGG_OK and data in ("vgg_pause", "vgg_keep"):
        _vflags.set_pause("user")
        msg = "⏸ Viagogo pausado (no reanudo solo). /vgg_reanudar cuando quieras."
    elif VGG_OK and data == "vgg_resume":
        _vflags.clear_pause()
        msg = "▶️ Viagogo reanudado."
    elif data == "vgg_ignore":
        msg = "👍 Sigo igual (con backoff)."
    try:
        api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": msg or "ok"})
    except Exception as e:
        print(f"  answerCallbackQuery failed: {e}", file=sys.stderr)
    if msg and chat_id:
        R.send_telegram(msg, chat_id=chat_id)


def main() -> int:
    if not TOKEN:
        print("ERROR: MONACO_TELEGRAM_BOT_TOKEN not set", file=sys.stderr)
        return 2
    print(f"[{R.now_utc()}] listener started. allowed chats: {ALLOWED or 'ALL'}")
    offset = load_offset()
    while True:
        try:
            resp = api("getUpdates", {"offset": offset, "timeout": 30,
                                      "allowed_updates": ["message", "callback_query"]}, timeout=40)
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                save_offset(offset)
                try:
                    if upd.get("message"):
                        handle(upd["message"])
                    elif upd.get("callback_query"):
                        handle_callback(upd["callback_query"])
                except Exception as e:
                    print(f"  handle error: {e}", file=sys.stderr)
        except Exception as e:
            print(f"  getUpdates error: {e}", file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
