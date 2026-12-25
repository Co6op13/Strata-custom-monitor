""" collectors.py — чтение источников телеметрии (stdlib only). """
import glob
import json
import os
import re
import time
import urllib.request


def read_file(path):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return None


def read_num(path, scale=1.0):
    raw = read_file(path)
    if raw is None:
        return None
    try:
        return float(raw) * scale
    except ValueError:
        return None


# ---------- GPU ----------

_GPU_CACHE = None

def find_gpus():
    """Все amdgpu-устройства в /sys/class/drm/card*, без хардкода индексов. Кэш."""
    global _GPU_CACHE
    if _GPU_CACHE is not None:
        return _GPU_CACHE
    gpus = []
    for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
        dev = os.path.join(card, "device")
        # DRIVER может быть в card*/uevent или card*/device/uevent
        uevent = read_file(os.path.join(card, "uevent")) or ""
        if "DRIVER=amdgpu" not in uevent:
            uevent = read_file(os.path.join(dev, "uevent")) or ""
        if "DRIVER=amdgpu" not in uevent:
            continue
        name = read_file(os.path.join(dev, "board_name")) or None
        if name is None:
            name = read_file(os.path.join(dev, "product_name"))
        if name is None:
            # имя через lspci по PCI-адресу (однократно, кэшируется)
            slot = read_file(os.path.join(dev, "uevent"))
            addr = None
            if slot:
                for line in slot.splitlines():
                    if line.startswith("PCI_SLOT_NAME="):
                        addr = line.split("=", 1)[1]
            if addr:
                import subprocess
                try:
                    out = subprocess.run(["lspci", "-nn", "-s", addr],
                                         capture_output=True, text=True, timeout=5).stdout
                    name = out.split(":")[2].strip().split(" (")[0].strip() or None
                except Exception:
                    pass
        hwmon = _find_hwmon(dev)
        gpus.append({
            "card": os.path.basename(card),
            "dev": dev,
            "name": name,
            "hwmon": hwmon,
        })
    _GPU_CACHE = gpus
    return gpus


def _find_hwmon(dev):
    for h in sorted(glob.glob(os.path.join(dev, "hwmon", "hwmon*"))):
        if read_file(os.path.join(h, "name")) == "amdgpu":
            return h
    return None


def read_gpu(g):
    """Снимок метрик одного GPU. Возвращает dict + источник каждого поля."""
    dev, h = g["dev"], g["hwmon"]
    d = {"name": g["name"], "card": g["card"]}
    d["vram_total"] = read_num(os.path.join(dev, "mem_info_vram_total"))
    d["vram_used"] = read_num(os.path.join(dev, "mem_info_vram_used"))
    d["vram_free"] = (d["vram_total"] - d["vram_used"]) if d["vram_used"] is not None and d["vram_total"] else None
    d["gpu_busy_pct"] = read_num(os.path.join(dev, "gpu_busy_percent"))
    d["gtt_used"] = read_num(os.path.join(dev, "mem_info_gtt_used"))
    if h:
        d["temp_c"] = read_num(os.path.join(h, "temp1_input"), 0.001)
        d["power_w"] = read_num(os.path.join(h, "power1_input"), 1e-6)
        d["power_limit_w"] = read_num(os.path.join(h, "power1_cap"), 1e-6)
        d["fan_rpm"] = read_num(os.path.join(h, "fan1_input"))
        d["fan_target_rpm"] = read_num(os.path.join(h, "fan1_target"))
        d["clock_mhz"] = read_num(os.path.join(h, "freq1_input"), 1e-6)
        d["voltage_mv"] = read_num(os.path.join(h, "in0_input"))
    else:
        for k in ("temp_c", "power_w", "power_limit_w", "fan_rpm", "fan_target_rpm", "clock_mhz", "voltage_mv"):
            d[k] = None
    # состояние драйвера: текущий DPM-уровень
    dpm = read_file(os.path.join(dev, "pp_dpm_sclk"))
    d["dpm_active"] = None
    if dpm:
        for line in dpm.splitlines():
            if "*" in line:
                d["dpm_active"] = line.strip()
    d["sources"] = {
        "vram": "driver(sysfs)", "gpu_busy_pct": "driver(sysfs)",
        "temp_c": "hwmon", "power_w": "hwmon", "fan_rpm": "hwmon",
        "clock_mhz": "hwmon", "dpm": "driver(sysfs)",
    }
    return d


