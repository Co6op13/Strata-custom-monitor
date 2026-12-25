// Strata Monitor — компактная консоль. Live 1 Гц + история по выбранному диапазону.
// Единицы: VRAM bytes->GiB (/2^30), Strata memoryUsedGb уже GiB, load/%, RAM GiB.
const $ = id => document.getElementById(id);
const fmt = (v, d = 1) => (v == null || Number.isNaN(v)) ? "N/A" : Number(v).toFixed(d);
const GIB = 2 ** 30;
const MAX_POINTS = 900;
let busy = false; let seedLen = -1;
let rangeSec = parseInt(new URLSearchParams(location.search).get("range") || "3600", 10) || 3600;

const H = { t: [], loadD: [], loadS: [], cpu: [], pwr: [], temp: [], cpuT: [],
            vramD: [], vramS: [], ramU: [], ramT: [], cpuPwr: [] };
const TPS = { t: [], o: [], p: [] };  // decode/prefill скорость: история запросов + live-точки

function push(t, p) {
  for (const k of Object.keys(H)) {
    H[k].push(k === "t" ? t : p[k]);
    if (H[k].length > MAX_POINTS) H[k].shift();
  }
}

function fromCurrent(d) {
  const g = (d.gpus && d.gpus[0]) || {};
  const s = d.strata || {};
  return {
    loadD: g.gpu_busy_pct, loadS: s.load_pct, cpu: (d.cpu || {}).load_pct,
    pwr: g.power_w,
    temp: g.temp_c, cpuT: (d.cpu || {}).temp_c, cpuPwr: (d.rapl || {}).cpu_power_w, vramD: g.vram_used != null ? g.vram_used / GIB : null,
    vramS: s.mem_used_gb != null ? s.mem_used_gb : null,
    ramU: (d.mem || {}).ram_used, ramT: (d.mem || {}).ram_total,
  };
}

const COL = { driver: "#3ed0c4", strata: "#6fa8ff", amber: "#e7b455", dim: "#243147" };

const CHARTS = [
  { id: "load", keys: [["loadD", COL.driver], ["loadS", COL.strata], ["cpu", COL.amber]],
    legend: [["GPU driver", COL.driver], ["GPU Strata", COL.strata], ["CPU", COL.amber]],
    fixed: [0, 100], yFmt: v => fmt(v, 0) + "%" },
  { id: "pwr", keys: [["pwr", COL.amber], ["cpuPwr", COL.strata]],
    legend: [["GPU board W", COL.amber], ["CPU pkg W", COL.strata]], minSpan: 20, yFmt: v => fmt(v, 0) + " W" },
  { id: "tps", special: "tps",
    legend: [["Output (decode)", COL.driver], ["Prefill", COL.strata]], minSpan: 10, yFmt: v => fmt(v, 0) },
  { id: "temp", keys: [["temp", COL.amber], ["cpuT", COL.strata]],
    legend: [["GPU °C", COL.amber], ["CPU °C", COL.strata]], minSpan: 10, yFmt: v => fmt(v, 0) + "°" },
  { id: "vram", keys: [["vramD", COL.driver], ["vramS", COL.strata]],
    legend: [["driver", COL.driver], ["Strata", COL.strata]], minSpan: 1, yFmt: v => fmt(v, 1) + " GiB" },
  { id: "mem", keys: [["ramU", COL.strata], ["ramT", COL.dim]],
    legend: [["used", COL.strata], ["total", COL.dim]], minSpan: 2, yFmt: v => fmt(v, 1) + " GiB" },
];

