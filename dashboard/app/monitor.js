// Monitor: "Is the network under attack right now?" One sentence, four numbers, the timeline, the graph.
import { $, catColor, css, esc, get, int, pct, post, toast } from "../js/lib/core.js";
import { markerPlugin, mount as chart } from "../js/lib/charts.js";
import { GraphView } from "../js/lib/graphview.js";
import { withBusy } from "../js/lib/ui.js";

let root, timer, busy = false, site = null, gview, gWin = null, tlSig = "", marks = [];
const EVENT_VAR = { attack: "--critical", normal: "--good", teach: "--accent", phase: "--muted" };
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const predicted = (w) => Object.entries(w.counts || {}).reduce((a, [k, v]) => a + (k === "Benign" ? 0 : v), 0);
const TL_MIN = 15;

export async function mount(el) {
  root = el;
  root.innerHTML = `
    <div class="view-head"><div><h2>Monitor</h2><p>Is the network under attack right now?</p></div></div>
    <div class="card hero" id="mo-hero">
      <div class="say" id="mo-say"><b class="big">Waiting for traffic…</b></div>
      <div class="controls">
        <select id="mo-cat" aria-label="recorded attack to replay">
          <option>DoS</option><option>PortScan</option><option>DDoS</option><option>BruteForce</option><option>Botnet</option><option>Infiltration</option></select>
        <button class="btn primary" id="mo-replay" title="Feed a real recorded attack (from the test data) through the live detector. Nothing real is attacked.">▶ Replay an attack</button>
      </div>
    </div>
    <div class="seg" id="mo-sites" role="group" aria-label="traffic source" style="margin-top:12px"></div>
    <div class="row k4">
      <div class="card kpi"><div class="label">Traffic · last 5 min</div><div class="value num" id="mo-flows">–</div><div class="detail">network flows scored</div></div>
      <div class="card kpi"><div class="label">Alarms · last 5 min</div><div class="value num" id="mo-alarms">–</div><div class="detail" id="mo-alarms-d">confident detections</div></div>
      <div class="card kpi"><div class="label">Open incidents</div><div class="value num" id="mo-inc">–</div><div class="detail"><a href="#incidents">see why →</a></div></div>
      <div class="card kpi"><div class="label">Detector</div><div class="value" id="mo-model">–</div><div class="detail" id="mo-model-d">version</div></div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3>What happened, minute by minute</h3>
      <p class="sub">grey: all traffic · yellow: traffic the detector thinks is an attack · red: confident alarms · numbered lines: when an attack or phase started</p>
      <div class="chart" style="height:230px"><canvas id="mo-tl"></canvas></div>
      <p class="plain" id="mo-last"></p>
    </div>
    <div class="row c2">
      <div class="card"><h3 id="mo-gtitle">Who is talking to whom</h3>
        <p class="sub">computers are dots, connections are lines · red = part of a detected attack</p>
        <div class="graph-stage" id="mo-graph" style="height:320px"></div></div>
      <div class="card"><h3>Latest alarms</h3><div id="mo-feed"></div></div>
    </div>`;
  gview = new GraphView($("#mo-graph", root));
  $("#mo-replay", root).addEventListener("click", (e) => withBusy(e.target, async () => {
    const category = $("#mo-cat", root).value;
    try {
      const r = await post("/sensor/replay_recorded", { category, site: "sandbox" });
      const hit = Object.entries(r.counts || {}).filter(([k]) => k !== "Benign").reduce((a, [, v]) => a + v, 0);
      toast(`Replayed ${int(r.replayed)} recorded ${category} flows: ${int(hit)} detected as attacks`);
      site = "sandbox"; gWin = null; tlSig = ""; await tick();
    } catch (err) { toast(err.message); }
  }));
  await tick();
  timer = setInterval(tick, 3000);
}
export const activate = () => tick();
export const refresh = () => { tlSig = ""; gWin = null; tick(); };

async function tick() {
  if (!root?.isConnected) { clearInterval(timer); return; }
  if (document.hidden || !root.classList.contains("on") || busy) return;
  busy = true;
  try { await body(); } finally { busy = false; }
}

