// "Final research questions": the experiments run for the final submission (scripts/final_chain.ps1,
// scripts/spread_chain.ps1). Every number comes from /results/final, which reads the files those runs wrote;
// a panel whose experiment has not finished says so instead of showing a number.
import { $, attachExport, css, esc, f3, get, pct, state, table } from "../lib/core.js";
import { barOptions, mount } from "../lib/charts.js";
import { makeSortable, showError } from "../lib/ui.js";

let root;
// Own labels and colours: these models are not in the console's model registry (they only appear here).
const M = {
  gnn_ewc_replay:      { label: "GNN + EWC + replay (ours)", v: "--m-ours" },
  ffnn_ewc_replay:     { label: "Per-flow network + EWC + replay", v: "--m-ffnn" },
  ffnn_ctx_ewc_replay: { label: "Per-flow network + host counts + EWC + replay", v: "--m-ffnn-naive" },
  xgboost_replay:      { label: "XGBoost that keeps learning (replay)", v: "--m-xgb" },
  xgboost_ctx_replay:  { label: "XGBoost + host counts (replay)", v: "--m-gnn-ewc" },
  gnn_joint:           { label: "GNN, retrained on all data (reference)", v: "--m-joint" },
  ffnn_ctx_joint:      { label: "Per-flow + host counts, all data (reference)", v: "--muted" },
  xgboost_joint:       { label: "XGBoost, all data (reference)", v: "--muted" },
  gnn_replay:          { label: "GNN + replay only", v: "--m-gnn-replay" },
  gnn_derpp:           { label: "GNN + DER++ (published)", v: "--m-gnn-ewc" },
  gnn_lwf:             { label: "GNN + LwF (published)", v: "--m-gnn-naive" },
  gnn_agem:            { label: "GNN + A-GEM (published)", v: "--m-ffnn" },
  gnn_naive:           { label: "GNN (graph)", v: "--m-ours" },
  ffnn_naive:          { label: "Per-flow network", v: "--m-ffnn" },
  xgboost_static:      { label: "XGBoost", v: "--m-xgb" },
  ffnn_ctx_naive:      { label: "Per-flow network + host counts", v: "--m-ffnn-naive" },
  xgboost_ctx_static:  { label: "XGBoost + host counts", v: "--m-gnn-ewc" },
};
const lab = (m) => M[m]?.label || m;
const SHORT = { gnn_ewc_replay: "GNN (ours)", ffnn_ewc_replay: "Per-flow NN", ffnn_ctx_ewc_replay: "Per-flow NN + counts",
  xgboost_replay: "XGBoost (replay)", xgboost_ctx_replay: "XGBoost + counts", gnn_joint: "GNN, all data",
  ffnn_ctx_joint: "Per-flow + counts, all data", xgboost_joint: "XGBoost, all data", gnn_replay: "GNN replay only",
  gnn_derpp: "DER++", gnn_agem: "A-GEM", gnn_lwf: "LwF" };
const short = (m) => SHORT[m] || lab(m);
const col = (m) => css(M[m]?.v || "--muted");
const cell = (m) => `<span class="model-cell"><span class="swatch" style="background:${col(m)}"></span>${esc(lab(m))}</span>`;
const pm = (r) => (r.macro_f1_std == null ? f3(r.macro_f1) : `${f3(r.macro_f1)} ± ${f3(r.macro_f1_std)}`);
const showChart = (canvasId, on) => { const c = $(`#${canvasId}`, root)?.closest(".chart"); if (c) c.style.display = on ? "" : "none"; };
const notYet = (what) => `<div class="empty"><span class="title">Not run yet</span>${esc(what)} has not finished; this panel fills in when it does.</div>`;
const SPREAD = [["none", "as recorded"], ["spread_4", "4 hosts"], ["spread_16", "16"], ["spread_64", "64"],
                ["spread_256", "256"], ["spread_all", "every flow"]];

export async function mount_(el) { root = el; await render(); }
export { mount_ as mount };
export const refresh = () => render();