async function seed(rangeSec) {
  for (const k of Object.keys(H)) H[k].length = 0;
  for (const k of Object.keys(TPS)) TPS[k].length = 0;
  let rows = [];
  try {
    rows = await (await fetch(`/api/history?range=${rangeSec}&limit=20000`)).json();
    seedLen = rows.length;
  } catch (e) { /* история недоступна */ }
  if (rows.length) {
    const stride = Math.max(1, Math.floor(rows.length / MAX_POINTS));
    for (let i = 0; i < rows.length; i += stride) {
      const r = rows[i];
      push(r.ts, {
        loadD: r.gpu_load_driver, loadS: r.gpu_load_strata, cpu: r.cpu_load,
        pwr: r.gpu_power,
        temp: r.gpu_temp, cpuT: r.cpu_temp, cpuPwr: r.cpu_power_w,
        vramD: r.vram_used_driver != null ? r.vram_used_driver / GIB : null,
        vramS: r.vram_used_strata != null ? r.vram_used_strata / GIB : null,
        ramU: r.ram_used, ramT: r.ram_total,
      });
    }
  }
  // TPS: непрерывная серия — активные секунды реальные, простои нули (линия не рвётся)
  const ents = [];
  try {
    const reqs = await (await fetch(`/api/requests?range=${rangeSec}`)).json();
    for (const r of reqs) ents.push([r.ts, r.tps, r.prompt_tps]);
  } catch (e) { /* requests недоступны */ }
  const idleStride = Math.max(1, Math.floor(rows.length / MAX_POINTS));
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    const o = r.output_tps, p = r.prompt_tps;
    if ((o != null && o > 0) || (p != null && p > 0)) ents.push([r.ts, o, p]);
    else if (i % idleStride === 0) ents.push([r.ts, 0, 0]);
  }
  ents.sort((a, b) => a[0] - b[0]);
  for (const [t, o, p] of ents) { TPS.t.push(t); TPS.o.push(o); TPS.p.push(p); }
  drawAll();
}

// ---------- отрисовка ----------
function drawTps(cv, def) {
  const { ctx, W, h } = setup(cv, 96);
  ctx.fillStyle = "#8291a8"; ctx.font = "11px monospace";
  if (!TPS.t.length) { ctx.fillText("нет запросов в диапазоне", 8, h / 2); return; }
  const vals = TPS.o.concat(TPS.p).filter(v => v != null);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (hi - lo < def.minSpan) { const c = (lo + hi) / 2; lo = c - def.minSpan / 2; hi = c + def.minSpan / 2; }
  const pad = (hi - lo) * 0.1; lo -= pad; hi += pad;
  lo = Math.max(lo, 0);
  const span = hi - lo || 1;
  const padL = { l: 34, r: 8, t: 6, b: 14 };
  const ih = h - padL.t - padL.b, iw = W - padL.l - padL.r;
  const Y = v => padL.t + ih - ((v - lo) / span) * ih;
  const tMin = TPS.t[0], tMax = TPS.t[TPS.t.length - 1];
  const X = t => padL.l + (t - tMin) / Math.max(tMax - tMin, 1) * iw;
  ctx.strokeStyle = "#243147"; ctx.fillStyle = "#8291a8"; ctx.font = "10px monospace"; ctx.lineWidth = 1;
  for (let i = 0; i <= 2; i++) {
    const y = padL.t + ih * i / 2;
    ctx.beginPath(); ctx.moveTo(padL.l, y); ctx.lineTo(W - padL.r, y); ctx.stroke();
    ctx.fillText(def.yFmt(hi - span * i / 2), 3, y + 3);
  }
  const line = (arr, color) => {
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
    let started = false;
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i];
      if (v == null) { started = false; continue; }
      const x = X(TPS.t[i]), y = Y(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    }
    ctx.stroke();
    // точки запросов — видны отдельные запуски
    ctx.fillStyle = color;
    for (let i = 0; i < arr.length; i++) if (arr[i] != null) { ctx.beginPath(); ctx.arc(X(TPS.t[i]), Y(arr[i]), 2.2, 0, 7); ctx.fill(); }
  };
  line(TPS.o, COL.driver); line(TPS.p, COL.strata);
}

function setup(cv, cssH) {
  const dpr = window.devicePixelRatio > 0 ? window.devicePixelRatio : 1;
  const W = cv.clientWidth || 300;
  cv.width = Math.round(W * dpr);
  cv.height = Math.round(cssH * dpr);
  const ctx = cv.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, cssH);
  return { ctx, W, h: cssH };
}

