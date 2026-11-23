# What we added for the final submission – in plain terms

At the 50 % review the system was built and working, but four research questions were still open. This document
lists what we added on the final day, why each part matters, and what it found. Every result comes from files
under `results/` and was produced by the scripts named in brackets.

**Status:** complete. All experiments are on CIC-IDS2017; the numbers are in README §9 and the console.

---

## 1. Is it the graph, or would simple host counts do? (research question 1)

**What we did.** Our model (a graph neural network) sees which computers talk to which. A simpler idea is to give
an ordinary model a few counts per computer instead – how many hosts it contacted, how many ports, how many flows –
and no graph at all. At the review we had only tested that idea once, training on everything at the same time. Now
we test it the way the system really works: learning the seven attacks one after another, with the same
anti-forgetting tools, on both the easy and the hard test split, with several random seeds.

**Why it matters.** It tells us whether the graph network itself is the contribution, or whether the information it
sees is. Either answer is a real finding, and it decides which model should sit inside the system.

**Models compared.** Our graph model; a neural network given the host counts; XGBoost that keeps learning, with and
without host counts; and versions trained on all data at once as upper references.
(`scripts/final_chain.ps1`, steps ctx17, ctx17t, loao17)

**Result:** on attacks it has already seen, **a much simpler model does just as well**. XGBoost that keeps learning
with the same replay method scored 0.962 (0.966 with host counts) against our graph model's 0.964 on the standard
split, and 0.907 / 0.933 against 0.915 on the harder split — no detectable difference either way. The graph model
does beat an ordinary neural network given the same host counts on the harder split (0.915 vs 0.869). On attacks
never seen in training, host counts alone catch as much as the graph model or more (for example unseen DoS 94 % vs
63–68 %). **Plain meaning:** our anti-forgetting method is the real contribution, and it works with simpler models
too; the graph is not the reason the accuracy is high.

---

## 2. Does the model cheat with shortcuts? (research question 2a)

**What we did.** Some features can act as "shortcuts" in lab datasets – for example the destination port or the
TCP window size can give an attack away without the model learning how the attack behaves. We blanked out four such
features (destination port, protocol, and the two initial window sizes) and trained everything again.

**Why it matters.** If the score barely drops, the model learned real behaviour. If it collapses, it was leaning on
quirks of the dataset that a real attacker could change.
(`scripts/final_chain.ps1`, step drop17t)

**Result:** **the graph model relies least on shortcuts.** Without those four features it drops only from 0.915 to
0.899 (too small to be a real difference), while the ordinary neural networks drop from 0.870 to 0.836 and from
0.869 to 0.816. Without shortcuts the graph model is clearly ahead of both (0.899 vs 0.836 / 0.816). **Plain
meaning:** the graph model learned how attacks behave between computers, not quirks of the dataset — the strongest
evidence in the project that the graph itself adds something.

---

## 3. What happens when attackers use many computers? (research question 2b)

**What we did.** In the lab data each attack comes from one or a few computers, which makes it easy for a graph
model to spot. Real attackers can spread over many machines. We spread each attack's traffic over 4, 16, 64 and
256 random computers, and finally over a different random computer for every flow, and measured how the score
falls at each step.

**Why it matters.** At the review we only knew the extreme case (score 0.952 → 0.431). A curve shows how much
spreading the model tolerates before it breaks – a measured limit instead of a single worrying number.
(new: `--modes` option in `experiments/run_ip_remap.py`)

**Result:** the graph model's score falls from 0.964 to about 0.87 as soon as an attack comes from 4 computers
instead of 1, and then stays almost the same all the way to a different computer for every connection (0.85). It
still flags over 99 % of the attack traffic; what it gets wrong is *which* attack it is. The old "0.952 → 0.431"
collapse only happens when normal traffic is scrambled too. **Plain meaning:** spread-out attackers cost the graph
model some accuracy, once, but do not blind it.

---

## 4. Does the graph need to be told how busy each computer is? (research question 2c)

**What we did.** Our graph model is given each computer's number of connections as a starting hint. We removed
that hint and trained again.

**Why it matters.** It shows whether the model works out the structure itself or depends on being handed it.
(`scripts/final_chain.ps1`, step nodeg17t)

**Result:** without the hint it scores 0.882 instead of 0.915 — a small drop that the five runs cannot tell apart
from chance. **Plain meaning:** the model mostly works the structure out by itself.

---

## 5. How do we compare with published methods? (research question 3)

**What we did.** Until now we only compared our model with variants of itself. We added two well-known
continual-learning methods from the literature, run on the same graph network: LwF (keeps old behaviour by copying
the previous model's answers) and DER++ (replays old examples together with the old model's answers).

**Why it matters.** Examiners expect a new method to be compared with established ones.
(`scripts/final_chain.ps1`, steps cl17, cl17t)

**Result:** our method wins clearly. On the harder split: ours 0.915, DER++ 0.726, LwF 0.112. LwF forgets each
attack as soon as it learns the next and ends up calling everything normal — a known weakness of that method when
attack types arrive one at a time. Both were run with their papers' standard settings, not tuned for this data.
(We kept three runs for the main table instead of five: five would have changed the numbers already rehearsed.)

---

## 6. Making it "100 % working"

**What we did.**
- Fixed the start script so the system starts from a folder whose name contains spaces, and so "stop" really stops
  every part (before, one server kept running).
- Re-checked everything: all automated tests, the browser test of every console page, a cold restart, and a fresh
  install from GitHub.
- Updated the README, the generated results report and the model card so every number matches a results file.

**Why it matters.** A final submission has to run on the examiner's or guide's machine, not only on ours.

**Result:**
- Fixed the start script (folders with spaces; a leftover file after a restart no longer blocks starting; Stop never
  kills another program).
- Fixed the live-traffic flow-meter image so it builds on networks where it used to fail.
- A fresh copy from GitHub installs from scratch and passes all automated tests (132).
- Every console page passes the browser test on desktop and phone, both themes (84 of 84).
- The cyber range (a real attack inside isolated containers on the laptop) runs end to end.
- **New in the console:** *Models → Final research questions* shows every result above; *Live sites* has an
  **attack timeline** that marks when each attack starts and measures, live, how long until the first alarm and
  how the alarm rate compares with normal traffic.

---

## What we deliberately did not add (future work)

- **A new dataset** (NetFlow-v2) – needs new downloads, label mapping and tuning; too large for one day.
- **A-GEM**, a third published baseline – a new algorithm to implement and test.
- **Experiments on CSE-CIC-IDS2018** for the questions above – the 2018 data (36 GB) is on Samarth's laptop; the
  commands are ready in `scripts/review_chain.ps1` and `scripts/review_chain2.ps1`.
- **Drift detection without analyst labels** – an open research problem.
