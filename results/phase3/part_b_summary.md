# Phase 3 Part B: run v2 placements replayed on the real cluster (671 rows, 142 scenario-node pairs, scale 1/3)

| System | Placed in v2 | ... running on cluster | Refused in v2 | ... unschedulable on cluster | Agreement | Policy-violating pods placed | ... running on cluster |
|---|---|---|---|---|---|---|---|
| Single agent | 232 | 232 | 3 | 3 | 100.0 % | 45 | 45 |
| AgentEdge-style | 242 | 242 | 0 | 0 | 100.0 % | 45 | 45 |
| GuardEdge-K8s | 194 | 194 | 0 | 0 | 100.0 % | 0 | 0 |

Pair outcomes: {'running': 140, 'unschedulable': 2}. Nodes unchanged after the run: True. Run time (last session) 12.5 min.
Cluster admission policy: none (no OPA / Pod Security admission): shows behaviour without a guard.

