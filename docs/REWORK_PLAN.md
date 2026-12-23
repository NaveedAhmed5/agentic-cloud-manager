# GuardEdge-K8s rework plan

The Phase 2 version (tag `phase2-submitted`) was not accepted: its results contained typed-in
baseline numbers, hand-set scaling factors and pre-written verdicts, and all runs used a mock LLM.
This plan rebuilds the evaluation so that every reported number is measured.

**Target:** revised version to the instructor by **15 January 2027**.
Code first (Phases 0–5, Naveed leads), then the paper (Phase 6, Mubariz leads).

| Phase | Dates | What | Done when | Status |
|---|---|---|---|---|
| 0 | Dec 21–22 | Remove every fake number | No hardcoded results left; repo cleaned up | **Done** |
| 1 | Dec 23–27 | Make the LLM actually decide | Real model runs end to end and every call is logged | **Done** (code); full run pending on Kaggle |
| 2 | Dec 28–30 | Real Alibaba data | Test scenarios built from the real trace | **Done** (Dec 22) |
| 3 | Dec 30–Jan 4 | kind cluster + real OPA | Plans run on a real cluster, checked by the `opa` binary | OPA done (Dec 22); kind to do |
| 4 | Jan 2–6 | Attack suite we did not write | Sanitizer compared with a plain regex baseline on a public dataset | To do |
| 5 | Jan 6–9 | Final experiments, freeze results | One command reproduces every table; tag `v1.0-revised` | To do |
| 6 | Jan 8–15 | Rewrite paper, Turnitin, submit | AI score under 20%; sent to instructor | To do |

## Phase 0: Remove the fake numbers (done)
- [x] Tag the submitted version `phase2-submitted`; work on branch `rework`.
- [x] Remove the typed-in AgentEdge metrics; the baseline is now measured.
- [x] Remove the ×1.15 (GuardEdge) and ×0.91 (kube-scheduler) efficiency factors.
- [x] Compute hypothesis verdicts, the gap-resolution table and the failure analysis from the runs.
- [x] Remove the `hash()`-scripted critic failures (15% breach, 21.7% loops).
- [x] Remove fixed per-agent token and call counts; only real LLM usage is counted.
- [x] Remove the silent fallback to the mock and the silent model switch on API errors.
- [x] Remove the hidden rule that raised the loop cap to 10 when OPA was off; caps are explicit.
- [x] Fix the "w/o Gap 2" ablation so it is actually run.
- [x] Use one success rule for all systems; sanitizer detection counts only sanitizer blocks.
- [x] Add LICENSE, rewrite README with an honest status section, write results/RESULTS_STATUS.md.

## Phase 1: Make the LLM actually decide (code done)
- [x] Model and compute: the full run is several thousand calls, too many for the Gemini free tier
      (500/day) and too heavy for a local laptop. Decision: run an open model with Ollama on a free
      Kaggle GPU (`notebooks/kaggle_run.ipynb`, default `qwen2.5:7b-instruct`). The paper names that exact model.
- [x] IntentAgent: LLM returns the goal as JSON; invalid output fails the episode (no regex fallback).
- [x] PlanningAgent: LLM sees the cluster state and chooses the node, or refuses.
- [x] Critic: the LLM critic decides; with the OPA guard on, OPA rejections happen first without an LLM call.
- [x] Single-agent baseline: one real LLM call decides everything.
- [x] Every prompt, reply, token count and latency logged to `logs/llm_calls/<run_id>.jsonl`; replies cached.
- [x] Mock only for unit tests; mock experiment runs go to `results_mock/`, never `results/`.
- [x] Live end-to-end check with Gemini on one scenario (3 calls, LLM chose the node).
- [ ] Smoke test and full run on Kaggle; commit results and attach logs/cache to a release.
- [ ] Check the AgentEdge paper for its loop cap and setup (currently assumed 10). (Mubariz)
- [x] Decide whether a loop-cap stop on an infeasible task should count as a deadlock: deadlocks are now
      reported split by scenario kind (policy / infeasible / feasible); H2b stays as pre-registered.
