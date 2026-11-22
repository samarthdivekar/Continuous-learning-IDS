// Live sites: real traffic from sensor machines (src/live). Each sensor uploads short capture chunks;
// the server converts them with the pinned CICFlowMeter, scores them with the live model and files them
// per site. Here you watch per-site traffic, triage incidents (dry-run rules), label flows and adapt the
// model without forgetting. Distinct from "Drift replay", which replays the recorded dataset.
import { catColor, css, esc, get, int, pct, post, toast } from "../lib/core.js";
import { markerPlugin, mount as mountChart } from "../lib/charts.js";
import { GraphView } from "../lib/graphview.js";
import { withBusy } from "../lib/ui.js";

let root, timer, ticking = false, tickAgain = false, sel = null, teachSel, incSig = "", gview, gWindow = null, tlSig = "", tlEvents = [];

const CLASSES = ["Benign", "BruteForce", "DoS", "WebAttack", "Infiltration", "Botnet", "PortScan", "DDoS"];

export async function mount(el) {
  root = el;
  const stepNum = (n) => `<span style="display:inline-grid;place-items:center;width:24px;height:24px;border-radius:50%;background:var(--accent);color:#fff;font-size:13px;font-weight:700;margin-right:9px;vertical-align:middle">${n}</span>`;
  root.innerHTML = `
    <div class="view-head"><div><h2>Live sites</h2>
      <p>Watch traffic get scored by the model in real time, then teach it. Follow the three steps below.
      Nothing is ever blocked — proposed actions are a dry run.</p></div>
      <div class="toolbar">
        <button class="btn" id="st-reset" title="Forget live learning and go back to the trained model">⟲ Reset model</button>
      </div></div>

    <div class="card" id="st-step1" style="margin-bottom:16px">
      <div class="card-head"><div><h3>${stepNum(1)}Get traffic in</h3>
        <p class="sub">pick any source — the easiest is the sandbox replay (safe, nothing real is attacked)</p></div></div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:4px">
        <label class="inline">Replay a recorded attack:
          <select id="st-replay-cat" aria-label="recorded attack to replay">
            <option>DoS</option><option>PortScan</option><option>DDoS</option>
            <option>BruteForce</option><option>Infiltration</option><option>Botnet</option></select></label>
        <button class="btn primary" id="st-replay" title="Feed a real recorded window of this attack through the live scorer">▶ Replay into the live view</button>
      </div>
      <p class="note" style="margin-top:12px"><b>Other sources:</b> run the <b>cyber range</b> in the desktop app (isolated containers: office traffic and an attacker, streamed live),
        or start a sensor on a machine: <span class="mono">python sensor/agent.py --server http://THIS-PC:8000 --site home --iface &lt;n&gt;</span></p>
      <div id="st-nosites" class="empty" style="margin-top:10px"><span class="title">No traffic yet</span>Replay an attack above (or run the cyber range) and it appears below within a few seconds.</div>
    </div>

    <section id="st-step2" class="hidden" style="margin-bottom:16px">
      <h3 style="margin:0 0 4px">${stepNum(2)}Watch it scored</h3>
      <p class="sub" style="margin:0 0 12px">each source is a <b>site</b>; a red number means the model flagged attacks there</p>
      <div id="st-sites" class="grid g4" style="margin-bottom:16px"></div>
      <div class="card" id="st-timeline" style="margin-bottom:16px">
        <div class="card-head"><div><h3 id="st-tltitle">Attack timeline</h3>
          <p class="sub">every capture chunk as it reached the console: flows (grey) and flows the model flagged (red). Dashed lines mark
          when something started &mdash; an attack, normal traffic, teaching. Sandbox replays and the cyber range mark themselves.</p></div></div>
        <div class="chart" style="height:220px"><canvas id="st-tl-c"></canvas></div>
        <div id="st-tl-phases" style="margin-top:12px"></div><div id="st-tl-feed" style="margin-top:12px"></div></div>
      <div class="card" id="st-graphcard">
        <div class="card-head"><div><h3 id="st-gtitle">Live traffic graph</h3>
          <p class="sub" id="st-gsub">hosts are dots, flows are lines; red = the model predicts an attack. Scroll to zoom, drag to pan, hover a host.</p></div>
          <div class="toolbar"><button class="icon-btn small" id="st-gfit" title="Fit the graph">⤢ Fit</button></div></div>
        <div class="graph-stage" id="st-gstage" style="height:340px"></div>
        <div class="legend" id="st-glegend" style="margin-top:10px"></div></div>
    </section>

    <section id="st-step3" class="hidden">
      <h3 style="margin:0 0 4px">${stepNum(3)}Review &amp; teach</h3>
      <p class="sub" style="margin:0 0 12px">triage the incidents, then label traffic and adapt — the model learns without forgetting</p>
      <div class="card" id="st-model" style="margin-bottom:16px"></div>
      <div class="grid g-8-4">
        <div class="card"><div class="card-head"><div><h3>Incidents <span id="st-scope" class="muted"></span></h3>
          <p class="sub">confident alarms of the last 15 minutes, grouped by attacker/victim. <b>Triage →</b> opens one in the
          <a href="#soc">Incident queue</a> (why it was flagged, the dry-run rule, approve / reject, status); <b>Confirm</b> and
          <b>Normal</b> label its flows for teaching.</p></div></div>
          <div id="st-incidents"></div></div>
        <div class="grid" style="gap:16px">
          <div class="card"><h3>Unsure — needs an analyst</h3><p class="sub">the model could not tell attack from normal (its calibrated prediction set held both), so no alarm was raised</p>
            <div id="st-unsure"></div></div>
          <div class="card"><h3>Unfamiliar traffic</h3><p class="sub">called benign but unlike anything seen in training — candidates for a new attack</p>
            <div id="st-unfamiliar"></div></div>
          <div class="card"><h3>Teach the model</h3>
            <p class="sub">label recent traffic, then adapt. Adaptation is gated: if it would forget old attacks, it is rolled back.</p>
            <div id="st-teach"></div></div>
        </div>
      </div>
    </section>`;
  root.querySelector("#st-reset").addEventListener("click", (e) =>
    withBusy(e.target, async () => { try { const r = await post("/live/reset"); toast(`model reset to v${r.version}`); await tick(); } catch (err) { toast(err.message); } }));
  root.querySelector("#st-replay").addEventListener("click", (e) => withBusy(e.target, async () => {
    const category = root.querySelector("#st-replay-cat").value;
    try {
      const r = await post("/sensor/replay_recorded", { category, site: "sandbox" });
      const flagged = r.counts ? Object.entries(r.counts).filter(([k]) => k !== "Benign").map(([k, v]) => `${v} ${k}`).join(", ") : "";
      toast(`Replayed ${r.replayed} recorded ${category} flows → ${flagged || "all benign"}`);
      sel = "sandbox"; gWindow = null; await tick();
    } catch (err) { toast(err.message); }
  }));
  gview = new GraphView(root.querySelector("#st-gstage"));
  root.querySelector("#st-gfit").addEventListener("click", () => gview.fit());
  await tick();
  timer = setInterval(tick, 2000);
}

