// Strata Monitor — Overview. Live 1 Гц + начальная история из SQLite.
// Единицы: VRAM driver/Strata в GiB (стримит байты -> /2^30; Strata memoryUsedGb уже GiB),
// RAM в GiB, load в % (шкала 0-100 фиксирована).
const $ = id => document.getElementById(id);
const fmt = (v, d = 1) => (v == null || Number.isNaN(v)) ? "N/A" : Number(v).toFixed(d);
const GIB = 2 ** 30;

const HIST = { t: [], vramD: [], vramS: [], loadD: [], loadS: [], ramU: [], ramT: [] };
const MAX_POINTS = 1200;
let busy = false;          // защита от наложения параллельных запросов
let seeded = false;

function pushPoint(t, p) {
  HIST.t.push(t);
  HIST.vramD.push(p.vramD); HIST.vramS.push(p.vramS);
  HIST.loadD.push(p.loadD); HIST.loadS.push(p.loadS);
  HIST.ramU.push(p.ramU); HIST.ramT.push(p.ramT);
  for (const k of Object.keys(HIST)) if (HIST[k].length > MAX_POINTS) HIST[k].shift();
}

function pointFromCurrent(d) {
  const g = (d.gpus && d.gpus[0]) || {};
  const s = d.strata || {};
  return {
    t: d.ts,
    vramD: g.vram_used != null ? g.vram_used / GIB : null,
    vramS: s.mem_used_gb != null ? s.mem_used_gb : null,   // Strata отдаёт GiB
    loadD: g.gpu_busy_pct,
    loadS: s.load_pct,
    ramU: (d.mem || {}).ram_used, ramT: (d.mem || {}).ram_total,
  };
}

async function seedHistory() {
  try {
    const rows = await (await fetch("/api/history?range=3600&limit=20000")).json();
    if (!rows.length) { seeded = true; return; }
    const stride = Math.max(1, Math.floor(rows.length / MAX_POINTS));
    for (let i = 0; i < rows.length; i += stride) {
      const r = rows[i];
      pushPoint(r.ts, {
        t: r.ts,
        vramD: r.vram_used_driver != null ? r.vram_used_driver / GIB : null,
        vramS: r.vram_used_strata != null ? r.vram_used_strata / GIB : null,
        loadD: r.gpu_load_driver, loadS: r.gpu_load_strata,
        ramU: r.ram_used, ramT: r.ram_total,
      });
    }
  } catch (e) { /* история недоступна — живём на live-данных */ }
  seeded = true;
}

// ---------- отрисовка ----------
function setupCanvas(cv, cssH) {
  const W = cv.clientWidth || 600;
  cv.width = Math.round(W * devicePixelRatio);
  cv.height = Math.round(cssH * devicePixelRatio);
  const ctx = cv.getContext("2d");
  ctx.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
  ctx.clearRect(0, 0, W, cssH);
  return { ctx, W, H: cssH };
}

function frame(ctx, W, H, pad, yMin, yMax, yFmt) {
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const span = Math.max(yMax - yMin, 1e-9);
  const Y = v => pad.t + ih - ((v - yMin) / span) * ih;
  ctx.strokeStyle = "#243147"; ctx.fillStyle = "#8291a8";
  ctx.font = "11px monospace"; ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i++) {
    const y = pad.t + ih * i / 3;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    ctx.fillText(yFmt(yMax - span * i / 3), 4, y + 4);
  }
  const tMin = HIST.t[0] || 0, tMax = HIST.t[HIST.t.length - 1] || 1;
  const X = t => pad.l + (t - tMin) / Math.max(tMax - tMin, 1) * iw;
  if (HIST.t.length > 1) {
    ctx.fillText(new Date(tMax * 1000).toLocaleTimeString(), W - pad.r - 62, H - 5);
    ctx.fillText(new Date(tMin * 1000).toLocaleTimeString(), pad.l + 2, H - 5);
  }
  return { X, Y, tMin, tMax };
}

function series(ctx, fr, arr, color, width) {
  ctx.strokeStyle = color; ctx.lineWidth = width || 1.6; ctx.beginPath();
  let started = false;
  for (let i = 0; i < arr.length; i++) {
    const v = arr[i];
    if (v == null) { started = false; continue; }
    const x = fr.X(HIST.t[i]), y = fr.Y(v);
    if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
  }
  ctx.stroke();
}

