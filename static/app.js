// app.js — итерация 1: карточки + график VRAM/GPU load, poll 1 Hz.
const HIST_MAX = 900; // ~15 мин при 1 Гц
const hist = { t: [], vramUsed: [], vramStrata: [], gpuLoad: [] };

const $ = id => document.getElementById(id);
const fmt = (v, d = 1) => v == null ? "N/A" : Number(v).toFixed(d);

function card(label, value, unit, sub, cls) {
  return `<div class="card ${cls || ""}">
    <div class="label">${label}</div>
    <div class="value">${value}<span class="unit">${unit}</span></div>
    <div class="sub">${sub || ""}</div></div>`;
}

function renderCards(d) {
  const g = (d.gpus && d.gpus[0]) || {};
  const s = d.strata || {};
  const m = d.mem || {};
  const c = d.cpu || {};
  const vramUsedGiB = g.vram_used != null ? (g.vram_used / 2 ** 30) : null;
  const vramTotalGiB = g.vram_total != null ? (g.vram_total / 2 ** 30) : null;
  const load = g.gpu_busy_pct;
  const loadCls = load == null ? "" : load > 95 ? "warn" : "";
  const tempCls = g.temp_c == null ? "" : g.temp_c >= 80 ? "crit" : g.temp_c >= 70 ? "warn" : "";
  $("cards").innerHTML = [
    card("GPU Load", fmt(load, 0), "%", `driver · Strata ${fmt(s.load_pct, 0)}%`, loadCls),
    card("VRAM", fmt(vramUsedGiB, 2), "GiB",
      `driver free ${fmt(vramTotalGiB != null && vramUsedGiB != null ? vramTotalGiB - vramUsedGiB : null, 2)} · Strata ${fmt(s.mem_used_gb, 2)} GB`, ""),
    card("GPU Temp", fmt(g.temp_c, 0), "°C", `hwmon${g.hwmon ? "" : " · N/A"}`, tempCls),
    card("Power", fmt(g.power_w, 0), "W", `limit ${fmt(g.power_limit_w, 0)} W`, ""),
    card("CPU", fmt(c.load_pct, 0), "%", `${fmt(c.freq_mhz, 0)} MHz · ${fmt(c.temp_c, 0)}°C`, ""),
    card("RAM", fmt(m.ram_used, 1), "GiB", `из ${fmt(m.ram_total, 1)} GiB`, ""),
  ].join("");
  $("server-state").textContent = d.strata && d.strata.ok ? "источники OK" : "Strata N/A";
  $("server-state").className = "badge " + (d.strata && d.strata.ok ? "ok" : "bad");
  $("updated").textContent = new Date().toLocaleTimeString();
}

function push(d) {
  const g = (d.gpus && d.gpus[0]) || {};
  const s = d.strata || {};
  hist.t.push(Date.now() / 1000);
  hist.vramUsed.push(g.vram_used != null ? g.vram_used / 2 ** 30 : null);
  hist.vramStrata.push(s.mem_used_gb != null ? s.mem_used_gb * 7.45058 : null); // GB -> GiB
  hist.gpuLoad.push(g.gpu_busy_pct);
  for (const k of Object.keys(hist)) if (hist[k].length > HIST_MAX) hist[k].shift();
}

function drawChart() {
  const cv = $("chart"), ctx = cv.getContext("2d");
  const CSSH = 260; // фиксированная высота в CSS (см. style.css)
  const W = cv.clientWidth || 800;
  // backing store задаётся явно и НЕ читается обратно — иначе экспоненциальный рост
  cv.width = Math.round(W * devicePixelRatio);
  cv.height = Math.round(CSSH * devicePixelRatio);
  ctx.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0); // без накопления
  ctx.clearRect(0, 0, W, CSSH);
  const pad = { l: 48, r: 12, t: 22, b: 20 };
  const iw = W - pad.l - pad.r, ih = CSSH - pad.t - pad.b;
  const tMin = hist.t[0] || 0, tMax = hist.t[hist.t.length - 1] || 1;
  const X = t => pad.l + (t - tMin) / Math.max(tMax - tMin, 1) * iw;
  // шкала VRAM: 0..max(наблюдённое)*1.15, минимум 8 GiB
  const peak = hist.vramUsed.reduce((m, v) => v != null && v > m ? v : m, 0);
  const vTotal = Math.max(peak * 1.15, 8);
  const Yv = v => pad.t + ih - (v / vTotal) * ih;
  const Yl = v => pad.t + ih - (Math.min(v, 100) / 100) * ih;
  // сетка + подписи
  ctx.strokeStyle = "#243147"; ctx.fillStyle = "#7f8ea3";
  ctx.font = "11px monospace"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + ih * i / 4;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    ctx.fillText(fmt(vTotal * (1 - i / 4), 1) + " GiB", 4, y + 4);
  }
  // временные метки
  if (hist.t.length > 1) {
    ctx.fillText(new Date(tMax * 1000).toLocaleTimeString(), W - pad.r - 60, CSSH - 6);
    ctx.fillText(new Date(tMin * 1000).toLocaleTimeString(), pad.l + 2, CSSH - 6);
  }
  function line(arr, Y, color, width) {
    ctx.strokeStyle = color; ctx.lineWidth = width || 1.6; ctx.beginPath();
    let started = false;
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i];
      if (v == null) { started = false; continue; }
      const x = X(hist.t[i]), y = Y(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
  line(hist.gpuLoad, Yl, "#e8b34b", 1.2);
  line(hist.vramUsed, Yv, "#39d0d8", 2);
  line(hist.vramStrata, Yv, "#5aa7f0", 1.4);
  // легенда сверху, вне графика
  ctx.font = "12px monospace";
  const legend = [["VRAM driver", "#39d0d8"], ["VRAM Strata", "#5aa7f0"], ["GPU load %", "#e8b34b"]];
  let lx = pad.l + 6;
  for (const [name, color] of legend) {
    ctx.fillStyle = color; ctx.fillRect(lx, 8, 10, 3);
    ctx.fillStyle = "#7f8ea3"; ctx.fillText(name, lx + 14, 12);
    lx += ctx.measureText(name).width + 40;
  }
}

async function refresh() {
  try {
    const d = await (await fetch("/api/current")).json();
    renderCards(d); push(d); drawChart();
    $("db-state").textContent = "DB";
  } catch (e) {
    $("server-state").textContent = "offline";
    $("server-state").className = "badge bad";
  }
}
refresh();
setInterval(refresh, 1000);
window.addEventListener("resize", drawChart);