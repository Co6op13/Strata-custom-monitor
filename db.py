""" db.py — SQLite: схема, пакетная запись, выборки, ретенция."""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry(
  ts INTEGER NOT NULL,
  gpu_load_driver REAL, gpu_load_strata REAL,
  vram_used_driver REAL, vram_total REAL, vram_free_driver REAL,
  vram_used_strata REAL,
  gpu_temp REAL, gpu_power REAL, gpu_power_limit REAL, fan_rpm REAL, fan_target REAL,
  clock_mhz REAL, cpu_load REAL, cpu_freq REAL, cpu_temp REAL,
  ram_used REAL, ram_total REAL, swap_used REAL, swap_total REAL,
  disk_read REAL, disk_write REAL, net_rx REAL, net_tx REAL,
  output_tps REAL, prompt_tps REAL, ctx_used INT, ctx_max INT
);
CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(ts);
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, started_at INTEGER, ended_at INTEGER,
  model TEXT, backend TEXT, tokens_in INT, tokens_out INT,
  duration_ms INT, tps REAL, prompt_tps REAL, state TEXT, config_json TEXT
);
CREATE TABLE IF NOT EXISTS configs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, instance_id TEXT, captured_at INTEGER,
  args_json TEXT, source_path TEXT
);
CREATE TABLE IF NOT EXISTS events(
  ts INTEGER, kind TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS llm_requests(
  id TEXT PRIMARY KEY, ts INTEGER, model TEXT,
  tokens_in INT, tokens_out INT, tps REAL, prompt_tps REAL,
  duration_ms INT, state TEXT
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        self.add_column("telemetry", "cpu_power_w", "REAL")
        self._buf = []
        self._last_flush = time.time()

    def queue_telemetry(self, row: dict):
        with self.lock:
            self._buf.append(row)

    def flush(self):
        """Пакетный COMMIT раз в ~10 с. Ошибка COMMIT не теряет буфер."""
        with self.lock:
            if not self._buf or time.time() - self._last_flush < 10:
                return
            cols = list(self._buf[0].keys())
            try:
                self.conn.executemany(
                    "INSERT INTO telemetry (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))),
                    [tuple(r[c] for c in cols) for r in self._buf])
                self.conn.commit()
                self._buf.clear()
            except sqlite3.Error as e:
                # буфер сохраняем, повторим на следующем flush
                try:
                    self.add_event("db_flush_error", str(e))
                except sqlite3.Error:
                    pass
            self._last_flush = time.time()

    def flush_now(self):
        with self.lock:
            if self._buf:
                cols = list(self._buf[0].keys())
                self.conn.executemany(
                    "INSERT INTO telemetry (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))),
                    [tuple(r[c] for c in cols) for r in self._buf])
                self._buf.clear()
                self.conn.commit()
            self._last_flush = time.time()

    def upsert_session(self, s: dict):
        with self.lock:
            self.conn.execute(
                """INSERT INTO sessions(id,started_at,ended_at,model,backend,tokens_in,tokens_out,
                   duration_ms,tps,prompt_tps,state,config_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET state=excluded.state,
                     ended_at=excluded.ended_at, tps=excluded.tps, prompt_tps=excluded.prompt_tps""",
                (s["id"], s["started_at"], s["ended_at"], s["model"], s["backend"],
                 s["tokens_in"], s["tokens_out"], s["duration_ms"], s["tps"],
                 s["prompt_tps"], s["state"], s.get("config_json")))
            self.conn.commit()

    def add_config(self, instance_id, args, path):
        with self.lock:
            self.conn.execute("INSERT INTO configs(instance_id,captured_at,args_json,source_path) VALUES(?,?,?,?)",
                              (instance_id, int(time.time()), json.dumps(args, ensure_ascii=False), path))
            self.conn.commit()

    def add_request(self, r):
        with self.lock:
            self.conn.execute(
                """INSERT INTO llm_requests(id,ts,model,tokens_in,tokens_out,tps,prompt_tps,duration_ms,state)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     state=excluded.state,
                     tps=COALESCE(excluded.tps, llm_requests.tps),
                     prompt_tps=COALESCE(excluded.prompt_tps, llm_requests.prompt_tps),
                     tokens_in=COALESCE(excluded.tokens_in, llm_requests.tokens_in),
                     tokens_out=COALESCE(excluded.tokens_out, llm_requests.tokens_out),
                     duration_ms=COALESCE(excluded.duration_ms, llm_requests.duration_ms)""",
                (r["id"], r["ts"], r["model"], r["tokens_in"], r["tokens_out"],
                 r["tps"], r["prompt_tps"], r["duration_ms"], r["state"]))
            self.conn.commit()

    def requests(self, since_ts, limit=5000):
        with self.lock:
            cur = self.conn.execute(
                "SELECT * FROM llm_requests WHERE ts>=? ORDER BY ts LIMIT ?", (since_ts, limit))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def known_request_ids(self):
        with self.lock:
            return {row[0] for row in self.conn.execute("SELECT id FROM llm_requests")}

    def add_event(self, kind, detail):
        with self.lock:
            self.conn.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)",
                              (int(time.time()), kind, detail))
            self.conn.commit()
        with self.lock:
            self.conn.execute("INSERT INTO events(ts,kind,detail) VALUES(?,?,?)",
                              (int(time.time()), kind, detail))
            self.conn.commit()

    def set_meta(self, k, v):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, str(v)))
            self.conn.commit()

    def get_meta(self, k, default=None):
        with self.lock:
            row = self.conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return row[0] if row else default

    def add_column(self, table, col, decl):
        """Аддитивная миграция: только ADD COLUMN, ничего не удаляет."""
        with self.lock:
            try:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # колонка уже есть

    def history(self, since_ts, limit=20000):
        with self.lock:
            cur = self.conn.execute(
                "SELECT * FROM telemetry WHERE ts>=? ORDER BY ts LIMIT ?", (since_ts, limit))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def latest(self):
        with self.lock:
            cur = self.conn.execute("SELECT * FROM telemetry ORDER BY ts DESC LIMIT 1")
            cols = [d[0] for d in cur.description]
            row = cur.fetchone()
            return dict(zip(cols, row)) if row else None

    def sessions(self, limit=200):
        with self.lock:
            cur = self.conn.execute("SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?", (limit,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def events(self, limit=100):
        with self.lock:
            cur = self.conn.execute("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def count(self):
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0]