// авто-шкала: минимальный размах + выравнивание, чтобы постоянная линия не липла к краю
function autoScale(arr, minSpan, padFrac = 0.08) {
  const vals = arr.filter(v => v != null);
  if (!vals.length) return [0, 1];
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi - lo < minSpan) { const c = (lo + hi) / 2; lo = c - minSpan / 2; hi = c + minSpan / 2; }
  const pad = (hi - lo) * padFrac;
  return [lo - pad, hi + pad];
}

function drawVram() {
  const cv = $("ch-vram"); const { ctx, W, H } = setupCanvas(cv, 220);
  const [lo, hi] = autoScale(HIST.vramD.concat(HIST.vramS), 1);
  const fr = frame(ctx, W, H, { l: 46, r: 12, t: 10, b: 18 }, lo, hi, v => fmt(v, 1) + " GiB");
  series(ctx, fr, HIST.vramD, "#3ed0c4", 2);
  series(ctx, fr, HIST.vramS, "#6fa8ff", 1.6);
}

function drawLoad() {
  const cv = $("ch-load"); const { ctx, W, H } = setupCanvas(cv, 220);
  const fr = frame(ctx, W, H, { l: 40, r: 12, t: 10, b: 18 }, 0, 100, v => fmt(v, 0) + "%");
  series(ctx, fr, HIST.loadD, "#3ed0c4", 2);
  series(ctx, fr, HIST.loadS, "#6fa8ff", 1.6);
}

function drawMem() {
  const cv = $("ch-mem"); const { ctx, W, H } = setupCanvas(cv, 220);
  const [lo, hi] = autoScale(HIST.ramU.concat(HIST.ramT), 2);
  const fr = frame(ctx, W, H, { l: 46, r: 12, t: 10, b: 18 }, lo, hi, v => fmt(v, 1) + " GiB");
  series(ctx, fr, HIST.ramT, "#243147", 3);          // total — тихая база
  series(ctx, fr, HIST.ramU, "#6fa8ff", 2);
}

function drawAll() { drawVram(); drawLoad(); drawMem(); }

// ---------- рендер блоков ----------
function card(label, value, unit, sub, cls) {
  return `<div class="card ${cls || ""}">
    <div class="label">${label}</div>
    <div class="value">${value}<span class="unit">${unit}</span></div>
    <div class="sub">${sub || "&nbsp;"}</div></div>`;
}

