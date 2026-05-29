#!/usr/bin/env python3
"""
monaco-rocher POLLER: corre cada 60s (systemd timer).

- Vigila los 3 niveles de Rocher del GP de Mónaco 2026.
- Alerta al grupo cuando la ocupación baja de 100% (o baja más → más liberadas).
- Heartbeat cada 6h confirmando que seguimos vivos y Cloudflare no nos bloqueó.
- Si el parseo falla, avisa (throttle 1/h) para no morir en silencio.

stdlib-only. Lógica compartida en rocher_lib.py.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import rocher_lib as R

STATE_PATH = Path(__file__).resolve().parent.parent / "state" / "last.json"
HEARTBEAT_SECONDS = 6 * 3600


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def main() -> int:
    state = load_state()
    bootstrap = "events" not in state
    prev = state.get("events", {})
    results = R.fetch_all()
    R.append_history(results, src="poll")  # JSONL append-only: salud Cloudflare/fetch

    new_events, alerts, parse_errors = {}, [], []
    for r in results:
        ev_id, label, info, err = r["event_id"], r["label"], r["info"], r["error"]
        if info is None:
            parse_errors.append(f"{label}: {err}")
            new_events[ev_id] = prev.get(ev_id, {})
            continue
        occ = info["occupancy"]
        last_occ = prev.get(ev_id, {}).get("occupancy")
        new_events[ev_id] = {**info, "checked": R.now_utc()}
        if not bootstrap and occ < 100 and (last_occ is None or occ < last_occ):
            alerts.append((label, info, last_occ))

    state["events"] = new_events
    state["last_run"] = R.now_utc()

    # --- bootstrap: resumen inicial + set heartbeat ---
    if bootstrap:
        R.send_telegram(R.format_status(results, header="🏁 <b>Monitor Rocher activo</b> — te aviso apenas se libere una entrada."))
        state["last_heartbeat"] = R.now_utc()

    # --- alertas de liberación ---
    for label, info, last_occ in alerts:
        prev_txt = f" (antes {last_occ}%)" if last_occ is not None else ""
        R.send_telegram(
            f"🚨 <b>¡SE LIBERÓ ROCHER!</b>\n\n"
            f"<b>{label}</b>\n💶 Precio: {info['price']}\n"
            f"📊 Ocupación: {info['occupancy']}%{prev_txt}\n\n"
            f'👉 <a href="{R.BUY_URL}">Comprar ahora</a>\n⏱ {R.now_utc()}'
        )

    # --- heartbeat cada 6h ---
    if not bootstrap:
        last_hb = R.parse_ts(state.get("last_heartbeat", ""))
        due = last_hb is None or (datetime.now(timezone.utc) - last_hb).total_seconds() >= HEARTBEAT_SECONDS
        if due:
            R.send_telegram(R.format_status(results, header="💓 <b>Heartbeat</b> — monitor Rocher sigue vivo"))
            state["last_heartbeat"] = R.now_utc()

    # --- errores de parseo (throttle 1/h) ---
    if parse_errors and not bootstrap:
        last_err = R.parse_ts(state.get("last_error_sent", ""))
        if last_err is None or (datetime.now(timezone.utc) - last_err).total_seconds() > 3600:
            R.send_telegram("⚠️ <b>Monitor Rocher</b>: problema leyendo la web (posible Cloudflare)\n" + "\n".join(parse_errors))
            state["last_error_sent"] = R.now_utc()

    save_state(state)
    summary = " | ".join(f"{eid}={new_events.get(eid,{}).get('occupancy','?')}%" for eid in R.ROCHER_EVENTS)
    print(f"[{R.now_utc()}] {summary} | alerts={len(alerts)} errors={len(parse_errors)} bootstrap={bootstrap}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