export function refresh() { tick(); }
export function activate() { tick(); }

// Views stay mounted when hidden, so the 2 s poll runs only while this tab is on screen, and never overlaps
// itself (a slow tick used to stack up behind the next one and keep the API busy on every other tab).
async function tick() {
  if (!root || !root.isConnected) { clearInterval(timer); return; }
  if (document.hidden || !root.closest(".view")?.classList.contains("on")) return;
  if (ticking) { tickAgain = true; return; }       // a click asked for fresh data mid-poll: run once more after
  ticking = true;
  try { do { tickAgain = false; await tickBody(); } while (tickAgain); } finally { ticking = false; }
}

async function tickBody() {
  let sites;
  try { sites = (await get("/live/sites")).sites; } catch { return; }
  const hasData = sites.length > 0;
  // Steps 2 and 3 stay hidden until some traffic arrives, so an empty tab is one clear call to action
  // instead of a wall of empty panels.
  root.querySelector("#st-nosites").style.display = hasData ? "none" : "";
  root.querySelector("#st-step2").classList.toggle("hidden", !hasData);
  root.querySelector("#st-step3").classList.toggle("hidden", !hasData);
  if (!hasData) return;
  renderSites(sites);
  if (sel && !sites.some((s) => s.site === sel)) sel = null;
  // default to the site that sent traffic most recently, not the first in the list (often an old, idle one)
  if (!sel && sites.length) sel = [...sites].sort((x, y) => (x.seconds_since ?? 1e12) - (y.seconds_since ?? 1e12))[0].site;
  root.querySelector("#st-scope").textContent = sel ? `· ${sel}` : "· all sites";

  const badge = document.querySelector("#sites-badge");
  if (badge) badge.classList.toggle("hidden", !sites.some((s) => s.online && s.flows_5min));

  await renderTimeline();
  await renderModel();
  await renderDrift();
  const q = sel ? `site=${encodeURIComponent(sel)}&windows=200&minutes=15` : "windows=200&minutes=15";
  const inc = await get(`/live/incidents?${q}`).catch(() => null);
  if (inc) {
    // re-render the incident list only when it actually changed, so clicks/scroll are not interrupted
    const sig = JSON.stringify([sel, inc.n_flows, inc.incidents.map((i) => [i.category, i.key_host, i.n_flows, i.record?.status]),
      inc.unfamiliar.map((u) => [u.host, u.flows]), (inc.unsure || []).map((u) => [u.host, u.flows])]);
    if (sig !== incSig) { incSig = sig; renderIncidents(inc); renderUnfamiliar(inc.unfamiliar); renderUnsure(inc.unsure || []); }
  }
  // the teach panel has a text input; rebuild it only when the selected site changes
  if (sel !== teachSel) { teachSel = sel; renderTeach(sel); gWindow = null; }
  await renderGraph();
}