function render(d) {
  const g = (d.gpus && d.gpus[0]) || {};
  const s = d.strata || {};
  const c = d.cpu || {}, m = d.mem || {}, dk = d.disk || {}, nt = d.net || {};
  const vUsed = g.vram_used != null ? g.vram_used / GIB : null;
  const vTotal = g.vram_total != null ? g.vram_total / GIB : null;
  const vFree = (vUsed != null && vTotal != null) ? vTotal - vUsed : null;

  $("gpu-src").textContent = g.name ? g.name.replace(/Advanced Micro Devices, Inc\. \[AMD\/ATI\] /, "") : "GPU не обнаружен";
  const load = g.gpu_busy_pct;
  const tempCls = g.temp_c == null ? "" : g.temp_c >= 80 ? "crit" : g.temp_c >= 70 ? "warn" : "";
  const pwrCls = (g.power_w != null && g.power_limit_w) ? (g.power_w / g.power_limit_w > 0.95 ? "warn" : "") : "";
  $("gpu-cards").innerHTML = [
    card("GPU Load", fmt(load, 0), "%", `driver · Strata ${fmt(s.load_pct, 0)}%`, load == null ? "" : load > 95 ? "warn" : ""),
    card("VRAM", fmt(vUsed, 2), "GiB", `free ${fmt(vFree, 2)} GiB (driver) · Strata ${fmt(s.mem_used_gb, 2)} GiB`),
    card("Temperature", fmt(g.temp_c, 0), "°C", "hwmon amdgpu", tempCls),
    card("Power", fmt(g.power_w, 0), "W", `limit ${fmt(g.power_limit_w, 0)} W · fan ${fmt(g.fan_rpm, 0)} RPM`, pwrCls),
  ].join("");

  // LLM Performance
  const ok = s.ok && !s.stale;
  const pTps = ok ? s.prompt_tps : null;
  const oTps = ok ? s.output_tps : null;
  const statNote = !s.ok ? "источник недоступен" : s.stale ? "данные устарели" : (s.phase ? "фаза: " + s.phase : "");
  $("stat-prefill").className = "stat prefill" + (pTps == null ? " na" : "");
  $("stat-prefill").innerHTML = `<div class="label">Prefill · prompt processing</div>
    <div class="value">${fmt(pTps, 1)}<span class="unit">tok/s</span></div>
    <div class="note">${statNote}</div>`;
  $("stat-output").className = "stat output" + (oTps == null ? " na" : "");
  $("stat-output").innerHTML = `<div class="label">Generation · output</div>
    <div class="value">${fmt(oTps, 1)}<span class="unit">tok/s</span></div>
    <div class="note">${statNote}</div>`;
  const q = s.queue || {};
  const engCls = s.engine_status === "running" ? "" : "warn";
  $("llm-engine").innerHTML = [
    ["Engine", s.engine_status || "N/A", engCls],
    ["Phase", s.phase || "N/A", ""],
    ["Queue", q.running != null ? `${q.running} run / ${q.waiting} wait` : "N/A", ""],
    ["Context", s.ctx_used != null && s.ctx_max ? `${fmt(s.ctx_used, 0)} / ${fmt(s.ctx_max, 0)} tok` : "N/A", ""],
  ].map(([k, v, cls]) => `<div class="row"><span class="k">${k}</span><span class="v ${cls}">${v}</span></div>`).join("");

  // readouts
  $("ro-vram").textContent = `used ${fmt(vUsed, 2)} GiB · free ${fmt(vFree, 2)} GiB`;
  $("ro-load").textContent = `driver ${fmt(load, 0)}% · Strata ${fmt(s.load_pct, 0)}%`;
  $("ro-mem").textContent = `${fmt(m.ram_used, 1)} / ${fmt(m.ram_total, 1)} GiB`;

  // легенды
  const legend = (el, items) => $(el).innerHTML = items.map(([n, col]) =>
    `<span class="item"><span class="swatch" style="background:${col}"></span>${n}</span>`).join("");
  legend("lg-vram", [["VRAM used — driver", "#3ed0c4"], ["VRAM used — Strata", "#6fa8ff"]]);
  legend("lg-load", [["driver", "#3ed0c4"], ["Strata", "#6fa8ff"]]);
  legend("lg-mem", [["RAM used", "#6fa8ff"], ["RAM total", "#243147"]]);

  // System
  const sys = [
    ["CPU", `${fmt(c.load_pct, 0)}%`, `${fmt(c.freq_mhz, 0)} MHz · ${fmt(c.temp_c, 0)}°C`],
    ["RAM", `${fmt(m.ram_used, 1)} GiB`, `из ${fmt(m.ram_total, 1)} GiB`],
    ["Swap", `${fmt(m.swap_used, 1)} GiB`, `из ${fmt(m.swap_total, 1)} GiB`],
    ["Disk I/O", `${fmt(dk.read_mbs, 1)} / ${fmt(dk.write_mbs, 1)} MB/s`, "read / write"],
    ["Net", `${fmt(nt.rx_mbs, 2)} / ${fmt(nt.tx_mbs, 2)} MB/s`, "rx / tx"],
    ["Uptime", d.uptime != null ? fmt(d.uptime / 3600, 1) + " h" : "N/A", ""],
  ];
  $("sys-row").innerHTML = sys.map(([k, v, sub]) =>
    `<div class="sysitem"><span class="k">${k}</span><span class="v">${v}</span><span class="k">${sub}</span></div>`).join("");

  // статус-пилюли
  const app = $("pill-app");
  app.textContent = d.errors && d.errors.length ? "ошибки источников" : "app ok";
  app.className = "pill " + (d.errors && d.errors.length ? "warn" : "ok");
  $("pill-db").textContent = "DB ok"; $("pill-db").className = "pill ok";
  const st = $("pill-strata");
  st.textContent = !s.ok ? "Strata N/A" : s.stale ? "Strata stale" : "Strata ok";
  st.className = "pill " + (!s.ok ? "bad" : s.stale ? "warn" : "ok");
  $("pill-updated").textContent = new Date().toLocaleTimeString();
}

async function tick() {
  if (busy) return;                 // не допускаем наложения запросов
  busy = true;
  try {
    const d = await (await fetch("/api/current")).json();
    render(d);
    pushPoint(d.ts, pointFromCurrent(d));
    drawAll();
  } catch (e) {
    const st = $("pill-strata"); st.textContent = "offline"; st.className = "pill bad";
  } finally { busy = false; }
}

seedHistory().then(() => { tick(); setInterval(tick, 1000); });
window.addEventListener("resize", drawAll);