async function body() {
  let sites;
  try { sites = (await get("/live/sites")).sites; } catch { return; }
  if (site && !sites.some((s) => s.site === site)) site = null;
  if (!site && sites.length) site = [...sites].sort((a, b) => a.seconds_since - b.seconds_since)[0].site;
  const s = sites.find((x) => x.site === site);
  const sitesEl = $("#mo-sites", root);
  sitesEl.innerHTML = sites.length > 1 ? sites.map((x) => `<button data-s="${esc(x.site)}" class="${x.site === site ? "on" : ""}">${esc(x.site)}${x.flagged_5min ? " ●" : ""}</button>`).join("") : "";
  sitesEl.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => { site = b.dataset.s; gWin = null; tlSig = ""; tick(); }));
  document.querySelector("#nav-alarm")?.classList.toggle("hidden", !sites.some((x) => x.flagged_5min > 0));

  const [inc, model] = await Promise.all([
    site ? get(`/live/incidents?site=${encodeURIComponent(site)}&windows=300&minutes=15`).catch(() => null) : null,
    get("/live/model").catch(() => null)]);
  hero(s, inc);
  $("#mo-flows", root).textContent = s ? int(s.flows_5min) : "–";
  $("#mo-alarms", root).textContent = s ? int(s.flagged_5min) : "–";
  $("#mo-alarms-d", root).textContent = s?.unsure_5min ? `${int(s.unsure_5min)} more too uncertain to alarm` : "confident detections";
  $("#mo-inc", root).textContent = inc ? int(inc.incidents.length) : "–";
  if (model) {
    // the version counts every change (teaching AND resets), so count accepted teachings since the last reset instead
    const h = model.history || [];
    const taught = h.slice(h.map((x) => !!x.reset).lastIndexOf(true) + 1).filter((x) => x.accepted).length;
    $("#mo-model", root).textContent = taught ? `Taught ${taught}×` : "Original";
    $("#mo-model-d", root).textContent = taught ? `learned from your labels · version ${model.version}` : "exactly as trained on the datasets";
  }
  if (site) { await timeline(); await graph(); }
}

function hero(s, inc) {
  const box = $("#mo-hero", root), say = $("#mo-say", root);
  if (!s) {
    box.className = "card hero";
    say.innerHTML = `<b class="big">No traffic yet.</b><span>Replay a recorded attack, run the cyber range, or start a sensor.</span>`;
    return;
  }
  if (s.flagged_5min > 0) {
    const top = [...(inc?.incidents || [])].sort((x, y) => String(y.end).localeCompare(String(x.end)))[0];   // the most recent, not the biggest
    box.className = "card hero attack";
    say.innerHTML = `<b class="big">Attack detected on ${esc(s.site)}${top ? `: ${esc(top.category)} from ${esc(top.key_host)}` : ""}</b>
      <span>${int(s.flagged_5min)} alarms in the last 5 minutes${inc ? ` · ${int(inc.incidents.length)} incident${inc.incidents.length === 1 ? "" : "s"} to review` : ""}. Nothing is blocked automatically.</span>`;
  } else {
    box.className = "card hero calm";
    say.innerHTML = `<b class="big">No alarms on ${esc(s.site)} in the last 5 minutes.</b><span>${int(s.flows_5min)} flows scored · ${s.online ? "receiving traffic" : `last traffic ${int(s.seconds_since)} s ago`}.</span>`;
  }
}