// ------------------------------------------------------------------ attack timeline
const EVENT_VAR = { attack: "--critical", normal: "--good", teach: "--accent", phase: "--muted" };
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

const TL_MINUTES = 15;          // the timeline shows the site's last 15 minutes of chunks
const GAP_SECONDS = 45;         // a longer silence between chunks breaks the line instead of drawing a flat plateau
const predicted = (x) => Object.entries(x.counts || {}).reduce((a, [k, v]) => a + (k === "Benign" ? 0 : v), 0);

async function renderTimeline() {
  const site = sel ? `site=${encodeURIComponent(sel)}&` : "";
  const [w, ev] = await Promise.all([get(`/live/windows?${site}limit=600`).catch(() => null),
                                     get(`/live/events?${site}limit=60`).catch(() => null)]);
  if (!w) return;
  const all = w.windows.filter((x) => x.received_at).map((x) => ({ ...x, t: Date.parse(x.received_at), pred: predicted(x) }));
  // redraw only when a new chunk or event arrived (the poll runs every 2 s)
  const sig = JSON.stringify([sel, all.at(-1)?.window_id, ev?.events.at(-1)?.id]);
  if (sig === tlSig) return;
  tlSig = sig;
  root.querySelector("#st-tltitle").textContent = `Attack timeline${sel ? ` · ${sel}` : ""} · last ${TL_MINUTES} min`;
  if (!all.length) { root.querySelector("#st-tl-phases").innerHTML = `<div class="empty">No chunks from this site yet.</div>`; return; }
  const from = all.at(-1).t - TL_MINUTES * 60000;
  const wins = all.filter((x) => x.t >= from);
  const events = (ev?.events || []).map((e) => ({ ...e, t: Date.parse(e.at) })).filter((e) => e.t >= from);
  tlEvents = events.map((e, i) => ({ ...e, n: i + 1 }));
  const t0 = Math.min(wins[0].t, ...events.map((e) => e.t));
  const pts = (val) => {
    const out = [];
    wins.forEach((x, i) => {
      if (i && x.t - wins[i - 1].t > GAP_SECONDS * 1000) out.push({ x: (wins[i - 1].t - t0) / 1000 + 1, y: null });
      out.push({ x: (x.t - t0) / 1000, y: val(x) });
    });
    return out;
  };
  const line = (label, v, data, width, alpha) => ({ label, data, borderColor: css(v), backgroundColor: css(v) + alpha,
    fill: true, stepped: true, pointRadius: 0, borderWidth: width, spanGaps: false });
  mountChart(root.querySelector("#st-tl-c"), {
    type: "line",
    data: { datasets: [line("flows", "--muted", pts((x) => x.n_flows), 1.5, "26"),
                       line("predicted attack", "--warn", pts((x) => x.pred), 1.8, "40"),
                       line("alarms (confident)", "--critical", pts((x) => x.flagged), 2.2, "66")] },
    options: { animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: { legend: { display: true, position: "bottom" },
        tooltip: { callbacks: { title: (items) => clock(t0 + items[0].parsed.x * 1000), label: (c) => ` ${c.dataset.label}: ${int(c.parsed.y)}` } } },
      scales: { x: { type: "linear", grid: { display: false }, ticks: { callback: (v) => clock(t0 + v * 1000), maxTicksLimit: 8 } },
                y: { beginAtZero: true, grid: { color: css("--grid") }, ticks: { precision: 0 } } } },
    plugins: [markerPlugin(() => tlEvents.map((e) => ({ x: (e.t - t0) / 1000, color: css(EVENT_VAR[e.kind] || "--muted"),
      label: String(e.n), alpha: 0.85, width: 2 })))],
  });
  renderPhases(wins, tlEvents);
  renderFeed(wins);
}