# ---------- CPU / RAM / диск / сеть ----------

def _read_proc_stat_cpu():
    line = read_file("/proc/stat")
    if not line:
        return None
    parts = line.split()
    if parts[0] != "cpu":
        return None
    vals = list(map(int, parts[1:8]))
    idle = vals[3] + vals[4]
    return idle, sum(vals)


def read_cpu(prev):
    cur = _read_proc_stat_cpu()
    load = None
    if cur and prev:
        d_idle = cur[0] - prev[0]
        d_total = cur[1] - prev[1]
        load = round(100.0 * (d_total - d_idle) / d_total, 1) if d_total > 0 else None
    # частота: cpuinfo_cur_freq (kHz -> MHz), иначе /proc/cpuinfo MHz
    freqs = [read_num(p, 0.001) for p in glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/cpuinfo_cur_freq")]
    freqs = [f for f in freqs if f]
    cpu_freq_mhz = round(sum(freqs) / len(freqs)) if freqs else None
    if cpu_freq_mhz is None:
        import re as _re
        raw = read_file("/proc/cpuinfo")
        if raw:
            m = _re.findall(r"cpu MHz\s*:\s*([\d.]+)", raw)
            if m:
                cpu_freq_mhz = round(sum(map(float, m)) / len(m))
    cpu_temp = None
    for h in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        if read_file(os.path.join(h, "name")) == "coretemp":
            cpu_temp = read_num(os.path.join(h, "temp1_input"), 0.001)
            break
    return {"load_pct": load, "freq_mhz": cpu_freq_mhz, "temp_c": cpu_temp}, cur


def read_mem():
    mi = read_file("/proc/meminfo")
    out = {}
    if mi:
        kv = {}
        for line in mi.splitlines():
            k, _, v = line.partition(":")
            kv[k.strip()] = int(v.strip().split()[0])  # kB
        f = 1024.0
        out["ram_total"] = kv.get("MemTotal", 0) / f / 1024  # GiB
        out["ram_available"] = kv.get("MemAvailable", 0) / f / 1024
        out["ram_used"] = out["ram_total"] - out["ram_available"]
        out["swap_total"] = kv.get("SwapTotal", 0) / f / 1024
        out["swap_free"] = kv.get("SwapFree", 0) / f / 1024
        out["swap_used"] = out["swap_total"] - out["swap_free"]
    return out


def read_disk(prev):
    """Возвращает (io dict, prev-стейт). io: MB/s по каждому диску + суммарно."""
    raw = read_file("/proc/diskstats")
    cur = {}
    if raw:
        for line in raw.splitlines():
            p = line.split()
            name = p[2]
            # только физические диски (не разделы, не part)
            if re.match(r"^(sd[a-z]+|nvme\d+n\d+|vd[a-z]+)$", name):
                sectors_r, sectors_w = int(p[5]), int(p[9])
                cur[name] = (sectors_r, sectors_w)
    io = {"read_mbs": 0.0, "write_mbs": 0.0, "per_disk": {}}
    if prev:
        dt = max(time.time() - prev["_t"], 0.001)
        for name, (sr, sw) in cur.items():
            psr, psw = prev.get(name, (sr, sw))
            r = (sr - psr) * 512 / dt / 1e6
            w = (sw - psw) * 512 / dt / 1e6
            io["per_disk"][name] = {"read_mbs": round(r, 2), "write_mbs": round(w, 2)}
            io["read_mbs"] += r
            io["write_mbs"] += w
        io["read_mbs"] = round(io["read_mbs"], 2)
        io["write_mbs"] = round(io["write_mbs"], 2)
    return io, {"_t": time.time(), **cur}


def read_net(prev):
    raw = read_file("/proc/net/dev")
    cur = {}
    if raw:
        for line in raw.splitlines()[2:]:
            name, _, rest = line.partition(":")
            p = rest.split()
            if len(p) >= 16:
                cur[name.strip()] = (int(p[0]), int(p[8]))  # rx bytes, tx bytes
    net = {"rx_mbs": 0.0, "tx_mbs": 0.0}
    if prev:
        dt = max(time.time() - prev["_t"], 0.001)
        rx = tx = 0
        for name, (r, t) in cur.items():
            if name == "lo":
                continue
            pr, pt = prev.get(name, (r, t))
            rx += max(r - pr, 0)
            tx += max(t - pt, 0)
        net["rx_mbs"] = round(rx / dt / 1e6, 3)
        net["tx_mbs"] = round(tx / dt / 1e6, 3)
    return net, {"_t": time.time(), **cur}


def read_uptime():
    raw = read_file("/proc/uptime")
    return float(raw.split()[0]) if raw else None


def read_rapl_energy_uj():
    """CPU package energy (µJ) через минимальное sudoers-право (только cat energy_uj)."""
    import subprocess
    try:
        out = subprocess.run(
            ["sudo", "-n", "cat", "/sys/class/powercap/intel-rapl:0/energy_uj"],
            capture_output=True, text=True, timeout=3).stdout.strip()
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def read_disk_free():
    out = {}
    raw = read_file("/proc/self/mounts")
    if not raw:
        return out
    seen = set()
    for line in raw.splitlines():
        p = line.split()
        if len(p) < 3 or p[2] != "ext4" and p[2] != "xfs" or p[1] in seen:
            continue
        try:
            st = os.statvfs(p[1])
        except OSError:
            continue
        seen.add(p[1])
        out[p[1]] = {
            "total_gib": round(st.f_blocks * st.f_frsize / 2**30, 1),
            "free_gib": round(st.f_bavail * st.f_frsize / 2**30, 1),
        }
    return out


# ---------- Strata ----------

def read_strata(base="http://127.0.0.1:8791"):
    """Минимальный снимок Strata /api/monitor. Возвращает None при недоступности."""
    try:
        req = urllib.request.Request(base + "/api/monitor", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            data = json.loads(r.read().decode())
    except Exception:
        return None
    out = {
        "ok": True,
        "phase": data.get("phase"),
        "output_tps": data.get("outputTps"),
        "prompt_tps": data.get("promptTps"),
        "queue": data.get("queue"),
        "ctx_used": (data.get("context") or {}).get("usedTokens"),
        "ctx_max": (data.get("context") or {}).get("maxTokens"),
        "engine": data.get("engine", {}),
        "totals": data.get("totals"),
    }
    gpus = (data.get("hardware") or {}).get("gpus") or []
    out["strata_gpus"] = [
        {
            "id": g.get("id"),
            "mem_used_gb": g.get("memoryUsedGb"),
            "load_pct": g.get("utilizationPct"),
            "temp_c": g.get("temperatureC"),
            "power_w": g.get("powerW"),
            "pcie_gen": g.get("pcieGen"),
            "pcie_width": g.get("pcieWidth"),
            "clock_mhz": g.get("clockMhz"),
            "fan_pct": g.get("fanPct"),
            "source": g.get("source"),
        }
        for g in gpus
    ]
    out["requests"] = [
        {
            "id": r.get("id"), "at": r.get("at"), "state": r.get("state"),
            "tokens_in": r.get("tokensIn"), "tokens_out": r.get("tokensOut"),
            "duration_ms": r.get("durationMs"), "tps": r.get("tps"),
            "prompt_tps": r.get("promptTps"), "model": r.get("model"),
        }
        for r in (data.get("requests") or [])[:20]
    ]
    return out


def read_strata_configs(dirpath="/home/co6op13/.strata/data/native-instances"):
    """Фактические аргументы запусков из конфигов Strata. Секреты не извлекаем."""
    out = []
    for path in sorted(glob.glob(os.path.join(dirpath, "*.json"))):
        raw = read_file(path)
        if not raw:
            continue
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        out.append({"instance_id": cfg.get("instance_id") or os.path.basename(path)[:-5],
                    "path": path, "model_name": cfg.get("model_name"),
                    "backend": cfg.get("backend"), "port": cfg.get("port"),
                    "args": cfg.get("args"), "user_args": cfg.get("user_args")})
    return out