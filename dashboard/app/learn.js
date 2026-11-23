// Learn: "Can it learn a new attack without forgetting the old ones?" Label → teach → safety check.
import { $, catColor, esc, f3, get, int, pct, post, toast } from "../js/lib/core.js";
import { withBusy } from "../js/lib/ui.js";

let root, site = null;

export async function mount(el) {
  root = el;
  root.innerHTML = `
    <div class="view-head"><div><h2>Learn</h2>
      <p>Teach the detector what it got right or wrong on your network. A safety check rejects any update that would make it
      forget the attacks it already knows.</p></div>
      <button class="btn" id="le-reset" title="Forget everything taught here and go back to the model trained on the datasets">⟲ Back to the trained detector</button></div>
    <div class="seg" id="le-sites" role="group" aria-label="traffic source" style="margin-bottom:12px"></div>
    <div class="row" style="margin-top:0;grid-template-columns:minmax(0,5fr) minmax(0,3fr) minmax(0,4fr)">
      <div class="card"><h3><span class="step-n">1</span>Tell it what you saw</h3>
        <p class="sub">for each incident: a real attack, or a false alarm?</p>
        <div id="le-label"></div>
        <p class="plain" style="margin-top:14px">Everything else this source sent in the last
          <input id="le-min" type="number" value="5" min="1" max="240" style="width:56px"> minutes was normal:</p>
        <button class="btn small" id="le-normal" style="margin-top:6px">Mark as normal</button></div>
      <div class="card"><h3><span class="step-n">2</span>Teach it</h3>
        <p class="sub">the detector retrains on your labels plus stored examples of old attacks, so it does not forget them</p>
        <button class="btn primary" id="le-adapt">Teach the detector</button>
        <p class="plain muted" id="le-adapt-note">Takes up to a minute. The detector keeps working meanwhile.</p></div>
      <div class="card"><h3><span class="step-n">3</span>Safety check</h3>
        <p class="sub">tested on recorded attacks it learned before: rolled back if it would forget them or raise more false alarms</p>
        <div id="le-check"><div class="empty">No teaching yet.</div></div></div>
    </div>
    <div class="card" style="margin-top:16px"><h3>Teaching history</h3><div id="le-hist"></div></div>`;
  $("#le-reset", root).addEventListener("click", (e) => withBusy(e.target, async () => {
    try { const r = await post("/live/reset"); toast(`Back to the trained detector (v${r.version}).`); await render(); } catch (err) { toast(err.message); }
  }));
  $("#le-normal", root).addEventListener("click", (e) => withBusy(e.target, async () => {
    if (!site) return toast("No traffic yet.");
    try {
      const r = await post("/live/label", { label: "Benign", site, last_minutes: Number($("#le-min", root).value) });
      toast(`${int(r.labelled)} flows marked normal${r.skipped_suspicious ? ` (${int(r.skipped_suspicious)} suspicious flows left for you to decide)` : ""}.`);
    } catch (err) { toast(err.message); }
  }));
  $("#le-adapt", root).addEventListener("click", (e) => withBusy(e.target, async () => {
    $("#le-adapt-note", root).textContent = "Teaching…";
    try {
      const r = await post("/live/adapt", site ? { site } : {});
      $("#le-adapt-note", root).innerHTML = r.accepted ? `<span style="color:var(--good)">Done: now version ${int(r.version)}.</span>` : `<span style="color:var(--warn)">Rolled back by the safety check.</span>`;
      check(r);
      await render();
    } catch (err) { $("#le-adapt-note", root).textContent = err.message; }
  }));
  await render();
}
export const activate = () => render();
export const refresh = () => render();