/** Each phase, measured from the chunks that reached the console between one event and the next. */
function renderPhases(wins, events) {
  const el = root.querySelector("#st-tl-phases");
  if (!events.length) {
    el.innerHTML = `<p class="note">No events marked here in the last ${TL_MINUTES} minutes: run the cyber range or a sandbox replay to see phases measured.</p>`;
    return;
  }
  const now = Date.now();
  let lastNormal = null;
  const rows = events.map((e, i) => {
    const end = events[i + 1]?.t ?? now;
    const inside = wins.filter((x) => x.t >= e.t && x.t < end);
    const sum = (f) => inside.reduce((a, x) => a + f(x), 0);
    const flows = sum((x) => x.n_flows), alarms = sum((x) => x.flagged);
    const cats = {};
    inside.forEach((x) => Object.entries(x.counts || {}).forEach(([k, v]) => { cats[k] = (cats[k] || 0) + v; }));
    const total = Object.values(cats).reduce((a, v) => a + v, 0);
    const top = Object.entries(cats).filter(([k]) => k !== "Benign").sort((a, b) => b[1] - a[1])[0];
    const minutes = Math.max((end - e.t) / 60000, 1 / 60);
    const first = inside.find((x) => x.flagged > 0);
    const r = { e, flows, pred: total ? (total - (cats.Benign || 0)) / total : null, top, topShare: top && total ? top[1] / total : null,
                perMin: alarms / minutes, delay: first ? Math.round((first.t - e.t) / 1000) : null, baseline: lastNormal };
    if (e.kind === "normal") lastNormal = r;
    return r;
  });
  const vsNormal = (r, f, fmt) => (r.e.kind === "attack" && r.baseline ? ` <span class="muted small">(normal ${fmt(f(r.baseline))})</span>` : "");
  el.innerHTML = `<div class="table-wrap"><table class="data"><thead><tr><th>#</th><th>Started</th><th>What</th><th class="num">Flows</th>
    <th class="num">Predicted attack</th><th>Top predicted category</th><th class="num">Alarms / min</th><th class="num">First alarm</th></tr></thead><tbody>${rows.map((r) => `
    <tr><td class="num"><b style="color:${css(EVENT_VAR[r.e.kind] || "--muted")}">${r.e.n}</b></td><td class="mono small">${clock(r.e.t)}</td>
      <td>${esc(r.e.label)}</td><td class="num">${int(r.flows)}</td>
      <td class="num">${r.pred == null ? "–" : pct(r.pred)}${vsNormal(r, (b) => b.pred, (v) => pct(v))}</td>
      <td>${r.top ? `<span class="swatch" style="background:${catColor(r.top[0])}"></span>${esc(r.top[0])} ${pct(r.topShare)}` : "–"}${
        r.e.kind === "attack" && r.baseline?.top && r.top ? ` <span class="muted small">(normal: ${esc(r.baseline.top[0])} ${pct(r.baseline.topShare)})</span>` : ""}</td>
      <td class="num">${Math.round(r.perMin)}${vsNormal(r, (b) => b.perMin, (v) => Math.round(v))}</td>
      <td class="num">${r.e.kind === "attack" ? (r.delay == null ? "none yet" : `${r.delay} s`) : ""}</td></tr>`).join("")}</tbody></table></div>
    <p class="note"><b>Predicted attack</b>: share of flows the model labels as any attack. <b>Alarms</b>: only the confident ones — flows
    the model is unsure about go to the analyst instead of raising an alarm. <b>First alarm</b>: time from the attack's start to the
    first alarm reaching the console (capture, flow extraction and scoring included). On a network the model has not learned yet it
    also labels normal traffic as attacks, so compare each attack with the normal phase before it.</p>`;
}

