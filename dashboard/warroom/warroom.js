// War Room: the blue team's wall for the Red-vs-Blue demo. Polls the API; every number shown is measured
// by the back end (nothing is simulated here). Reuses the console's API helper, changes nothing in it.
import { esc, get, int, post } from "../js/lib/core.js";

const SITE = "war-room";
const $ = (s) => document.querySelector(s);
const MITRE = { PortScan: ["T1046", "Network Service Discovery"], BruteForce: ["T1110", "Brute Force"],
  DoS: ["T1499", "Endpoint Denial of Service"], DDoS: ["T1498", "Network Denial of Service"],
  WebAttack: ["T1190", "Exploit Public-Facing Application"], Infiltration: ["T1046", "Internal discovery after compromise"],
  Botnet: ["T1071", "Application Layer Protocol (C2)"] };
const CAT = { Benign: "#3a465c", PortScan: "#ff9f1a", BruteForce: "#ff5c8a", DoS: "#ff3b3b", DDoS: "#ff2d2d",
  WebAttack: "#c084fc", Infiltration: "#f97316", Botnet: "#e11d48" };
const ROLE = { "10.89.0.10": "web", "10.89.0.11": "ssh", "10.89.0.12": "files-1", "10.89.0.13": "files-2",
  "10.89.0.14": "files-3", "10.89.0.21": "ws-21", "10.89.0.22": "ws-22", "10.89.0.23": "ws-23",
  "10.89.0.24": "ws-24", "10.89.0.25": "ws-25", "10.89.0.26": "ws-26", "10.89.0.27": "ws-27",
  "10.89.0.28": "ws-28", "10.89.0.29": "ws-29 (hacked)", "10.89.0.100": "ATTACKER", "10.89.0.101": "bot-101", "10.89.0.102": "bot-102",
  "10.89.0.103": "bot-103" };
const RED_TEAM = new Set(["10.89.0.100", "10.89.0.101", "10.89.0.102", "10.89.0.103", "10.89.0.29"]);

const S = { summary: null, incidents: [], explain: new Map(), seenIncidents: new Set(), sound: false,
  meter: null, prevMeter: null, shadow: null, blocks: [], busy: false, lastVersion: null, firstLoad: true };
try { S.sound = localStorage.getItem("gnnids.wr.sound") === "1"; } catch { /* private mode */ }

function toast(msg, ms = 3500) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), ms);
}

// ------------------------------------------------------------------ sound (generated, no files)
let actx = null;
function beep() {
  if (!S.sound) return;
  try {
    actx = actx || new AudioContext();
    [0, 0.28, 0.56].forEach((t) => {
      const o = actx.createOscillator(), g = actx.createGain();
      o.type = "square"; o.frequency.value = 880; g.gain.value = 0.06;
      o.connect(g).connect(actx.destination); o.start(actx.currentTime + t); o.stop(actx.currentTime + t + 0.18);
    });
  } catch { /* no audio */ }
}
function setSound(on) {
  S.sound = on; try { localStorage.setItem("gnnids.wr.sound", on ? "1" : "0"); } catch { /* */ }
  $("#b-sound").textContent = on ? "🔊 sound on" : "🔇 sound off";
  if (on) beep();
}