async function render() {
  const { dataset } = state;
  root.innerHTML = `
    <div class="view-head"><div><h2>Final research questions</h2>
      <p>The four questions left open at the 50 % review, answered by the final experiments. Each panel states how many
      seeds it rests on; with three to five seeds every difference is <b>indicative</b>, not proven.</p></div></div>
    <div class="card" id="fq-rq1"><h3>1 · Graph, or simple host counts? <span class="muted">— attacks learned one after another</span></h3>
      <p class="sub">final macro-F1 after all seven attacks; every model uses replay so none forgets</p>
      <div class="seg" id="fq-split" role="group" aria-label="test split" style="margin:6px 0 10px">
        <button data-v="interleaved" class="on">Interleaved split</button><button data-v="temporal">Temporal split (harder)</button></div>
      <div class="grid g2"><div class="chart tall"><canvas id="fq-rq1-c"></canvas></div><div><div id="fq-rq1-t"></div><div id="fq-rq1-n"></div></div></div></div>
    <div class="grid g2" style="margin-top:16px">
      <div class="card" id="fq-unseen"><h3>1b · Attacks never seen in training</h3>
        <p class="sub">share of the held-out attack's flows flagged as an attack · % per seed · each model trained once on the other attacks</p>
        <div id="fq-unseen-t"></div></div>
      <div class="card" id="fq-short"><h3>2 · Does it rely on shortcut features?</h3>
        <p class="sub">temporal split, macro-F1 with all features vs with destination port, protocol and both initial window sizes blanked out</p>
        <div class="chart"><canvas id="fq-short-c"></canvas></div><div id="fq-short-t"></div>
        <h3 style="margin-top:18px">2b · Does the graph need the connection-count hint?</h3>
        <p class="sub">our GNN on the temporal split, with and without the per-host degree node feature</p><div id="fq-deg-t"></div></div>
    </div>
    <div class="card" id="fq-spread" style="margin-top:16px"><h3>3 · What if the attacker uses many computers?</h3>
      <p class="sub">macro-F1 when each window's attack flows are moved onto k fresh source hosts (benign traffic untouched)</p>
      <div class="chart tall"><canvas id="fq-spread-c"></canvas></div><div id="fq-spread-t" style="margin-top:12px"></div></div>
    <div class="card" id="fq-rq3" style="margin-top:16px"><h3>4 · Against published continual-learning methods</h3>
      <p class="sub">same graph network, three ways to avoid forgetting · LwF and DER++ use their papers' default settings (not tuned)</p>
      <div class="grid g2"><div class="chart"><canvas id="fq-rq3-c"></canvas></div><div id="fq-rq3-t"></div></div></div>
    <div class="card" id="fq-stats" style="margin-top:16px"><h3>Are the differences real?</h3>
      <p class="sub">paired over seeds (ours = GNN + EWC + replay): a difference counts only when the bootstrap and t 95 % intervals both exclude zero</p>
      <div id="fq-stats-t"></div>
    </div>`;
  let d;
  try { d = await get(`/results/final?dataset=${dataset}`); }
  catch (e) { showError($("#fq-rq1-t", root), e, { what: "the final results" }); return; }
  rq1(d.rq1_seen, "interleaved");
  root.querySelectorAll("#fq-split button").forEach((b) => b.addEventListener("click", () => {
    root.querySelectorAll("#fq-split button").forEach((x) => x.classList.toggle("on", x === b)); rq1(d.rq1_seen, b.dataset.v);
  }));
  unseen(d.rq1_unseen);
  spread(d.rq2_spread);
  shortcut(d.rq2_shortcut, d.rq2_degree);
  rq3(d.rq3);
  stats(d.stats, dataset);
}

function hbar(canvas, rows, { min = 0 } = {}) {
  mount(canvas, { type: "bar", data: { labels: rows.map((r) => short(r.model)), datasets: [{ label: "macro-F1",
    data: rows.map((r) => r.macro_f1), backgroundColor: rows.map((r) => col(r.model)), borderRadius: 5 }] },
    options: { ...barOptions({ horizontal: true, yFmt: f3 }), scales: { y: { grid: { display: false } },
      x: { min, max: 1, ticks: { callback: (v) => f3(v) } } } } });
}