function draw(def) {
  const cv = $("ch-" + def.id);
  if (def.special === "tps") return drawTps(cv, def);
  const { ctx, W, h } = setup(cv, 96);
  const pad = { l: 34, r: 8, t: 6, b: 14 };
  const iw = W - pad.l - pad.r, ih = h - pad.t - pad.b;
  let lo, hi;
  if (def.fixed) { [lo, hi] = def.fixed; }
  else {
    const vals = [];
    for (const [k] of def.keys) for (const v of H[k]) if (v != null) vals.push(v);
    if (!vals.length) { lo = 0; hi = 1; }
    else {
      lo = Math.min(...vals); hi = Math.max(...vals);
      if (hi - lo < def.minSpan) { const c = (lo + hi) / 2; lo = c - def.minSpan / 2; hi = c + def.minSpan / 2; }
      const p = (hi - lo) * 0.1; lo -= p; hi += p;
      lo = Math.max(lo, 0);  // скорость/нагрузка/температура не бывают отрицательными
    }
  }
  const span = hi - lo || 1;
  const Y = v => pad.t + ih - ((v - lo) / span) * ih;
  const tMin = H.t[0] || 0, tMax = H.t[H.t.length - 1] || 1;
  const X = t => pad.l + (t - tMin) / Math.max(tMax - tMin, 1) * iw;
  ctx.strokeStyle = "#243147"; ctx.fillStyle = "#8291a8";
  ctx.font = "10px monospace"; ctx.lineWidth = 1;
  for (let i = 0; i <= 2; i++) {
    const y = pad.t + ih * i / 2;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    ctx.fillText(def.yFmt(hi - span * i / 2), 3, y + 3);
  }
  if (H.t.length > 1) {
    ctx.fillText(new Date(tMax * 1000).toLocaleTimeString(), W - pad.r - 56, h - 3);
  }
  for (const [k, color] of def.keys) {
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
    let started = false;
    for (let i = 0; i < H[k].length; i++) {
      const v = H[k][i];
      if (v == null) { started = false; continue; }
      const x = X(H.t[i]), y = Y(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
}
function drawAll() { for (const d of CHARTS) draw(d); }

// ---------- рендер ----------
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
  const vFree = (vUsed != null && g.vram_total != null) ? g.vram_total / GIB - vUsed : null;
  const ok = s.ok && !s.stale;

  $("cards").innerHTML = [
    card("GPU Load", fmt(g.gpu_busy_pct, 0), "%", `Strata ${fmt(s.load_pct, 0)}%`, "fast"),
    card("CPU Load", fmt(c.load_pct, 0), "%", `${fmt(c.freq_mhz, 0)} MHz`, "fast"),
    card("Output TPS", ok ? fmt(s.output_tps, 1) : "N/A", "tok/s", ok ? "фаза: " + (s.phase || "—") : "источник N/A", "fast"),
    card("Prefill TPS", ok ? fmt(s.prompt_tps, 1) : "N/A", "tok/s", "prompt processing", "fast"),
    card("GPU Power", fmt(g.power_w, 0), "W", `limit ${fmt(g.power_limit_w, 0)} W`, "slow"),
    card("GPU Temp", fmt(g.temp_c, 0), "°C", g.temp_c >= 70 ? "нагрев" : "норма", g.temp_c >= 80 ? "crit" : g.temp_c >= 70 ? "warn" : "slow"),
  ].join("");

  $("ro-load").textContent = `${fmt(g.gpu_busy_pct, 0)}% / ${fmt(s.load_pct, 0)}%`;
  $("ro-pwr").textContent = `GPU ${fmt(g.power_w, 0)} W · CPU ${fmt((d.rapl || {}).cpu_power_w, 0)} W · System (estimated) ${fmt((d.rapl || {}).sys_est_w, 0)} W ×${fmt((d.rapl || {}).factor, 2)}`;
  const tstat = arr => {
    const v = arr.filter(x => x != null);
    if (!v.length) return null;
    const avg = v.reduce((a, b) => a + b, 0) / v.length;
    return { avg, min: Math.min(...v), max: Math.max(...v) };
  };
  const ds = tstat(TPS.o), ps = tstat(TPS.p);
  const fs = (st, d) => st ? `avg ${fmt(st.avg, d)} · min ${fmt(st.min, d)} · max ${fmt(st.max, d)}` : "N/A";
  $("ro-tps").textContent = `decode ${fs(ds, 1)} · prefill ${fs(ps, 1)}`;
  $("ro-temp").textContent = `${fmt(g.temp_c, 0)} °C`;
  $("ro-vram").textContent = `${fmt(vUsed, 2)} / free ${fmt(vFree, 2)} GiB`;
  $("ro-mem").textContent = `${fmt(m.ram_used, 1)} / ${fmt(m.ram_total, 1)} GiB`;

  for (const def of CHARTS) {
    $("lg-" + def.id).innerHTML = def.legend.map(([n, col]) =>
      `<span class="item"><span class="swatch" style="background:${col}"></span>${n}</span>`).join("");
  }

  const sys = [
    ["Disk", `${fmt(dk.read_mbs, 1)}/${fmt(dk.write_mbs, 1)} MB/s`, ""],
    ["Net", `${fmt(nt.rx_mbs, 2)}/${fmt(nt.tx_mbs, 2)} MB/s`, ""],
    ["Swap", `${fmt(m.swap_used, 1)}/${fmt(m.swap_total, 1)} GiB`, ""],
    ["RAM free", `${fmt(m.ram_available, 1)} GiB`, ""],
    ["Uptime", d.uptime != null ? fmt(d.uptime / 3600, 1) + " h" : "N/A", ""],
    ["Engine", s.engine_status || "N/A", ""],
    ["Queue", s.queue ? `${s.queue.running}/${s.queue.waiting}` : "N/A", ""],
    ["Ctx", s.ctx_used != null && s.ctx_max ? `${fmt(s.ctx_used, 0)}/${fmt(s.ctx_max, 0)}` : "N/A", ""],
    ["Estimated Energy", (d.rapl || {}).energy_wh != null ? fmt(d.rapl.energy_wh, 1) + " Wh" : "N/A", ""],
  ];
  $("sys-row").innerHTML = sys.map(([k, v]) =>
    `<div class="sysitem"><span class="k">${k}</span><span class="v">${v}</span></div>`).join("");

  const st = $("pill-strata");
  st.textContent = !s.ok ? "Strata N/A" : s.stale ? "Strata stale" : "Strata ok";
  st.className = "pill " + (!s.ok ? "bad" : s.stale ? "warn" : "ok");
  $("pill-updated").textContent = new Date().toLocaleTimeString();
}

async function tick() {
  if (busy) return;
  busy = true;
  try {
    const d = await (await fetch("/api/current")).json();
    render(d);
    push(d.ts, fromCurrent(d));
    const s = d.strata || {};
    if (s.ok && !s.stale && s.output_tps != null) {
      TPS.t.push(d.ts); TPS.o.push(s.output_tps); TPS.p.push(s.prompt_tps);
      for (const k of Object.keys(TPS)) if (TPS[k].length > MAX_POINTS) TPS[k].shift();
    }
    drawAll();
  } catch (e) {
    const st = $("pill-strata"); st.textContent = "offline"; st.className = "pill bad";
  } finally { busy = false; }
}

$("ranges").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  rangeSec = parseInt(b.dataset.range, 10);
  for (const x of $("ranges").children) x.classList.toggle("on", x === b);
  seed(rangeSec);
});

for (const x of $("ranges").children) x.classList.toggle("on", parseInt(x.dataset.range, 10) === rangeSec);
seed(rangeSec).then(() => { tick(); setInterval(tick, 1000); });
window.addEventListener("resize", drawAll);