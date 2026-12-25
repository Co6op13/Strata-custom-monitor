# SPEC.md — strata-monitor: GPU & LLM Monitor

Версия: 1.0 (итерация 0). Дата: 2026-12-25.
Статус: утверждена, реализация начинается с итерации 1.

## 1. Назначение

Независимый веб-монитор оборудования и локальных LLM на сервере `llm` (192.168.0.231, Ubuntu 24.04).
Не заменяет и не модифицирует Strata (порт 8791). Порт приложения: **8792**.
Цели: достоверная телеметрия GPU/системы в реальном времени, история в SQLite, учёт сессий локальных моделей и их конфигураций, сравнение запусков, подробные графики, видимость расхождений между источниками (драйвер vs Strata).

## 2. Окружение (проверено на сервере)

- GPU: 1× AMD Ellesmere (RX 570/580-класс), 8 GiB VRAM, PCI 03:00.0 → `/sys/class/drm/card1` (карта не `card0`! Обнаружение через `/sys/class/drm/card*` + `uevent`, фильтрация по `DRIVER=amdgpu`).
- CPU: Intel Xeon E5-2620 v3, 12 потоков; RAM 31 GiB; диски `/` (sda) и `/mnt/nvme` (nvme0n1); сеть `enp6s0`.
- Strata v0.2.37-gfx803, служба `strata.service` (User=co6op13), порт 8791; движок: llama-класс `strata` backend=hip, порт 18500 (127.0.0.1, требует API key — **не используем**, ключ не извлекаем).
- LACT 0.10.2 (`lactd.service`); сокет `/var/run/lactd.sock` root:sudo — qwena в группе sudo, доступ есть; но все нужные метрики уже есть в sysfs, LACT как источник не подключаем (см. §11).
- Python 3.12.3 (stdlib: sqlite3, http.server — внешних зависимостей нет; venv не нужен).
- qwena: passwordless sudo. Приложение будет работать под `co6op13` (как strata), права на чтение конфигов Strata получаются легально через запуск от co6op13. Root для приложения не требуется — **все метрики читаются безroot**.

## 3. Источники данных (все проверены фактически)

| Источник | Что даёт | Частота | Способ |
|---|---|---|---|
| `/sys/class/drm/card*/device/mem_info_vram_used`, `mem_info_vram_total`, `mem_info_gtt_used` | VRAM driver: used/total/free, GTT | 1 Hz | чтение файлов |
| `/sys/class/drm/card*/device/gpu_busy_percent` | Загрузка GPU по драйверу | 1 Hz | чтение |
| `hwmon` amdgpu (`hwmon2`): `temp1_input`, `power1_input`, `power1_cap`, `fan1_input` (RPM), `fan1_target`, `freq1_input`, `in0_input` (mV) | Температура, мощность, лимит, RPM вентилятора, частота ядра, напряжение | 1 Hz | чтение |
| `hwmon` coretemp / nvme | Температура CPU / SSD | 1 Hz | чтение |
| `/proc/stat`, `/proc/cpuinfo`, `cpufreq/cpuinfo_*_freq` | CPU load (дельта), частоты | 1 Hz | чтение |
| `/proc/meminfo`, `/proc/swaps` | RAM/SWAP | 1 Hz | чтение |
| `/proc/diskstats`, `df` | Диск I/O (дельта), свободное место | 1 Hz / 60 s | чтение |
| `/proc/net/dev` | Сеть (дельта) | 1 Hz | чтение |
| `/proc/uptime` | Uptime | 1 Hz | чтение |
| `http://127.0.0.1:8791/api/monitor` (Strata) | phase, outputTps/promptTps, queue, context, engine.status, **Strata VRAM (memoryUsedGb)**, Strata GPU-датчики, история requests (tps, promptTps, tokens, durationMs), totals | 2 s | HTTP GET |
| `/home/co6op13/.strata/data/native-instances/*.json` | Фактические аргументы запуска моделей (args, kv, max-context, spec, mtp, backend, port) | при обнаружении изменений (mtime, 30 s) | чтение (от co6op13) |

Не используемые источники: llama-server API на 18500 (требует ключ), LACT-сокет (дублирует sysfs), rocm-smi (не установлен).