/** The newest chunks with alerts, newest first. */
function renderFeed(wins) {
  const hits = wins.filter((x) => x.flagged > 0).slice(-8).reverse();
  const top = (c) => Object.entries(c || {}).filter(([k]) => k !== "Benign").sort((a, b) => b[1] - a[1])[0];
  root.querySelector("#st-tl-feed").innerHTML = `<h3 style="margin:0 0 6px">Latest alarms</h3>` + (hits.length
    ? hits.map((x) => { const t = top(x.counts);
        return `<div class="note" style="margin:0 0 4px"><span class="mono small">${clock(x.t)}</span> ·
          <b style="color:var(--critical)">${int(x.flagged)}</b> of ${int(x.n_flows)} flows${t ? ` · mostly <span class="swatch" style="background:${catColor(t[0])}"></span>${esc(t[0])}` : ""}</div>`; }).join("")
    : `<p class="note">No alerts on this site yet.</p>`);
}

async function renderGraph() {
  // show the most recent non-empty window of the selected site, reloading only when a newer one arrives
  const q = sel ? `?site=${encodeURIComponent(sel)}&limit=8` : "?limit=8";
  const w = await get(`/live/windows${q}`).catch(() => null);
  const latest = w && [...w.windows].reverse().find((x) => x.n_flows > 0);
  if (!latest) {
    if (gWindow !== "none") { gWindow = "none"; gview.setData({ nodes: [], edges: [] });
      root.querySelector("#st-gsub").textContent = "waiting for traffic from this site…";
      root.querySelector("#st-glegend").innerHTML = ""; }
    return;
  }
  if (latest.window_id === gWindow) return;
  gWindow = latest.window_id;
  // the site's last two minutes: the same span each chunk is scored in (one chunk alone is a few flows)
  const g = await get(`/live/site_graph?site=${encodeURIComponent(latest.site)}&seconds=120`).catch(() => null);
  if (!g || gWindow !== latest.window_id) return;
  gview.mode = "truth";
  gview.setData(g);
  const age = latest.received_at ? Math.max(0, Math.round((Date.now() - Date.parse(latest.received_at)) / 1000)) : null;
  root.querySelector("#st-gtitle").textContent = `Live traffic graph · ${esc(latest.site)}`;
  root.querySelector("#st-gsub").innerHTML = `last 2 min · ${int(g.n_nodes)} hosts, ${int(g.n_edges)} flows · ${int(g.n_attack_edges)} predicted attack` +
    (g.truncated ? ` · showing the busiest ${g.nodes.length} hosts` : "") +
    (age != null ? ` · newest chunk ${age}s ago` : "");
  const cats = Object.entries(g.category_counts || {});
  root.querySelector("#st-glegend").innerHTML = (cats.length
    ? cats.map(([c, v]) => `<span class="item" style="cursor:default"><i class="line" style="background:${catColor(c)}"></i>${esc(c)} <span class="muted num">${int(v)}</span></span>`).join("")
    : `<span class="item" style="cursor:default"><i class="line" style="background:var(--benign-edge)"></i>all benign</span>`)
    + `<span class="item" style="cursor:default"><i class="line" style="background:var(--critical);height:10px;width:10px;border-radius:50%"></i>host in a predicted attack</span>`;
}