function rq1(sec, split) {
  const rows = (sec?.[split] || []).slice().sort((a, b) => b.macro_f1 - a.macro_f1);
  showChart("fq-rq1-c", rows.length > 0);
  if (!rows.length) { $("#fq-rq1-t", root).innerHTML = notYet(`The ${split}-split run`); $("#fq-rq1-n", root).innerHTML = ""; return; }
  hbar($("#fq-rq1-c", root), rows, { min: 0.6 });
  $("#fq-rq1-t", root).innerHTML = table([
    { title: "Model", html: (r) => cell(r.model) }, { title: "Seeds", num: true, value: (r) => r.n_seeds ?? "?" },
    { title: "Macro-F1", num: true, value: pm }, { title: "Remembers 1st attack", num: true, value: (r) => f3(r.retention) },
    { title: "False alarms", num: true, value: (r) => pct(r.fpr, 3) }], rows);
  makeSortable($("#fq-rq1-t", root));
  attachExport($("#fq-rq1-t", root), { rows, canvas: () => $("#fq-rq1-c", root), name: `final_rq1_${split}` });
  const ours = rows.find((r) => r.model === "gnn_ewc_replay");
  const best = rows.filter((r) => !r.model.endsWith("_joint"))[0];
  $("#fq-rq1-n", root).innerHTML = ours && best ? `<p class="note">Best model that learns attacks one by one: <b>${esc(lab(best.model))}</b>
    (${pm(best)}); ours ${pm(ours)}. Overlapping ± ranges mean the two cannot be told apart with these seeds.
    The "all data" rows are references trained on everything at once, not continual learners.</p>` : "";
}

function unseen(sec) {
  if (!sec?.available) { $("#fq-unseen-t", root).innerHTML = notYet("The host-count unseen-attack run (3 seeds)"); return; }
  const all = [...(sec.graph || []), ...(sec.context || [])];
  const models = ["gnn_naive", "ffnn_naive", "xgboost_static", "ffnn_ctx_naive", "xgboost_ctx_static"]
    .filter((m) => all.some((r) => r.model === m));
  const cats = [...new Set(all.map((r) => r.held_out_category))].sort();
  const per = (c, m) => {
    const r = all.find((x) => x.held_out_category === c && x.model === m);
    return r ? String(r.heldout_detection_rate_per_seed).split(" ").map((v) => (Number(v) * 100).toFixed(1)).join(" / ") : "–";
  };
  $("#fq-unseen-t", root).innerHTML = table([{ title: "Held out", value: (c) => c },
    ...models.map((m) => ({ title: lab(m), html: (c) => `<span class="mono small">${esc(per(c, m))}</span>` }))], cats)
    + `<p class="note">Graph, per-flow and XGBoost rows are the 50 %-review runs; the host-count rows are new. Seeds 42 / 43 / 44.</p>`;
}

function spread(sec) {
  showChart("fq-spread-c", !!sec?.available);
  if (!sec?.available) { $("#fq-spread-t", root).innerHTML = notYet("The attacker-spread run"); return; }
  const rows = sec.rows;
  const models = ["gnn_ewc_replay", "ffnn_ctx_ewc_replay", "ffnn_ewc_replay"].filter((m) => rows.some((r) => r.model === m));
  const v = (m, k) => rows.find((r) => r.model === m && r.ip_mode === k);
  mount($("#fq-spread-c", root), { type: "line", data: { labels: SPREAD.map((s) => s[1]), datasets: models.map((m) => ({
    label: lab(m), data: SPREAD.map(([k]) => v(m, k)?.macro_f1_seen_mean ?? null), borderColor: col(m), backgroundColor: col(m),
    borderWidth: m === "gnn_ewc_replay" ? 3.3 : 2.2, pointRadius: 4, tension: 0.1 })) },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: true, position: "bottom" },
      tooltip: { callbacks: { label: (c) => ` ${c.dataset.label}: ${f3(c.parsed.y)}` } } },
      scales: { x: { grid: { display: false }, title: { display: true, text: "attack spread over k source hosts" } },
                y: { min: 0.7, max: 1, ticks: { callback: (x) => f3(x) } } } } });
  const n = rows[0]?.n ?? "?";
  const levels = [...SPREAD, ["random_src", "all sources random (benign too)"]];
  $("#fq-spread-t", root).innerHTML = table([{ title: "Attack spread over", value: (l) => l[1] },
    ...models.map((m) => ({ title: short(m), num: true, value: (l) => {
      const r = v(m, l[0]);
      return r ? (r.macro_f1_seen_std == null ? f3(r.macro_f1_seen_mean) : `${f3(r.macro_f1_seen_mean)} ± ${f3(r.macro_f1_seen_std)}`) : "–";
    } }))], levels)
    + `<p class="note">Mean over ${esc(n)} seeds. "All sources random" also scrambles benign traffic — the old single test;
       the curve moves only the attackers. The plain per-flow network never sees hosts, so its line is flat by design.</p>`;
}

