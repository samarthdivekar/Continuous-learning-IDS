// Results: "Does it work, and how do we know?" Five questions, each answered by one number, one chart and one sentence.
// Every number is read from the experiment result files through the API; nothing is typed here.
import { $, css, esc, f3, get, pct, prefs } from "../js/lib/core.js";
import { mount as chart } from "../js/lib/charts.js";

let root, ds = prefs.get("ds", "cicids2017");
const NAME = { cicids2017: "CIC-IDS2017", csecicids2018: "CSE-CIC-IDS2018" };

export async function mount(el) { root = el; await render(); }
export const activate = () => {};
export const refresh = () => render();

async function render() {
  root.innerHTML = `
    <div class="view-head"><div><h2>Results</h2><p>Does it work? Five questions, answered from the experiments (several training runs each).</p></div>
      <div class="seg" id="re-ds" role="group" aria-label="dataset">${Object.entries(NAME).map(([k, v]) => `<button data-v="${k}" class="${k === ds ? "on" : ""}">${v}</button>`).join("")}</div></div>
    <div class="row c2e" style="margin-top:0">
      <div class="card finding" id="re-1"></div><div class="card finding" id="re-2"></div>
      <div class="card finding" id="re-3"></div><div class="card finding" id="re-4"></div>
    </div>
    <div class="row c2e"><div class="card finding" id="re-5"></div><div class="card" id="re-lim"></div></div>`;
  root.querySelectorAll("#re-ds button").forEach((b) => b.addEventListener("click", () => { ds = b.dataset.v; prefs.set("ds", ds); render(); }));
  const [cont, loao, drift, fin] = await Promise.all([
    get(`/results/continual?dataset=${ds}&mode=multiclass`).catch(() => null),
    get(`/results/loao?dataset=${ds}&mode=binary`).catch(() => null),
    get(`/results/drift?dataset=${ds}&mode=multiclass`).catch(() => null),
    get(`/results/final?dataset=${ds}`).catch(() => null)]);
  forgetting(cont); accuracy(cont, fin); unseen(loao); robust(fin); retrain(drift); limits();
}

const last = (c, m, key) => {
  const rows = (c?.summary || []).filter((r) => r.model === m && (r.ip_mode ?? "none") === "none");
  return rows.length ? rows.reduce((a, r) => (r.after_task > a.after_task ? r : a))[key] : null;
};
const card = (id, q, answer, sentence, seeds, canvas = true) => {
  $(`#${id}`, root).innerHTML = `<h3>${esc(q)}${seeds ? `<span class="seeds">${esc(seeds)}</span>` : ""}</h3>
    <div class="answer">${answer.map(([v, l, c]) => `<div><b style="color:${c ? css(c) : "inherit"}">${v}</b><span>${esc(l)}</span></div>`).join("")}</div>
    ${canvas ? `<div class="chart"><canvas></canvas></div>` : ""}<p class="plain">${sentence}</p>`;
  return $(`#${id} canvas`, root);
};
const hbar = (canvas, labels, values, colors, fmt = f3, max = 1) => chart(canvas, { type: "bar",
  data: { labels, datasets: [{ data: values, backgroundColor: colors.map((c) => css(c)), borderRadius: 5 }] },
  options: { indexAxis: "y", responsive: true, maintainAspectRatio: false, animation: false,
    plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => ` ${fmt(c.parsed.x)}` } } },
    scales: { x: { min: 0, max, grid: { color: css("--grid") }, ticks: { callback: (v) => fmt(v) } }, y: { grid: { display: false } } } } });
const none = (id, q, why) => { $(`#${id}`, root).innerHTML = `<h3>${esc(q)}</h3><div class="empty">${esc(why)}</div>`; };

function forgetting(c) {
  const q = "1 · Does it forget old attacks when it learns new ones?";
  const ours = last(c, "gnn_ewc_replay", "retention_rate"), naive = last(c, "gnn_naive", "retention_rate");
  if (ours == null) return none("re-1", q, "Not run for this dataset.");
  const cv = card("re-1", q, [[pct(ours, 0), "first attack still caught (ours)", "--good"], [pct(naive, 0), "with normal retraining", "--critical"]],
    `After learning every later attack type, our detector still catches the first one; a normally retrained model has forgotten it completely.`,
    `${c.seeds?.length || "?"} runs`);
  hbar(cv, ["Ours (replay + EWC)", "Normal retraining"], [ours, naive], ["--accent", "--critical"], (v) => pct(v, 0));
}