## 4. Перечень параметров

GPU (на каждый найденный amdgpu-устройство): name, vram_total (физ.), vram_used_driver, vram_free_driver, vram_used_strata, vram_free_strata, vram_delta (разница источников), gpu_busy_driver (%), gpu_load_strata (%), clock_core, clock_mem (нет → N/A; `mem_info` clock не отдаёт), temp, power_w, power_limit_w, power_pct, fan_rpm, fan_target_rpm, voltage_mV, pcie gen/width (из Strata-датчиков, source=Strata), driver state (pp_dpm_sclk current level).

Система: cpu_load_total, cpu_load_per_core, cpu_freq, cpu_temp, ram_used/free/total, swap_used/total, disk io read/write MB/s, disk free, net rx/tx MB/s, uptime.

LLM: model, backend, engine state (running/stopped), context used/max, output_tps, prompt_tps, queue, requests (id, tokensIn, tokensOut, durationMs, tps, promptTps, state, time).

Каждый показатель отдаёт `source` (driver / strata / proc / sysfs). Недоступное → `null` → в UI `N/A`.

## 5. Структура БД (SQLite, WAL): `data/monitor.db`

```sql
telemetry(ts INTEGER, gpu_load_driver REAL, gpu_load_strata REAL,
  vram_used_driver REAL, vram_total REAL, vram_used_strata REAL,
  gpu_temp REAL, gpu_power REAL, gpu_power_limit REAL, fan_rpm REAL, fan_target REAL,
  clock_mhz REAL, cpu_load REAL, cpu_temp REAL, ram_used REAL, ram_total REAL,
  swap_used REAL, swap_total REAL, disk_read REAL, disk_write REAL,
  net_rx REAL, net_tx REAL, output_tps REAL, prompt_tps REAL, ctx_used INT, ctx_max INT)
-- индекс по ts; пакетная вставка буфером ≤10 с

sessions(id TEXT PK, started_at INT, ended_at INT, model TEXT, backend TEXT,
  tokens_in INT, tokens_out INT, duration_ms INT, tps REAL, prompt_tps REAL,
  state TEXT, config_json TEXT)   -- config_json: снимок args+окружения, без секретов

configs(id INTEGER PK, instance_id TEXT, captured_at INT, args_json TEXT, source_path TEXT)

events(ts INT, kind TEXT, detail TEXT)   -- старт/стоп движка, ошибки источников, сессии

meta(k TEXT, v TEXT)                     -- версии, hw info
```
Retention: raw ≤ 7 дней; после 7 дней агрегация в 1-минутные строки (min/avg/max ключевых полей, таблица `telemetry_1m`); raw > 30 дней удаляется. Ошибки sources пишутся в `events`.

## 6. Сбор

- Один Python-процесс, event-loop 1 Hz: sysfs + /proc (дёшево, ~0.1% CPU).
- Strata `/api/monitor` каждые 2 s (payload ~10–20 KB); извлекаем только нужные поля; кэш id запросов для дедупликации сессий.
- Конфиги native-instances: опрос mtime каждые 30 s; при изменении — снимок в `configs` (секреты вырезаются: любые поля/аргументы с key/token/secret/password).
- Запись в БД: буфер, COMMIT раз в 10 s в одной транзакции.
- Сессия LLM: новый request из Strata history со state=done → строка `sessions` + снимок актуального `configs` + телеметрия-окно ±60 s связывается по времени на UI.

## 7. Страницы UI

1. **Overview** — верхняя панель (имя, время обновления, состояние БД, индикаторы источников, выбор GPU); карточки GPU Load / VRAM / Temp / Power / CPU / RAM со спарклайнами; большой график GPU+VRAM; ряд графиков temp/power/fan; CPU/RAM/диск/сеть; лента событий и последних запросов.
2. **GPU** — все параметры GPU с явными источниками; блок «VRAM: driver vs Strata» с разницей; N/A где данных нет.
3. **LLM Sessions** — таблица requests/сессий (модель, tps, prompt_tps, токены, длительность), фильтр, привязка к конфигурации.
4. **Charts** — множественные графики, выбор параметров, общий курсор, zoom/pan, диапазоны 1m/15m/1h/6h/24h/7d/custom, min/avg/max, маркеры сессий.
5. **Compare** — выбор ≥2 сессий, таблица различий (абс. + %), конфигурации рядом, предупреждение при несовместимых моделях/контексте.
6. **History** — архив измерений (пагинация, экспорт CSV), события.
7. **Settings** — частота опроса, retention, источники (read-only сводка), статус служб.