function shortcut(sec, deg) {
  showChart("fq-short-c", !!sec?.available);
  if (!sec?.available) { $("#fq-short-t", root).innerHTML = notYet("The shortcut-feature run (5 seeds)"); }
  else {
    const models = sec.no_shortcuts.map((r) => r.model);
    const a = (m) => sec.all_features?.find((r) => r.model === m), b = (m) => sec.no_shortcuts.find((r) => r.model === m);
    mount($("#fq-short-c", root), { type: "bar", data: { labels: models.map(short), datasets: [
      { label: "all features", data: models.map((m) => a(m)?.macro_f1 ?? null), backgroundColor: models.map((m) => col(m)), borderRadius: 5 },
      { label: "no shortcut features", data: models.map((m) => b(m)?.macro_f1 ?? null), backgroundColor: models.map((m) => col(m) + "66"), borderRadius: 5 }] },
      options: { ...barOptions({ yFmt: f3 }), plugins: { legend: { display: true, position: "bottom" } } } });
    $("#fq-short-t", root).innerHTML = table([{ title: "Model", html: (m) => cell(m) },
      { title: "All features", num: true, value: (m) => (a(m) ? pm(a(m)) : "–") },
      { title: "No shortcuts", num: true, value: (m) => pm(b(m)) },
      { title: "Seeds", num: true, value: (m) => b(m).n_seeds ?? "?" }], models);
  }
  const w = deg?.with_degree?.[0], wo = deg?.without_degree?.[0];
  $("#fq-deg-t", root).innerHTML = deg?.available && w && wo
    ? table([{ title: "GNN node features", value: (r) => r[0] }, { title: "Macro-F1", num: true, value: (r) => pm(r[1]) },
             { title: "Seeds", num: true, value: (r) => r[1].n_seeds ?? "?" }],
            [["connection counts (default)", w], ["none (constant)", wo]])
    : notYet("The no-degree run (5 seeds)");
}

function rq3(sec) {
  showChart("fq-rq3-c", !!sec?.available);
  if (!sec?.available) { $("#fq-rq3-t", root).innerHTML = notYet("The LwF / DER++ / A-GEM runs"); return; }
  const models = ["gnn_ewc_replay", "gnn_replay", "gnn_derpp", "gnn_agem", "gnn_lwf"];
  const v = (s, m) => sec[s]?.find((r) => r.model === m);
  mount($("#fq-rq3-c", root), { type: "bar", data: { labels: models.map(short), datasets: [
    { label: "interleaved", data: models.map((m) => v("interleaved", m)?.macro_f1 ?? null), backgroundColor: models.map((m) => col(m)), borderRadius: 5 },
    { label: "temporal", data: models.map((m) => v("temporal", m)?.macro_f1 ?? null), backgroundColor: models.map((m) => col(m) + "66"), borderRadius: 5 }] },
    options: { ...barOptions({ yFmt: f3 }), plugins: { legend: { display: true, position: "bottom" } } } });
  $("#fq-rq3-t", root).innerHTML = table([{ title: "Method", html: (m) => cell(m) },
    { title: "Interleaved", num: true, value: (m) => (v("interleaved", m) ? pm(v("interleaved", m)) : "–") },
    { title: "Temporal", num: true, value: (m) => (v("temporal", m) ? pm(v("temporal", m)) : "–") },
    { title: "Retention", num: true, value: (m) => f3(v("interleaved", m)?.retention) }], models)
    + `<p class="note">LwF learns each new attack only from new data, so it cannot protect earlier attack types and here ends up calling
       all traffic normal — a known weakness of distillation-only methods when classes arrive one at a time.</p>`;
}

function stats(sec, dataset) {
  const tag = dataset === "cicids2017" ? "2017" : "2018";
  const rows = (sec?.rows || []).filter((r) => String(r.comparison).startsWith(tag));
  if (!rows.length) { $("#fq-stats-t", root).innerHTML = notYet("The paired statistics"); return; }
  const fmt = (r, v) => (r.metric === "false-positive rate" ? `${(v * 100).toFixed(3)} pp` : (v >= 0 ? "+" : "") + f3(v));
  $("#fq-stats-t", root).innerHTML = table([{ title: "Split", value: (r) => r.comparison.replace(/^\d{4} · /, "") },
    { title: "Question", value: (r) => r.question }, { title: "Metric", value: (r) => r.metric },
    { title: "Other model", value: (r) => short(r.other) },
    { title: "Ours − other", num: true, value: (r) => fmt(r, r.mean_diff) },
    { title: "Verdict", value: (r) => String(r.verdict).replace(/[a-z]+(?:_[a-z]+)+/g, (id) => short(id)) }], rows);
  makeSortable($("#fq-stats-t", root));
}
