# Demo script (about 8 minutes)

Start everything with one command, then follow the six steps. Every headline number below is in
`results/`; the live-demo counts (incident queue, explanation text, stream feed) are read off the screen.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_stack.ps1 -Open
```

The ML service takes about a minute to load its models; the dashboard works immediately. If the
model service is down, the console says so in a banner and names the tabs that still work.

---

## 1 · The claim (Overview, 1 min)

> "The model learned seven attack types one after another and still detects the first one perfectly."

* **0.964 ± 0.020** macro-F1 over 3 seeds on the interleaved split, **0.915 ± 0.031** over 5 seeds on the
  harder temporal split (train on each attack's earlier traffic, test on its latest), and ~100 % retention
  of the first attack type on both.
* A normally retrained model: **0 %** retention — it forgets completely.
* False alarms: **0.07 %**, about 66 in every 100,000 normal flows.

The grey line of text under the title says this in plain English; the verdict table below shows
"adapts?" and "remembers?" per model. Turn on **Compare models** to show every baseline.

## 2 · What an analyst does with it (Incident queue, 2 min)

> "A detector that outputs 100,000 alerts is useless. This is the queue a person actually works."

* Set **Source → Recorded** and scope **One window**, then press **Load incidents**: ~5,000 flows in the window, **4,986 flagged**, folded into **1 incident**.
* Switch the scope to **Recent** and press **Scan windows** → scans 20 windows (~98,000 flows) into **14 incidents**.
* Click an incident: the **plain-English explanation** ("probed 996 different destination ports — a
  port-scan pattern"), the evidence bars, and the network context.
* The **proposed containment** with the exact iptables rule. Say clearly: *nothing is executed; the
  analyst approves and the decision is recorded as a dry run.*
* **Open report** → a printable one-pager (Print → Save as PDF) to attach to a ticket.

## 3 · It keeps learning (Drift replay, under Evaluate, 2 min)

> "Traffic changes. The system notices and retrains itself."

* Keep **Recorded run** selected and press **▶ Play** (instant). Watch the error rate rise when a new attack appears, ADWIN flag it, and the model
  adapt mid-stream (the feed prints `error 4.7 % → 65.6 % adapted`).
* Headline comparison (2017, 3 seeds): never adapting ends at **0.230**; adapting at about **0.96**. With clean
  task blocks a fixed schedule is better than ADWIN (0.980 vs 0.960, half the retrains). With two attacks mixed
  per period ADWIN averages higher (0.968 vs 0.926, not a detectable difference) and still retrains twice as often.
  On 2018 (3 seeds) ADWIN uses about half the retrains (23 vs 48) and only ties the schedule on quality
  (0.836 ± 0.117 vs 0.828 ± 0.010).

## 4 · Why a graph (Graph explorer, 1 min)

> "A port scan fans out from one host; a flood fans in to one victim. A per-flow model cannot see that."

* Pick an attack window and show the shape. The **model-error overlay** marks the mistakes.
* The evidence: on 2018, across 18 held-out runs (six attacks, three seeds) the graph model catches over 80 %
  of an unseen attack in 8, the per-flow model at most 0.07 % in all 18. DoS (98.6 % on all three seeds)
  replicates; DDoS is caught on all three but varies (99.4 %, 82.6 %, 67.5 %). Say the other half too: BruteForce and Botnet swap between seeds.

## 5 · The honest part (Models → Unseen attacks, Adaptation & trust, 1.5 min)

Examiners reward measured limitations:

* **Randomised source hosts** drop the GNN from 0.952 to **0.431** (all three seeds); the per-flow model is unaffected.
  Training with randomisation recovers **0.914** (one seed) but costs in-distribution accuracy (0.938 ± 0.063 vs 0.964 over three seeds) — a trade-off, not a win.
* **EWC alone fails** (0.300); replay is what prevents forgetting.
* **Uncertainty-only labelling fails** (0.438); half uncertain + half random reaches **0.937** with
  1,700 labels instead of ~100,000.
* **On 2018 nobody detects unseen Infiltration** (≤ 0.3 % on all three seeds) — it looks like normal traffic; on 2017 about half is caught.

## 6 · It is reproducible (Reproducibility, 0.5 min)

* Every hyper-parameter was chosen on the validation split; test windows were used only by final runs.
* `python -m experiments.reproduce_all --dataset cicids2017` regenerates every number and figure.
* The λ sweep, tuning table and run metadata are all on this tab.

---

## Likely questions

| Question | Answer |
|---|---|
| "Is it better than a commercial NDR?" | Not comparable — this is an evaluated research prototype with dry-run response only. The README says so. |
| "Why not just XGBoost?" | It cannot learn new attack types: 0.231 macro-F1 and it detects 1.3 % of attacks it never saw. |
| "Does the graph really help?" | In distribution, only slightly: +0.044 on the temporal split (5 seeds) is an indicative gain; +0.036 on the interleaved split (3 seeds) is not a detectable difference, and there the per-flow model has fewer false alarms. On attacks never seen in training, clearly but unevenly: over 80 % in 8 of 18 held-out runs (2018, three seeds) vs ≤ 0.07 % for the per-flow model; DoS replicates on all three seeds and DDoS on most, BruteForce and Botnet swap between seeds. |
| "What about false alarms?" | 0.07 % at flow level; abstention removes them entirely at the right α, and incident grouping leaves 50 items with 84 % precision. |
| "Can it run live?" | Scoring a 5,000-flow window takes 5.5 ms on the laptop GPU and 10.5 ms on the CPU (p50), about 630,000 and 460,000 flows per second (README §8). That excludes flow export and graph building from raw traffic. |
| "What is new here?" | The combination: continual learning + drift-triggered retraining + an operator-facing layer, evaluated on error-corrected data with negative results reported. |
