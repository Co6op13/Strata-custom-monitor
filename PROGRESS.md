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

**Итерация 1.5 — исправления и редизайн (локально, НЕ развёрнуто на сервер):**
- Единицы: подтверждено по исходникам Strata (`device-probes.mjs`: `memoryUsedGb = MiB/1024`) — поле фактически **GiB**. Фронтенд: убран неверный множитель `7.45058` (из-за него линия Strata улетала за шкалу — «прямая линия» у пользователя); `app.py` хранит байты корректно; история пересчитывается /2^30.
- Графики разделены: GPU VRAM (driver+Strata, шкала GiB), GPU Load (фикс 0–100%), System Memory (RAM used/total, GiB, не смешивается с VRAM). Начальная история из `/api/history?range=3600`, защита от наложения запросов (`busy`), авто-шкала с минимальным размахом (постоянная линия не липнет к краю), пропуски разрывают линию, `setTransform` сохранён.
- LLM Performance: крупные Prefill/Output tok/s из Strata (не вычисляются), N/A при отсутствии/недоступности, индикация stale; движок/фаза/очередь/контекст компактом.
- Надёжность: Strata-опрос в отдельном потоке (тайм-аут 3 с не блокирует системный цикл); ошибки источников изолированы `_safe`; события Strata только на переходах ok↔fail и смены engine-статуса; `history` с LIMIT в SQL; ошибка COMMIT не теряет буфер; `cpuinfo_cur_freq` kHz→MHz (/1000); статика работает на Windows (normpath backslash).
- Редизайн Overview по скиллу frontend-design: токены палитры/типографики зафиксированы, секции GPU / LLM / Charts / System, выразительный элемент — пара TPS-статов; CSS Grid/Flex, адаптив до узкого экрана.
- Проверено: `py_compile` OK, `node --check` OK; локальный прогон + headless Edge: широкий 1366 (скриншот), узкий breakpoint (скриншот, sw==cw — переполнения нет), графики с засеянной тестовой БД (автшкала/линии/пропуски). Данные Strata сверены с live API сервера (7.85 GiB vs driver 7.847 GiB).
- Не развёрнуто на сервер (запрещено без разрешения); commit/push не делал.

**Далее:** итерация 2 (полная телеметрия в UI, ядра CPU), после разрешения — развёртывание на сервер.