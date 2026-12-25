""" app.py — strata-monitor: сбор + HTTP API + статика. Порт 8792. Stdlib only."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import collectors
import db as dbmod

BASE = os.path.dirname(os.path.abspath(__file__))
DB = dbmod.DB(os.path.join(BASE, "data", "monitor.db"))

STATE = {
    "gpus": [],            # список снимков GPU (driver)
    "gpu_names": [],
    "cpu": {}, "mem": {}, "disk": {}, "net": {}, "uptime": None, "disk_free": {},
    "strata": None, "strata_configs": [],
    "started": time.time(),
    "last_tick": 0, "errors": [],
}
PREV = {}


def tick():
    """Один цикл сбора: 1 Hz."""
    now = time.time()
    try:
        STATE["gpus"] = [collectors.read_gpu(g) for g in collectors.find_gpus()]
        STATE["gpu_names"] = [g["name"] or g["card"] for g in STATE["gpus"]]
        cpu, cpu_prev = collectors.read_cpu(PREV.get("cpu"))
        PREV["cpu"] = cpu_prev
        STATE["cpu"] = cpu
        STATE["mem"] = collectors.read_mem()
        io, disk_prev = collectors.read_disk(PREV.get("disk"))
        PREV["disk"] = disk_prev
        STATE["disk"] = io
        net, net_prev = collectors.read_net(PREV.get("net"))
        PREV["net"] = net_prev
        STATE["net"] = net
        STATE["uptime"] = collectors.read_uptime()
        STATE["disk_free"] = collectors.read_disk_free()
    except Exception as e:
        STATE["errors"].append(("collector", str(e), now))
        STATE["errors"] = STATE["errors"][-20:]

    # Strata каждые 2 s
    if now - STATE.get("last_strata", 0) >= 2:
        STATE["last_strata"] = now
        s = collectors.read_strata()
        prev_engine = (STATE["strata"] or {}).get("engine", {}).get("status")
        if s is None:
            if prev_engine is not None or not STATE["strata"]:
                DB.add_event("strata_unavailable", "Strata /api/monitor недоступен")
            STATE["strata"] = None
        else:
            STATE["strata"] = s
            eng = s.get("engine", {}).get("status")
            if eng != prev_engine and prev_engine is not None:
                DB.add_event("engine_status", "%s -> %s" % (prev_engine, eng))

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
            "ok": s is not None,
            "phase": (s or {}).get("phase"),
            "output_tps": (s or {}).get("output_tps"),
            "prompt_tps": (s or {}).get("prompt_tps"),
            "engine_status": ((s or {}).get("engine") or {}).get("status"),
            "mem_used_gb": sg.get("mem_used_gb"),
            "load_pct": sg.get("load_pct"),
            "pcie_gen": sg.get("pcie_gen"), "pcie_width": sg.get("pcie_width"),
            "source": sg.get("source"),
        } if True else None,
        "errors": STATE["errors"][-5:],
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

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/current":
            return self._send(200, current_payload())
        if u.path == "/api/history":
            q = parse_qs(u.query)
            rng = int(q.get("range", ["300"])[0])
            rows = DB.history(int(time.time()) - rng)
            return self._send(200, rows)
        if u.path == "/api/health":
            return self._send(200, {"ok": True, "uptime": time.time() - STATE["started"],
                                    "db_rows": DB.count(), "strata": STATE["strata"] is not None})
        if u.path == "/":
            return self._file("static/index.html", "text/html; charset=utf-8")
        p = os.path.normpath(u.path.lstrip("/"))
        if p.startswith("static/") and ".." not in p:
            ext = {"html": "text/html", "js": "text/javascript", "css": "text/css"}.get(p.rsplit(".", 1)[-1], "text/plain")
            return self._file(os.path.join(BASE, p), ext + "; charset=utf-8")
        return self._send(404, {"error": "not found"})

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                return self._send(200, f.read(), ctype)
        except OSError:
            return self._send(404, {"error": "not found"})


def main():
    port = int(os.environ.get("MONITOR_PORT", "8792"))
    DB.set_meta("started", int(time.time()))
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("strata-monitor listening on :%d" % port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()