function renderSites(sites) {
  root.querySelector("#st-sites").innerHTML = sites.map((s) => {
    const on = s.site === sel;
    const alert = s.flagged_5min > 0;
    return `<button class="card kpi site-card${on ? " hl" : ""}" data-site="${esc(s.site)}" style="text-align:left;cursor:pointer;border-color:${alert ? "var(--critical)" : on ? "var(--accent)" : ""}">
      <div class="label" style="display:flex;align-items:center;gap:6px">
        <span class="dot" style="background:${s.online ? "var(--good)" : "var(--muted)"};width:8px;height:8px;border-radius:50%;display:inline-block"></span>
        ${esc(s.site)}</div>
      <div class="value num" style="font-size:26px;color:${alert ? "var(--critical)" : "var(--ink)"}">${int(s.flagged_5min)}</div>
      <div class="note">flagged / 5 min · ${int(s.flows_5min)} flows · ${s.online ? "online" : `${int(s.seconds_since)}s ago`}${s.unsure_5min ? ` · <span style="color:var(--warn)">${int(s.unsure_5min)} unsure</span>` : ""}${s.unfamiliar_5min ? ` · <span style="color:var(--warn)">${int(s.unfamiliar_5min)} unfamiliar</span>` : ""}</div>
    </button>`;
  }).join("");
  root.querySelectorAll(".site-card").forEach((b) => b.addEventListener("click", () => { sel = b.dataset.site; tick(); }));
}

async function renderModel() {
  const m = await get("/live/model").catch(() => null);
  const el = root.querySelector("#st-model");
  if (!m) { el.innerHTML = `<div class="empty">Live model unavailable (is the model service up?).</div>`; return; }
  // the newest few events since the last reset: older history is noise on a working screen
  const all = (m.history || []).slice().reverse();
  const cut = all.findIndex((h) => h.reset);
  const hist = (cut === -1 ? all : all.slice(0, cut + 1)).slice(0, 4);
  el.innerHTML = `<div class="card-head"><div><h3>Live model · v${int(m.version)}</h3>
    <p class="sub">teaching keeps the last epoch that passes the gate: it is rolled back if it forgets (old-attack macro-F1
    −${pct(m.max_drop, 0)}, any category −${pct(m.max_recall_drop ?? 0.05, 0)}) or adds false alarms (+${pct(m.max_fpr_rise ?? 0.005, 1)})</p></div></div>
    ${hist.length ? hist.map((h) => {
      if (h.reset) return `<div class="note" style="padding:4px 0"><span class="tag">reset</span> back to the trained model</div>`;
      const ok = h.accepted;
      return `<div class="note" style="padding:4px 0">${ok ? '<span class="tag good">adapted</span>' : '<span class="tag warn">rolled back</span>'}
        v${int(h.version)} · ${int(h.labelled_flows)} labels · old-attack F1 ${f3(h.old_attacks_before?.macro_f1)} → ${f3(h.old_attacks_after?.macro_f1)}${
        h.site_holdout ? ` · site false alarms ${pct(h.site_holdout.fpr_before)} → ${pct(h.site_holdout.fpr_after)}` : ""}${
        ok && h.epochs_kept ? ` · ${int(h.epochs_kept)} epoch${h.epochs_kept > 1 ? "s" : ""}` : ""}${
        ok ? "" : `<div class="muted">${esc(h.reason || "")}</div>`}</div>`;
    }).join("") : `<p class="note">No live adaptations yet — the model is exactly as trained.</p>`}`;
}

async function renderDrift() {
  const el = root.querySelector("#st-drift");
  if (!el) return;
  const d = await get("/live/drift").catch(() => null);
  const s = d && d.sites.find((x) => x.site === sel);
  if (!s) { el.innerHTML = "Drift: no new analyst labels for this site yet."; return; }
  const rate = `the model disagreed with your labels on <b>${pct(s.error_rate)}</b> of ${int(s.labelled)} new labels`;
  el.innerHTML = !s.enough_labels ? `Drift: ${rate} (needs ${int(d.min_labels)}+ labels to judge).`
    : s.adapt_recommended ? `<span style="color:var(--warn)"><b>Drift detected:</b> ${rate} — adapting is recommended.</span>`
    : `Drift: ${rate} — below the ${pct(d.threshold, 0)} threshold.`;
}

// flow ids of the rows on screen, by key: an incident can hold thousands, so they stay out of the DOM
let rowFlows = {};