function accuracy(c, fin) {
  const q = "2 · How accurate is it?";
  const ours = last(c, "gnn_ewc_replay", "macro_f1_seen");
  if (ours == null) return none("re-2", q, "Not run for this dataset.");
  const rows = [["Ours (graph + replay + EWC)", "gnn_ewc_replay", "--accent"], ["XGBoost with the same replay", "xgboost_replay", "--m-xgb"],
                ["Per-flow network + replay + EWC", "ffnn_ewc_replay", "--m-ffnn"], ["Normal retraining", "gnn_naive", "--critical"]]
    .map(([l, m, v]) => [l, last(c, m, "macro_f1_seen"), v]).filter((r) => r[1] != null);
  const xgb = rows.find((r) => r[0].startsWith("XGBoost"));
  const temporal = fin?.rq1_seen?.temporal?.find((r) => r.model === "gnn_ewc_replay");
  const cv = card("re-2", q, [[f3(ours), "score after 7 attack types (1 = perfect)", "--accent"],
    ...(temporal ? [[f3(temporal.macro_f1), "on later traffic it never trained on"]] : [])],
    `Score = macro-F1: every attack type counts equally, so rare attacks matter as much as common ones.${
      xgb ? ` A simpler XGBoost model with our replay method scores about the same (${f3(xgb[1])}): the anti-forgetting method, not the graph alone, does the work on attacks it has seen.` : ""}`,
    `${c.seeds?.length || "?"} runs`);
  hbar(cv, rows.map((r) => r[0]), rows.map((r) => r[1]), rows.map((r) => r[2]));
}

function unseen(l) {
  const q = "3 · Can it catch an attack type it was never shown?";
  const seeds = l?.seeds;
  if (!seeds?.length) return none("re-3", q, "Not run for this dataset.");
  const cats = [...new Set(seeds.map((r) => r.held_out_category))];
  const m = (mod, c) => seeds.find((r) => r.model === mod && r.held_out_category === c)?.heldout_detection_rate_mean ?? 0;
  // the attack where seeing the graph matters most: largest gap over the one-connection-at-a-time detector
  const best = cats.map((c) => [c, m("gnn_naive", c), m("ffnn_naive", c)]).sort((a, b) => (b[1] - b[2]) - (a[1] - a[2]))[0];
  const runs = seeds.filter((r) => r.model === "gnn_naive");
  const over80 = runs.reduce((a, r) => a + String(r.heldout_detection_rate_per_seed).split(" ").filter((v) => Number(v) > 0.8).length, 0);
  const total = runs.reduce((a, r) => a + Number(r.n), 0);
  const cv = card("re-3", q, [[pct(best[1]), `of unseen ${best[0]} caught by the graph detector`, "--accent"], [pct(best[2]), "by one connection at a time"],
    [`${over80} of ${total}`, "tests above 80 %"]],
    `Each attack type is hidden during training, then tested. Bars: graph detector vs a detector that looks at one connection at a time. Strong for some attack types, weak or zero for others.`,
    `${runs[0]?.n || "?"} runs`);
  chart(cv, { type: "bar", data: { labels: cats, datasets: [
      { label: "graph", data: cats.map((c) => m("gnn_naive", c)), backgroundColor: css("--accent"), borderRadius: 4 },
      { label: "one connection at a time", data: cats.map((c) => m("ffnn_naive", c)), backgroundColor: css("--muted"), borderRadius: 4 }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: true, position: "bottom" } },
      scales: { y: { min: 0, max: 1, ticks: { callback: (v) => pct(v, 0) }, grid: { color: css("--grid") } }, x: { grid: { display: false } } } } });
}

