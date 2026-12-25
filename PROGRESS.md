# PROGRESS.md

## Итерация 0 — спецификация ✅ (2026-12-25)
- Изучены источники на сервере `llm` (192.168.0.231): GPU AMD Ellesmere 8 GiB (`/sys/class/drm/card1`, не card0!), hwmon amdgpu/coretemp/nvme, /proc, Strata `/api/monitor` (порт 8791), конфиги native-instances, LACT 0.10.2 (не подключён — дублирует sysfs, сокет root:sudo).
- Создан `SPEC.md` (11 разделов, итерации 0–6, критерии готовности, ограничения).

## Итерация 1 — минимальный прототип ✅ (2026-12-25)
**Реализовано:**
- Независимое приложение на Python 3.12 stdlib (без внешних зависимостей): `app.py` (HTTP :8792 + цикл сбора 1 Гц), `collectors.py` (sysfs/proc/Strata), `db.py` (SQLite WAL, пакетная запись раз в 10 с).
- Автообнаружение GPU через `/sys/class/drm/card*` + `DRIVER=amdgpu` (учтён `device/uevent`), имя через lspci, кэш списка.
- Метрики: VRAM driver (used/total/free), gpu_busy_percent, temp, power+limit, fan RPM+target, clock, voltage, DPM; CPU load/freq/temp, RAM/SWAP, disk I/O, net, uptime; Strata: phase, tps, engine, VRAM Strata.
- SQLite `data/monitor.db`: telemetry (26 колонок), sessions, configs, events, meta.
- UI: Overview — 6 карточек (GPU Load, VRAM, Temp, Power, CPU, RAM), график VRAM (driver+Strata) и GPU load, автообновление 1 Гц, тёмная «лабораторная» стилистика.
- API: `/api/current`, `/api/history?range=`, `/api/health`.

**Файлы:** `app.py`, `collectors.py`, `db.py`, `static/index.html`, `static/style.css`, `static/app.js`, `SPEC.md`, `PROGRESS.md` в `/home/co6op13/ai/strata-monitor/`.

**Проверено (фактически):**
- Процесс работает под `co6op13` на сервере, порт 8792; `/`, статика, API — все 200.
- Данные реальные: VRAM driver 7.85 GiB, Strata 7.85 GB (расхождение источников видно), GPU temp 42–57°C, power ~49–175 W, fan 1168–2158 RPM, CPU 12 потоков load/freq 1367 MHz, RAM 20.6/31 GiB.
- БД растёт ~1 строка/с (1900+ строк за час), history отдаётся.
- Strata (8791) не затронута, отвечает 200. Нагрузка монитора: 0.4% CPU, 27 MB RSS.

**Исправленные ошибки:** DRIVER в `device/uevent` (не в `card*/uevent`) — GPU не определялся; имя GPU через lspci; частота CPU через `/proc/cpuinfo` (нет cpuinfo_cur_freq).

**Hotfix (после жалобы пользователя на «ломаный» график):**
- Корень: `drawChart` читал `cv.height` обратно после умножения на dpr → backing-store рос экспоненциально каждый кадр (белый экран); накопительный `ctx.scale` дублировал/искажал линии.
- Фикс: фиксированная CSS-высота `#chart{height:260px}`, backing store задаётся явно (`cv.width/clientWidth*dpr`), `ctx.setTransform(dpr,...)` вместо накопительного scale, легенда вынесена из области графика, добавлены временные метки оси X. `node --check` пройден, файлы развёрнуты (app.js 5479B, содержит setTransform).
- Требует жёсткой перезагрузки страницы (Ctrl+F5) у пользователя.

**Не работает/ограничения:** gpu_busy_percent драйвера иногда 0 при активной генерации (показываем оба источника); частота VRAM и резерв — N/A (драйвер не отдаёт); PCIe — только из Strata.

**Далее — итерация 2:** CPU по ядрам, полная панель источников, диск/сеть в UI, GPU-страница.