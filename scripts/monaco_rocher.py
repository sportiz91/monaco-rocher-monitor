#!/usr/bin/env python3
"""
monaco-rocher POLLER: runs every 60s (systemd timer).

- Watches the 3 Rocher packages of the Monaco GP 2026.
- Alerts the group when occupancy drops below 100% (or drops further -> more freed).
- Heartbeat every 6h confirming we're alive and Cloudflare didn't block us.
- If parsing fails, it reports it (throttled 1/h) so it never dies silently.

stdlib-only. Shared logic in rocher_lib.py.
Telegram-facing strings are kept in Spanish (product UX language).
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
    R.append_history(results, src="poll")  # append-only JSONL: Cloudflare/fetch health

    new_events, alerts, fetch_errors = {}, [], []
    for r in results:
        ev_id, label, info, err, st = r["event_id"], r["label"], r["info"], r["error"], r["state"]
        if st == "fetch_error":
            # real problem: web didn't answer / table didn't render. Worth alerting on.
            fetch_errors.append(f"{label}: {err}")
            new_events[ev_id] = prev.get(ev_id, {})
            continue
        if st == "closed":
            # web is fine, Rocher just isn't on sale that day yet -> normal, stay silent.
            new_events[ev_id] = prev.get(ev_id, {})
            continue
        # st == "open": Rocher row present
        occ = info["occupancy"]
        last_occ = prev.get(ev_id, {}).get("occupancy")
        new_events[ev_id] = {**info, "checked": R.now_utc()}
        if not bootstrap and occ < 100 and (last_occ is None or occ < last_occ):
            alerts.append((label, info, last_occ))

    state["events"] = new_events
    state["last_run"] = R.now_utc()

    # --- bootstrap: initial summary + seed heartbeat ---
    if bootstrap:
        R.send_telegram(R.format_status(results, header="🏁 <b>Monitor Rocher activo</b> — te aviso apenas se libere una entrada."))
        state["last_heartbeat"] = R.now_utc()

    # --- release alerts ---
    for label, info, last_occ in alerts:
        prev_txt = f" (antes {last_occ}%)" if last_occ is not None else ""
        R.send_telegram(
            f"🚨 <b>¡SE LIBERÓ ROCHER!</b>\n\n"
            f"<b>{label}</b>\n💶 Precio: {info['price']}\n"
            f"📊 Ocupación: {info['occupancy']}%{prev_txt}\n\n"
            f'👉 <a href="{R.BUY_URL}">Comprar ahora</a>\n⏱ {R.now_utc()}'
        )

    # --- heartbeat every 6h ---
    if not bootstrap:
        last_hb = R.parse_ts(state.get("last_heartbeat", ""))
        due = last_hb is None or (datetime.now(timezone.utc) - last_hb).total_seconds() >= HEARTBEAT_SECONDS
        if due:
            R.send_telegram(R.format_status(results, header="💓 <b>Heartbeat</b> — monitor Rocher sigue vivo"))
            state["last_heartbeat"] = R.now_utc()

    # --- web fetch errors: only alert if they persist >=2 consecutive runs ---
    # Only real fetch errors count here (HTTP 4xx/5xx, timeout, table didn't render).
    # A "closed" day (Rocher not on sale yet) is NOT an error and never triggers this —
    # that was the false-alarm bug: most days legitimately have no Rocher row.
    # A single transient blip self-heals next minute and stays silent — still recorded
    # in history.jsonl (visible via /logs). Alerting on every blip trains us to ignore it.
    streak = (state.get("error_streak", 0) + 1) if fetch_errors else 0
    state["error_streak"] = streak
    if fetch_errors and not bootstrap and streak >= 2:
        last_err = R.parse_ts(state.get("last_error_sent", ""))
        if last_err is None or (datetime.now(timezone.utc) - last_err).total_seconds() > 3600:
            R.send_telegram(f"⚠️ <b>Monitor Rocher</b>: la web viene fallando hace {streak} corridas seguidas\n" + "\n".join(fetch_errors))
            state["last_error_sent"] = R.now_utc()

    save_state(state)
    summary = " | ".join(f"{eid}={new_events.get(eid,{}).get('occupancy','?')}%" for eid in R.ROCHER_EVENTS)
    print(f"[{R.now_utc()}] {summary} | alerts={len(alerts)} fetch_errors={len(fetch_errors)} bootstrap={bootstrap}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
