/* Sat Set Tap — dashboard acara
   Data langsung dari WebSocket /ws (snapshot tiap detik).
   Semua angka yang ditampilkan berasal dari Redis lewat backend;
   tidak ada angka karangan di sisi ini. */

(() => {
  "use strict";

  const $  = (id) => document.getElementById(id);
  const el = (sel, root = document) => root.querySelector(sel);
  const all = (sel, root = document) => [...root.querySelectorAll(sel)];

  // ── riwayat per bucket, satu bucket = satu snapshot ──
  const HIST = 20;
  const hist = {
    tap: { ok: [], no: [] },   // diterima vs ditolak
    lat: { avg: [], max: [] }, // latensi rata-rata vs maks
    res: { ok: [], retry: [], no: [] }, // masuk vs retry vs ditolak
    at: [],                   // label waktu tiap bucket
  };
  // ── palet (diambil dari CSS supaya satu sumber) ──
  const css = getComputedStyle(document.documentElement);
  const C = {
    violet: css.getPropertyValue("--violet").trim(),
    amber:  css.getPropertyValue("--amber").trim(),
    rose:   css.getPropertyValue("--rose").trim(),
    green:  css.getPropertyValue("--green").trim(),
    teal:   css.getPropertyValue("--teal").trim(),
    violetPale: "#d6cdff",
    rosePale:   "#f0bbcd",
    grid:   "#f1f1f3",
    axis:   "#a6a6b0",
  };

  const pad = (n) => String(n).padStart(2, "0");
  const clock = (d = new Date()) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const hm = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return isNaN(d) ? iso.slice(11, 19) : `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  };

  // ── canvas: DPR-aware, digambar ulang saat ukuran berubah ──
  function fitCanvas(cv) {
    const r = cv.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width  = Math.max(1, Math.round(r.width  * dpr));
    cv.height = Math.max(1, Math.round(r.height * dpr));
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: r.width, h: r.height };
  }

  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    const m = v / p;
    const step = m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10;
    return step * p;
  }

  // grid + label Y, dipakai ketiga model chart
  function drawGrid(ctx, w, h, max, yFmt, { padL = 34, padR = 4, padT = 8, padB = 6 } = {}) {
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

  /* Model 1 — bar bertumpuk (chart1 referensi).
     Bar lebar dengan sudut atas membulat, seri kedua menumpuk. */
  function drawStack(cv, series, colors, { yFmt = (v) => v } = {}) {
    const { ctx, w, h } = fitCanvas(cv);

    const n = Math.max(...series.map((s) => s.length), 0) || 1;
    const totals = [];
    for (let i = 0; i < n; i++) totals.push(series.reduce((a, s) => a + (s[i] || 0), 0));
    const max = niceMax(Math.max(...totals, 1));
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, yFmt);

    // bar lebar bertumpuk, sudut atas membulat
    const slot = plotW / n;
    const bw = Math.max(4, Math.min(18, slot * 0.56));
    for (let i = 0; i < n; i++) {
      const x = padL + slot * i + (slot - bw) / 2;
      let acc = 0;
      series.forEach((s, si) => {
        const v = s[i] || 0;
        if (v <= 0) return;
        const hh = (v / max) * plotH;
        const y = padT + plotH - ((acc + v) / max) * plotH;
        ctx.fillStyle = colors[si];
        ctx.beginPath();
        const r = Math.min(2.5, hh / 2, bw / 2);
        const y0 = y, y1 = y + hh;
        ctx.moveTo(x, y1);
        ctx.lineTo(x, y0 + r);
        ctx.quadraticCurveTo(x, y0, x + r, y0);
        ctx.lineTo(x + bw - r, y0);
        ctx.quadraticCurveTo(x + bw, y0, x + bw, y0 + r);
        ctx.lineTo(x + bw, y1);
        ctx.closePath();
        ctx.fill();
        acc += v;
      });
    }
  }

  /* Model 2 — bar tipis berpasangan, seri kedua lebih tinggi & pucat
     (chart2 referensi: garis-garis rapat seperti durasi per request). */
  function drawPaired(cv, base, top, colors, { yFmt = (v) => v } = {}) {
    const { ctx, w, h } = fitCanvas(cv);
    const n = Math.max(base.length, top.length, 1);
    const max = niceMax(Math.max(...base, ...top, 1));
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, yFmt);

    const slot = plotW / n;
    const bw = Math.max(1.5, Math.min(4, slot * 0.26));
    for (let i = 0; i < n; i++) {
      const x = padL + slot * i + slot / 2;
      const vb = base[i] || 0, vt = top[i] || 0;
      // batang tinggi & pucat di belakang
      if (vt > 0) {
        const hh = (vt / max) * plotH;
        ctx.fillStyle = colors[1];
        ctx.fillRect(x - bw * 1.3, padT + plotH - hh, bw, hh);
      }
      // batang gelap di depan
      if (vb > 0) {
        const hh = (vb / max) * plotH;
        ctx.fillStyle = colors[0];
        ctx.fillRect(x + bw * 0.3, padT + plotH - hh, bw, hh);
      }
    }
  }

  /* Model 3 — bar berkelompok, tiap kelompok 3 seri berdampingan
     (chart3 referensi: 3XX / 4XX / 5XX). */
  function drawGrouped(cv, series, colors, { yFmt = (v) => v } = {}) {
    const { ctx, w, h } = fitCanvas(cv);
    const n = Math.max(...series.map((s) => s.length), 0) || 1;
    const max = niceMax(Math.max(...series.flat(), 1));
    const { plotH, plotW, padL, padT } = drawGrid(ctx, w, h, max, yFmt);

    const slot = plotW / n;
    const k = series.length;
    const bw = Math.max(1.5, Math.min(5, (slot * 0.62) / k));
    const groupW = bw * k + (k - 1) * 1;
    for (let i = 0; i < n; i++) {
      const x0 = padL + slot * i + (slot - groupW) / 2;
      series.forEach((s, si) => {
        const v = s[i] || 0;
        if (v <= 0) return;
        const hh = Math.max(1, (v / max) * plotH);
        ctx.fillStyle = colors[si];
        ctx.fillRect(x0 + si * (bw + 1), padT + plotH - hh, bw, hh);
      });
    }
  }

  function pushHist(arr, v, n = HIST) {
    arr.push(v);
    while (arr.length > n) arr.shift();
  }

  function renderCharts() {
    // chart1: bar bertumpuk
    drawStack($("c-tap"), [hist.tap.ok, hist.tap.no], [C.violet, C.amber]);
    // chart2: bar tipis berpasangan
    drawPaired($("c-lat"), hist.lat.avg, hist.lat.max, [C.violet, C.violetPale],
               { yFmt: (v) => v >= 1000 ? (v / 1000).toFixed(1) + "s" : Math.round(v) + "ms" });
    // chart3: bar berkelompok
    drawGrouped($("c-res"), [hist.res.ok, hist.res.retry, hist.res.no],
                [C.violet, C.teal, C.rose]);

    // label sumbu X: waktu tiap bucket (nyata, bukan karangan)
    ["ax-tap", "ax-lat", "ax-res"].forEach((id) => {
      const box = $(id);
      if (!box) return;
      const at = hist.at;
      const picks = [0, Math.floor(at.length / 2), at.length - 1].filter((i) => at[i]);
      box.innerHTML = picks.map((i) => `<span>${at[i]}</span>`).join("") || "<span>—</span>";
    });
  }

  // ── render panel ──
  function renderStats(d) {
    const s = d.stats || {};
    const reg   = s.total_registered ?? 0;
    const entry = s.total_entry ?? 0;
    const tap   = s.total_tap ?? 0;
    const online = s.online_gates ?? 0;
    const gates = Object.keys(s.gates || {});

    $("k-reg").textContent   = reg;
    $("k-entry").textContent = entry;
    $("k-tap").textContent   = tap;
    $("k-gates").textContent = online;
    $("k-gates-tot").textContent = gates.length;
    $("k-entry-foot").textContent = reg ? `${Math.round((entry / reg) * 100)}% dari terdaftar` : "belum ada peserta";
    $("k-gates-foot").textContent = gates.length ? (online === gates.length ? "semua gate terjangkau" : `${gates.length - online} gate tanpa sinyal`) : "menunggu sinyal";

    // sisa kuota: peserta terdaftar yang belum masuk
    // (dihitung backend dari last_entry, bukan counter kumulatif)
    const q = d.quota || {};
    const qEnt = q.entered ?? 0;
    const qReg = q.registered ?? 0;
    $("q-left").textContent = q.not_entered ?? 0;
    $("q-all").textContent  = qReg;
    $("q-in").textContent   = qEnt;
    $("q-out").textContent  = q.not_entered ?? 0;
    $("q-bar").style.width  = qReg ? `${Math.round((qEnt / qReg) * 100)}%` : "0%";
    $("f-max").textContent  = s.token_max ?? q.token_max ?? 1;

    // "Sudah Masuk" pakai angka backend yang sudah benar (bukan counter)
    $("k-entry").textContent = qEnt;
    $("k-entry-foot").textContent = qReg
      ? `${Math.round((qEnt / qReg) * 100)}% dari terdaftar`
      : "belum ada peserta";

    // chart diisi dari analytics backend: hitungan per menit dari gate:log
    const an = d.analytics || {};
    const labels = (an.labels || []).map((m) => m.slice(11, 16));
    const okMin  = an.all_allowed || [];
    const noMin  = an.all_denied  || [];
    hist.tap.ok = okMin.slice(-HIST);
    hist.tap.no = noMin.slice(-HIST);
    hist.at     = labels.slice(-HIST);

    // retry per menit = record dedupe di log saat ini
    const dupByMinute = {};
    (d.log || []).forEach((e) => {
      if (e.status !== "duplicate") return;
      const k = (e.timestamp || "").slice(11, 16);
      dupByMinute[k] = (dupByMinute[k] || 0) + 1;
    });
    hist.res.ok    = hist.tap.ok;
    hist.res.no    = hist.tap.no;
    hist.res.retry = hist.at.map((k) => dupByMinute[k] || 0);

    // latensi LoRa nyata per gate: network["gate_N"].latency (list ms dari receiver)
    const net = d.network || {};
    const latAvg = [], latMax = [];
    Object.values(net).forEach((n) => {
      const lt = n && n.latency;
      if (lt && lt.samples > 0) {
        latAvg.push(lt.avg || 0);
        latMax.push(lt.max || 0);
      }
    });
    if (latAvg.length) {
      pushHist(hist.lat.avg, Math.round(latAvg.reduce((a, b) => a + b, 0) / latAvg.length));
      pushHist(hist.lat.max, Math.max(...latMax));
    } else {
      pushHist(hist.lat.avg, 0);
      pushHist(hist.lat.max, 0);
    }
    renderCharts();

    const nAnom = ((d.anomaly && d.anomaly.active) || d.anomalies || []).length;
    $("nav-anom").textContent = nAnom;
    $("nav-anom").classList.toggle("hot", nAnom > 0);
  }

  // "gate_1" -> "1"
  const gidNum = (k) => String(k).replace(/^gate_/, "");

  function renderGates(stats) {
    const gates = stats.gates || {};
    const ids = Object.keys(gates).sort();
    $("gate-sum").textContent = `${ids.length} gate`;

    // tombol segmen
    const tog = $("gate-toggles");
    const prev = new Set(all(".seg-btn.on", tog).map((b) => b.dataset.g));
    const sel = prev.size ? prev : new Set(ids);
    tog.innerHTML = "";
    if (!ids.length) { tog.innerHTML = `<span class="muted">belum ada gate</span>`; return; }

    const mk = (label, key) => {
      const b = document.createElement("button");
      b.className = "seg-btn" + (sel.has(key) ? " on" : "");
      b.dataset.g = key;
      b.textContent = label;
      b.onclick = () => { b.classList.toggle("on"); renderGateList(stats); };
      tog.appendChild(b);
    };
    if (ids.length > 1) mk("Semua", "ALL");
    ids.forEach((id) => mk(`Gate ${gidNum(id)}`, id));
    renderGateList(stats);
  }

  function renderGateList(stats) {
    const gates = stats.gates || {};
    const net = (last && last.network) || {};
    const active = new Set(all(".seg-btn.on").map((b) => b.dataset.g));
    const showAll = active.has("ALL") || active.size === 0;
    const list = $("gate-list");
    list.innerHTML = "";
    const ids = Object.keys(gates).sort();
    if (!ids.length) { list.innerHTML = `<p class="muted pad">Belum ada gate.</p>`; return; }

    ids.filter((id) => showAll || active.has(id)).forEach((id) => {
      const g = gates[id];
      const n = net[id] || net[`gate_${gidNum(id)}`] || {};
      const row = document.createElement("div");
      row.className = "gate-row";
      const dot = g.online ? "on" : "off";
      const rssi = (n.rssi && n.rssi.current) ? `${n.rssi.current} dBm` : "—";
      const lat  = (n.latency && n.latency.avg > 0) ? `${n.latency.avg} ms` : "—";
      row.innerHTML = `
        <span class="gate-name"><i class="gate-dot ${dot}"></i>Gate ${gidNum(id)}</span>
        <span class="gate-meta">${g.total_tap ?? 0} tap</span>
        <span class="gate-meta">${lat}</span>
        <span class="gate-meta">${rssi}</span>`;
      list.appendChild(row);
    });
  }

  const TAGS = {
    allowed:            ["ok",  "check", "Masuk"],
    denied_token_empty: ["no",  "x",     "Kuota habis"],
    denied_unregistered:["no",  "x",     "Tidak terdaftar"],
    denied_locked:      ["lock","lock",  "Gate terkunci"],
    duplicate:          ["dup", "clock", "Retry"],
  };

  function renderLog(log) {
    const q = ($("q-log").value || "").toLowerCase();
    const rows = (log || []).filter((e) => {
      if (!q) return true;
      return [e.ktp_uid, e.gate_id, e.status, e.command].join(" ").toLowerCase().includes(q);
    });
    $("log-count").textContent = `${rows.length} kejadian`;
    const body = $("log-body");
    body.innerHTML = "";
    if (!rows.length) {
      body.innerHTML = `<tr class="empty-row"><td colspan="6">Belum ada tap.</td></tr>`;
      return;
    }
    rows.slice(0, 200).forEach((e) => {
      const [cls, icon, label] = TAGS[e.status] || ["dup", "clock", e.status || "—"];
      const tr = document.createElement("tr");
      const rssi = (e.rssi !== undefined && e.rssi !== null && e.rssi !== 0) ? `${e.rssi}` : "—";
      tr.innerHTML = `
        <td class="mono">${hm(e.timestamp)}</td>
        <td class="mono strong">${e.ktp_uid || "—"}</td>
        <td>Gate ${gidNum(e.gate_id ?? "—")}</td>
        <td><span class="tag ${cls}"><svg class="ico"><use href="#i-${icon}"/></svg>${label}</span></td>
        <td>${e.token_left !== undefined && e.token_left !== null ? e.token_left : "—"}</td>
        <td class="mono">${rssi}</td>`;
      body.appendChild(tr);
    });
  }

  function renderSecurity(d) {
    // bentuk asli: { window_min, total, reasons:[{status,label,count,last}] }
    const dr = d.deny_reasons || {};
    const rows = (dr.reasons || []).filter((x) => x.count > 0)
      .sort((a, b) => b.count - a.count);
    $("deny-total").textContent = dr.total ?? rows.reduce((a, x) => a + x.count, 0);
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

    // anomali: backend mengirim { anomaly: { active:[...] } }
    const anoms = (d.anomaly && d.anomaly.active) || d.anomalies || [];
    $("anom-badge").textContent = `${anoms.length} anomali`;
    $("anom-badge").className = "badge " + (anoms.length ? "warn" : "ok");
    const al = $("anom-list");
    al.innerHTML = "";
    if (!anoms.length) {
      al.innerHTML = `<li class="muted">Tidak ada anomali.</li>`;
    } else {
      anoms.forEach((a) => {
        const li = document.createElement("li");
        li.className = "anom-item";
        li.innerHTML = `<b>${a.type || a.kind || "anomali"}</b> gate ${a.gate_id ?? "—"}${a.count ? ` · ${a.count}x` : ""}`;
        al.appendChild(li);
      });
    }
  }

  let last = null;

  function renderAll(d) {
    last = d;
    renderStats(d);
    renderGates(d.stats || {});
    renderLog(d.log || []);
    renderSecurity(d);
    $("side-reg").textContent = (d.stats || {}).total_registered ?? 0;
    $("foot-ts").textContent = clock();
  }

  // ── WebSocket ──
  let ws = null, retry = 0, timer = null;

  function setLive(on) {
    $("ws-lbl").textContent = on ? "live" : "menyambung";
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
    ws.onclose = () => {
      setLive(false);
      const wait = Math.min(10000, 1000 * Math.pow(1.6, retry++));
      timer = setTimeout(connect, wait);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  }

  // ── interaksi ──
  function wire() {
    all("[data-scroll]").forEach((b) => {
      b.onclick = () => {
        const target = $(b.dataset.scroll);
        if (!target) return;
        target.scrollIntoView({ behavior: "smooth", block: "start" });
        all("[data-scroll]").forEach((o) => o.classList.remove("is-active"));
        if (b.classList.contains("nav-item") || b.classList.contains("tab")) b.classList.add("is-active");
      };
    });

    $("q-log").oninput = () => last && renderLog(last.log || []);

    $("btn-export").onclick = () => {
      const rows = [["waktu", "kartu", "gate", "status", "kuota", "latensi_ms", "rssi"]];
      ((last && last.log) || []).forEach((e) => rows.push(
        [e.timestamp, e.ktp_uid, e.gate_id, e.status, e.token_left, e.latency_ms, e.rssi]));
      const csv = rows.map((r) => r.map((v) => v ?? "").join(",")).join("\n");
      const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: "log-tap.csv" });
      a.click();
      URL.revokeObjectURL(url);
    };

    $("btn-data").onclick = () => {
      window.open("/api/docs", "_blank", "noopener");
    };

    document.addEventListener("keydown", (e) => {
      if (e.key === "/" && document.activeElement.tagName !== "INPUT") {
        e.preventDefault();
        (document.activeElement === $("q") ? $("q-log") : $("q")).focus();
      }
    });

    window.addEventListener("resize", renderCharts);
  }

  window.renderAll = renderAll;

  // jam lokal
  setInterval(() => { $("clock").textContent = clock(); }, 1000);
  $("clock").textContent = clock();

  wire();
  renderCharts();
  connect();
})();
