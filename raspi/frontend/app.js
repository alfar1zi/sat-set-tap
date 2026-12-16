/* Sat Set Tap — dashboard acara
   Data langsung dari WebSocket /ws (snapshot tiap detik).
   Semua angka berasal dari Redis lewat backend; tidak ada angka karangan.

   Waktu: backend mengirim epoch-ms (ts_ms / labels_ms). Semua tampilan
   waktu diformat ke timezone perangkat pengguna (Windows/Linux/macOS),
   bukan menyalin jam dinding Raspberry Pi. */

(() => {
  "use strict";

  const $   = (id) => document.getElementById(id);
  const all = (sel, root = document) => [...root.querySelectorAll(sel)];

  const HIST = 30;                    // bucket per chart (menit)
  const hist = { ok: [], no: [], at: [], latLabels: [], latAvg: [], latMax: [] };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

  const css = getComputedStyle(document.documentElement);
  const C = {
    violet: css.getPropertyValue("--violet").trim(),
    amber:  css.getPropertyValue("--amber").trim(),
    pale:   "#8f7fd6",
    grid:   "#f1f1f3",
    axis:   "#6b6b76",
  };

  const pad = (n) => String(n).padStart(2, "0");
  const clock = (d = new Date()) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const gidNum = (k) => String(k ?? "").replace(/^gate_/, "");

  // ── waktu: epoch ms → waktu lokal device ──
  function parseServerTs(s) {
    // Data lama (sebelum ts_ms ada): string tanpa offset ditulis jam server
    // (Raspberry Pi, Asia/Jakarta = UTC+7). Parse sebagai +07:00 supaya
    // instan waktunya benar, lalu ditampilkan di timezone device.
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
  const hm = (e) => fmtMs(eventMs(e), true, false);
  const tzName = (() => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "lokal"; }
    catch (_) { return "lokal"; }
  })();

  // ── canvas ──
  function fitCanvas(cv) {
    const r = cv.getBoundingClientRect();
    if (!r.width || !r.height) return { ctx: cv.getContext("2d"), w: 0, h: 0 };
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width  = Math.max(1, Math.round(r.width  * dpr));
    cv.height = Math.max(1, Math.round(r.height * dpr));
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: r.width, h: r.height };
  }

  function intMax(v) {
    if (v <= 0) return 2;
    return Math.max(2, Math.ceil(v));
  }

  function drawGrid(ctx, w, h, max, yFmt, padL = 34, padR = 4, padT = 8, padB = 8) {
    const plotH = h - padT - padB;
    ctx.font = "10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let g = 0; g <= 2; g++) {
      const v = (max / 2) * g;
      const y = padT + plotH - (v / max) * plotH;
      ctx.strokeStyle = C.grid;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, y + 0.5);
      ctx.lineTo(w - padR, y + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = C.axis;
      ctx.fillText(yFmt(v), padL - 6, y);
    }
    return { plotH, plotW: w - padL - padR, padL, padR, padT, padB };
  }

  function roundTop(ctx, x, y, w, h, r) {
    const rr = Math.min(r, h / 2, w / 2);
    ctx.beginPath();
    ctx.moveTo(x, y + h);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h);
    ctx.closePath();
  }

  /* chart bertumpuk (diterima + ditolak) */
  function drawStack(cv, a, b, colors) {
    const { ctx, w, h } = fitCanvas(cv);
    if (!w || !h) return null;
    const n = Math.max(a.length, b.length, 1);
    const totals = [];
    for (let i = 0; i < n; i++) totals.push((a[i] || 0) + (b[i] || 0));
    const max = intMax(Math.max(...totals, 0));
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, (v) => String(Math.round(v)));

    const slot = plotW / n;
    const bw = Math.max(4, Math.min(18, slot * 0.5));
    for (let i = 0; i < n; i++) {
      const x = padL + slot * i + (slot - bw) / 2;
      let acc = 0;
      [[a[i] || 0, colors[0]], [b[i] || 0, colors[1]]].forEach(([v, col]) => {
        if (v <= 0) return;
        const hh = (v / max) * plotH;
        const y = padT + plotH - ((acc + v) / max) * plotH;
        ctx.fillStyle = col;
        roundTop(ctx, x, y, bw, hh, 2.5);
        ctx.fill();
        acc += v;
      });
    }
    return { n, slot, padL, plotW, padT, plotH };
  }

  /* chart berpasangan tipis (latensi rata-rata vs maks per gate) */
  function drawPaired(cv, base, top, colors, yFmt) {
    const { ctx, w, h } = fitCanvas(cv);
    if (!w || !h) return null;
    const n = Math.max(base.length, top.length, 1);
    const max = intMax(Math.max(1, ...base, ...top));
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, yFmt);

    const slot = plotW / n;
    const bw = Math.max(3, Math.min(8, slot * 0.24));
    for (let i = 0; i < n; i++) {
      const x = padL + slot * i + slot / 2;
      const vt = top[i] || 0, vb = base[i] || 0;
      if (vt > 0) {
        ctx.fillStyle = colors[1];
        ctx.fillRect(x - bw * 1.2, padT + plotH - (vt / max) * plotH, bw, (vt / max) * plotH);
      }
      if (vb > 0) {
        ctx.fillStyle = colors[0];
        ctx.fillRect(x + bw * 0.2, padT + plotH - (vb / max) * plotH, bw, (vb / max) * plotH);
      }
    }
    return { n, slot, padL, plotW, padT, plotH };
  }

  function emptyNote(ctx, w, h, text) {
    ctx.fillStyle = C.axis;
    ctx.font = "12px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, w / 2, h / 2);
  }

  // ── tooltip hover ──
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  document.body.appendChild(tip);

  function bindHover(cv, geom, rowsFor) {
    cv.onmousemove = (ev) => {
      if (!geom) return;
      const r = cv.getBoundingClientRect();
      const x = ev.clientX - r.left;
      const i = Math.floor((x - geom.padL) / geom.slot);
      if (i < 0 || i >= geom.n) { tip.hidden = true; return; }
      const rows = rowsFor(i);
      if (!rows) { tip.hidden = true; return; }
      tip.innerHTML = rows
        .map(([k, v, bold]) => `<span class="${bold ? "tip-b" : ""}">${esc(k)}</span><b>${esc(v)}</b>`)
        .join("");
      tip.hidden = false;
      const tw = tip.offsetWidth;
      const th = tip.offsetHeight;
      tip.style.left = Math.min(window.innerWidth - tw - 12, Math.max(8, ev.clientX + 12)) + "px";
      tip.style.top = Math.max(8, ev.clientY - th - 12) + "px";
    };
    cv.onmouseleave = () => { tip.hidden = true; };
  }

  // ── render chart ──
  let geomTap = null, geomLat = null;

  function renderCharts() {
    const cvTap = $("c-tap"), cvLat = $("c-lat");
    if (!cvTap || !cvLat) return;

    if (!hist.at.length) {
      [cvTap, cvLat].forEach((cv) => {
        const { ctx, w, h } = fitCanvas(cv);
        if (w && h) emptyNote(ctx, w, h, "Belum ada data");
      });
      $("ax-tap").innerHTML = "";
      $("ax-lat").innerHTML = "";
      geomTap = geomLat = null;
      return;
    }

    geomTap = drawStack(cvTap, hist.ok, hist.no, [C.violet, C.amber]);
    bindHover(cvTap, geomTap, (i) => [
      ["Waktu", hist.at[i] + ` (${tzName})`, true],
      ["Diterima", hist.ok[i] || 0],
      ["Ditolak", hist.no[i] || 0],
    ]);

    geomLat = drawPaired(cvLat, hist.latAvg, hist.latMax, [C.violet, C.pale],
      (v) => v >= 1000 ? (v / 1000).toFixed(1) + "s" : Math.round(v) + "ms");
    bindHover(cvLat, geomLat, (i) => [
      [hist.latLabels[i] || "Gate", "latensi proses", true],
      ["Rata-rata", (hist.latAvg[i] || 0) + " ms"],
      ["Maks", (hist.latMax[i] || 0) + " ms"],
    ]);

    const setAxis = (id, labels) => {
      const box = $(id);
      if (!box) return;
      const n = labels.length;
      if (!n) { box.innerHTML = ""; return; }
      const idx = n <= 3 ? labels.map((_, i) => i) : [0, Math.floor(n / 2), n - 1];
      box.innerHTML = idx.map((i) => `<span>${esc(labels[i] || "")}</span>`).join("");
    };
    setAxis("ax-tap", hist.at);
    setAxis("ax-lat", hist.latLabels);
  }

  // ── render angka ──
  function renderHero(d) {
    const q = d.quota || {};
    const s = d.stats || {};
    const reg = q.registered ?? 0;
    const ent = q.entered ?? 0;
    const pct = reg ? Math.round((ent / reg) * 100) : 0;

    $("hero-in").textContent  = ent;
    $("hero-reg").textContent = reg;
    $("hero-pct").textContent = pct + "%";
    $("hero-left").textContent = q.not_entered ?? 0;
    $("hero-tap").textContent  = s.total_tap ?? 0;
    $("hero-out").textContent  = s.total_exit ?? 0;
    $("hero-on").textContent   = s.online_gates ?? 0;
    $("hero-gt").textContent   = Object.keys(s.gates || {}).length;
    $("hero-bar").style.width = reg ? pct + "%" : "0%";
  }

  const TAGS = {
    allowed:                  ["ok",   "check", "Masuk"],
    exit:                     ["ok",   "next",  "Keluar"],
    exit_unknown:             ["dup",  "next",  "Keluar asing"],
    denied_token_empty:       ["no",   "x",     "Kuota habis"],
    denied_unregistered:      ["no",   "x",     "Kartu belum terdaftar"],
    denied_locked:            ["lock", "lock",  "Gate terkunci"],
    denied_wrong_direction:   ["no",   "x",     "Arah gate salah"],
    duplicate:                ["dup",  "clock", "Retry"],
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
      body.innerHTML = "";
      if (!rows.length) {
        body.innerHTML = `<tr class="empty-row"><td colspan="7">Belum ada tap.</td></tr>`;
        return;
      }
      const frag = document.createDocumentFragment();
      rows.slice(0, 300).forEach((e) => {
        const [cls, icon, label] = TAGS[e.status] || ["dup", "clock", e.status || "—"];
        const rssi = (e.rssi !== undefined && e.rssi !== null && e.rssi !== 0) ? e.rssi : "—";
        const lat  = (e.latency_ms !== undefined && e.latency_ms !== null) ? e.latency_ms + " ms" : "—";
        const ms   = eventMs(e);
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td class="mono" title="${esc(fmtMs(ms, true, true))}">${esc(fmtMs(ms, true, false))}</td>
          <td class="mono strong">${esc(e.ktp_uid || "—")}</td>
          <td>Gate ${esc(gidNum(e.gate_id ?? "—"))}</td>
          <td><span class="tag ${cls}"><svg class="ico" aria-hidden="true"><use href="#i-${icon}"/></svg>${esc(label)}</span>${e.manual ? ' <span class="tag dup">manual</span>' : ""}</td>
          <td>${e.token_left !== undefined && e.token_left !== null ? esc(e.token_left) : "—"}</td>
          <td class="mono">${esc(lat)}</td>
          <td class="mono">${esc(rssi)}</td>`;
        frag.appendChild(tr);
      });
      body.appendChild(frag);
    });
  }

  function renderGates(d) {
    const gates = d.stats?.gates || {};
    const net = d.network || {};
    const ids = Object.keys(gates).sort();
    $("gate-sum").textContent = `${ids.length} gate`;
    const list = $("gate-list");
    list.innerHTML = "";
    if (!ids.length) {
      list.innerHTML = `<p class="muted pad">Belum ada gate. Nyalakan gate node.</p>`;
      return;
    }
    ids.forEach((id) => {
      const g = gates[id];
      const n = net[id] || net[`gate_${gidNum(id)}`] || {};
      const lat = (n.latency && n.latency.avg > 0) ? n.latency.avg + " ms" : "—";
      const rssi = (n.rssi && n.rssi.current) ? n.rssi.current + " dBm" : "—";
      const locked = g.locked === true;
      const readerBad = g.online && g.reader_ok === false;
      const dot = locked ? "lock" : (readerBad ? "off" : (g.online ? "on" : "off"));
      const state = !g.online ? "offline" : (readerBad ? "reader mati" : "online");
      const hbMs = g.last_heartbeat_ms ?? parseServerTs(g.last_seen);
      const row = document.createElement("div");
      row.className = "gate-row";
      row.innerHTML = `
        <span class="gate-name"><i class="gate-dot ${dot}"></i>Gate ${esc(gidNum(id))}
          ${locked ? '<span class="tag lock">terkunci</span>' : ""}
          ${readerBad ? '<span class="tag no">reader mati</span>' : ""}</span>
        <span class="gate-meta">${esc(g.total_tap ?? 0)} tap</span>
        <span class="gate-meta">${esc(lat)}</span>
        <span class="gate-meta">${esc(rssi)}</span>
        <span class="gate-meta">${esc(state)} · ${esc(fmtMs(hbMs, false, false))}</span>`;
      list.appendChild(row);
    });
  }

  function renderSecurity(d) {
    const an = d.anomaly || {};
    const list = an.anomalies || [];
    $("anom-badge").textContent = `${list.length} anomali`;
    $("anom-badge").className = "badge " + (list.length ? "warn" : "ok");
    const al = $("anom-list");
    al.innerHTML = "";
    if (!list.length) {
      al.innerHTML = `<li class="muted">Tidak ada anomali.</li>`;
    } else {
      list.forEach((a) => {
        const li = document.createElement("li");
        li.className = "anom-item";
        const ms = eventMs(a);
        li.innerHTML = `<b>${esc(a.type || a.kind || "anomali")}</b>
          gate ${esc(gidNum(a.gate_id ?? "—"))}
          <span class="tag ${a.severity === "high" ? "no" : "lock"}">${esc(a.severity || "—")}</span>
          <span class="muted mono">${esc(fmtMs(ms, false, false))}</span>
          ${a.message ? `<span class="muted">${esc(a.message)}</span>` : ""}`;
        al.appendChild(li);
      });
    }
    const navAnom = $("nav-anom");
    navAnom.textContent = list.length;
    navAnom.hidden = list.length === 0;

    const dr = d.deny_reasons || {};
    const rows = (dr.reasons || []).filter((x) => x.count > 0).sort((a, b) => b.count - a.count);
    $("deny-total").textContent = rows.reduce((a, x) => a + x.count, 0);
    $("deny-window").textContent = `${dr.window_min ?? 5} menit terakhir`;
    const dl = $("deny-list");
    dl.innerHTML = "";
    if (!rows.length) {
      dl.innerHTML = `<li class="muted">Belum ada penolakan.</li>`;
    } else {
      const max = rows[0].count || 1;
      rows.forEach((x) => {
        const li = document.createElement("li");
        li.className = "deny-item";
        const lastTxt = x.last_ms ? fmtMs(x.last_ms, false, false) : (x.last || "—");
        li.innerHTML = `<span class="deny-bar"><span style="width:${Math.round((x.count / max) * 100)}%"></span></span>
          ${esc(x.label || x.status)}<span class="cnt">${esc(x.count)}</span>
          <span class="muted mono">${esc(lastTxt)}</span>`;
        dl.appendChild(li);
      });
    }
  }

  function renderChartsFromPayload(d) {
    const an = d.analytics || {};
    const labelsMs = an.labels_ms || [];
    hist.at = labelsMs.slice(-HIST).map((ms) => fmtMs(Number(ms), false, false).slice(0, 5));
    hist.ok = (an.all_allowed || []).slice(-HIST);
    hist.no = (an.all_denied  || []).slice(-HIST);

    // Latensi per gate (ms) — dari network, bukan bucket waktu.
    const net = d.network || {};
    const keys = Object.keys(net).sort();
    hist.latLabels = keys.map((k) => `Gate ${gidNum(k)}`);
    hist.latAvg = keys.map((k) => Math.round(net[k]?.latency?.avg || 0));
    hist.latMax = keys.map((k) => Math.round(net[k]?.latency?.max || 0));
    renderCharts();
  }

  // ── Alur receiver / transmit (gate:trace) ──
  const STAGE_LABEL = {
    RX: "RX", GATEWAY: "GW", DECISION: "KEPUTUSAN", TX: "TX",
    TX_CMD: "TX CMD", HEARTBEAT: "HB", SERIAL: "SERIAL",
  };
  const STAGE_ORDER = { RX: 1, GATEWAY: 2, DECISION: 3, TX: 4, TX_CMD: 4, HEARTBEAT: 2, SERIAL: 2 };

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
        singles.push({ id: null, gate_id: e.gate_id, ktp_uid: e.ktp_uid,
                       stages: [e], ts: e.ts_ms || 0, single: true });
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
    const rx  = f.stages.find((s) => s.stage === "RX");
    const tx  = f.stages.find((s) => s.stage === "TX" || s.stage === "TX_CMD");
    const hb  = f.stages.find((s) => s.stage === "HEARTBEAT");
    const gw  = f.stages.find((s) => s.stage === "GATEWAY");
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
        cls, label: finalLabel, kind: outcome === "exit" ? "tap" : "tap",
        tap: true, fail: outcome === "denied" && !st.startsWith("duplicate") ? true : !!failedStage,
        msg: dec.message || "", latency: dec.latency_ms,
      };
    }
    if (hb) {
      const rf = hb.reader_fail ? "reader gagal" : "reader ok";
      return { cls: hb.reader_fail ? "lock" : "dup", label: "Heartbeat",
               tap: false, fail: !!hb.reader_fail, msg: `${rf}${hb.locked ? ", terkunci" : ""}`,
               latency: null };
    }
    if (ser) {
      return { cls: ser.ok === false ? "no" : "dup", label: "Serial",
               tap: false, fail: ser.ok === false, msg: ser.message || "", latency: null };
    }
    if (rx && failedStage) {
      return { cls: "no", label: "Gagal diterima", tap: true, fail: true,
               msg: rx.error || rx.message || "Paket rusak", latency: null };
    }
    if (rx) {
      return { cls: "dup", label: "Diterima (diproses)", tap: true, fail: !!(tx && tx.tx_ok === false),
               msg: rx.message || "", latency: null };
    }
    if (gw) {
      return { cls: "dup", label: "Gateway", tap: false, fail: false,
               msg: gw.message || "", latency: null };
    }
    return { cls: "dup", label: "Lainnya", tap: false, fail: !!failedStage,
             msg: f.stages[0]?.message || "", latency: null };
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
    }
    return parts.filter(Boolean).join(" · ");
  }

  let flowFilter = "all";

  function renderFlow(trace) {
    const listBox = $("flow-list");
    if (!listBox) return;
    const flows = buildFlows(trace);

    // ringkasan angka dari trace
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
        ["TX terkirim", txOk, "ok"],
        ["TX gagal", txFail, txFail ? "warn" : "neutral"],
        ["Keputusan masuk/keluar", decAllowed, "ok"],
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
      return [f.ktp_uid, f.gate_id, f.id, ...f.stages.map((s) => `${s.stage} ${s.status || ""} ${s.message || ""} ${s.error || ""}`)]
        .join(" ").toLowerCase().includes(q);
    });
    const count = $("flow-count");
    if (count) count.textContent = `${filtered.length} alur`;

    if (!filtered.length) {
      listBox.innerHTML = `<p class="muted pad">Belum ada jejak receiver untuk filter ini.</p>`;
      return;
    }

    const frag = document.createDocumentFragment();
    filtered.slice(0, 120).forEach((f) => {
      const sm = f.summary;
      const item = document.createElement("div");
      item.className = "flow-item" + (sm.fail ? " is-fail" : "");
      const stagesHtml = f.stages.map((s) => {
        const bad = s.ok === false || s.tx_ok === false;
        const stLabel = STAGE_LABEL[s.stage] || s.stage || "?";
        return `<div class="flow-stage">
          <span class="stage-chip ${bad ? "no" : "ok"}">${esc(stLabel)}</span>
          <span class="mono">${esc(fmtMs(s.ts_ms, true, false))}</span>
          <span class="flow-detail">${esc(stageDetail(s))}</span>
        </div>`;
      }).join("");
      const latTxt = sm.latency != null ? `${sm.latency} ms` : "";
      item.innerHTML = `
        <div class="flow-head">
          <span class="mono flow-time">${esc(fmtMs(f.ts, true, false))}</span>
          <span class="tag ${sm.cls}">${esc(sm.label)}</span>
          <span class="mono strong">${esc(f.ktp_uid || "—")}</span>
          <span class="flow-gate">Gate ${esc(gidNum(f.gate_id ?? "—"))}</span>
          <span class="flow-msg">${esc(sm.msg || "")}</span>
          <span class="mono muted">${esc(latTxt)}</span>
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
    $("crumb-now").textContent = title;
    document.title = `${title} · Sat Set Tap`;
    if (push) history.replaceState(null, "", "#" + id.slice(2));
    renderCharts();
  }

  // ── WebSocket ──
  let ws = null, retry = 0, timer = null;

  function setLive(on) {
    const lbl = $("ws-lbl");
    if (!lbl) return;
    lbl.textContent = on ? `live · ${tzName}` : "menyambung…";
    $("side-live").className = "dot " + (on ? "on" : "off");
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
    ws.onclose = () => { setLive(false); timer = setTimeout(connect, Math.min(10000, 1000 * Math.pow(1.6, retry++))); };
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

    window.addEventListener("resize", renderCharts);
    window.addEventListener("hashchange", () => showView("v-" + (location.hash.slice(1) || "ringkasan"), false));

    document.addEventListener("keydown", (e) => {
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