/** Compact incident summary. Triage (why, rule, approve / reject, status) happens in the Incident queue. */
function renderIncidents(inc) {
  const el = root.querySelector("#st-incidents");
  if (!inc.incidents.length) {
    el.innerHTML = `<div class="empty">No confident alarm in the last 15 minutes${sel ? ` from ${esc(sel)}` : ""}. ${int(inc.n_flows)} flows seen.</div>`;
    return;
  }
  const STATUS_TAG = { open: "warn", reopened: "bad", acknowledged: "", closed: "good" };
  inc.incidents.forEach((i, k) => { rowFlows[`inc${k}`] = i.flow_ids || []; });
  el.innerHTML = inc.incidents.map((i, k) => {
    const r = i.record || {};
    return `<div class="incident" style="display:grid;grid-template-columns:1fr auto;gap:6px 12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--grid)">
      <div><span class="tag" style="background:${catColor(i.category)};color:#fff">${esc(i.category)}</span>
        <b class="mono">${esc(i.key_host)}</b> <span class="muted">${i.key_role === "source" ? "attacking" : "attacked"}</span>
        ${r.id ? `<span class="muted">· #${int(r.id)}</span> <span class="tag ${STATUS_TAG[r.status] ?? ""}">${esc(r.status)}</span>` : ""}
        <div class="note">${int(i.n_flows)} flows · ${int(i.n_sources)} → ${int(i.n_destinations)} hosts · conf ${pct(i.mean_confidence, 0)}${
          i.category_uncertain_share >= 0.5 ? ` · <span style="color:var(--warn)" title="sure it is an attack, less sure which kind">kind uncertain</span>` : ""}${
          i.top_ports?.length ? ` · ports ${i.top_ports.slice(0, 4).map((x) => esc(x)).join(", ")}` : ""}</div></div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end">
        ${r.id ? `<button class="btn small primary" data-triage="${int(r.id)}" title="Open in the Incident queue: why it was flagged, the rule, approve or reject">Triage →</button>` : ""}
        <button class="btn small" data-rows="inc${k}" data-cat="${esc(i.category)}" title="Teach: these flows are ${esc(i.category)}">Confirm</button>
        <button class="btn small ghost" data-rows="inc${k}" data-cat="Benign" title="Teach: these flows are normal (a false alarm)">Normal</button>
      </div></div>`;
  }).join("");
  el.querySelectorAll("[data-triage]").forEach((b) => b.addEventListener("click", () => {
    try { sessionStorage.setItem("gnnids.openIncident", b.dataset.triage); } catch { /* ignore */ }
    location.hash = "soc";
  }));
  bindLabelButtons(el);
}

/** One host's flows with a compact label picker (instead of a button per category). */
function picker(key, options, title) {
  return `<div style="display:flex;gap:6px;margin-top:6px">
    <select data-pick="${key}" aria-label="${esc(title)}" style="flex:1">${options.map((c) => `<option value="${c}">${c === "Benign" ? "Normal" : c}</option>`).join("")}</select>
    <button class="btn small" data-pick-go="${key}">Label</button></div>`;
}

function renderUnsure(list) {
  const el = root.querySelector("#st-unsure");
  if (!list.length) { el.innerHTML = `<div class="empty">The model was sure about every recent flow.</div>`; return; }
  el.innerHTML = list.slice(0, 8).map((u, k) => {
    rowFlows[`uns${k}`] = u.flow_ids || [];
    const lean = Object.entries(u.leaning || {}).sort((a, b) => b[1] - a[1]).map(([c, v]) => `${esc(c)} ${int(v)}`).join(", ");
    return `<div style="padding:8px 0;border-bottom:1px solid var(--grid)">
      <div style="display:flex;justify-content:space-between"><b class="mono">${esc(u.host)}</b><span class="num">${int(u.flows)} flows</span></div>
      <div class="note">${esc(u.site)} · leaning ${lean}</div>${picker(`uns${k}`, CLASSES, `label ${u.host}'s flows`)}</div>`;
  }).join("") + (list.length > 8 ? `<p class="note">+ ${int(list.length - 8)} more hosts</p>` : "");
  bindLabelButtons(el);
}

function renderUnfamiliar(unf) {
  const el = root.querySelector("#st-unfamiliar");
  if (!unf || !unf.length) { el.innerHTML = `<div class="empty">Nothing unfamiliar.</div>`; return; }
  el.innerHTML = unf.slice(0, 8).map((u, k) => {
    rowFlows[`unf${k}`] = u.flow_ids || [];
    return `<div style="padding:8px 0;border-bottom:1px solid var(--grid)">
      <div style="display:flex;justify-content:space-between"><b class="mono">${esc(u.host)}</b><span class="num">${int(u.flows)} flows</span></div>
      <div class="note">${esc(u.site)} · ${int(u.destinations)} destinations${u.ports?.length ? ` · ports ${u.ports.slice(0, 6).map((x) => esc(x)).join(", ")}` : ""}</div>
      ${picker(`unf${k}`, CLASSES, `label ${u.host}'s flows`)}</div>`;
  }).join("") + (unf.length > 8 ? `<p class="note">+ ${int(unf.length - 8)} more hosts</p>` : "");
  bindLabelButtons(el);
}

function bindLabelButtons(el) {
  el.querySelectorAll("[data-rows]").forEach((b) => b.addEventListener("click", () =>
    withBusy(b, () => labelIds(rowFlows[b.dataset.rows] || [], b.dataset.cat))));
  el.querySelectorAll("[data-pick-go]").forEach((b) => b.addEventListener("click", () => withBusy(b, () => {
    const cat = el.querySelector(`[data-pick="${b.dataset.pickGo}"]`).value;
    return labelIds(rowFlows[b.dataset.pickGo] || [], cat);
  })));
}

function renderTeach(site) {
  const el = root.querySelector("#st-teach");
  el.innerHTML = `
    <label class="field"><span>If recent traffic${site ? ` from <b>${esc(site)}</b>` : ""} is all normal, say so:</span></label>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px">
      last <input id="st-min" type="number" value="5" min="1" max="240" style="width:64px"> min →
      <button class="btn small" id="st-normal" ${site ? "" : "disabled title='pick a site first'"}>Mark normal</button>
    </div>
    <div id="st-drift" class="note" style="margin-bottom:10px"></div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <button class="btn primary" id="st-adapt">Adapt model now</button>
      <span class="note">learns from every label not yet used</span>
    </div>
    <p id="st-adapt-out" class="note" style="margin-top:8px"></p>`;
  const normal = el.querySelector("#st-normal");
  if (normal) normal.addEventListener("click", () => withBusy(normal, async () => {
    try {
      const r = await post("/live/label", { label: "Benign", site, last_minutes: Number(el.querySelector("#st-min").value) });
      toast(`labelled ${r.labelled} flows normal` + (r.skipped_suspicious ? ` · skipped ${r.skipped_suspicious} flagged/unfamiliar flows (label those individually)` : ""));
    } catch (e) { toast(e.message); }
  }));
  el.querySelector("#st-adapt").addEventListener("click", (e) => withBusy(e.target, async () => {
    const out = el.querySelector("#st-adapt-out");
    try {
      const r = await post("/live/adapt", site ? { site } : {});
      out.innerHTML = r.accepted
        ? `<span style="color:var(--good)">Adapted to v${int(r.version)} from ${int(r.labelled_flows)} labels (${int(r.epochs_kept)} epoch${r.epochs_kept > 1 ? "s" : ""}). Old-attack macro-F1 ${f3(r.old_attacks_before.macro_f1)} → ${f3(r.old_attacks_after.macro_f1)}${
            r.site_holdout ? `; this site's false alarms ${pct(r.site_holdout.fpr_before)} → ${pct(r.site_holdout.fpr_after)}` : ""}.</span>`
        : `<span style="color:var(--warn)">Rolled back: ${esc(r.reason || "would forget old attacks")}.</span>`;
      await tick();
    } catch (err) { out.textContent = err.message; }
  }));
}

async function labelIds(ids, category) {
  if (!ids || !ids.length) { toast("no flows to label"); return; }
  try { const r = await post("/live/label", { label: category, flow_ids: ids }); toast(`labelled ${r.labelled} flows as ${category}`); }
  catch (e) { toast(e.message); }
}

const f3 = (v) => (v == null || Number.isNaN(v) ? "–" : Number(v).toFixed(3));
