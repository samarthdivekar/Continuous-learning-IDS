// Simple console: four screens, each answering one question. The full console lives at /advanced/.
import { $, $$, get, prefs } from "../js/lib/core.js";
import { applyDefaults } from "../js/lib/charts.js";
import * as monitor from "./monitor.js";
import * as incidents from "./incidents.js";
import * as learn from "./learn.js";
import * as results from "./results.js";

const VIEWS = { monitor, incidents, learn, results };
const mounted = new Set();

async function show(name) {
  if (!VIEWS[name]) name = "monitor";
  $$(".nav-item").forEach((b) => b.classList.toggle("on", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("on", v.id === `view-${name}`));
  const el = $(`#view-${name}`);
  if (!mounted.has(name)) { mounted.add(name); await VIEWS[name].mount(el); }
  else VIEWS[name].activate?.();
}

function theme() {
  document.documentElement.dataset.theme = prefs.get("theme", "dark");
  $("#theme-btn").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = t; prefs.set("theme", t);
    applyDefaults();
    mounted.forEach((n) => VIEWS[n].refresh?.());         // charts pick up the new colours
  });
}

async function health() {
  const set = (id, ok, text) => { const r = $(id); r.querySelector(".dot").className = `dot ${ok ? "ok" : "bad"}`; r.querySelector(".status-val").textContent = text; };
  try {
    const h = await get("/health");
    set("#pill-api", true, "online");
    const ml = h.ml?.status === "ok";
    set("#pill-ml", ml, ml ? (h.ml.device || "online") : "down");
    $("#banner").classList.toggle("hidden", ml);
    if (!ml) $("#banner").innerHTML = "<b>The model service is starting or down.</b> Results still work; Monitor, Incidents and Learn need it.";
  } catch {
    set("#pill-api", false, "down"); set("#pill-ml", false, "?");
  }
}

theme();
applyDefaults();
$$(".nav-item").forEach((b) => b.addEventListener("click", () => { location.hash = b.dataset.view; }));
window.addEventListener("hashchange", () => show(location.hash.slice(1)));
health(); setInterval(health, 10000);
show(location.hash.slice(1) || "monitor");
