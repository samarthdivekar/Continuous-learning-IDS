"""Console smoke test: every page loads, in every layout, without a console error.

    python scripts/ui_smoke.py                       # against the running stack on :8080
    python scripts/ui_smoke.py --expect-ml down      # assert the model service is down (degraded mode)

Needs the stack running (scripts/run_stack.ps1) and Playwright (`pip install playwright`). It drives
the Edge already installed on Windows (channel "msedge"); elsewhere pass --browser chromium after
`python -m playwright install chromium`.

For every page and sub-page, at desktop width (1440 px) and phone width (iPhone 13), in dark and in
light theme, it fails when:
  * the page raises an uncaught JavaScript error;
  * the console logs any error, including any failed HTTP request (only 503s are expected, and only when
    the model service is down);
  * the page is still showing its loading placeholder after the timeout;
  * the document is wider than the viewport (horizontal scroll on a phone).
It also checks the sidebar reports the model service in the state --expect-ml asks for.
"""
from __future__ import annotations

import argparse
import re
import sys

from playwright.sync_api import sync_playwright

SIMPLE = ["monitor", "incidents", "learn", "results"]      # the simple console at /
PAGES = {                                                    # the advanced console at /advanced/
    "overview": [], "soc": [], "live": [], "sites": [], "explorer": [], "classify": [],
    "models": ["Accuracy & forgetting", "Unseen attacks & IP leakage", "Final research questions"],
    "adapt": ["Drift & retraining", "Trust: novelty, abstention, alert load"],
    "repro": [],
}


def check_page(page, view: str, sub: str | None, ml_down: bool, errors: list, timeout_ms: int, prefix: str = "") -> list[str]:
    errors.clear()
    page.goto(f"{BASE}{prefix}/#{view}")
    page.wait_for_load_state("domcontentloaded")
    if sub:
        page.get_by_role("button", name=sub, exact=True).click()
    page.wait_for_timeout(timeout_ms)
    problems = []
    # strict: with the model service up, ANY failed request is a problem (pages ask /results/index first and
    # never request an experiment that was not run); with it down, only its 503s are expected
    allowed = {503} if ml_down else set()
    for kind, text, status in errors:
        if kind == "pageerror":
            problems.append(f"uncaught error: {text}")
        elif status is None or status not in allowed:
            problems.append(f"console error: {text}" + (f" (HTTP {status})" if status else ""))
    section = page.locator(f"#view-{view}")
    if section.inner_text().strip() in ("", "Loading…"):
        problems.append("page still loading or empty")
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if overflow > 1:
        problems.append(f"document {overflow}px wider than the viewport")
    return problems


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--expect-ml", choices=["up", "down", "auto"], default="auto")
    ap.add_argument("--browser", choices=["msedge", "chromium"], default="msedge")
    ap.add_argument("--wait", type=int, default=3500, help="ms to let a page settle")
    args = ap.parse_args()
    BASE = args.base.rstrip("/")
    failures, checked = [], 0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=None if args.browser == "chromium" else "msedge", headless=True)
        layouts = {"desktop": {"viewport": {"width": 1440, "height": 900}}, "phone": p.devices["iPhone 13"]}
        # (layout, theme, dataset, label mode, compare): every layout x theme on the default context, then the
        # other dataset / label-mode / compare contexts once on desktop, so each switch in the top bar is loaded
        runs = [(lay, th, "cicids2017", "multiclass", "0") for lay in layouts for th in ("dark", "light")]
        runs += [("desktop", "dark", "csecicids2018", "multiclass", "0"),
                 ("desktop", "dark", "cicids2017", "multiclass", "1"), ("desktop", "dark", "csecicids2018", "multiclass", "1")]
        for layout, theme, ds, mode, compare in runs:
            opts = layouts[layout]
            ctx = browser.new_context(**opts)
            ctx.add_init_script(f"localStorage.setItem('gnnids.helpSeen','1');"
                                f"localStorage.setItem('gnnids.theme','{theme}');"
                                f"localStorage.setItem('gnnids.ds','{ds}');localStorage.setItem('gnnids.mode','{mode}');"
                                f"localStorage.setItem('gnnids.compare','{compare}');")
            page = ctx.new_page()
            errors: list = []
            page.on("pageerror", lambda e: errors.append(("pageerror", str(e), None)))

            def on_console(msg):
                if msg.type != "error" or "net::ERR_" in msg.text:   # network failures: see requestfailed
                    return
                m = re.search(r"status of (\d{3})", msg.text)
                errors.append(("console", msg.text, int(m.group(1)) if m else None))
            page.on("console", on_console)
            page.on("requestfailed", lambda r: errors.append(
                ("console", f"request failed: {r.url.replace(BASE, '')} ({r.failure})", None)))

            page.goto(f"{BASE}/advanced/#overview")
            page.wait_for_timeout(2500)
            ml_state = page.locator("#pill-ml .status-val").inner_text().strip()
            ml_down = ml_state != "online"
            if args.expect_ml != "auto" and ml_down != (args.expect_ml == "down"):
                failures.append(f"[{layout}/{theme}] model service is '{ml_state}', expected {args.expect_ml}")
            pages = [("", v, []) for v in SIMPLE] + [("/advanced", v, subs) for v, subs in PAGES.items()]
            for prefix, view, subs in pages:
                for sub in (subs or [None]):
                    if layout == "phone":                    # sub-tabs are reached the same way on a phone
                        page.evaluate("document.body.classList.remove('nav-open')")
                    probs = check_page(page, view, sub, ml_down, errors, args.wait, prefix)
                    checked += 1
                    where = f"[{layout}/{theme}/{ds}/{mode}{'/compare' if compare == '1' else ''}] {prefix or '/'} {view}{' › ' + sub if sub else ''}"
                    failures += [f"{where}: {x}" for x in probs]
                    print(f"{'FAIL' if probs else 'ok  '} {where}")
            ctx.close()
        # War Room (projector page, 1920x1080) and the Attacker page (desktop + phone): standalone pages
        standalone = [("war room", "/warroom/", {"viewport": {"width": 1920, "height": 1080}}, "#meter .mrow"),
                      ("attacker", "/attacker/", {"viewport": {"width": 1440, "height": 900}}, ".atk"),
                      ("attacker phone", "/attacker/", p.devices["iPhone 13"], ".atk")]
        for name, path, opts, must in standalone:
            ctx = browser.new_context(**opts)
            page = ctx.new_page()
            errs: list = []
            page.on("pageerror", lambda e: errs.append(f"uncaught error: {e}"))
            page.on("console", lambda m: m.type == "error" and "net::ERR_" not in m.text and errs.append(f"console error: {m.text}"))
            page.on("requestfailed", lambda r: errs.append(f"request failed: {r.url.replace(BASE, '')}"))
            page.goto(f"{BASE}{path}")
            page.wait_for_timeout(max(args.wait, 6000))
            if page.locator(must).count() == 0:
                errs.append(f"{must} never rendered")
            if page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") > 1:
                errs.append("document wider than the viewport")
            if page.evaluate("[...document.scripts].some(s => s.src && !s.src.startsWith(location.origin))"):
                errs.append("loads a script from another origin (must work offline)")
            checked += 1
            failures += [f"[{name}] {path}: {x}" for x in errs]
            print(f"{'FAIL' if errs else 'ok  '} [{name}] {path}")
            ctx.close()
        browser.close()
    print(f"\n{checked} page loads checked, model service {'down' if ml_down else 'up'}; {len(failures)} problem(s)")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