Стиль: Modern Technical Observatory — тёмный графитово-синий фон (#0d1117-подобный, не чёрный), панели светлее, бирюзовые/голубые акценты, янтарный warning, красный только critical; крупные числа, mono для техзначений; обновление без перезагрузки (poll /api/current 1 Hz), плавныеtransition.

## 8. Сравнение

Сравниваются только записанные сессии (requests из Strata history). Метрики: tps, prompt_tps, VRAM (окно ±30 s из telemetry), RAM, GPU load, temp, power, время на 1000 токенов. Разница абсолютная и %; если model/context различаются — баннер «условия не сопоставимы». Рядом — config_json каждого запуска.

## 9. Архитектура

```
/home/co6op13/ai/strata-monitor/
  app.py            # single process: collectors + HTTP + retention
  collectors.py     # sysfs/proc/strata readers (чистые функции → dict + source)
  db.py             # schema, batch writer, queries, retention
  static/           # index.html, app.js, charts.js, style.css (без сборки, без CDN)
  data/monitor.db, data/monitor.log
```
- Python 3.12 stdlib only (http.server ThreadingHTTPServer). Без Docker, без брокеров, без внешних пакетов.
- systemd: `strata-monitor.service`, User=co6op13, ExecStart=/usr/bin/python3 app.py, Restart=on-failure, после network.target.
- API: `GET /api/current`, `GET /api/history?range=&from=&to=`, `GET /api/gpus`, `GET /api/sessions`, `GET /api/configs`, `GET /api/compare?ids=`, `GET /api/events`, `GET /api/health`.

## 10. Итерации и критерии готовности

| # | Содержание | Критерий готовности |
|---|---|---|
| 0 | SPEC.md | этот файл; источники проверены |
| 1 | Прототип: обнаружение GPU, VRAM driver, GPU load, CPU/RAM, SQLite, Overview, автообновление 1 Hz, график VRAM+load, порт 8792 | страница открывается с реальными данными; БД растёт; Strata не затронута; нагрузка монитора <1% CPU |
| 2 | temp/power/fan/CPU cores/RAM+swap/disk/net/несколько GPU/источники в UI | все параметры с source, N/A где нет данных |
| 3 | Расширенные графики: zoom/pan, cursors, диапазоны, выбор параметров, min/avg/max | интерактив работает на истории ≥1 ч |
| 4 | Сессии LLM: requests из Strata, engine state, tps/prefill, конфиги, история | сессии появляются, конфиг снимается без секретов |
| 5 | Compare: выбор сессий, таблицы различий, предупреждения | сравнение двух реальных запросов показывает tps/VRAM/разлицы |
| 6 | systemd-служба, восстановление после рестарта, ретенция, полировка | служба автозапускается; после reboot монитор поднимается сам; БД не растёт бесконечно |

## 11. Ограничения и нерешённые вопросы

- `gpu_busy_percent` драйвера сейчас показывает 0 при активной генерации (известное поведение amdgpu на gfx803) — показываем оба источника и разницу, не «чиним».
- Частота видеопамяти: драйвер не отдаёт → N/A (укажем явно).
- VRAM «резерв»: `mem_info_vram_reserved` отсутствует → N/A.
- Fan target = fan1_target (RPM); целевой % не отдаётся.
- PCIe gen/width только из Strata-датчиков (source=Strata), драйвер их не даёт.
- API key llama-server (18500) не используется; метрики LLM берём из Strata `/api/monitor` (usageSource=reported).
- LACT не подключаем: сокет root:sudo, данные дублируются sysfs; при необходимости позже — адресное решение.
- Множественность GPU: код обобщён (перебор card*), фактически на сервере одна карта.