async function timeline() {
  const q = `site=${encodeURIComponent(site)}`;
  const [w, ev] = await Promise.all([get(`/live/windows?${q}&limit=600`).catch(() => null), get(`/live/events?${q}&limit=60`).catch(() => null)]);
  if (!w) return;
  const all = w.windows.filter((x) => x.received_at).map((x) => ({ ...x, t: Date.parse(x.received_at), pred: predicted(x) }));
  const sig = JSON.stringify([site, all.at(-1)?.window_id, ev?.events.at(-1)?.id]);
  if (sig === tlSig || !all.length) return;
  tlSig = sig;
  const from = all.at(-1).t - TL_MIN * 60000;
  const wins = all.filter((x) => x.t >= from);
  marks = (ev?.events || []).map((e) => ({ ...e, t: Date.parse(e.at) })).filter((e) => e.t >= from).map((e, i) => ({ ...e, n: i + 1 }));
  const t0 = Math.min(wins[0].t, ...marks.map((e) => e.t));
  const pts = (f) => { const o = []; wins.forEach((x, i) => { if (i && x.t - wins[i - 1].t > 45000) o.push({ x: (wins[i - 1].t - t0) / 1000 + 1, y: null }); o.push({ x: (x.t - t0) / 1000, y: f(x) }); }); return o; };
  const line = (label, v, data, width, a) => ({ label, data, borderColor: css(v), backgroundColor: css(v) + a, fill: true, stepped: true, pointRadius: 0, borderWidth: width });
  chart($("#mo-tl", root), { type: "line",
    data: { datasets: [line("all traffic", "--muted", pts((x) => x.n_flows), 1.5, "26"), line("looks like an attack", "--warn", pts((x) => x.pred), 1.8, "40"),
                       line("alarms", "--critical", pts((x) => x.flagged), 2.2, "66")] },
    options: { animation: false, responsive: true, maintainAspectRatio: false, parsing: false, interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: { legend: { display: false }, tooltip: { callbacks: { title: (it) => clock(t0 + it[0].parsed.x * 1000), label: (c) => ` ${c.dataset.label}: ${int(c.parsed.y)} flows` } } },
      scales: { x: { type: "linear", grid: { display: false }, ticks: { callback: (v) => clock(t0 + v * 1000), maxTicksLimit: 7 } },
                y: { beginAtZero: true, grid: { color: css("--grid") }, ticks: { precision: 0 } } } },
    plugins: [markerPlugin(() => marks.map((e) => ({ x: (e.t - t0) / 1000, color: css(EVENT_VAR[e.kind] || "--muted"), label: String(e.n), alpha: 0.85, width: 2 })))] });
  lastAttack(wins);
  feed(wins);
}

/** One sentence about the latest attack marker: how fast the first alarm came, and how it stood out from normal traffic. */
function lastAttack(wins) {
  const el = $("#mo-last", root);
  const i = marks.map((e) => e.kind).lastIndexOf("attack");
  if (i < 0) { el.innerHTML = marks.length ? "" : `<span class="muted">Replays and the cyber range mark when each attack starts.</span>`; return; }
  const a = marks[i], end = marks[i + 1]?.t ?? Date.now();
  const share = (from, to) => { const w = wins.filter((x) => x.t >= from && x.t < to); const f = w.reduce((s, x) => s + x.n_flows, 0); return f ? w.reduce((s, x) => s + x.pred, 0) / f : null; };
  const inside = wins.filter((x) => x.t >= a.t && x.t < end), first = inside.find((x) => x.flagged > 0);
  const normal = [...marks.slice(0, i)].reverse().find((e) => e.kind === "normal");
  const nEnd = normal ? marks[marks.indexOf(normal) + 1].t : null;
  const sa = share(a.t, end), sn = normal ? share(normal.t, nEnd) : null;
  el.innerHTML = `<b>${a.n} · ${esc(a.label)}</b> — ${first ? `first alarm <b>${Math.round((first.t - a.t) / 1000)} s</b> after it started` : "no alarm yet"}${
    sa != null ? `; <b>${pct(sa)}</b> of its traffic looked like an attack` : ""}${sn != null ? ` (normal traffic before it: ${pct(sn)})` : ""}.`;
}

function feed(wins) {
  const hits = wins.filter((x) => x.flagged > 0).slice(-6).reverse();
  const top = (c) => Object.entries(c || {}).filter(([k]) => k !== "Benign").sort((a, b) => b[1] - a[1])[0];
  $("#mo-feed", root).innerHTML = hits.length ? hits.map((x) => { const t = top(x.counts);
    return `<p class="plain"><span class="mono small muted">${clock(x.t)}</span> &nbsp;<b style="color:var(--critical)">${int(x.flagged)}</b> alarms${
      t ? ` · mostly <span class="swatch" style="background:${catColor(t[0])}"></span>${esc(t[0])}` : ""}</p>`; }).join("")
    : `<div class="empty">No alarms in the last ${TL_MIN} minutes.</div>`;
}

async function graph() {
  const w = await get(`/live/windows?site=${encodeURIComponent(site)}&limit=6`).catch(() => null);
  const latest = w && [...w.windows].reverse().find((x) => x.n_flows > 0);
  if (!latest || latest.window_id === gWin) return;
  gWin = latest.window_id;
  const g = await get(`/live/site_graph?site=${encodeURIComponent(site)}&seconds=120`).catch(() => null);
  if (!g) return;
  gview.mode = "truth"; gview.setData(g);
  $("#mo-gtitle", root).textContent = `Who is talking to whom · ${int(g.n_nodes)} computers, last 2 minutes`;
}
