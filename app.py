""" app.py — strata-monitor: сбор + HTTP API + статика. Порт 8792. Stdlib only."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import datetime

import collectors
import db as dbmod

BASE = os.path.dirname(os.path.abspath(__file__))
DB = dbmod.DB(os.path.join(BASE, "data", "monitor.db"))

STATE = {
    "gpus": [],            # список снимков GPU (driver)
    "gpu_names": [],
    "cpu": {}, "mem": {}, "disk": {}, "net": {}, "uptime": None, "disk_free": {},
    "strata": None, "strata_configs": [], "strata_last_ts": 0, "strata_ok": False,
    "started": time.time(),
    "last_tick": 0, "errors": [],
}
PREV = {}


def strata_loop():
    """Отдельный поток: опрос Strata каждые 2 с, тайм-аут не блокирует системный сбор."""
    seen = DB.known_request_ids()
    while True:
        try:
            s = collectors.read_strata()
            now = time.time()
            prev_ok = STATE["strata_ok"]
            prev_engine = (STATE["strata"] or {}).get("engine", {}).get("status")
            if s is None:
                STATE["strata"] = None
                STATE["strata_ok"] = False
                if prev_ok:  # событие только на переходе ok -> fail
                    DB.add_event("strata_unavailable", "Strata /api/monitor недоступен")
            else:
                STATE["strata"] = s
                STATE["strata_ok"] = True
                STATE["strata_last_ts"] = now
                if not prev_ok:
                    DB.add_event("strata_available", "Strata /api/monitor снова доступен")
                eng = s.get("engine", {}).get("status")
                if eng != prev_engine and prev_engine is not None:
                    DB.add_event("engine_status", "%s -> %s" % (prev_engine, eng))
                for r in s.get("requests", []):
                    rid = r.get("id")
                    if not rid:
                        continue
                    try:
                        ts = int(datetime.datetime.fromisoformat(
                            r["at"].replace("Z", "+00:00")).timestamp())
                    except Exception:
                        ts = int(time.time())
                    DB.add_request({"id": rid, "ts": ts, "model": r.get("model"),
                                    "tokens_in": r.get("tokens_in"), "tokens_out": r.get("tokens_out"),
                                    "tps": r.get("tps"), "prompt_tps": r.get("prompt_tps"),
                                    "duration_ms": r.get("duration_ms"), "state": r.get("state")})
        except Exception:
            pass  # сбой одного опроса Strata не убивает поток
        time.sleep(2)


def _safe(fn, *a):
    """Ошибка одного источника не прерывает остальные."""
    try:
        return fn(*a)
    except Exception as e:
        STATE["errors"].append((fn.__name__, str(e), time.time()))
        STATE["errors"] = STATE["errors"][-20:]
        return None


def tick():
    """Системный цикл сбора: 1 Гц, без Strata."""
    now = time.time()
    STATE["gpus"] = _safe(lambda: [collectors.read_gpu(g) for g in collectors.find_gpus()]) or STATE["gpus"]
    STATE["gpu_names"] = [g["name"] or g["card"] for g in STATE["gpus"]]
    cpu = _safe(collectors.read_cpu, PREV.get("cpu"))
    if cpu:
        STATE["cpu"] = cpu[0]
        PREV["cpu"] = cpu[1]
    STATE["mem"] = _safe(collectors.read_mem) or STATE["mem"]
    io = _safe(collectors.read_disk, PREV.get("disk"))
    if io:
        STATE["disk"] = io[0]
        PREV["disk"] = io[1]
    net = _safe(collectors.read_net, PREV.get("net"))
    if net:
        STATE["net"] = net[0]
        PREV["net"] = net[1]
    STATE["uptime"] = _safe(collectors.read_uptime) or STATE["uptime"]
    STATE["disk_free"] = _safe(collectors.read_disk_free) or STATE["disk_free"]

    # RAPL: CPU package power + оценённая энергия системы (коэффициент в конфиге/БД)
    prev_r = STATE.get("rapl_prev")
    e = _safe(collectors.read_rapl_energy_uj)
    cpu_pwr = None
    if e is not None and prev_r and prev_r.get("uj") is not None:
        d_e = e - prev_r["uj"]
        if d_e >= 0:  # отрицательная дельта = перезапуск счётчика, пропуск
            cpu_pwr = round(d_e / 1e6 / max(now - prev_r["t"], 0.001), 1)
    STATE["rapl_prev"] = {"uj": e, "t": now} if e is not None else prev_r
    gpu_w = STATE["gpus"][0].get("power_w") if STATE["gpus"] else None
    factor = STATE.get("power_factor", 1.2)
    est = None
    if cpu_pwr is not None and gpu_w is not None:
        est = round((cpu_pwr + gpu_w) * factor, 1)
        dt = max(now - STATE.get("last_energy_t", now), 0)
        STATE["energy_wh"] = STATE.get("energy_wh", 0.0) + est * dt / 3600
    STATE["last_energy_t"] = now
    STATE["rapl"] = {"cpu_power_w": cpu_pwr, "gpu_power_w": gpu_w,
                     "sys_est_w": est, "energy_wh": round(STATE.get("energy_wh", 0.0), 3),
                     "factor": factor}
    if int(now) % 10 == 0:
        DB.set_meta("energy_wh", round(STATE.get("energy_wh", 0.0), 3))

    s = STATE["strata"] or {}
    # строка телеметрии (итерация 1: GPU driver + CPU/RAM)
    g = STATE["gpus"][0] if STATE["gpus"] else {}
    s = STATE["strata"] or {}
    sg = (s.get("strata_gpus") or [{}])[0]
    row = {
        "ts": int(now),
        "gpu_load_driver": g.get("gpu_busy_pct"),
        "gpu_load_strata": sg.get("load_pct"),
        "vram_used_driver": g.get("vram_used"),
        "vram_total": g.get("vram_total"),
        "vram_free_driver": g.get("vram_free"),
        "vram_used_strata": (sg.get("mem_used_gb") * 2**30) if sg.get("mem_used_gb") is not None else None,
        "gpu_temp": g.get("temp_c"), "gpu_power": g.get("power_w"),
        "gpu_power_limit": g.get("power_limit_w"),
        "fan_rpm": g.get("fan_rpm"), "fan_target": g.get("fan_target_rpm"),
        "clock_mhz": g.get("clock_mhz"),
        "cpu_load": STATE["cpu"].get("load_pct"), "cpu_freq": STATE["cpu"].get("freq_mhz"),
        "cpu_temp": STATE["cpu"].get("temp_c"),
        "ram_used": STATE["mem"].get("ram_used"), "ram_total": STATE["mem"].get("ram_total"),
        "swap_used": STATE["mem"].get("swap_used"), "swap_total": STATE["mem"].get("swap_total"),
        "disk_read": STATE["disk"].get("read_mbs"), "disk_write": STATE["disk"].get("write_mbs"),
        "net_rx": STATE["net"].get("rx_mbs"), "net_tx": STATE["net"].get("tx_mbs"),
        "cpu_power_w": cpu_pwr,
        "output_tps": s.get("output_tps"), "prompt_tps": s.get("prompt_tps"),
        "ctx_used": s.get("ctx_used"), "ctx_max": s.get("ctx_max"),
    }
    DB.queue_telemetry(row)
    DB.flush()
    STATE["last_tick"] = now


def loop():
    # прогрев дельт
    collectors.read_cpu(None); collectors.read_disk(None); collectors.read_net(None)
    prev = collectors.read_cpu(PREV.get("cpu"))
    while True:
        tick()
        time.sleep(1)


def current_payload():
    g = STATE["gpus"][0] if STATE["gpus"] else None
    s = STATE["strata"]
    sg = ((s or {}).get("strata_gpus") or [{}])[0]
    out = {
        "ts": int(time.time()),
        "gpus": STATE["gpus"],
        "cpu": STATE["cpu"], "mem": STATE["mem"], "disk": STATE["disk"],
        "net": STATE["net"], "uptime": STATE["uptime"], "disk_free": STATE["disk_free"],
        "strata": {
            "ok": STATE["strata_ok"],
            "last_ts": STATE["strata_last_ts"],
            "stale": STATE["strata_ok"] and time.time() - STATE["strata_last_ts"] > 10,
            "phase": (s or {}).get("phase"),
            "output_tps": (s or {}).get("output_tps"),
            "prompt_tps": (s or {}).get("prompt_tps"),
            "engine_status": ((s or {}).get("engine") or {}).get("status"),
            "queue": (s or {}).get("queue"),
            "ctx_used": (s or {}).get("ctx_used"),
            "ctx_max": (s or {}).get("ctx_max"),
            "mem_used_gb": sg.get("mem_used_gb"),
            "load_pct": sg.get("load_pct"),
            "pcie_gen": sg.get("pcie_gen"), "pcie_width": sg.get("pcie_width"),
            "source": sg.get("source"),
        },
        "errors": STATE["errors"][-5:],
        "rapl": STATE.get("rapl"),
        "db_rows": None,
    }
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/settings":
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                f = float(body.get("power_factor"))
                if 0.5 <= f <= 3.0:
                    STATE["power_factor"] = f
                    DB.set_meta("power_factor", f)
                    return self._send(200, {"ok": True, "power_factor": f})
            except Exception:
                pass
            return self._send(400, {"error": "invalid power_factor"})
        return self._send(404, {"error": "not found"})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/current":
            return self._send(200, current_payload())
        if u.path == "/api/history":
            q = parse_qs(u.query)
            rng = int(q.get("range", ["300"])[0])
            limit = int(q.get("limit", ["20000"])[0])
            rows = DB.history(int(time.time()) - rng, limit)
            return self._send(200, rows)
        if u.path == "/api/requests":
            q = parse_qs(u.query)
            rng = int(q.get("range", ["3600"])[0])
            return self._send(200, DB.requests(int(time.time()) - rng))
        if u.path == "/api/settings" and self.command == "GET":
            return self._send(200, {"power_factor": STATE.get("power_factor", 1.2)})
        if u.path == "/api/health":
            return self._send(200, {"ok": True, "uptime": time.time() - STATE["started"],
                                    "db_rows": DB.count(), "strata": STATE["strata"] is not None})
        if u.path == "/":
            return self._file("static/index.html", "text/html; charset=utf-8")
        p = os.path.normpath(u.path.lstrip("/")).replace("\\", "/")
        if p.startswith("static/") and ".." not in p:
            ext = {"html": "text/html", "js": "text/javascript", "css": "text/css"}.get(p.rsplit(".", 1)[-1], "text/plain")
            return self._file(os.path.join(BASE, p), ext + "; charset=utf-8")
        return self._send(404, {"error": "not found"})

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            return self._send(404, {"error": "not found"})


def main():
    port = int(os.environ.get("MONITOR_PORT", "8792"))
    DB.set_meta("started", int(time.time()))
    try:
        STATE["power_factor"] = float(DB.get_meta("power_factor", "1.2"))
        STATE["energy_wh"] = float(DB.get_meta("energy_wh", "0"))
    except ValueError:
        STATE["power_factor"] = 1.2
    threading.Thread(target=strata_loop, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("strata-monitor listening on :%d" % port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()