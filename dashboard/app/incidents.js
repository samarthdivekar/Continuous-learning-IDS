// Incidents: "What happened, why, and what should we do?" A short list, then one incident explained in plain words.
import { $, catColor, esc, get, int, pct, post, prefs, toast } from "../js/lib/core.js";
import { withBusy } from "../js/lib/ui.js";

let root, list = [], selKey = null, timer, sig = "";
const explained = new Map();      // flow id -> explanation (each takes a few seconds to compute)
const keyOf = (i) => `${i.site}|${i.category}|${i.key_host}`;
const ACTION = { block_source: "Block the attacking computer", rate_limit_to_victim: "Rate-limit traffic to the target",
                 isolate_host: "Isolate the computer", investigate: "Investigate manually" };

export async function mount(el) {
  root = el;
  root.innerHTML = `
    <div class="view-head"><div><h2>Incidents</h2><p>Alarms grouped by attacker. Open one to see why it was flagged and decide what to do.</p></div></div>
    <div class="row c2" style="grid-template-columns:minmax(0,2fr) minmax(0,3fr);margin-top:0">
      <div class="card"><h3>Last hour <span class="muted" id="in-count"></span></h3><div class="inc-list" id="in-list"></div></div>
      <div class="card" id="in-detail"><div class="empty">Select an incident.</div></div>
    </div>`;
  await load();
  timer = setInterval(load, 5000);
}
export const activate = () => load();
export const refresh = () => { sig = ""; load(); };

async function load() {
  if (!root?.isConnected) { clearInterval(timer); return; }
  if (document.hidden || !root.classList.contains("on")) return;
  let d;
  try { d = await get("/live/incidents?windows=500&minutes=60"); } catch (e) { $("#in-list", root).innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  list = d.incidents || [];
  const s = JSON.stringify(list.map((i) => [keyOf(i), i.n_flows, i.record?.status]));
  const badge = document.querySelector("#nav-inc");
  if (badge) { badge.textContent = list.length; badge.classList.toggle("hidden", !list.length); }
  if (s === sig) return;
  sig = s;
  $("#in-count", root).textContent = `· ${list.length}`;
  if (!list.length) { $("#in-list", root).innerHTML = `<div class="empty">No incidents in the last hour. Replay an attack on Monitor to create one.</div>`; return; }
  if (!selKey || !list.some((i) => keyOf(i) === selKey)) selKey = keyOf(list[0]);
  $("#in-list", root).innerHTML = list.map((i) => `
    <button class="inc ${keyOf(i) === selKey ? "on" : ""}" data-k="${esc(keyOf(i))}">
      <span class="t"><span class="swatch" style="background:${catColor(i.category)}"></span>${esc(i.category)} from ${esc(i.key_host)}</span>
      <span class="m">${int(i.n_flows)} flows → ${int(i.n_destinations)} target${i.n_destinations === 1 ? "" : "s"} · ${esc(i.site)}${i.record?.status && i.record.status !== "open" ? ` · ${esc(i.record.status)}` : ""}</span>
    </button>`).join("");
  root.querySelectorAll(".inc").forEach((b) => b.addEventListener("click", () => {
    selKey = b.dataset.k; root.querySelectorAll(".inc").forEach((x) => x.classList.toggle("on", x === b)); detail();
  }));
  detail();
}

async function detail() {
  const i = list.find((x) => keyOf(x) === selKey);
  const el = $("#in-detail", root);
  if (!i) return;
  const p = i.proposed || {};
  el.innerHTML = `
    <h3><span class="swatch" style="background:${catColor(i.category)}"></span>${esc(i.category)} from ${esc(i.key_host)} <span class="tag dry">dry run</span></h3>
    <p class="lead" id="in-why">Working out why it was flagged (a few seconds)…</p>
    <div class="row c3" style="margin-top:0">
      <div><div class="muted small">Flows in this incident</div><b class="num" style="font-size:var(--t-xl)">${int(i.n_flows)}</b></div>
      <div><div class="muted small">Computers it targeted</div><b class="num" style="font-size:var(--t-xl)">${int(i.n_destinations)}</b></div>
      <div><div class="muted small">Detector confidence</div><b class="num" style="font-size:var(--t-xl)">${pct(i.mean_confidence)}</b></div>
    </div>
    <h3 style="margin-top:18px">What gave it away</h3><div class="bars" id="in-bars"></div>
    <h3 style="margin-top:18px">Proposed action</h3>
    <p class="plain"><b>${esc(ACTION[p.action] || p.action || "–")}</b>${p.target ? ` — ${esc(p.target)}` : ""}</p>
    ${p.rules?.linux ? `<div class="rule" style="margin-top:8px">${esc(p.rules.linux)}</div>` : ""}
    <div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap;align-items:center" id="in-decide">
      <button class="btn primary" data-d="approve">Approve</button><button class="btn" data-d="reject">Reject</button>
      <span class="note">Nothing is executed: the decision is recorded for the analyst.</span>
    </div>`;
  el.querySelectorAll("[data-d]").forEach((b) => b.addEventListener("click", () => withBusy(b, () => decide(i, b.dataset.d))));
  const flow = i.flow_ids?.[0];
  if (flow == null) return;
  try {
    if (!explained.has(flow)) explained.set(flow, await get(`/live/explain/${flow}`));
    const ex = explained.get(flow);
    if (selKey !== keyOf(i)) return;
    // the plain part of the explanation; the per-feature numbers are shown as bars below
    $("#in-why", root).textContent = String(ex.summary || "").split(" Strongest evidence")[0];
    const feats = (ex.features || []).filter((f) => f.direction === "towards").slice(0, 5);
    const max = Math.max(...feats.map((f) => f.attribution), 1e-9);
    const nb = ex.context_share ?? 0;
    $("#in-bars", root).innerHTML = feats.map((f) => `<div class="bar"><span>${esc(f.label)}</span><span class="track"><span class="fill" style="display:block;width:${(100 * f.attribution / max).toFixed(0)}%"></span></span><span></span></div>`).join("")
      + `<div class="bar"><span>traffic of neighbouring computers</span><span class="track"><span class="fill blue" style="display:block;width:${(100 * nb).toFixed(0)}%"></span></span><span class="muted small">${pct(nb)} of the evidence</span></div>`;
  } catch { $("#in-why", root).textContent = "The explanation is unavailable (is the model service up?)."; }
}

async function decide(i, decision) {
  const analyst = prefs.get("analyst", "") || "analyst";
  try {
    const a = await post("/live/actions", { site: i.site, category: i.category, target: i.proposed?.target || i.key_host, minutes: 60 });
    const d = a.status === "proposed" ? await post(`/actions/${a.id}/decision`, { decision, analyst, note: null }) : a;
    $("#in-decide", root).innerHTML = `<span class="tag ${d.status === "approved" ? "good" : "bad"}">${esc(d.status)}</span>
      <span class="note">by ${esc(d.decided_by || analyst)} · recorded, not executed</span>`;
    toast(`${i.category} from ${i.key_host}: ${d.status} (dry run)`);
  } catch (e) { toast(e.message); }
}
