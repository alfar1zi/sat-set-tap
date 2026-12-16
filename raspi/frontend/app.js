/* Sat Set Tap — dashboard operasi acara
   Data langsung dari WebSocket /ws (snapshot tiap detik).
   Semua angka berasal dari Redis lewat backend; tidak ada angka karangan.

   Waktu: backend mengirim epoch-ms (ts_ms / labels_ms). Semua tampilan
   waktu diformat ke timezone perangkat pengguna (Windows/Linux/macOS). */

(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const all = (sel, root = document) => [...root.querySelectorAll(sel)];

  const HIST = 30;
  const hist = {
    ok: [], no: [], retry: [], exit: [],
    at: [], full: [], latLabels: [], latAvg: [], latMax: [],
  };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

  const icon = (name, cls = "") =>
    `<svg class="ico${cls ? " " + cls : ""}" aria-hidden="true"><use href="/icons.svg#i-${name}"></use></svg>`;

  const rootCss = getComputedStyle(document.documentElement);
  const cssVar = (name) => rootCss.getPropertyValue(name).trim();
  const C = {
    mint: cssVar("--mint") || "#57E3A1",
    rose: cssVar("--rose") || "#FF7181",
    violet: cssVar("--violet") || "#B49CFF",
    violetDeep: cssVar("--violet-deep") || "#6E5BD6",
    amber: cssVar("--amber") || "#F7C65A",
    accent: cssVar("--accent") || "#FF7A1A",
    axis: cssVar("--ink-3") || "#7B7B87",
  };
  const FONT_UI = '"SF Pro Display","SF Pro Text",-apple-system,BlinkMacSystemFont,"Inter",sans-serif';
  const FONT_MONO = '"SF Mono","JetBrains Mono",ui-monospace,monospace';

  function alpha(hex, a) {
    const h = String(hex).trim().replace("#", "");
    if (h.length !== 6) return `rgba(255,255,255,${a})`;
    const n = parseInt(h, 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }

  const pad = (n) => String(n).padStart(2, "0");
  const clock = (d = new Date()) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const gidNum = (k) => String(k ?? "").replace(/^gate_/, "");

  // ── waktu: epoch ms → waktu lokal device ──
  function parseServerTs(s) {
    if (!s) return null;
    let str = String(s).trim().replace(" ", "T");
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(str)) str += "+07:00";
    const d = new Date(str);
    return isNaN(d) ? null : d.getTime();
  }
  function eventMs(e) {
    if (!e) return null;
    if (e.ts_ms !== undefined && e.ts_ms !== null && !isNaN(Number(e.ts_ms))) return Number(e.ts_ms);
    return parseServerTs(e.timestamp || e.server_timestamp || e.last_heartbeat);
  }
  function fmtMs(ms, withMs, withDate) {
    if (ms === null || ms === undefined || isNaN(Number(ms))) return "—";
    const d = new Date(Number(ms));
    const t = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` +
      (withMs ? "." + String(d.getMilliseconds()).padStart(3, "0") : "");
    if (!withDate) return t;
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${t}`;
  }
  const tzName = (() => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "lokal"; }
    catch (_) { return "lokal"; }
  })();

  // ── canvas helpers ──
  function fitCanvas(cv) {
    const r = cv.getBoundingClientRect();
    if (!r.width || !r.height) return { ctx: null, w: 0, h: 0 };
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const W = Math.max(1, Math.round(r.width * dpr));
    const H = Math.max(1, Math.round(r.height * dpr));
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, r.width, r.height);
    return { ctx, w: r.width, h: r.height };
  }

  function niceMax(v) {
    if (!isFinite(v) || v <= 0) return 2;
    if (v <= 2) return 2;
    if (v <= 4) return 4;
    const pow = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / pow;
    const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
    return step * pow;
  }

  function emptyNote(ctx, w, h, text) {
    ctx.fillStyle = C.axis;
    ctx.font = `500 11.5px ${FONT_UI}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, w / 2, h / 2);
  }

  function drawGrid(ctx, w, h, max, yFmt) {
    const padL = 36, padR = 12, padT = 16, padB = 26;
    const plotW = Math.max(1, w - padL - padR);
    const plotH = Math.max(1, h - padT - padB);
    ctx.font = `500 10px ${FONT_MONO}`;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let g = 0; g <= 2; g++) {
      const v = (max / 2) * g;
      const y = padT + plotH - (v / max) * plotH;
      ctx.strokeStyle = g === 0 ? "rgba(255,255,255,.11)" : "rgba(255,255,255,.055)";
      ctx.lineWidth = 1;
      const yy = Math.round(y) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padL, yy);
      ctx.lineTo(w - padR, yy);
      ctx.stroke();
      ctx.fillStyle = C.axis;
      ctx.fillText(yFmt(v), padL - 8, y);
    }
    return { padL, padR, padT, padB, plotW, plotH };
  }

  function roundTop(ctx, x, y, w, h, r) {
    const rr = Math.max(0, Math.min(r, h, w / 2));
    ctx.beginPath();
    ctx.moveTo(x, y + h);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h);
    ctx.closePath();
  }

  function monotonePath(ctx, pts) {
    if (!pts.length) return;
    const n = pts.length;
    if (n === 1) { ctx.moveTo(pts[0].x, pts[0].y); return; }
    const dx = [], dy = [], m = [];
    for (let i = 0; i < n - 1; i++) {
      dx[i] = pts[i + 1].x - pts[i].x;
      dy[i] = pts[i + 1].y - pts[i].y;
      m[i] = dx[i] === 0 ? 0 : dy[i] / dx[i];
    }
    const t = new Array(n);
    t[0] = m[0]; t[n - 1] = m[n - 2];
    for (let i = 1; i < n - 1; i++) {
      if (m[i - 1] * m[i] <= 0) t[i] = 0;
      else {
        const w1 = 2 * dx[i] + dx[i - 1];
        const w2 = dx[i] + 2 * dx[i - 1];
        t[i] = (w1 + w2) / (w1 / m[i - 1] + w2 / m[i]);
      }
    }
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 0; i < n - 1; i++) {
      const x1 = pts[i].x + dx[i] / 3;
      const y1 = pts[i].y + t[i] * dx[i] / 3;
      const x2 = pts[i + 1].x - dx[i] / 3;
      const y2 = pts[i + 1].y - t[i + 1] * dx[i] / 3;
      ctx.bezierCurveTo(x1, y1, x2, y2, pts[i + 1].x, pts[i + 1].y);
    }
  }

  function xTicks(n, plotW) {
    if (n <= 2) return [...Array(n).keys()];
    const count = Math.min(6, Math.max(2, Math.floor(plotW / 72)));
    const out = [0];
    for (let k = 1; k < count - 1; k++) out.push(Math.round(k * (n - 1) / (count - 1)));
    out.push(n - 1);
    return [...new Set(out)].sort((a, b) => a - b);
  }

  // ── tooltip chart ──
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  document.body.appendChild(tip);

  function hideTip() { tip.hidden = true; }

  function showTip(ev, rows) {
    tip.innerHTML = rows.map(([k, v, header]) =>
      header
        ? `<span class="tip-b">${esc(k)}</span>`
        : `<span>${esc(k)}</span><b>${esc(v)}</b>`).join("");
    tip.hidden = false;
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    const left = Math.min(window.innerWidth - tw - 12, Math.max(8, ev.clientX + 14));
    const top = Math.max(8, ev.clientY - th - 14);
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  function bindHover(cv, geom, rowsFor) {
    if (!cv) return;
    cv.onmousemove = (ev) => {
      if (!geom) return;
      const r = cv.getBoundingClientRect();
      const x = ev.clientX - r.left;
      const i = Math.floor((x - geom.padL) / geom.slot);
      if (i < 0 || i >= geom.n) { hideTip(); return; }
      const rows = rowsFor(i);
      if (!rows) { hideTip(); return; }
      showTip(ev, rows);
    };
    cv.onmouseleave = hideTip;
  }

  // ── chart tap per menit ──
  function drawTapChart() {
    const cv = $("c-tap");
    if (!cv) return null;
    const { ctx, w, h } = fitCanvas(cv);
    if (!ctx || !w || !h) return null;
    const n = hist.at.length;
    const sum = hist.ok.reduce((a, b) => a + (b || 0), 0) +
      hist.no.reduce((a, b) => a + (b || 0), 0) +
      hist.retry.reduce((a, b) => a + (b || 0), 0);
    if (!n || sum === 0) {
      emptyNote(ctx, w, h, "Belum ada tap pada 30 menit terakhir");
      return null;
    }

    const max = niceMax(Math.max(1, ...hist.ok, ...hist.no, ...hist.retry));
    const g = drawGrid(ctx, w, h, max, (v) => String(Math.round(v)));
    const slot = g.plotW / n;
    const xAt = (i) => g.padL + slot * (i + 0.5);
    const yAt = (v) => g.padT + g.plotH - (v / max) * g.plotH;

    // Ditolak: bar vertikal tipis
    const bw = Math.max(3, Math.min(12, slot * 0.34));
    ctx.fillStyle = alpha(C.rose, 0.82);
    for (let i = 0; i < n; i++) {
      const v = hist.no[i] || 0;
      if (v <= 0) continue;
      const hh = (v / max) * g.plotH;
      roundTop(ctx, xAt(i) - bw / 2, yAt(v), bw, hh, 3);
      ctx.fill();
    }

    // Diterima: area + garis halus (monotone cubic, tanpa overshoot)
    const pts = hist.ok.map((v, i) => ({ x: xAt(i), y: yAt(v || 0) }));
    const baseY = g.padT + g.plotH;
    if (pts.length > 1) {
      ctx.save();
      ctx.beginPath();
      monotonePath(ctx, pts);
      ctx.lineTo(pts[pts.length - 1].x, baseY);
      ctx.lineTo(pts[0].x, baseY);
      ctx.closePath();
      const grad = ctx.createLinearGradient(0, g.padT, 0, baseY);
      grad.addColorStop(0, alpha(C.mint, 0.22));
      grad.addColorStop(1, alpha(C.mint, 0));
      ctx.fillStyle = grad;
      ctx.fill();
      ctx.restore();

      ctx.beginPath();
      monotonePath(ctx, pts);
      ctx.strokeStyle = C.mint;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.stroke();

      if (n <= 12) {
        for (const p of pts) {
          ctx.beginPath();
          ctx.arc(p.x, p.y, 2.6, 0, Math.PI * 2);
          ctx.fillStyle = C.mint;
          ctx.fill();
          ctx.strokeStyle = "#121216";
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      }
    } else if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(pts[0].x, pts[0].y, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = C.mint;
      ctx.fill();
    }

    // label sumbu-x (tanpa tumpang tindih)
    const idxs = xTicks(n, g.plotW);
    ctx.font = `500 10px ${FONT_MONO}`;
    ctx.fillStyle = C.axis;
    ctx.textBaseline = "top";
    idxs.forEach((idx, pos) => {
      const label = hist.at[idx] || "";
      let x = xAt(idx);
      let align = "center";
      if (idxs.length > 1 && pos === 0) { x = g.padL; align = "left"; }
      else if (idxs.length > 1 && pos === idxs.length - 1) { x = w - g.padR; align = "right"; }
      ctx.textAlign = align;
      ctx.fillText(label, x, g.padT + g.plotH + 9);
    });

    return {
      n, slot, padL: g.padL, padT: g.padT, plotH: g.plotH,
      rows: (i) => [
        [`${hist.full[i] || hist.at[i]} (${tzName})`, null, true],
        ["Diterima", hist.ok[i] || 0],
        ["Ditolak", hist.no[i] || 0],
        ["Retry", hist.retry[i] || 0],
        ["Keluar", hist.exit[i] || 0],
      ],
    };
  }

  // ── chart latensi per gate ──
  function drawLatencyChart() {
    const cv = $("c-lat");
    if (!cv) return null;
    const { ctx, w, h } = fitCanvas(cv);
    if (!ctx || !w || !h) return null;
    const n = hist.latLabels.length;
    const top = Math.max(0, ...hist.latAvg, ...hist.latMax);
    if (!n || top <= 0) {
      emptyNote(ctx, w, h, n ? "Belum ada sampel latensi" : "Belum ada gate");
      return null;
    }

    const max = niceMax(top);
    const g = drawGrid(ctx, w, h, max, (v) =>
      v >= 1000 ? (v / 1000).toFixed(1).replace(".", ",") + "s" : Math.round(v) + "ms");
    const slot = g.plotW / n;
    const groupW = Math.min(64, slot * 0.48);
    const barW = Math.max(6, Math.min(18, groupW / 2 - 3));
    const gap = 4;

    for (let i = 0; i < n; i++) {
      const center = g.padL + slot * (i + 0.5);
      const va = hist.latAvg[i] || 0;
      const vm = hist.latMax[i] || 0;
      const drawBar = (x, v, color) => {
        if (v <= 0) return;
        const hh = (v / max) * g.plotH;
        roundTop(ctx, x, g.padT + g.plotH - hh, barW, hh, 4);
        ctx.fillStyle = color;
        ctx.fill();
      };
      drawBar(center - barW - gap / 2, va, C.violet);
      drawBar(center + gap / 2, vm, alpha(C.violet, 0.38));

      if (n <= 8) {
        ctx.font = `500 10px ${FONT_MONO}`;
        ctx.fillStyle = C.axis;
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        ctx.fillText(hist.latLabels[i], center, g.padT + g.plotH + 9);
      }
    }

    return {
      n, slot, padL: g.padL, padT: g.padT, plotH: g.plotH,
      rows: (i) => [
        [`${hist.latLabels[i] || "Gate"} · latensi proses`, null, true],
        ["Rata-rata", (hist.latAvg[i] || 0) + " ms"],
        ["Maks", (hist.latMax[i] || 0) + " ms"],
      ],
    };
  }

  // ── render chart ──
  function renderCharts() {
    const cvTap = $("c-tap"), cvLat = $("c-lat");
    if (!cvTap || !cvLat) return;

    const gTap = drawTapChart();
    bindHover(cvTap, gTap, gTap ? gTap.rows : null);
    if (!gTap) hideTip();

    const gLat = drawLatencyChart();
    bindHover(cvLat, gLat, gLat ? gLat.rows : null);

    const tapStat = $("tap-stat");
    if (tapStat) {
      const ok = hist.ok.reduce((a, b) => a + (b || 0), 0);
      const no = hist.no.reduce((a, b) => a + (b || 0), 0);
      tapStat.textContent = `${ok} masuk · ${no} ditolak`;
    }
    const latStat = $("lat-stat");
    if (latStat) latStat.textContent = hist.latLabels.length ? `${hist.latLabels.length} gate` : "—";
  }

  // ── render hero ──
  function renderHero(d) {
    const q = d.quota || {};
    const s = d.stats || {};
    const reg = q.registered ?? 0;
    const ent = q.entered ?? 0;
    const pct = reg ? Math.round((ent / reg) * 100) : 0;

    $("hero-in").textContent = ent;
    $("hero-reg").textContent = reg;
    $("hero-pct").textContent = pct + "%";
    $("hero-left").textContent = q.not_entered ?? 0;
    $("hero-tap").textContent = s.total_tap ?? 0;
    $("hero-out").textContent = s.total_exit ?? 0;
    $("hero-on").textContent = s.online_gates ?? 0;
    $("hero-gt").textContent = Object.keys(s.gates || {}).length;
    $("hero-bar").style.width = reg ? Math.min(100, Math.max(0, pct)) + "%" : "0%";
  }

  // ── log tap ──
  const TAGS = {
    allowed:                ["ok",   "check-circle",     "Masuk"],
    exit:                   ["info", "arrow-right",      "Keluar"],
    exit_unknown:           ["dup",  "arrow-right",      "Keluar asing"],
    denied_token_empty:     ["no",   "xmark-circle",     "Kuota habis"],
    denied_unregistered:    ["no",   "xmark-circle",     "Kartu belum terdaftar"],
    denied_locked:          ["lock", "lock",             "Gate terkunci"],
    denied_wrong_direction: ["no",   "xmark-circle",     "Arah gate salah"],
    duplicate:              ["dup",  "clock",            "Retry"],
  };

  function buildRows(log, query) {
    const q = (query || "").toLowerCase();
    return (log || []).filter((e) => !q || [e.ktp_uid, e.gate_id, e.status, e.command, e.name]
      .join(" ").toLowerCase().includes(q));
  }

  function renderLog(log) {
    [["q-log", "log-body", "log-count"],
     ["q-log-full", "log-body-full", "log-count-full"]].forEach(([qi, bi, ci]) => {
      const input = $(qi);
      if (!input) return;
      const rows = buildRows(log, input.value);
      $(ci).textContent = `${rows.length} kejadian`;
      const body = $(bi);
      if (!body) return;
      if (!rows.length) {
        body.innerHTML = `<tr class="empty-row"><td colspan="7">Belum ada tap.</td></tr>`;
        return;
      }
      const html = rows.slice(0, 300).map((e) => {
        const [cls, ic, label] = TAGS[e.status] || ["dup", "clock", e.status || "—"];
        const rssi = (e.rssi !== undefined && e.rssi !== null && e.rssi !== 0) ? e.rssi : "—";
        const lat = (e.latency_ms !== undefined && e.latency_ms !== null) ? e.latency_ms + " ms" : "—";
        const ms = eventMs(e);
        const quota = (e.token_left !== undefined && e.token_left !== null) ? e.token_left : "—";
        return `<tr>
          <td class="mono" title="${esc(fmtMs(ms, true, true))}">${esc(fmtMs(ms, true, false))}</td>
          <td class="mono strong">${esc(e.ktp_uid || "—")}</td>
          <td>Gate ${esc(gidNum(e.gate_id ?? "—"))}</td>
          <td><span class="tag ${cls}">${icon(ic)}<span>${esc(label)}</span></span>${e.manual ? ' <span class="tag dup">manual</span>' : ""}</td>
          <td class="mono">${esc(quota)}</td>
          <td class="mono">${esc(lat)}</td>
          <td class="mono">${esc(rssi)}</td>
        </tr>`;
      }).join("");
      body.innerHTML = html;

      // Ringkasan: tampilkan 8 baris utuh (hindari baris terpotong di batas
      // scroll). Jangan ukur saat view tersembunyi — rect = 0.
      if (bi === "log-body") {
        const wrap = body.closest(".table-wrap");
        const th = wrap && wrap.querySelector("thead");
        const first = body.querySelector("tr");
        if (wrap && th && first) {
          const thH = th.getBoundingClientRect().height;
          const rowH = first.getBoundingClientRect().height;
          if (thH > 0 && rowH > 0) {
            wrap.style.maxHeight = Math.round(thH + rowH * 8 + 1) + "px";
          }
        }
      }
    });
  }

  // ── gate ──
  function gateState(g) {
    const locked = g.locked === true;
    const readerBad = g.online && g.reader_ok === false;
    if (locked) return { dot: "lock", cls: "lock", icon: "lock", label: "Terkunci" };
    if (readerBad) return { dot: "off", cls: "no", icon: "warning-triangle", label: "Reader mati" };
    if (g.online) return { dot: "on", cls: "ok", icon: "check-circle", label: "Online" };
    return { dot: "off", cls: "dup", icon: "wifi-off", label: "Offline" };
  }

  function renderGates(d) {
    const gates = d.stats?.gates || {};
    const net = d.network || {};
    const ids = Object.keys(gates).sort((a, b) => Number(gidNum(a)) - Number(gidNum(b)));
    const sumTxt = `${ids.length} gate`;
    if ($("ov-gate-sum")) $("ov-gate-sum").textContent = sumTxt;
    if ($("gate-sum")) $("gate-sum").textContent = sumTxt;

    const ovList = $("ov-gate-list");
    if (ovList) {
      if (!ids.length) {
        ovList.innerHTML = `<p class="muted pad">Belum ada gate. Nyalakan gate node.</p>`;
      } else {
        ovList.innerHTML = ids.map((id) => {
          const g = gates[id] || {};
          const n = net[id] || net[`gate_${gidNum(id)}`] || {};
          const st = gateState(g);
          const lat = (n.latency && n.latency.avg > 0) ? Math.round(n.latency.avg) + " ms" : "—";
          const rssi = (n.rssi && n.rssi.current) ? n.rssi.current + " dBm" : "—";
          const hbMs = g.last_heartbeat_ms ?? parseServerTs(g.last_heartbeat || g.last_seen);
          const meta = [
            `${g.total_tap ?? 0} tap`,
            `latensi ${lat}`,
            `RSSI ${rssi}`,
            hbMs ? fmtMs(hbMs, false, false) : "belum ada heartbeat",
          ].map(esc).join('<span class="sep">·</span>');
          return `<div class="gate-row">
            <div class="gate-row-top">
              <span class="gate-name"><i class="gate-dot ${st.dot}"></i>Gate ${esc(gidNum(id))}</span>
              <span class="tag ${st.cls}">${icon(st.icon)}<span>${esc(st.label)}</span></span>
            </div>
            <div class="gate-row-meta">${meta}</div>
          </div>`;
        }).join("");
      }
    }

    const grid = $("gate-grid");
    if (grid) {
      if (!ids.length) {
        grid.innerHTML = `<p class="muted pad">Belum ada gate. Nyalakan gate node.</p>`;
      } else {
        grid.innerHTML = ids.map((id) => {
          const g = gates[id] || {};
          const n = net[id] || net[`gate_${gidNum(id)}`] || {};
          const st = gateState(g);
          const latAvg = (n.latency && n.latency.avg > 0) ? Math.round(n.latency.avg) + " ms" : "—";
          const latMax = (n.latency && n.latency.max > 0) ? Math.round(n.latency.max) + " ms" : "—";
          const rssi = (n.rssi && n.rssi.current) ? n.rssi.current + " dBm" : "—";
          const reader = g.online ? (g.reader_ok === false ? "Mati" : "OK") : "—";
          const hbMs = g.last_heartbeat_ms ?? parseServerTs(g.last_heartbeat);
          const lsMs = g.last_seen_ms ?? parseServerTs(g.last_seen);
          return `<article class="gate-card">
            <header class="gate-card-head">
              <span class="gate-card-title">${icon("antenna-signal")}Gate ${esc(gidNum(id))}</span>
              <span class="tag ${st.cls}">${icon(st.icon)}<span>${esc(st.label)}</span></span>
            </header>
            <div class="gate-metrics">
              <div class="gate-metric"><span class="kpi-lbl">Total tap</span><b>${esc(g.total_tap ?? 0)}</b></div>
              <div class="gate-metric"><span class="kpi-lbl">Latensi rata-rata</span><b>${esc(latAvg)}</b></div>
              <div class="gate-metric"><span class="kpi-lbl">Latensi maks</span><b>${esc(latMax)}</b></div>
              <div class="gate-metric"><span class="kpi-lbl">RSSI</span><b>${esc(rssi)}</b></div>
              <div class="gate-metric"><span class="kpi-lbl">Reader</span><b class="small">${esc(reader)}</b></div>
              <div class="gate-metric"><span class="kpi-lbl">Tap terakhir</span><b class="small">${esc(lsMs ? fmtMs(lsMs, false, false) : "—")}</b></div>
            </div>
            <footer class="gate-card-foot">
              <span>Heartbeat ${esc(hbMs ? fmtMs(hbMs, false, false) : "—")}</span>
              <span>Gate ${esc(gidNum(id))}</span>
            </footer>
          </article>`;
        }).join("");
      }
    }
  }

  // ── keamanan ──
  function anomalyRow(a) {
    const ms = eventMs(a);
    const sev = String(a.severity || "").toLowerCase();
    const high = sev === "high" || sev === "critical";
    const name = a.type || a.kind || "anomali";
    return `<li class="anom-item">
      ${icon("shield-alert")}
      <b>${esc(name)}</b>
      <span>gate ${esc(gidNum(a.gate_id ?? "—"))}</span>
      <span class="tag ${high ? "no" : "lock"}">${esc(a.severity || "—")}</span>
      <span class="mono">${esc(fmtMs(ms, false, false))}</span>
      ${a.message ? `<span class="muted">${esc(a.message)}</span>` : ""}
    </li>`;
  }

  function denyRowsHtml(rows, limit, compact) {
    if (!rows.length) return `<li class="muted">Belum ada penolakan.</li>`;
    const max = rows[0].count || 1;
    const list = rows.slice(0, limit || rows.length);
    return list.map((x) => {
      const lastTxt = x.last_ms ? fmtMs(x.last_ms, false, false) : (x.last || "—");
      const label = x.label || x.status || "—";
      return `<li class="deny-item">
        <span class="deny-bar"><span style="width:${Math.round((x.count / max) * 100)}%"></span></span>
        <span class="label">${esc(label)}</span>
        ${compact ? "" : `<span class="muted mono">${esc(lastTxt)}</span>`}
        <span class="cnt">${esc(x.count)}</span>
      </li>`;
    }).join("");
  }

  function renderSecurity(d) {
    const an = d.anomaly || {};
    const list = an.anomalies || [];
    const txt = `${list.length} anomali`;

    const fullBadge = $("anom-badge");
    if (fullBadge) {
      fullBadge.textContent = txt;
      fullBadge.className = "badge " + (list.length ? "warn" : "ok");
    }
    const ovBadge = $("ov-anom-badge");
    if (ovBadge) {
      ovBadge.textContent = txt;
      ovBadge.className = "badge " + (list.length ? "warn" : "ok");
    }

    const fullList = $("anom-list");
    if (fullList) {
      fullList.innerHTML = list.length
        ? list.map(anomalyRow).join("")
        : `<li class="muted">Tidak ada anomali.</li>`;
    }
    const ovList = $("ov-anom-list");
    if (ovList) {
      if (!list.length) {
        ovList.innerHTML = `<li class="muted">Tidak ada anomali aktif.</li>`;
      } else {
        const shown = list.slice(0, 2).map(anomalyRow).join("");
        const more = list.length > 2 ? `<li class="muted">+${list.length - 2} anomali lainnya</li>` : "";
        ovList.innerHTML = shown + more;
      }
    }

    const dr = d.deny_reasons || {};
    const rows = (dr.reasons || []).filter((x) => x.count > 0).sort((a, b) => b.count - a.count);
    const total = rows.reduce((a, x) => a + x.count, 0);
    const win = dr.window_min ?? 5;

    if ($("deny-total")) $("deny-total").textContent = total;
    if ($("deny-window")) $("deny-window").textContent = `${win} menit terakhir`;
    if ($("ov-deny-total")) $("ov-deny-total").textContent = total;
    if ($("ov-deny-window")) $("ov-deny-window").textContent = `${win} menit terakhir`;
    if ($("deny-list")) $("deny-list").innerHTML = denyRowsHtml(rows, rows.length, false);
    if ($("ov-deny-list")) $("ov-deny-list").innerHTML = denyRowsHtml(rows, 3, true);

    const navAnom = $("nav-anom");
    if (navAnom) {
      navAnom.textContent = list.length;
      navAnom.hidden = list.length === 0;
    }
  }

  // ── payload → chart state ──
  function renderChartsFromPayload(d) {
    const an = d.analytics || {};
    const labelsMs = (an.labels_ms || []).map(Number).filter(Number.isFinite).slice(-HIST);
    const n = labelsMs.length;
    hist.at = labelsMs.map((ms) => fmtMs(ms, false, false).slice(0, 5));
    hist.full = labelsMs.map((ms) => fmtMs(ms, false, true).slice(0, 16));
    const tail = (arr) => {
      const a = Array.isArray(arr) ? arr.slice(-n) : [];
      return n ? Array.from({ length: n }, (_, i) => Number(a[i] || 0)) : [];
    };
    hist.ok = tail(an.all_allowed);
    hist.no = tail(an.all_denied);
    hist.retry = tail(an.all_retry);
    hist.exit = tail(an.all_exit);

    const net = d.network || {};
    const keys = Object.keys(net).sort((a, b) => Number(gidNum(a)) - Number(gidNum(b)));
    hist.latLabels = keys.map((k) => `Gate ${gidNum(k)}`);
    hist.latAvg = keys.map((k) => Math.round(Number(net[k]?.latency?.avg || 0)));
    hist.latMax = keys.map((k) => Math.round(Number(net[k]?.latency?.max || 0)));
  }

  // ── alur receiver / transmit (gate:trace) ──
  const STAGE_LABEL = {
    RX: "RX", GATEWAY: "GW", DECISION: "KEPUTUSAN", TX: "TX",
    TX_CMD: "TX CMD", HEARTBEAT: "HB", SERIAL: "SERIAL",
  };

  function traceOrder(a, b) { return (a.ts_ms || 0) - (b.ts_ms || 0); }

  function buildFlows(trace) {
    const groups = new Map();
    const singles = [];
    for (const e of trace || []) {
      if (!e || typeof e !== "object") continue;
      if (e.trace_id) {
        if (!groups.has(e.trace_id)) groups.set(e.trace_id, {
          id: e.trace_id, gate_id: e.gate_id, ktp_uid: e.ktp_uid,
          stages: [], ts: 0,
        });
        const g = groups.get(e.trace_id);
        g.stages.push(e);
        g.ts = Math.max(g.ts, e.ts_ms || 0);
        if (e.gate_id != null) g.gate_id = e.gate_id;
        if (e.ktp_uid) g.ktp_uid = e.ktp_uid;
      } else {
        singles.push({
          id: null, gate_id: e.gate_id, ktp_uid: e.ktp_uid,
          stages: [e], ts: e.ts_ms || 0, single: true,
        });
      }
    }
    const flows = [...groups.values(), ...singles];
    for (const f of flows) {
      f.stages.sort(traceOrder);
      f.summary = summarizeFlow(f);
    }
    flows.sort((a, b) => b.ts - a.ts);
    return flows;
  }

  function summarizeFlow(f) {
    const dec = f.stages.find((s) => s.stage === "DECISION");
    const rx = f.stages.find((s) => s.stage === "RX");
    const tx = f.stages.find((s) => s.stage === "TX" || s.stage === "TX_CMD");
    const hb = f.stages.find((s) => s.stage === "HEARTBEAT");
    const gw = f.stages.find((s) => s.stage === "GATEWAY");
    const ser = f.stages.find((s) => s.stage === "SERIAL");
    const failedStage = f.stages.find((s) => s.ok === false);

    if (dec) {
      const st = dec.status || "";
      const [cls, , label] = TAGS[st] || ["dup", "", st || "Diproses"];
      const outcome = dec.outcome || (st === "allowed" ? "allowed" : "denied");
      let finalLabel = label;
      if (st === "duplicate") finalLabel = `Retry (${dec.original_status === "allowed" ? "Masuk" : "Ditolak"})`;
      if (st === "exit") finalLabel = "Keluar";
      if (st === "exit_unknown") finalLabel = "Keluar asing";
      return {
        cls, label: finalLabel, tap: true,
        fail: outcome === "denied" && !st.startsWith("duplicate") ? true : !!failedStage,
        msg: dec.message || "", latency: dec.latency_ms,
      };
    }
    if (hb) {
      const rf = hb.reader_fail ? "reader gagal" : "reader ok";
      return {
        cls: hb.reader_fail ? "lock" : "dup", label: "Heartbeat",
        tap: false, fail: !!hb.reader_fail,
        msg: `${rf}${hb.locked ? ", terkunci" : ""}`, latency: null,
      };
    }
    if (ser) {
      return {
        cls: ser.ok === false ? "no" : "dup", label: "Serial",
        tap: false, fail: ser.ok === false, msg: ser.message || "", latency: null,
      };
    }
    if (rx && failedStage) {
      return {
        cls: "no", label: "Gagal diterima", tap: true, fail: true,
        msg: rx.error || rx.message || "Paket rusak", latency: null,
      };
    }
    if (rx) {
      return {
        cls: "dup", label: "Diterima (diproses)", tap: true,
        fail: !!(tx && tx.tx_ok === false), msg: rx.message || "", latency: null,
      };
    }
    if (gw) {
      return { cls: "dup", label: "Gateway", tap: false, fail: false, msg: gw.message || "", latency: null };
    }
    return {
      cls: "dup", label: "Lainnya", tap: false, fail: !!failedStage,
      msg: f.stages[0]?.message || "", latency: null,
    };
  }

  function stageClass(s) {
    if (s.stage === "DECISION") {
      const st = s.status || "";
      if (st === "duplicate") return "warn";
      if (st === "allowed" || st === "exit" || st === "exit_unknown") return "ok";
      return "no";
    }
    if (s.stage === "TX" || s.stage === "TX_CMD") return s.tx_ok === false ? "no" : "ok";
    if (s.stage === "GATEWAY") return "sys";
    if (s.stage === "RX") return s.ok === false ? "no" : "ok";
    if (s.stage === "HEARTBEAT") return s.reader_fail ? "no" : "ok";
    if (s.stage === "SERIAL") return s.ok === false ? "no" : "sys";
    if (s.ok === false || s.tx_ok === false) return "no";
    return "ok";
  }

  function stageDetail(s) {
    const parts = [];
    if (s.stage === "RX") {
      if (s.command) parts.push(s.command);
      if (s.hop != null) parts.push(`hop ${s.hop}`);
      if (s.rssi != null && s.rssi !== 0) parts.push(`RSSI ${s.rssi}`);
      if (s.error) parts.push(s.error);
      if (s.message) parts.push(s.message);
    } else if (s.stage === "GATEWAY") {
      parts.push(s.message || s.raw_line || "");
    } else if (s.stage === "DECISION") {
      if (s.status) parts.push(s.status);
      if (s.original_status) parts.push(`asli: ${s.original_status}`);
      if (s.message) parts.push(s.message);
      if (s.latency_ms != null) parts.push(`${s.latency_ms} ms`);
      if (s.token_left != null) parts.push(`token ${s.token_left}${s.token_max != null ? "/" + s.token_max : ""}`);
    } else if (s.stage === "TX" || s.stage === "TX_CMD") {
      parts.push(s.tx_ok === false ? `GAGAL: ${s.error || "tulis serial gagal"}` : "terkirim ke gateway");
      if (s.command) parts.push(s.command);
      if (s.tx_line) parts.push(s.tx_line);
    } else if (s.stage === "HEARTBEAT") {
      parts.push(`reader_fail=${s.reader_fail ?? 0}`, s.locked ? "terkunci" : "terbuka");
      if (s.rssi != null) parts.push(`RSSI ${s.rssi}`);
    } else if (s.stage === "SERIAL") {
      parts.push(s.message || s.error || "");
    } else {
      if (s.message) parts.push(s.message);
      if (s.error) parts.push(s.error);
    }
    return parts.filter(Boolean).join(" · ");
  }

  let flowFilter = "all";

  function renderFlow(trace) {
    const listBox = $("flow-list");
    if (!listBox) return;
    const flows = buildFlows(trace);

    let rxN = 0, rxFail = 0, txOk = 0, txFail = 0, decAllowed = 0, decDenied = 0;
    for (const e of trace || []) {
      if (e.stage === "RX") { rxN++; if (e.ok === false) rxFail++; }
      if (e.stage === "TX" || e.stage === "TX_CMD") { if (e.tx_ok === false) txFail++; else txOk++; }
      if (e.stage === "DECISION") {
        if (e.status === "allowed" || e.status === "exit" || e.status === "exit_unknown") decAllowed++;
        else if (String(e.status || "").startsWith("denied")) decDenied++;
      }
    }
    const stats = $("flow-stats");
    if (stats) {
      stats.innerHTML = [
        ["RX diterima", rxN, "neutral"],
        ["RX gagal/CRC", rxFail, rxFail ? "warn" : "neutral"],
        ["TX terkirim", txOk, txOk ? "ok" : "neutral"],
        ["TX gagal", txFail, txFail ? "warn" : "neutral"],
        ["Keputusan masuk/keluar", decAllowed, decAllowed ? "ok" : "neutral"],
        ["Keputusan ditolak", decDenied, decDenied ? "warn" : "neutral"],
      ].map(([lbl, val, cls]) => `
        <div class="flow-stat">
          <span class="kpi-lbl">${esc(lbl)}</span>
          <b class="${cls}">${esc(val)}</b>
        </div>`).join("");
    }

    const q = (($("q-flow")?.value) || "").toLowerCase();
    const filtered = flows.filter((f) => {
      if (flowFilter === "tap" && !f.summary.tap) return false;
      if (flowFilter === "fail" && !f.summary.fail) return false;
      if (flowFilter === "sys" && f.summary.tap) return false;
      if (!q) return true;
      return [f.ktp_uid, f.gate_id, f.id, ...f.stages.map((s) =>
        `${s.stage} ${s.status || ""} ${s.message || ""} ${s.error || ""}`)]
        .join(" ").toLowerCase().includes(q);
    });
    const count = $("flow-count");
    if (count) count.textContent = `${filtered.length} alur`;

    if (!filtered.length) {
      const anyTrace = (trace || []).length > 0;
      listBox.innerHTML = `<p class="muted pad">${anyTrace
        ? "Tidak ada alur yang cocok dengan filter ini."
        : "Belum ada jejak receiver. Data alur muncul setelah gateway terhubung dan mengirim paket tap."}</p>`;
      return;
    }

    const frag = document.createDocumentFragment();
    filtered.slice(0, 120).forEach((f) => {
      const sm = f.summary;
      const item = document.createElement("div");
      item.className = "flow-item" + (sm.fail ? " is-fail" : "");
      const stagesHtml = f.stages.map((s) => {
        const sc = stageClass(s);
        const stLabel = STAGE_LABEL[s.stage] || s.stage || "?";
        return `<div class="flow-stage">
          <span class="stage-chip ${sc}">${esc(stLabel)}</span>
          <span class="mono">${esc(fmtMs(s.ts_ms, true, false))}</span>
          <span class="flow-detail">${esc(stageDetail(s))}</span>
        </div>`;
      }).join("");
      const [, ic, _lbl] = TAGS[Object.keys(TAGS).find((k) => TAGS[k][2] === sm.label) || ""] || [];
      const tagIcon = sm.cls === "ok" ? "check-circle" : sm.cls === "no" ? "xmark-circle" : sm.cls === "lock" ? "lock" : (ic || "clock");
      const latTxt = sm.latency != null ? `${sm.latency} ms` : "";
      const gateTxt = f.gate_id != null
        ? `<span class="flow-gate">Gate ${esc(gidNum(f.gate_id))}</span>` : "";
      item.innerHTML = `
        <div class="flow-head">
          <span class="flow-time">${esc(fmtMs(f.ts, true, false))}</span>
          <span class="tag ${sm.cls}">${icon(tagIcon)}<span>${esc(sm.label)}</span></span>
          <span class="mono strong">${esc(f.ktp_uid || "—")}</span>
          ${gateTxt}
          <span class="flow-msg">${esc(sm.msg || "")}</span>
          <span class="flow-lat">${esc(latTxt)}</span>
        </div>
        <div class="flow-stages">${stagesHtml}</div>`;
      frag.appendChild(item);
    });
    listBox.innerHTML = "";
    listBox.appendChild(frag);
  }

  // ── state & render utama ──
  let last = null;
  let lastJson = { log: "", trace: "" };
  let lastSnapAt = 0;

  window.renderAll = function (d) {
    last = d;
    lastSnapAt = Date.now();
    setLive(true);
    renderHero(d);
    renderChartsFromPayload(d);
    renderCharts();
    const logJson = JSON.stringify(d.log || []);
    if (logJson !== lastJson.log) {
      lastJson.log = logJson;
      renderLog(d.log || []);
    }
    renderGates(d);
    renderSecurity(d);
    const traceJson = JSON.stringify(d.trace || []);
    if (traceJson !== lastJson.trace) {
      lastJson.trace = traceJson;
      renderFlow(d.trace || []);
    }
    const ms = d.stats?.server_ts_ms ?? Date.now();
    $("foot-ts").textContent = fmtMs(ms, false, true);
  };

  // ── view switching ──
  const VIEWS = {
    "v-ringkasan": ["Ringkasan Acara", "Pemantauan tap KTP gate masuk · data langsung dari gate node"],
    "v-gate":      ["Gate",            "Status tiap gate: online, terkunci, latensi, sinyal"],
    "v-flow":      ["Alur RX / TX",    "Jejak lengkap receiver & transmit: RX, keputusan, balasan, gateway"],
    "v-keamanan":  ["Keamanan",        "Anomali aktif dan alasan peserta ditolak"],
    "v-log":       ["Log Tap",         "Seluruh kejadian tap yang diterima dashboard"],
  };

  function showView(id, push = true) {
    if (!VIEWS[id]) id = "v-ringkasan";
    all(".view").forEach((v) => { v.hidden = v.id !== id; });
    all(".nav-item[data-view]").forEach((b) => {
      const on = b.dataset.view === id;
      b.classList.toggle("is-active", on);
      if (on) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    const [title, sub] = VIEWS[id];
    $("page-title").textContent = title;
    $("page-sub").textContent = sub;
    document.title = `${title} · Sat Set Tap`;
    if (push) history.replaceState(null, "", "#" + id.slice(2));
    hideTip();
    requestAnimationFrame(renderCharts);
  }

  // ── WebSocket ──
  let ws = null, retry = 0, timer = null;

  function setLive(on) {
    const lbl = $("ws-lbl");
    if (!lbl) return;
    lbl.textContent = on ? `Live · ${tzName}` : "Terputus";
    const dot = $("side-live");
    if (dot) dot.className = "dot " + (on ? "on" : "off");
  }

  function connect() {
    clearTimeout(timer);
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => { retry = 0; setLive(true); };
    ws.onmessage = (ev) => {
      try { renderAll(JSON.parse(ev.data)); }
      catch (e) { console.warn("payload tidak valid", e); }
    };
    ws.onclose = () => {
      setLive(false);
      timer = setTimeout(connect, Math.min(10000, 1000 * Math.pow(1.6, retry++)));
    };
    ws.onerror = () => { try { ws.close(); } catch (_) { /* noop */ } };
  }

  // ── export CSV ──
  function csvCell(v) {
    const s = v === null || v === undefined ? "" : String(v);
    return `"${s.replace(/"/g, '""')}"`;
  }
  function downloadCsv(rows, name) {
    const csv = "\uFEFF" + rows.map((r) => r.map(csvCell).join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: name });
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportCsv() {
    const rows = [["waktu_lokal", "tz", "waktu_epoch_ms", "kartu", "gate", "status", "kuota", "latensi_ms", "rssi"]];
    ((last && last.log) || []).forEach((e) => {
      const ms = eventMs(e);
      rows.push([
        fmtMs(ms, true, true), tzName, ms ?? "",
        e.ktp_uid, e.gate_id, e.status, e.token_left, e.latency_ms, e.rssi,
      ]);
    });
    downloadCsv(rows, "log-tap.csv");
  }

  function exportTraceCsv() {
    const rows = [["waktu_lokal", "tz", "waktu_epoch_ms", "trace_id", "stage", "gate", "kartu", "status", "command", "hop", "rssi", "ok", "pesan", "raw"]];
    for (const e of (last && last.trace) || []) {
      rows.push([
        fmtMs(e.ts_ms, true, true), tzName, e.ts_ms ?? "", e.trace_id ?? "",
        e.stage, e.gate_id, e.ktp_uid, e.status ?? e.outcome ?? "",
        e.command, e.hop, e.rssi, e.tx_ok ?? e.ok ?? "",
        e.message || e.error || "", e.tx_line || e.raw_line || e.raw_hex || "",
      ]);
    }
    downloadCsv(rows, "trace-receiver.csv");
  }

  function wire() {
    all(".nav-item[data-view]").forEach((b) => {
      b.onclick = () => showView(b.dataset.view);
    });

    ["q-log", "q-log-full"].forEach((id) => {
      const el = $(id);
      if (el) el.oninput = () => last && renderLog(last.log || []);
    });
    const qFlow = $("q-flow");
    if (qFlow) qFlow.oninput = () => last && renderFlow(last.trace || []);

    all("#flow-filter .seg-btn").forEach((b) => {
      b.onclick = () => {
        flowFilter = b.dataset.flow;
        all("#flow-filter .seg-btn").forEach((x) => x.classList.toggle("on", x === b));
        if (last) renderFlow(last.trace || []);
      };
    });

    ["btn-export", "btn-export-full"].forEach((id) => {
      const el = $(id);
      if (el) el.onclick = exportCsv;
    });
    const bt = $("btn-flow-export");
    if (bt) bt.onclick = exportTraceCsv;

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      hideTip();
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(renderCharts, 120);
    });
    window.addEventListener("scroll", hideTip, { passive: true });
    window.addEventListener("hashchange", () => showView("v-" + (location.hash.slice(1) || "ringkasan"), false));

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { hideTip(); return; }
      if (e.key !== "/" || e.target.tagName === "INPUT") return;
      const box = all(".view:not([hidden]) input[type=search]")[0];
      if (box) { e.preventDefault(); box.focus(); }
    });
  }

  setInterval(() => {
    $("clock").textContent = clock();
    if (lastSnapAt && Date.now() - lastSnapAt > 5000) setLive(false);
  }, 1000);
  $("clock").textContent = clock();
  $("clock").title = `Waktu lokal perangkat (${tzName})`;

  wire();
  renderCharts();
  showView("v-" + (location.hash.slice(1) || "ringkasan"), false);
  connect();
})();
