/* Sat Set Tap — dashboard acara
   Data langsung dari WebSocket /ws (snapshot tiap detik).
   Semua angka berasal dari Redis lewat backend; tidak ada angka karangan. */

(() => {
  "use strict";

  const $   = (id) => document.getElementById(id);
  const all = (sel, root = document) => [...root.querySelectorAll(sel)];

  const HIST = 20;                    // bucket per chart
  const hist = { ok: [], no: [], retry: [], at: [], latAvg: [], latMax: [] };

  const css = getComputedStyle(document.documentElement);
  const C = {
    violet: css.getPropertyValue("--violet").trim(),
    amber:  css.getPropertyValue("--amber").trim(),
    rose:   css.getPropertyValue("--rose").trim(),
    pale:   "#8f7fd6",
    grid:   "#f1f1f3",
    axis:   "#6b6b76",
  };

  const pad = (n) => String(n).padStart(2, "0");
  const clock = (d = new Date()) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const hm = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return isNaN(d) ? String(iso).slice(11, 19) : `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  };
  // "gate_1" -> "1"
  const gidNum = (k) => String(k).replace(/^gate_/, "");

  // ── canvas ──
  function fitCanvas(cv) {
    const r = cv.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width  = Math.max(1, Math.round(r.width  * dpr));
    cv.height = Math.max(1, Math.round(r.height * dpr));
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: r.width, h: r.height };
  }

  // tick bilangan bulat: 0..max dibagi 2 langkah, dibulatkan ke atas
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

  /* chart berpasangan tipis (latensi rata-rata vs maks) */
  function drawPaired(cv, base, top, colors, yFmt) {
    const { ctx, w, h } = fitCanvas(cv);
    const n = Math.max(base.length, top.length, 1);
    const max = Math.max(1, ...base, ...top);
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, yFmt);

    const slot = plotW / n;
    const bw = Math.max(1.5, Math.min(4, slot * 0.24));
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
        .map(([k, v, bold]) => `<span class="${bold ? "tip-b" : ""}">${k}</span><b>${v}</b>`)
        .join("");
      tip.hidden = false;
      const tw = tip.offsetWidth;
      tip.style.left = Math.min(window.innerWidth - tw - 12, Math.max(8, ev.clientX + 12)) + "px";
      tip.style.top = (ev.clientY - tip.offsetHeight - 12) + "px";
    };
    cv.onmouseleave = () => { tip.hidden = true; };
  }

  // ── render chart ──
  let geomTap = null, geomLat = null;

  function renderCharts() {
    const cvTap = $("c-tap"), cvLat = $("c-lat");

    if (!hist.at.length) {
      [cvTap, cvLat].forEach((cv) => {
        const { ctx, w, h } = fitCanvas(cv);
        emptyNote(ctx, w, h, "Belum ada data");
      });
      $("ax-tap").innerHTML = "";
      $("ax-lat").innerHTML = "";
      return;
    }

    geomTap = drawStack(cvTap, hist.ok, hist.no, [C.violet, C.amber]);
    bindHover(cvTap, geomTap, (i) => [
      ["Waktu", hist.at[i] || "—", true],
      ["Diterima", hist.ok[i] || 0],
      ["Ditolak", hist.no[i] || 0],
    ]);

    geomLat = drawPaired(cvLat, hist.latAvg, hist.latMax, [C.violet, C.pale],
      (v) => v >= 1000 ? (v / 1000).toFixed(1) + "s" : Math.round(v) + "ms");
    bindHover(cvLat, geomLat, (i) => [
      ["Waktu", hist.at[i] || "—", true],
      ["Rata-rata", (hist.latAvg[i] || 0) + " ms"],
      ["Maks", (hist.latMax[i] || 0) + " ms"],
    ]);

    // label sumbu X: tepat di bawah bucket pertama, tengah, terakhir
    const label = (id) => {
      const box = $(id);
      const n = hist.at.length;
      const idx = [0, Math.floor(n / 2), n - 1];
      box.innerHTML = idx.map((i) => `<span>${hist.at[i] || ""}</span>`).join("");
    };
    label("ax-tap");
    label("ax-lat");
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
    $("hero-on").textContent   = s.online_gates ?? 0;
    $("hero-gt").textContent   = Object.keys(s.gates || {}).length;
    // bar = proporsi yang SUDAH masuk (judul menyebut "sudah masuk")
    $("hero-bar").style.width = reg ? pct + "%" : "0%";
  }

  const TAGS = {
    allowed:             ["ok",   "check", "Masuk"],
    denied_token_empty:  ["no",   "x",     "Kuota habis"],
    denied_unregistered: ["no",   "x",     "Kartu belum terdaftar"],
    denied_locked:       ["lock", "lock",  "Gate terkunci"],
    duplicate:           ["dup",  "clock", "Retry"],
  };

  function buildRows(log, query) {
    const q = (query || "").toLowerCase();
    return (log || []).filter((e) => !q || [e.ktp_uid, e.gate_id, e.status, e.command]
      .join(" ").toLowerCase().includes(q));
  }

  function renderLog(log) {
    [["q-log", "log-body", "log-count"],
     ["q-log-full", "log-body-full", "log-count-full"]].forEach(([qi, bi, ci]) => {
      const input = $(qi);
      if (!input) return;
      const chips = all(".chip", input.parentElement);
      const rows = buildRows(log, input.value);
      $(ci).textContent = `${rows.length} kejadian`;
      const body = $(bi);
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
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td class="mono">${hm(e.timestamp)}</td>
          <td class="mono strong">${e.ktp_uid || "—"}</td>
          <td>Gate ${gidNum(e.gate_id ?? "—")}</td>
          <td><span class="tag ${cls}"><svg class="ico" aria-hidden="true"><use href="#i-${icon}"/></svg>${label}</span></td>
          <td>${e.token_left !== undefined && e.token_left !== null ? e.token_left : "—"}</td>
          <td class="mono">${lat}</td>
          <td class="mono">${rssi}</td>`;
        frag.appendChild(tr);
      });
      body.appendChild(frag);
      void chips;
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
      const row = document.createElement("div");
      row.className = "gate-row";
      row.innerHTML = `
        <span class="gate-name"><i class="gate-dot ${dot}"></i>Gate ${gidNum(id)}
          ${locked ? '<span class="tag lock">terkunci</span>' : ""}
          ${readerBad ? '<span class="tag no">reader mati</span>' : ""}</span>
        <span class="gate-meta">${g.total_tap ?? 0} tap</span>
        <span class="gate-meta">${lat}</span>
        <span class="gate-meta">${rssi}</span>
        <span class="gate-meta">${state}</span>`;
      list.appendChild(row);
    });
  }

  function renderSecurity(d) {
    // anomaly: { total_active, high, locked_gates, anomalies:[...] }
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
        li.innerHTML = `<b>${a.type || a.kind || "anomali"}</b>
          gate ${gidNum(a.gate_id ?? "—")}
          <span class="tag ${a.severity === "high" ? "no" : "lock"}">${a.severity || "—"}</span>`;
        al.appendChild(li);
      });
    }
    const navAnom = $("nav-anom");
    navAnom.textContent = list.length;
    navAnom.hidden = list.length === 0;

    // deny reasons: { window_min, total, reasons:[{status,label,count,last}] }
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
        li.innerHTML = `<span class="deny-bar"><span style="width:${Math.round((x.count / max) * 100)}%"></span></span>
          ${x.label || x.status}<span class="cnt">${x.count}</span>
          <span class="muted">${x.last}</span>`;
        dl.appendChild(li);
      });
    }
  }

  function renderChartsFromPayload(d) {
    const an = d.analytics || {};
    const labels = (an.labels || []).slice(-HIST).map((m) => m.slice(11, 16));
    hist.at     = labels;
    hist.ok     = (an.all_allowed || []).slice(-HIST);
    hist.no     = (an.all_denied  || []).slice(-HIST);
    hist.retry  = (an.all_retry   || []).slice(-HIST);

    // latensi dari network[].latency; satu bucket = satu snapshot
    const net = d.network || {};
    let sumAvg = 0, cnt = 0, mx = 0;
    Object.values(net).forEach((n) => {
      const lt = n && n.latency;
      if (lt && lt.samples > 0) { sumAvg += lt.avg || 0; cnt++; mx = Math.max(mx, lt.max || 0); }
    });
    const push = (arr, v) => { arr.push(v); while (arr.length > HIST) arr.shift(); };
    push(hist.latAvg, cnt ? Math.round(sumAvg / cnt) : 0);
    push(hist.latMax, mx);
    renderCharts();
  }

  let last = null;

  function renderAll(d) {
    last = d;
    renderHero(d);
    renderChartsFromPayload(d);
    renderLog(d.log || []);
    renderGates(d);
    renderSecurity(d);
    $("foot-ts").textContent = clock();
  }
  window.renderAll = renderAll;

  // ── view switching (navigasi sungguhan) ──
  const VIEWS = {
    "v-ringkasan": ["Ringkasan Acara", "Pemantauan tap KTP gate masuk · data langsung dari gate node"],
    "v-gate":      ["Gate",            "Status tiap gate: online, terkunci, latensi, sinyal"],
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
    $("ws-lbl").textContent = on ? "live" : "menyambung…";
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
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  }

  // ── interaksi ──
  function exportCsv() {
    const rows = [["waktu", "kartu", "gate", "status", "kuota", "latensi_ms", "rssi"]];
    ((last && last.log) || []).forEach((e) => rows.push(
      [e.timestamp, e.ktp_uid, e.gate_id, e.status, e.token_left, e.latency_ms, e.rssi]));
    const csv = rows.map((r) => r.map((v) => v ?? "").join(",")).join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: "log-tap.csv" });
    a.click();
    URL.revokeObjectURL(url);
  }

  function wire() {
    all(".nav-item[data-view]").forEach((b) => {
      b.onclick = () => showView(b.dataset.view);
    });

    ["q-log", "q-log-full"].forEach((id) => {
      const el = $(id);
      if (el) el.oninput = () => last && renderLog(last.log || []);
    });

    ["btn-export", "btn-export-full"].forEach((id) => {
      const el = $(id);
      if (el) el.onclick = exportCsv;
    });

    window.addEventListener("resize", renderCharts);
    window.addEventListener("hashchange", () => showView("v-" + (location.hash.slice(1) || "ringkasan"), false));

    // "/" fokus pencarian di view yang sedang tampil
    document.addEventListener("keydown", (e) => {
      if (e.key !== "/" || e.target.tagName === "INPUT") return;
      const box = all(".view:not([hidden]) input[type=search]")[0];
      if (box) { e.preventDefault(); box.focus(); }
    });
  }

  setInterval(() => { $("clock").textContent = clock(); }, 1000);
  $("clock").textContent = clock();

  wire();
  renderCharts();
  showView("v-" + (location.hash.slice(1) || "ringkasan"), false);
  connect();
})();
