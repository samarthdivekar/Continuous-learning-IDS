// Attacker page: launch the pre-scripted range attacks and watch the attacker's terminal output live.
// The page can only pick an attack by id; commands and targets are fixed and guard-checked on the server.
import { esc, get, post } from "../js/lib/core.js";

const $ = (s) => document.querySelector(s);
let current = null, since = 0, timer = null;

async function rangeState() {
  try {
    const s = await get("/range/status");
    $("#r-state").innerHTML = s.up ? `<span class="ok">range up · ${s.containers.length} hosts · ${s.flows_per_s} flows/s to the IDS</span>`
      : `<span class="warn">range down${s.image_ready ? "" : " · image missing (build once while online)"}</span>`;
    document.querySelectorAll(".atk").forEach((b) => (b.disabled = !s.up));
  } catch (e) { $("#r-state").textContent = "API not reachable"; }
}

async function menu() {
  const { attacks } = await get("/range/attacks");
  $("#menu").innerHTML = attacks.map((a) => `<button class="atk" data-id="${esc(a.id)}">${esc(a.name)}
      <small>${esc(a.description)}</small><span class="m">${esc(a.mitre)} ${esc(a.mitre_name)} · ~${a.seconds}s · from ${esc(a.sources.join(", "))}</span></button>`).join("");
  document.querySelectorAll(".atk").forEach((b) => b.addEventListener("click", () => launch(b)));
}

async function launch(btn) {
  btn.disabled = true;
  try {
    const run = await post(`/range/attacks/${btn.dataset.id}/launch`);
    current = run.id; since = 0;
    $("#term").textContent = "";
    $("#t-title").textContent = `${run.name} · ${run.mitre} · launched ${new Date(run.launched_at).toLocaleTimeString()}`;
    follow();
  } catch (e) { $("#term").textContent += `\nrefused: ${e.message}\n`; }
  finally { setTimeout(() => (btn.disabled = false), 1500); }
}

async function follow() {
  clearTimeout(timer);
  if (!current) return;
  try {
    const r = await get(`/range/runs/${current}?since=${since}`);
    if (r.log.length) {
      const t = $("#term");
      t.textContent += r.log.join("\n") + "\n";
      t.scrollTop = t.scrollHeight;
      since = r.log_total;
    }
    $("#t-state").innerHTML = r.detected ? `<span class="ok">BLUE TEAM DETECTED YOU in ${r.time_to_detect_s.toFixed(1)} s</span>`
      : r.status === "finished" ? "finished · not detected yet" : `running ${r.elapsed_s.toFixed(0)} s`;
  } catch { /* keep polling */ }
  timer = setTimeout(follow, 700);
}

$("#r-up").addEventListener("click", async (e) => {
  e.target.disabled = true; $("#r-state").textContent = "starting the range (about 15 s)…";
  try { await post("/range/up"); } catch (err) { $("#r-state").textContent = err.message; }
  e.target.disabled = false; rangeState();
});
$("#r-down").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { await post("/range/down"); } catch { /* */ }
  e.target.disabled = false; rangeState();
});
menu().then(rangeState);
setInterval(rangeState, 5000);
get("/range/runs").then(({ runs }) => { if (runs[0]) { current = runs[0].id; $("#t-title").textContent = `${runs[0].name} (latest run)`; follow(); } }).catch(() => {});