// ------------------------------------------------------------------ graph (d3 force, persistent nodes)
const svg = d3.select("#graph");
const view = svg.append("g");                                   // pan / zoom layer
const gLinks = view.append("g"), gNodes = view.append("g");
const zoom = d3.zoom().scaleExtent([0.3, 4]).on("zoom", (e) => view.attr("transform", e.transform));
svg.call(zoom).on("dblclick.zoom", null);
const drag = d3.drag()
  .on("start", (e, d) => { if (!e.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
  .on("drag", (e, d) => { d.fx = e.x; d.fy = e.y; })
  .on("end", (e, d) => { if (!e.active) sim.alphaTarget(0.02); d.fx = null; d.fy = null; });
let nodes = new Map(), sim = null;
function graphSize() { const r = $("#graph").getBoundingClientRect(); return [Math.max(r.width, 300), Math.max(r.height, 300)]; }
function initSim() {
  const [w, h] = graphSize();
  sim = d3.forceSimulation().force("charge", d3.forceManyBody().strength(-1100)).force("center", d3.forceCenter(w / 2, h / 2))
    .force("link", d3.forceLink().id((d) => d.ip).distance(170).strength(0.2)).force("collide", d3.forceCollide(44))
    .on("tick", tick).alphaTarget(0.02);                      // keeps a gentle, living motion
}
function tick() {
  gLinks.selectAll("line").attr("x1", (d) => d.source.x).attr("y1", (d) => d.source.y).attr("x2", (d) => d.target.x).attr("y2", (d) => d.target.y);
  gNodes.selectAll("g.node").attr("transform", (d) => `translate(${d.x},${d.y})`);
}
function drawGraph(g) {
  if (!sim) initSim();
  const blocked = new Set(S.blocks.filter((b) => b.status === "BLOCKED").map((b) => b.target));
  const keep = new Map();
  for (const n of g.nodes || []) {
    const old = nodes.get(n.ip) || { ip: n.ip, x: undefined, y: undefined };
    keep.set(n.ip, Object.assign(old, n));
  }
  nodes = keep;
  const byId = new Map(g.nodes.map((n) => [n.id, n.ip]));
  const links = (g.edges || []).map((e) => ({ source: byId.get(e.source), target: byId.get(e.target), cat: e.category,
    flows: e.flows, atk: e.attack_flows })).filter((l) => l.source && l.target);
  const attackers = new Set();
  for (const l of links) if (l.atk > 0 && l.cat !== "Benign") {
    // the attacking end: a red-team address if present, else the source
    if (RED_TEAM.has(l.source) || !RED_TEAM.has(l.target)) attackers.add(l.source); else attackers.add(l.target);
  }
  const L = gLinks.selectAll("line").data(links, (d) => `${d.source.ip || d.source}>${d.target.ip || d.target}`);
  L.exit().remove();
  L.enter().append("line").merge(L).attr("class", (d) => "link" + (d.cat !== "Benign" ? " atk" : ""))
    .attr("stroke", (d) => CAT[d.cat] || "#ff3b3b").attr("stroke-width", (d) => Math.min(9, 1.2 + Math.log2(1 + d.flows)));
  const N = gNodes.selectAll("g.node").data([...nodes.values()], (d) => d.ip);
  N.exit().remove();
  const enter = N.enter().append("g").attr("class", "node").call(drag);
  enter.append("circle");
  enter.append("text").attr("dy", 34).attr("text-anchor", "middle");
  const all = enter.merge(N);
  all.attr("class", (d) => "node" + (blocked.has(d.ip) ? " blocked" : attackers.has(d.ip) ? " attacker" : ""));
  all.select("circle").attr("r", (d) => (attackers.has(d.ip) ? 14 : 9 + Math.min(9, Math.log2(1 + d.degree))))
    .attr("fill", (d) => (d.attack_degree > 0 ? "#ff9f1a" : ROLE[d.ip]?.startsWith("ws") ? "#4d8dff" : "#8ea2c4"));
  all.select("text").text((d) => (blocked.has(d.ip) ? "BLOCKED " : "") + (ROLE[d.ip] || d.ip));
  sim.nodes([...nodes.values()]);
  sim.force("link").links(links);
  sim.alpha(Math.max(sim.alpha(), 0.25)).restart();
  const cats = Object.keys(g.category_counts || {});
  $("#legend").innerHTML = [["Benign", "normal"], ...cats.map((c) => [c, c])]
    .map(([c, t]) => `<span><i style="background:${CAT[c] || "#ff3b3b"}"></i>${esc(t)}</span>`).join("");
  $("#g-hint").textContent = `${int(g.n_nodes)} hosts · ${int(g.n_edges)} connections in the last 60 s · ${int(g.n_attack_edges)} raised an alarm`;
}
window.addEventListener("resize", () => { if (sim) { const [w, h] = graphSize(); sim.force("center", d3.forceCenter(w / 2, h / 2)).alpha(0.3).restart(); } });

// ------------------------------------------------------------------ stopwatch
function renderWatch() {
  const runs = S.summary?.runs || [];
  const w = $("#watch"), sub = $("#watch-sub");
  const r = runs[0];
  if (!r) { w.className = "watch"; w.innerHTML = "00.0<small>s</small>"; return; }
  $("#w-name").textContent = `${r.name} · ${r.mitre} ${r.mitre_name}`;
  const launched = Date.parse(r.launched_at);
  const graceOver = r.ended_at && Date.now() - Date.parse(r.ended_at) > 60_000;
  if (r.detected) {
    w.className = "watch detected"; w.innerHTML = `${r.time_to_detect_s.toFixed(1)}<small>s</small>`;
    sub.innerHTML = `<b>DETECTED</b> as ${esc(Object.keys(r.predicted).sort((a, b) => r.predicted[b] - r.predicted[a])[0] || "")}
      · ${int(r.alarm_flows)} alarms on ${int(r.attack_flows)} attack flows (incl. capture + flow extraction + scoring)`;
  } else if (graceOver) {
    w.className = "watch missed"; w.innerHTML = "NOT DETECTED";
    sub.textContent = `${int(r.attack_flows)} attack flows reached the IDS, ${int(r.flagged_flows)} looked suspicious, none raised a confident alarm.`;
  } else {
    w.className = "watch running"; w.innerHTML = `${((Date.now() - launched) / 1000).toFixed(1)}<small>s</small>`;
    sub.textContent = r.status === "running" ? "Attack running… waiting for the first alarm on the attacker's traffic." :
      "Attack finished; still waiting for its last captures to be scored.";
  }
  $("#runs").innerHTML = runs.slice(0, 6).map((x) => {
    const st = x.detected ? `<span class="ok">${x.time_to_detect_s.toFixed(1)} s</span>` :
      (x.ended_at && Date.now() - Date.parse(x.ended_at) > 60_000) ? `<span class="no">missed</span>` : `<span class="wait">running</span>`;
    return `<div class="r"><span>${esc(x.name)}</span>${st}<span>${int(x.alarm_flows)}/${int(x.attack_flows)} alarms</span></div>`;
  }).join("");
}

// ------------------------------------------------------------------ incident
function topIncident() {
  const open = S.incidents.filter((i) => !["closed"].includes(i.record?.status));
  return open[0] || null;
}
function renderIncident() {
  const inc = topIncident();
  const el = $("#incident");
  $("#i-count").textContent = S.incidents.length ? `${S.incidents.length} open` : "";
  const banner = $("#banner");
  if (!inc) {
    el.innerHTML = `<div class="empty">No incident. The detector has raised no alarm on the range in the last 5 minutes.</div>`;
    banner.hidden = true; return;
  }
  const [code, name] = MITRE[inc.category] || ["–", ""];
  const blk = S.blocks.find((b) => b.target === inc.proposed?.target && b.status === "BLOCKED");
  banner.hidden = !!blk;
  $("#banner-text").textContent = `ALARM · ${inc.category} from ${inc.key_host}${ROLE[inc.key_host] ? " (" + ROLE[inc.key_host] + ")" : ""}`;
  $("#banner-mitre").textContent = `MITRE ATT&CK ${code} · ${name}`;
  const key = `${inc.category}|${inc.key_host}`;
  const ex = S.explain.get(key);
  const p = inc.proposed || {};
  el.innerHTML = `
    <div class="inc-title"><span class="cat">${esc(inc.category)}</span> from <span>${esc(inc.key_host)}</span>
      <span class="tag mitre">${esc(code)} ${esc(name)}</span>${blk ? `<span class="tag blocked">BLOCKED</span>` : ""}</div>
    <div class="inc-facts"><span><b>${int(inc.n_flows)}</b>flows</span><span><b>${int(inc.n_destinations)}</b>targets</span>
      <span><b>${(inc.top_ports || []).slice(0, 4).join(", ") || "–"}</b>top ports</span></div>
    <div class="inc-reason">${ex ? esc(ex) : esc(p.rationale || "")}</div>
    <div class="note">Suggested rule (${esc(p.action || "")}), applied only inside the range and only after you approve:</div>
    <div class="rule">${esc(p.rules?.linux || "–")}</div>
    <div class="btns">${blk ? `<button class="btn undo" id="i-undo">Undo block</button>
        <span class="note">rule active on ${blk.containers.length} range hosts since ${new Date(blk.applied_at).toLocaleTimeString()}</span>` :
      `<button class="btn approve" id="i-approve">Approve &amp; block</button><button class="btn dismiss" id="i-dismiss">Dismiss</button>
       <span class="note">Nothing is applied without this click.</span>`}</div>`;
  $("#i-approve")?.addEventListener("click", (e) => approve(inc, e.target));
  $("#i-dismiss")?.addEventListener("click", (e) => dismiss(inc, e.target));
  $("#i-undo")?.addEventListener("click", (e) => undo(blk, e.target));
  if (!ex && inc.flow_ids?.length && !S.explain.has(key + "?")) {
    S.explain.set(key + "?", 1);
    get(`/live/explain/${inc.flow_ids[0]}`).then((x) => {
      S.explain.set(key, String(x.summary || "").split(" Strongest evidence")[0]); renderIncident();
    }).catch(() => {});
  }
}
async function approve(inc, btn) {
  btn.disabled = true;
  try {
    const a = await post("/live/actions", { site: SITE, category: inc.category, target: inc.proposed.target, minutes: 5 });
    if (a.status === "proposed") await post(`/actions/${a.id}/decision`, { decision: "approve", analyst: "war-room" });
    const blk = await post("/range/enforce", { action_id: a.id, analyst: "war-room" });
    toast(`BLOCKED ${blk.target} on ${blk.containers.length} range hosts`);
    await refreshSummary();
  } catch (e) { toast(e.message, 6000); btn.disabled = false; }
}
async function dismiss(inc, btn) {
  btn.disabled = true;
  try { await post(`/live/incident_records/${inc.record.id}/status`, { status: "closed", analyst: "war-room", note: "dismissed in the War Room" }); await refreshIncidents(); }
  catch (e) { toast(e.message); btn.disabled = false; }
}
async function undo(blk, btn) {
  btn.disabled = true;
  try { await post(`/range/blocks/${blk.id}/undo`, { analyst: "war-room" }); toast(`Block on ${blk.target} removed`); await refreshSummary(); }
  catch (e) { toast(e.message); btn.disabled = false; }
}

// ------------------------------------------------------------------ memory meter
function renderMeter() {
  const m = S.meter, sh = S.shadow?.available ? S.shadow : null, pv = S.prevMeter;
  if (!m) return;
  const cats = Object.keys(m.recall_per_category);
  const bar = (cls, v, prev) => `<div class="mbar ${cls}${v < 0.5 ? " collapsed" : ""}"><span class="fill" style="width:${(v * 100).toFixed(1)}%"></span>
      ${prev != null ? `<span class="prev" style="left:calc(${(prev * 100).toFixed(1)}% - 1px)"></span>` : ""}<span class="val">${(v * 100).toFixed(0)}%</span></div>`;
  $("#meter").innerHTML = `<div class="mhead"><span>attack class</span><span>ours (deployed, v${m.version})</span><span>naive retraining${sh ? "" : " (not run)"}</span></div>` +
    cats.map((c) => `<div class="mrow"><span class="name" style="color:${CAT[c] || "#fff"}">${esc(c)}</span>
      ${bar("ours", m.recall_per_category[c], pv?.recall_per_category?.[c])}
      ${sh ? bar("naive", sh.recall_per_category[c] ?? 0, null) : `<div class="mbar naive"><span class="val" style="color:var(--muted)">–</span></div>`}</div>`).join("") +
    `<div class="mfoot">macro-F1 on old attacks: <b>ours ${m.macro_f1.toFixed(3)}</b>${sh ? ` · naive ${sh.macro_f1.toFixed(3)}` : ""} ·
     measured on ${int(m.n_flows)} held-out flows in ${m.seconds}s${sh ? ` · naive: ${esc(sh.info.settings)}, ${sh.info.epochs} epochs, never deployed` : ""}</div>`;
}
async function refreshMeter(force) {
  const v = S.summary?.model?.version;
  if (!force && v === S.lastVersion && S.meter) return;
  try {
    const m = await get("/warroom/meter");
    if (S.meter && S.meter.version !== m.version) S.prevMeter = S.meter;
    S.meter = m; S.lastVersion = v; renderMeter();
  } catch (e) { $("#meter").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

// ------------------------------------------------------------------ learning acts
function setBusy(on) { S.busy = on; document.querySelectorAll(".act").forEach((b) => (b.disabled = on)); }
async function act(btn, fn) {
  if (S.busy) return;
  setBusy(true);
  try { await fn(); } catch (e) { $("#result").innerHTML = `<b class="bad">${esc(e.message)}</b>`; } finally { setBusy(false); refreshSummary(); }
}
function showVerdict(title, sub, pass) {
  $("#v-title").textContent = title; $("#v-sub").innerHTML = sub;
  document.querySelector(".verdict-box").classList.toggle("pass", !!pass);
  $("#verdict").hidden = false;
}
function wireActs() {
  $("#a-normal").addEventListener("click", (e) => act(e.target, async () => {
    const r = await post("/warroom/mark_normal", { minutes: 5 });
    $("#result").innerHTML = `${int(r.labelled)} range flows labelled <b class="ok">normal</b> (attacker addresses excluded: exact ground truth).`;
  }));
  $("#a-label").addEventListener("click", (e) => act(e.target, async () => {
    const run = S.summary?.runs?.[0];
    if (!run) throw new Error("no attack run yet");
    const r = await post("/warroom/label_run", { run_id: run.id });
    $("#result").innerHTML = `${int(r.labelled)} flows of “${esc(run.name)}” labelled <b>${esc(r.label)}</b>.`;
  }));
  $("#a-teach").addEventListener("click", (e) => act(e.target, async () => {
    const r = await post("/warroom/teach", { minutes: 30 });
    $("#result").innerHTML = r.accepted ? `<b class="ok">ACCEPTED</b> · now v${r.version} · ${r.epochs_kept}/${r.epochs_max} epochs kept ·
      old-attack macro-F1 ${r.old_attacks_before.macro_f1.toFixed(3)} → ${r.old_attacks_after.macro_f1.toFixed(3)} · ${r.seconds}s` :
      `<b class="bad">ROLLED BACK</b> · ${esc(r.reason)} · ${r.seconds}s`;
    await refreshMeter(true);
  }));
  $("#a-naive").addEventListener("click", (e) => act(e.target, async () => {
    const r = await post("/warroom/naive", { minutes: 30 });
    S.shadow = r; renderMeter();
    const lost = Object.entries(r.recall_per_category).filter(([c, v]) => (S.meter?.recall_per_category?.[c] ?? 0) - v > 0.05).map(([c]) => c);
    $("#result").innerHTML = `Naive copy trained in ${r.info.seconds}s (never deployed). ${lost.length ? `<b class="bad">Forgot: ${esc(lost.join(", "))}</b>` : "It kept the old classes this time."}`;
  }));
  $("#a-bad").addEventListener("click", (e) => act(e.target, async () => {
    const r = await post("/warroom/bad_update", { minutes: 30 });
    if (r.gate_rejected) {
      const lost = r.forgotten?.length ? `would forget <b>${esc(r.forgotten.join(", "))}</b>` : "would fail the safety check";
      showVerdict("UPDATE REJECTED", `${lost}<br><span style="font-size:18px;color:#b4bfd1">${esc(r.reason)}<br>Rolled back: the deployed model is unchanged (v${r.version}).</span>`);
      $("#result").innerHTML = `<b class="bad">ROLLED BACK</b> · bad update rejected in ${r.seconds}s`;
    } else {
      showVerdict("Gate did not reject it", `${esc(r.reason)}`, true);
      $("#result").innerHTML = `<b>Gate passed the sabotage candidate</b> · not deployed (sabotage test)`;
    }
  }));
  $("#v-close").addEventListener("click", () => ($("#verdict").hidden = true));
}
function renderProgress(p) {
  const box = $("#progress");
  if (!p?.busy) { box.hidden = true; return; }
  box.hidden = false;
  const frac = p.epochs_max ? Math.min(1, (p.epoch || 0) / p.epochs_max) : 0.1;
  $("#p-fill").style.width = `${(frac * 100).toFixed(0)}%`;
  const kind = { teach: "Teaching (replay + EWC)", naive: "Naive retraining", bad_update: "Bad update" }[p.kind] || p.kind;
  $("#p-text").textContent = `${kind}: ${p.phase}${p.epoch ? ` · epoch ${p.epoch}/${p.epochs_max}` : ""} · ${Math.round(Date.now() / 1000 - p.started)}s`;
}

// ------------------------------------------------------------------ polling
async function refreshSummary() {
  try {
    const s = await get("/warroom/summary");
    S.summary = s; S.blocks = s.range.blocks || [];
    const r = s.range;
    $("#c-rate").textContent = r.up ? r.flows_per_s : "off";
    $("#c-flows").textContent = int(r.flows_scored);
    $("#c-ms").textContent = r.infer_ms != null ? Number(r.infer_ms).toFixed(1) : "–";
    $("#c-lat").textContent = r.last_latency_s != null ? `${r.last_latency_s}s` : "–";
    S.thr = r.alarm_min_confidence ?? 0;
    if (document.activeElement !== $("#c-thr")) $("#c-thr").value = String(S.thr);
    const lu = s.model.last_update;
    $("#c-model").innerHTML = `v${s.model.version} ${lu ? `<span class="pill ${lu.status === "ACCEPTED" ? "ok" : "bad"}">${lu.status}</span>` :
      `<span class="pill">${s.model.started_from ? "DEMO START" : "TRAINED"}</span>`}`;
    document.querySelector(".dot-live").style.background = r.up && r.streaming ? "" : "#555";
    renderWatch(); renderProgress(s.progress);
    const run = s.runs?.[0];
    $("#a-label-sub").textContent = run ? `“${run.name}” → ${run.category}` : "no attack yet";
    $("#l-status").textContent = lu ? `last update: ${lu.status} (${lu.kind})` : "";
    refreshMeter(false);
  } catch (e) { $("#c-rate").textContent = "API?"; }
}
async function refreshIncidents() {
  try {
    const d = await get(`/live/incidents?site=${SITE}&minutes=5&windows=200&min_confidence=${S.thr || 0}`);
    S.incidents = d.incidents || [];
    const fresh = S.incidents.filter((i) => !S.seenIncidents.has(`${i.category}|${i.key_host}`));
    fresh.forEach((i) => S.seenIncidents.add(`${i.category}|${i.key_host}`));
    if (fresh.length && !S.firstLoad) beep();
    S.firstLoad = false;
    renderIncident();
    $("#peace").hidden = S.incidents.length > 0 || !S.summary?.range?.up;
  } catch { /* keep the last view */ }
}
async function refreshGraph() {
  // same rule as the alarm banner: an edge is red only if its flows raised ALARMS (confident, >= threshold)
  try { drawGraph(await get(`/live/site_graph?site=${SITE}&seconds=60&max_nodes=60&alarms_only=true&min_confidence=${S.thr || 0}`)); } catch { /* */ }
}
async function refreshDrift() {
  try {
    const d = await get("/warroom/drift");
    const el = $("#c-drift");
    if (!d.available) { el.innerHTML = `<span class="pill">n/a</span>`; return; }
    el.innerHTML = d.drift ? `<span class="pill warn" title="ADWIN: error ${d.last_detection.from} → ${d.last_detection.to}">DRIFT</span>` :
      `<span class="pill ok" title="${int(d.labelled)} labelled flows watched">stable</span>`;
  } catch { /* */ }
}

$("#b-sound").addEventListener("click", () => setSound(!S.sound));
$("#c-thr").addEventListener("change", async (e) => {
  try { await post("/range/settings", { alarm_min_confidence: Number(e.target.value) }); toast(`Alarm threshold: confidence ≥ ${e.target.value === "0" ? "any" : e.target.value}`); }
  catch (err) { toast(err.message); }
  await refreshSummary(); refreshIncidents();
});
setSound(S.sound);
setInterval(() => ($("#clock").textContent = new Date().toLocaleTimeString()), 1000);
wireActs();
refreshSummary(); refreshIncidents(); refreshGraph(); refreshDrift();
setInterval(refreshSummary, 2000);
setInterval(refreshIncidents, 3000);
setInterval(refreshGraph, 3000);
setInterval(refreshDrift, 5000);
setInterval(renderWatch, 100);
get("/warroom/meter?which=shadow").then((s) => { S.shadow = s; renderMeter(); }).catch(() => {});


// ------------------------------------------------------------------ graph tools + live resize
document.getElementById("g-fit").addEventListener("click", () => svg.transition().duration(500).call(zoom.transform, d3.zoomIdentity));
document.getElementById("g-shake").addEventListener("click", () => {
  nodes.forEach((n) => { n.fx = null; n.fy = null; });
  if (sim) sim.alpha(1).restart();
});
new ResizeObserver(() => {
  if (!sim) return;
  const [w, h] = graphSize();
  sim.force("center", d3.forceCenter(w / 2, h / 2)).alpha(0.3).restart();
}).observe(document.querySelector(".graph-card"));

// ------------------------------------------------------------------ movable, resizable panels (layout kept per browser)
const grid = document.querySelector(".grid");
const LKEY = "gnnids.wr.layout";
function saveLayout() {
  const cards = [...grid.querySelectorAll(".card")].map((c) => ({ id: c.dataset.card, wide: c.classList.contains("wide"),
    h: c.style.height || null }));
  try { localStorage.setItem(LKEY, JSON.stringify(cards)); } catch { /* private mode */ }
}
function loadLayout() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(LKEY) || "null"); } catch { /* */ }
  if (!Array.isArray(saved)) return;
  for (const c of saved) {
    const el = grid.querySelector(`.card[data-card="${c.id}"]`);
    if (!el) continue;
    grid.appendChild(el);
    el.classList.toggle("wide", !!c.wide);
    if (c.h) el.style.height = c.h;
  }
}
loadLayout();
let dragged = null;
grid.querySelectorAll(".card").forEach((card) => {
  const grip = card.querySelector(".grip");
  grip.addEventListener("pointerdown", () => (card.draggable = true));
  card.addEventListener("dragstart", (e) => { dragged = card; card.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
  card.addEventListener("dragend", () => {
    card.draggable = false; card.classList.remove("dragging");
    grid.querySelectorAll(".drop-target").forEach((x) => x.classList.remove("drop-target")); saveLayout();
  });
  card.addEventListener("dragover", (e) => { if (dragged && dragged !== card) { e.preventDefault(); card.classList.add("drop-target"); } });
  card.addEventListener("dragleave", () => card.classList.remove("drop-target"));
  card.addEventListener("drop", (e) => {
    e.preventDefault(); card.classList.remove("drop-target");
    if (!dragged || dragged === card) return;
    const cards = [...grid.children];
    if (cards.indexOf(dragged) < cards.indexOf(card)) card.after(dragged); else card.before(dragged);
  });
  card.querySelector(".size").addEventListener("click", () => { card.classList.toggle("wide"); saveLayout(); });
  new ResizeObserver(() => { if (card.style.height) saveLayout(); }).observe(card);
});
