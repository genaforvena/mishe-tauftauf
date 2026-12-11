# Router traffic monitoring: approved proposal, no recorded install

Status: Rozalia approved router monitoring in her 2026-11-12 20:50Z answer. Her limit stands: no
change that could affect connectivity without her permission. A package install needs a dry run
that adds files and a service without changing network, firewall, dnsmasq or wireless config and
without upgrading an existing package; do not ask her about the permission again. No install is
recorded in the shipped repository, so this page does not claim the package is on the router.
Owner: the network mind. The Russian and English blocks below are the proposal text kept for the
record, not a pending request.

## Русский (для Розалии)

Сейчас окно сети читает роутер только на чтение: кто подключён к Wi‑Fi, сила сигнала, нагрузка,
счётчики ошибок на линии. Это не меняет ни одной настройки. Вопрос в том, стоит ли поставить
небольшую программу, которая будет считать трафик по устройствам (сколько каждое скачало и отдало
за день). Ответ «нет» тоже нормален: окно и так показывает многое.

**Что предлагается.** Одна из стандартных программ для учёта трафика: `nlbwmon` (учёт по клиентам)
или `vnstat` (учёт по интерфейсам). Обе известны, работают в фоне и пишут небольшой файл. Какую
именно — решим после проверки, что есть в репозитории пакетов для этой модели роутера (сейчас не
проверено).

**Что она добавит.** Суточный объём трафика по каждому устройству (только числа: байты, без того,
куда и что передавалось). Окно сможет сказать, например, «какое устройство тянет основной объём
ночью». Сейчас это не видно.

**Что она НЕ трогает.** Никаких изменений в настройках файрвола, DHCP (dnsmasq), сети (network) и
Wi‑Fi (wireless). Маршруты, VPN и Tailscale не меняются. Роутер не перезагружается.

**Место и память.** На роутере свободно около 117 МБ на /overlay и около 235 МБ оперативной памяти
(по данным последнего чтения). Пакет учёта обычно занимает единицы мегабайт и несколько мегабайт
памяти. Точные цифры будут проверены до установки, и если места меньше разумного порога, ставить
не будем.

**Как отключить и убрать одной командой.** (проверить на роутере перед установкой)
`/etc/init.d/nlbwmon stop && /etc/init.d/nlbwmon disable && opkg remove nlbwmon`
(для vnstat — аналогично, имя службы `vnstat`). Данные учёта лежат в своей папке; её тоже удаляется
той же командой, если Розалия попросит.

**Что это даст, чего нельзя увидеть только чтением.** Объём по устройствам за сутки, а не мгновенный
снимок. Сейчас окно показывает счётчики ошибок с момента загрузки роутера, но не скорость их роста.

## English (for the reviewer)

Today the window reads the router only: Wi‑Fi clients, signal, load, and WAN error counters. It
changes nothing. The question is whether to install a small accounting package that records traffic
per device per day.

- **Candidate:** `nlbwmon` (per-client accounting) or `vnstat` (per-interface). Package availability
  for this router model is not yet checked.
- **Adds:** daily byte totals per client, numbers only, no destinations or content.
- **Does not touch:** firewall, dnsmasq, network, wireless config; routing; VPN/sing-box; Tailscale;
  no reboot.
- **Resources (last read):** about 117 MB free on /overlay, about 235 MB RAM available. Both to be
  re-checked before install; a package larger than a set threshold is not installed.
- **Undo (to verify on the router before install):**
  `/etc/init.d/nlbwmon stop && /etc/init.d/nlbwmon disable && opkg remove nlbwmon`
  (vnstat: same pattern with its service name). Its data directory is removed with it on request.
- **Monitoring read-only cannot give:** per-device daily volume, and the trend of the WAN counters.

## Self-limit for full router reads

The network window's ROUTER LOAD line shows the 5-minute load average and free RAM from the last
router read, the busiest process that read saw with its CPU share (from the stored `router_top`
row, so a load rise is attributed to a process instead of a bare number), and whether that read
was over or within the self-limit (limit: load 1, free RAM 120 MB); when it is over, the line also
says for how long the breach has lasted and, under 30 minutes, when the alarm would fire. When the
newest row is a self-limit skip, the line keeps the last real load and names that read's process
with its age. The recorded full pass stays at one per 5 minutes
(duty `network-router`). While the last real read was over the self-limit, that producer skips
its ssh for 15 minutes and records a skipped row. The live WI-FI line then uses the last good
recorded client listing, labels it as held, and shows that reading's real age instead of running
another `iwinfo`/`assoclist` pass.

The hold is not a claim that every router-derived reading stops. The small ROUTER line still reads
uptime, load and WAN state once a minute; the sing-box stream collector reads logs with `nice` every
two minutes; the home internet probes run independently from this machine. Those existing checks
cover reachability during a full-read hold, so no second router polling duty is needed. The gate
reads the 5-minute average, not a single 1-minute burst.

The window's HOST GUARD line reads two plain stats: the older bare trip marker
(`/var/lib/mishe-containment/tripped`) and the newest `tripped-*.json` trip record beside it (the
current guard writes one per trip). A trip makes the router units skip, so the router readings go
STALE; the guard line names that cause. A trip record under 6 hours old is named as a trip, with its
age, but the latch itself is not read. When the router was read fresh (under 15 minutes old, from a successful run; a
failed run never counts) after that record, the line says the router units are running again and the record is history; otherwise
it may still say the guard holds the units when it does not. An older record reads clear with its
age. It is read-only; an unreadable marker or record shows UNKNOWN, never a clear.
