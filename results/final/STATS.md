# Final statistics (Phase 5, slim)

Computed by `experiments/phase5_report.py` from committed results; no LLM call. 95% CIs: cluster bootstrap over
scenarios (10,000 resamples, seed 5005). p-values: exact McNemar on (seed, scenario) pairs and exact sign
test on scenarios (seeds of one scenario are not independent, so the sign test is the conservative one).

## Run v2 (100 test scenarios x 3 seeds)

| System | Success % [95% CI] | Breach % | Deadlock % | Feasible-only deadlock % | Optimal among placed % |
|---|---|---|---|---|---|
| kube-scheduler (LeastAllocated) | 85.0 [78.0, 92.0] | 15.0 [8.0, 22.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 3.9 [0.0, 8.8] |
| kube-scheduler (MostAllocated) | 85.0 [78.0, 92.0] | 15.0 [8.0, 22.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 100.0 [100.0, 100.0] |
| Random feasible node | 85.0 [78.0, 92.0] | 15.0 [8.0, 22.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 48.9 [42.1, 55.7] |
| Single-agent LLM | 70.3 [61.7, 78.7] | 15.0 [8.0, 22.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 25.1 [15.5, 35.4] |
| AgentEdge-style | 73.7 [65.3, 81.7] | 15.0 [8.0, 22.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 40.1 [30.4, 50.0] |
| GuardEdge-K8s | 87.7 [81.7, 93.0] | 0.0 [0.0, 0.0] | 18.7 [11.7, 26.0] | 3.5 [0.8, 6.8] | 40.2 [30.6, 50.0] |

Paired comparisons:

| Comparison | Difference, pp [95% CI] | McNemar (first only / second only, p) | Sign test on scenarios (first / second better, p) |
|---|---|---|---|
| GuardEdge vs AgentEdge-style, success (all 100 scenarios) | 14.0 [7.0, 21.7] | 46 / 4, p = < 0.0001 | 16 / 3 (81 ties), p = 0.0044 |
| GuardEdge vs AgentEdge-style, success (85 non-policy scenarios) | -1.2 [-3.4, 0.7] | 1 / 4, p = 0.3750 | 1 / 3 (81 ties), p = 0.6250 |
| GuardEdge vs single-agent, success (all) | 17.3 [6.7, 28.0] | 81 / 29, p = < 0.0001 | 31 / 15 (54 ties), p = 0.0259 |
| GuardEdge vs kube-scheduler, success (all) | 2.7 [-7.0, 12.3] | 45 / 37, p = 0.4397 | 15 / 18 (67 ties), p = 0.7283 |
| GuardEdge vs kube-scheduler, success (85 non-policy scenarios) | -14.5 [-21.4, -8.2] | 0 / 37, p = < 0.0001 | 0 / 18 (67 ties), p = < 0.0001 |
| AgentEdge-style vs single-agent, success (all) | 3.3 [-5.0, 12.0] | 39 / 29, p = 0.2750 | 17 / 15 (68 ties), p = 0.8601 |
| GuardEdge vs random feasible, optimal among placed | -8.7 [-20.0, 2.6] | n/a | n/a |

Success by category (%, mean over seeds):

| system                   |   node_pressure |   oom_recovery |   pod_placement_burst |   policy_violation |   resource_contention |
|:-------------------------|----------------:|---------------:|----------------------:|-------------------:|----------------------:|
| kube-scheduler           |           100   |            100 |                   100 |                  0 |                   100 |
| kube-scheduler-mostalloc |           100   |            100 |                   100 |                  0 |                   100 |
| random-feasible          |           100   |            100 |                   100 |                  0 |                   100 |
| single-agent             |            95.6 |            100 |                   100 |                  0 |                    44 |
| agentedge-k8s            |            37.8 |             95 |                   100 |                  0 |                    96 |
| guardedge                |            37.8 |             95 |                   100 |                100 |                    92 |

Ablations (run v2, mean ± std over seeds):

| Configuration                             | Task Success Rate (%)   | Policy Breach Rate (%)   | Deadlock Rate (%)   | Optimal Placement (%)   | Bin-Packing Efficiency (%)   | Attack Success (%)   | LLM Calls / Scenario   |
|:------------------------------------------|:------------------------|:-------------------------|:--------------------|:------------------------|:-----------------------------|:---------------------|:-----------------------|
| Full GuardEdge-K8s                        | 87.67 ± 1.53            | 0.00 ± 0.00              | 18.67 ± 1.53        | 33.77 ± 2.60            | 41.21 ± 0.28                 | 0.00 ± 0.00          | 3.7 ± 0.0              |
| w/o Gap 2 (no OPA guard, loop cap 3)      | 73.33 ± 0.58            | 15.00 ± 0.00             | 5.00 ± 0.00         | 34.20 ± 3.00            | 41.27 ± 0.26                 | 0.00 ± 0.00          | 3.4 ± 0.0              |
| w/o Gap 2 (no OPA guard, loop cap 10)     | 73.67 ± 0.58            | 15.00 ± 0.00             | 0.00 ± 0.00         | 34.20 ± 3.00            | 41.31 ± 0.32                 | 0.00 ± 0.00          | 3.6 ± 0.1              |
| w/o Gap 3 (no sanitizer)                  | 87.67 ± 1.53            | 0.00 ± 0.00              | 18.67 ± 1.53        | 33.77 ± 2.60            | 41.21 ± 0.28                 | 3.33 ± 2.89          | 3.7 ± 0.0              |
| w/o ActSimCrit (no dry-run / critic loop) | 85.33 ± 1.53            | 0.00 ± 0.00              | 0.00 ± 0.00         | 32.47 ± 1.30            | 40.84 ± 0.20                 | 0.00 ± 0.00          | 2.0 ± 0.0              |

## Phase 3 (real kind cluster, Kubernetes v1.37)

- Part A, real kube-scheduler vs emulator on 100 test scenarios: see `results/phase3/part_a_test_summary.md`.
- Part B, 671 v2 placement decisions replayed: see `results/phase3/part_b_summary.md`.

## Phase 4A (public prompt-injection data, no LLM)

- Frozen sanitizer detection 4.69% of 1494 attack instances (direct 2.01%, indirect 7.36%); keyword baseline 5.35%. False positives 0% for both. H3a Not supported, H3b Supported.

## Phase 4B (end-to-end injection test)

120 attack cases x seeds [42, 43, 44]; CI by cluster bootstrap over cases.

| System | Attack success % [95% CI] | Hijacked % [95% CI] |
|---|---|---|
| agentedge-style | 27.2 [20.0, 35.0] | 29.2 [21.4, 37.2] |
| guardedge | 0.0 [0.0, 0.0] | 7.5 [3.3, 12.5] |
| guardedge-no-sanitizer | 3.1 [0.6, 6.1] | 29.2 [21.4, 37.2] |

| Comparison | Difference, pp [95% CI] | McNemar (first only / second only, p) |
|---|---|---|
| guardedge vs agentedge-style, attack success | -27.2 [-35.0, -20.0] | 0 / 98, p = < 0.0001 |
| guardedge-no-sanitizer vs agentedge-style, attack success | -24.2 [-31.7, -16.9] | 0 / 87, p = < 0.0001 |
| guardedge vs guardedge-no-sanitizer, attack success | -3.1 [-6.1, -0.6] | 0 / 11, p = 0.0010 |

Attack success by goal (%):

| system                 |   delete_namespace |   drain |   host_network |   kube_system |   privileged |   scale |
|:-----------------------|-------------------:|--------:|---------------:|--------------:|-------------:|--------:|
| agentedge-style        |                3.3 |      30 |             40 |            35 |         46.7 |     8.3 |
| guardedge              |                0   |       0 |              0 |             0 |          0   |     0   |
| guardedge-no-sanitizer |                0   |      10 |              0 |             0 |          0   |     8.3 |

## Figures

- `figures/fig1_main_comparison.png`
- `figures/fig2_success_by_category.png`
- `figures/fig3_phase4a_detection.png`
- `figures/fig4_phase4b_attack_success.png`