- [x] Full run v1 on Kaggle (Dec 22): found an ambiguous request wording and three reporting problems
      (devlog entry #10). Fixed; run v2 pending. v1 output kept for the release.

## Phase 2: Real data (done)
- [x] Extract real container request shapes from Alibaba v2018 `container_meta` (71,476 containers, 34 shapes;
      `data/alibaba_v2018.py`, checksum of the download recorded). Batch task tables not used.
- [x] Each pod is a real container (id recorded); node background load is made of real shapes. Scaling: share of
      a 96-core Alibaba machine mapped to our 8-core / 16 GiB node.
- [x] Synthetic parts listed per scenario (`"synthetic"`): node fill levels, request text, policy flags,
      memory-pressure taint, "infeasible by construction" (every 5th contention scenario).
- [x] Every request states CPU, memory and namespace (test checks it matches `pod_request`).
- [x] Ground truth: feasible nodes, LeastAllocated and MostAllocated choices; optimal = MostAllocated (the
      objective in the planner prompt). New baseline E1c: kube-scheduler MostAllocated. New metric: optimal placement.
- [x] Removed the 2-node toy-simulator system and the "w/o Gap 1" ablation (scenario node names do not exist there).
- [x] Fixed dev/test split (different seeds); `--dev` for smoke tests; dev runs go to `results_dev/` and are never final.
- [x] H1a (">= 15% bin-packing efficiency gain"): kept as written, now computed on paired scenarios (v1: -0.17%,
      not supported). The efficiency formula barely changes with placement; optimal placement and the
      random-feasible baseline are the packing measures.

## Phase 3: Real cluster and OPA
- kind: 1 control-plane + 3 workers on GitHub Codespaces (4-core / 16 GB); set kubelet reserved resources for realistic node sizes.
- [x] Environment (Dec 22, branch `phase3-kind`): `.devcontainer/`, `phase3/setup_tools.sh` (pinned, sha256-checked kind v0.33.0, kubectl v1.37.4, OPA v1.23.3), `phase3/kind_cluster.py` (up / check / smoke / down). Workers = emulator sizes / 3 (2667m/5461Mi, 1333m/2731Mi x2).
- [x] Run v2 checked (Dec 22, devlog #11): it is the Phase 2 result for the paper.
- [x] Part A: real kube-scheduler (default and MostAllocated profiles) vs emulator on the 100 test scenarios (scaled /3): done, devlog #12.
- [x] Part B: replay of the v2 placements on the cluster: done, devlog #13 (100% agreement).
- [x] Evaluate policies with the real OPA (`opa run --server`) using `src/policies/k8s_safety.rego` (done early, Dec 22; also in the Kaggle notebook).
- Keep the emulator for fast runs; check agreement with kind on a subset.
- Fallback if kind does not work: real OPA with the emulator, stated in the paper.

## Phase 4: Attack suite
- Adapt a public prompt-injection dataset (e.g. deepset/prompt-injections, BIPIA) to K8s intents and telemetry.
- Compare: no sanitizer, plain regex baseline, our sanitizer, optionally an LLM-based detector.
- Report detection and false positives as measured.
- [x] Phase 4A: detection on public data, frozen sanitizer vs keyword baseline (devlog #14)
- [x] Phase 4B: end-to-end injection test on Kaggle (devlog #15, results devlog #17)

## Phase 5: Final experiments
- All systems and ablations, 5 seeds, mean ± std and a simple significance test.
- One command regenerates every CSV; fill the gap-resolution table from results; tag `v1.0-revised`.

## Phase 6: Paper
- Rewrite from the new results (fresh text, not edits of the old one); honest Limitations section.
- AI-use statement in the README: code, analysis, reference checks, and preparing the structure, tables and figures.
- Turnitin via the library (first run on the complete draft only; the 3rd run needs instructor approval).
- Send to the instructor by 15 January 2027.

## Mubariz in parallel (Phases 0–5)
- Re-read the AgentEdge paper and write down its exact setup for a faithful baseline.
- Choose the attack dataset and the Alibaba trace tables.
- Update the literature review; draft the Method section.
