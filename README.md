# monaco-rocher-monitor

Monitor de disponibilidad de entradas para el **Gran Premio de Mónaco de F1 2026**
(sector *Rocher*) que avisa por Telegram en cuanto se libera una entrada.

La web oficial muestra el sector como agotado (100% ocupado), pero se liberan
plazas cuando un comprador no puede asistir y suelta su lugar. Este bot vigila
esa disponibilidad cada 60 segundos y alerta al instante.

> Proyecto personal. Python **stdlib-only** (cero dependencias), corre 24/7 en un
> VPS con systemd.

---

## Cómo funciona

La parte interesante fue el reconocimiento. El front de la web es muy dinámico
(JavaScript renderiza la tabla de tribunas), por eso herramientas de
"page-watching" como distill.io no la agarran bien. Pero detrás hay un endpoint
AJAX crudo que devuelve todo:

```
POST /wp-content/themes/monaco-grandprix/part/part-billets/ajax-v5/load_table_infos.php
Content-Type: application/x-www-form-urlencoded
X-Requested-With: XMLHttpRequest

event_id=5&lang=fr
```

Devuelve una tabla HTML con el **% de ocupación** (`Taux d'occupation`) de cada
tribuna. **No requiere browser, ni cookies, ni autenticación**, y Cloudflare deja
pasar el POST. El sector Rocher aparece en tres `event_id` (paquetes de días) a
distinto precio. El monitor parsea la fila Rocher y alerta cuando la ocupación
baja de 100% (o baja todavía más → se liberaron más).

## Arquitectura

```
VPS (systemd)
│
├── monaco-rocher.timer ──► monaco-rocher.service   (oneshot, cada 60s)
│      • consulta los 3 event_id de Rocher
│      • alerta a Telegram si se libera una entrada
│      • heartbeat cada 6h ("sigo vivo")
│      • escribe state/history.jsonl (telemetría)
│
└── monaco-rocher-bot.service   (long-running, Restart=always)
       • escucha comandos vía getUpdates long-polling
       • /check, /logs, /help
```

Las dos unidades comparten la lógica en [`scripts/rocher_lib.py`](scripts/rocher_lib.py)
(fetch con telemetría, parseo, formato, envío a Telegram, log JSONL).

**Por qué dos servicios:** el poller es un *oneshot* a prueba de balas (corre,
mira, muere — si crashea, el próximo tick arranca limpio). Pero un *oneshot* no
puede escuchar comandos. El `/check` necesita un proceso vivo haciendo
long-polling, así que vive en un servicio aparte con `Restart=always`. Si el
listener se cae, **las alertas críticas siguen saliendo igual**.

## Comandos de Telegram

| Comando | Qué hace |
|---|---|
| `/check` | Consulta la web ahora y devuelve la tabla de los 3 Rocher + estado de Cloudflare |
| `/logs [N]` | Digest de las últimas N corridas (default 10) + resumen de salud de 24h |
| `/help` | Ayuda |

Los comandos solo responden en los chats permitidos (el grupo configurado y, opcionalmente, el admin por privado).

## Observabilidad

Cada corrida agrega una línea a `state/history.jsonl` con telemetría completa:

```json
{"ts":"2026-05-29 09:30:48Z","src":"poll","ok":true,"cf":"ok",
 "events":{"5":{"occ":100,"status":200,"ms":4081,"bytes":14075}, ...},"errors":[]}
```

`status` (HTTP), `ms` (latencia) y `bytes` permiten detectar si Cloudflare empieza
a bloquear o a tirar challenges (403/503, latencia que se dispara, o respuestas
chicas que no son la tabla). Se rota con `logrotate` (ver `deploy/`).

## Setup

Requisitos: Python 3.8+ (stdlib, sin pip install) y un bot de Telegram
([@BotFather](https://t.me/BotFather)).

```bash
# 1. Configurar secretos
cp monaco.env.example monaco.env
$EDITOR monaco.env   # completar token + chat_id

# 2. Probar local (no envía a Telegram, imprime en consola)
DRY_RUN=1 python3 scripts/monaco_rocher.py
```

### Deploy en un VPS (systemd)

```bash
sudo mkdir -p /opt/monaco-rocher/{scripts,state}
sudo cp scripts/*.py /opt/monaco-rocher/scripts/
sudo cp monaco.env /opt/monaco-rocher/        # tu archivo real, no el .example
sudo chmod 600 /opt/monaco-rocher/monaco.env

sudo cp deploy/*.service deploy/*.timer /etc/systemd/system/
sudo cp deploy/monaco-rocher.logrotate /etc/logrotate.d/monaco-rocher
sudo systemctl daemon-reload
sudo systemctl enable --now monaco-rocher.timer monaco-rocher-bot.service
```

Ajustá los paths (`/opt/monaco-rocher`) y el `User=` en los unit files según tu setup.

### Logs

```bash
journalctl -fu monaco-rocher.service        # poller
journalctl -fu monaco-rocher-bot.service    # listener de comandos
```

## Licencia

MIT
