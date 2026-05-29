#!/usr/bin/env python3
"""
monaco-rocher LISTENER: proceso long-running (systemd Type=simple, Restart=always).

Escucha comandos del bot vía long-polling de getUpdates y responde:
  /check  -> consulta en vivo los 3 Rocher y devuelve la tabla + estado Cloudflare
  /start, /help -> ayuda

Solo responde en los chats permitidos (el grupo + el admin por DM).
stdlib-only. Lógica de fetch/format en rocher_lib.py.
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import rocher_lib as R

OFFSET_PATH = Path(__file__).resolve().parent.parent / "state" / "bot_offset.json"
TOKEN = R.TELEGRAM_BOT_TOKEN

# chats permitidos: grupo + admin (DM)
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
    # normalizar /cmd@botname -> /cmd
    cmd = text.split()[0].split("@")[0].lower()

    if ALLOWED and chat_id not in ALLOWED:
        print(f"  ignorado cmd {cmd} de chat no permitido {chat_id}", file=sys.stderr)
        return

    if cmd == "/check":
        R.send_telegram("🔎 Consultando la web oficial…", chat_id=chat_id)
        results = R.fetch_all()
        R.append_history(results, src="check")
        R.send_telegram(R.format_status(results), chat_id=chat_id)
        print(f"  /check respondido a {chat_id}")
    elif cmd == "/logs":
        parts = text.split()
        n = 10
        if len(parts) > 1 and parts[1].isdigit():
            n = max(1, min(int(parts[1]), 30))
        R.send_telegram(R.format_logs(n), chat_id=chat_id)
        print(f"  /logs respondido a {chat_id}")
    elif cmd in ("/start", "/help"):
        R.send_telegram(HELP, chat_id=chat_id)
        print(f"  {cmd} respondido a {chat_id}")


def main() -> int:
    if not TOKEN:
        print("ERROR: MONACO_TELEGRAM_BOT_TOKEN no seteado", file=sys.stderr)
        return 2
    print(f"[{R.now_utc()}] listener arrancado. chats permitidos: {ALLOWED or 'TODOS'}")
    offset = load_offset()
    while True:
        try:
            resp = api("getUpdates", {"offset": offset, "timeout": 30,
                                      "allowed_updates": ["message"]}, timeout=40)
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                save_offset(offset)
                msg = upd.get("message")
                if msg:
                    try:
                        handle(msg)
                    except Exception as e:
                        print(f"  error handle: {e}", file=sys.stderr)
        except Exception as e:
            print(f"  getUpdates error: {e}", file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