async function render() {
  const sites = (await get("/live/sites").catch(() => ({ sites: [] }))).sites;
  if (site && !sites.some((s) => s.site === site)) site = null;
  if (!site && sites.length) site = [...sites].sort((a, b) => a.seconds_since - b.seconds_since)[0].site;
  const sEl = $("#le-sites", root);
  sEl.innerHTML = sites.length > 1 ? sites.map((s) => `<button data-s="${esc(s.site)}" class="${s.site === site ? "on" : ""}">${esc(s.site)}</button>`).join("") : "";
  sEl.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => { site = b.dataset.s; render(); }));
  await labels();
  const m = await get("/live/model").catch(() => null);
  if (!m) { $("#le-hist", root).innerHTML = `<div class="empty">The model service is not reachable.</div>`; return; }
  const hist = m.history || [];
  const runs = hist.slice(hist.map((h) => !!h.reset).lastIndexOf(true) + 1);   // teachings since the last reset
  if (runs.length) check(runs.at(-1));
  $("#le-hist", root).innerHTML = runs.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Update</th><th>Result</th>
      <th class="num">Labels used</th><th class="num">Old attacks: score before → after</th><th class="num">False alarms before → after</th></tr></thead><tbody>${
      runs.slice().reverse().map((h, k) => `<tr><td>#${runs.length - k}</td><td>${h.accepted ? `<span class="tag good">kept · v${int(h.version)}</span>` : `<span class="tag bad">rolled back</span>`}</td>
      <td class="num">${int(h.labelled_flows)}</td><td class="num">${f3(h.old_attacks_before?.macro_f1)} → ${f3(h.old_attacks_after?.macro_f1)}</td>
      <td class="num">${pct(h.old_attacks_before?.fpr, 2)} → ${pct(h.old_attacks_after?.fpr, 2)}</td></tr>`).join("")}</tbody></table></div>`
    : `<div class="empty">Nothing taught yet: the detector is exactly as trained on the datasets.</div>`;
}

async function labels() {
  const el = $("#le-label", root);
  if (!site) { el.innerHTML = `<div class="empty">No traffic yet. Replay an attack on Monitor or run the cyber range.</div>`; return; }
  const d = await get(`/live/incidents?site=${encodeURIComponent(site)}&windows=300&minutes=30`).catch(() => null);
  const inc = (d?.incidents || []).slice(0, 5);
  if (!inc.length) { el.innerHTML = `<p class="plain muted">No incidents on ${esc(site)} in the last 30 minutes.</p>`; return; }
  el.innerHTML = inc.map((i, k) => `
    <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid var(--border)">
      <span><span class="swatch" style="background:${catColor(i.category)}"></span><b>${esc(i.category)}</b> from ${esc(i.key_host)}
        <span class="muted small">· ${int(i.n_flows)} flows${i.labelled ? ` · ${int(i.labelled)} labelled` : ""}</span></span>
      <span style="display:flex;gap:6px;white-space:nowrap;flex:none"><button class="btn small" data-k="${k}" data-l="${esc(i.category)}">Real attack</button>
        <button class="btn small" data-k="${k}" data-l="Benign">False alarm</button></span></div>`).join("");
  el.querySelectorAll("button[data-k]").forEach((b) => b.addEventListener("click", () => withBusy(b, async () => {
    const i = inc[Number(b.dataset.k)];
    try { const r = await post("/live/label", { label: b.dataset.l, flow_ids: i.flow_ids || [] });
      toast(`${int(r.labelled)} flows labelled ${b.dataset.l === "Benign" ? "normal" : b.dataset.l}.`); await labels(); }
    catch (err) { toast(err.message); }
  })));
}

/** The safety check of one teaching run, in three plain lines and the per-attack scores it kept. */
function check(h) {
  const b = h.old_attacks_before || {}, a = h.old_attacks_after || {};
  const cats = Object.entries(a.recall_per_category || {});
  $("#le-check", root).innerHTML = `
    <p class="plain" style="font-size:var(--t-lg)">${h.accepted ? `<b style="color:var(--good)">Kept.</b> It learned without forgetting.` : `<b style="color:var(--warn)">Rolled back.</b> ${esc(h.reason || "It would have forgotten old attacks.")}`}</p>
    <p class="plain">Old attacks: score <b>${f3(b.macro_f1)} → ${f3(a.macro_f1)}</b> · false alarms on recorded normal traffic <b>${pct(b.fpr, 2)} → ${pct(a.fpr, 2)}</b>${
      h.site_holdout ? ` · on this network <b>${pct(h.site_holdout.fpr_before)} → ${pct(h.site_holdout.fpr_after)}</b>` : ""}</p>
    ${cats.length ? `<div class="bars" style="margin-top:10px">${cats.map(([c, v]) => `<div class="bar"><span><span class="swatch" style="background:${catColor(c)}"></span>${esc(c)} still caught</span>
      <span class="track"><span class="fill blue" style="display:block;width:${(100 * v).toFixed(0)}%"></span></span><span class="num small">${pct(v)}</span></div>`).join("")}</div>` : ""}`;
}