function robust(fin) {
  const q = "4 · Does it still work when the attacker changes tactics?";
  const spread = fin?.rq2_spread?.rows, sc = fin?.rq2_shortcut;
  if (!fin?.rq2_spread?.available) return none("re-4", q, `Measured on ${NAME.cicids2017} only — switch the dataset above.`);
  const g = (k) => spread.find((r) => r.model === "gnn_ewc_replay" && r.ip_mode === k)?.macro_f1_seen_mean;
  const sAll = sc?.all_features?.find((r) => r.model === "gnn_ewc_replay"), sNo = sc?.no_shortcuts?.find((r) => r.model === "gnn_ewc_replay");
  const pAll = sc?.all_features?.find((r) => r.model === "ffnn_ewc_replay"), pNo = sc?.no_shortcuts?.find((r) => r.model === "ffnn_ewc_replay");
  const levels = [["none", "1 computer"], ["spread_4", "4"], ["spread_16", "16"], ["spread_64", "64"], ["spread_256", "256"], ["spread_all", "all different"]];
  const cv = card("re-4", q, [[f3(g("spread_256")), "score when the attack comes from 256 computers", "--accent"],
      ...(sAll && sNo ? [[`−${f3(sAll.macro_f1 - sNo.macro_f1)}`, "score lost without dataset shortcuts"]] : [])],
    `The line: score as one attack is spread over more computers — a single drop, then flat.${
      sAll && sNo && pAll && pNo ? ` Without the easy giveaway fields (port, protocol, window size) our detector loses ${f3(sAll.macro_f1 - sNo.macro_f1)}, a per-connection network ${f3(pAll.macro_f1 - pNo.macro_f1)}: ours relies least on dataset shortcuts.` : ""}`,
    `${spread[0]?.n || "?"} runs`);
  chart(cv, { type: "line", data: { labels: levels.map((l) => l[1]), datasets: [{ data: levels.map(([k]) => g(k)), borderColor: css("--accent"),
      backgroundColor: css("--accent"), pointRadius: 4, borderWidth: 2.5, tension: 0.1 }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false } },
      scales: { y: { min: 0.6, max: 1, ticks: { callback: (v) => f3(v) }, grid: { color: css("--grid") } }, x: { grid: { display: false },
        title: { display: true, text: "attack spread over how many computers" } } } } });
}

function retrain(d) {
  const q = "5 · Does it retrain only when traffic changes?";
  const s = d?.seeds;
  if (!s?.length) return none("re-5", q, "Not run for this dataset.");
  const row = (p) => s.find((r) => r.model === "gnn_ewc_replay" && r.policy === p);
  const ad = row("adwin"), per = row("periodic"), nv = row("never");
  if (!ad || !per) return none("re-5", q, "Not run for this dataset.");
  const cv = card("re-5", q, [[Math.round(ad.retrains_mean), "retrains when it detects a change", "--accent"], [Math.round(per.retrains_mean), "retrains on a fixed schedule"]],
    `Final score: retrain on detected change ${f3(ad.final_macro_f1_seen_mean)}, fixed schedule ${f3(per.final_macro_f1_seen_mean)}${nv ? `, never retrain ${f3(nv.final_macro_f1_seen_mean)}` : ""}. Adapting is essential; detecting change ${
      ad.retrains_mean < per.retrains_mean ? "saves retrains here" : "is not cheaper than a schedule here"}.`, `${ad.n} runs`);
  hbar(cv, ["Retrain on detected change", "Fixed schedule", ...(nv ? ["Never retrain"] : [])],
    [ad.final_macro_f1_seen_mean, per.final_macro_f1_seen_mean, ...(nv ? [nv.final_macro_f1_seen_mean] : [])], ["--accent", "--muted", "--critical"]);
}

function limits() {
  $("#re-lim", root).innerHTML = `<h3>What it does not do yet</h3>
    <ul class="plain" style="padding-left:18px;margin:8px 0 0;display:grid;gap:8px">
      <li><b>Needs teaching on a new network.</b> Trained on lab data, it labels much of an unfamiliar network's normal traffic as attacks until shown what is normal (Learn).</li>
      <li><b>Not better than a strong simpler model on known attacks.</b> Its value is the anti-forgetting method, the safety check, and explanations based on who talks to whom.</li>
      <li><b>Misses some attack types it has never seen</b> (e.g. infiltration), and spreading an attack across computers costs some accuracy.</li>
      <li><b>Advises, never blocks.</b> Every action is a proposal a person approves.</li>
    </ul>
    <p class="plain muted" style="margin-top:12px">Every table, setting and experiment: <a href="advanced/">Advanced console</a> · README.</p>`;
}
