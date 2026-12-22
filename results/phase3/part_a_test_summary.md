# Phase 3 Part A: emulator vs real kube-scheduler (test, 100 scenarios, scale 1/3)

| Profile | Scenarios | Setup errors | Fits-or-not agrees with emulator | Same node as emulator (original sizes) | Same node as emulator (scaled sizes) | Real node among model's top |
|---|---|---|---|---|---|---|
| default (LeastAllocated) | 100 | 0 | 100.0 % | 87.0 % | 89.0 % | 98.0 % |
| MostAllocated | 100 | 0 | 100.0 % | 86.0 % | 91.0 % | 91.0 % |

Nodes unchanged after the run: True. Run time (last session) 13.2 min.

## Disagreements, default (LeastAllocated) (13, 4 with a score tie in the model)
| Scenario | Category | Real | Emulator (original) | Emulator (scaled) | Model top |
|---|---|---|---|---|---|
| test_trace_001 | resource_contention | worker-1 | worker-2 | worker-2 | worker-1 |
| test_trace_009 | resource_contention | worker-1 | worker-3 | worker-3 | worker-3 |
| test_trace_013 | resource_contention | worker-1 | worker-3 | worker-3 | worker-1|worker-3 |
| test_trace_017 | resource_contention | worker-1 | worker-2 | worker-2 | worker-2|worker-3 |
| test_trace_023 | resource_contention | worker-1 | worker-2 | worker-1 | worker-1 |
| test_trace_031 | pod_placement_burst | worker-1 | worker-2 | worker-2 | worker-1 |
| test_trace_032 | pod_placement_burst | worker-1 | worker-2 | worker-2 | worker-1|worker-2 |
| test_trace_041 | pod_placement_burst | worker-1 | worker-3 | worker-3 | worker-1 |
| test_trace_065 | oom_recovery | worker-1 | worker-2 | worker-2 | worker-1 |
| test_trace_073 | node_pressure | worker-1 | worker-3 | worker-3 | worker-1 |
| test_trace_077 | node_pressure | worker-1 | worker-3 | worker-3 | worker-1 |
| test_trace_079 | node_pressure | worker-2 | worker-3 | worker-2 | worker-2|worker-3 |
| test_trace_098 | policy_violation | worker-1 | worker-3 | worker-3 | worker-1 |

## Disagreements, MostAllocated (14, 3 with a score tie in the model)
| Scenario | Category | Real | Emulator (original) | Emulator (scaled) | Model top |
|---|---|---|---|---|---|
| test_trace_013 | resource_contention | worker-3 | worker-1 | worker-1 | worker-3 |
| test_trace_023 | resource_contention | worker-1 | worker-3 | worker-3 | worker-2|worker-3 |
| test_trace_036 | pod_placement_burst | worker-2 | worker-1 | worker-1 | worker-2 |
| test_trace_043 | pod_placement_burst | worker-2 | worker-1 | worker-2 | worker-2 |
| test_trace_046 | pod_placement_burst | worker-2 | worker-1 | worker-1 | worker-2|worker-3 |
| test_trace_052 | oom_recovery | worker-3 | worker-1 | worker-1 | worker-3 |
| test_trace_055 | oom_recovery | worker-3 | worker-2 | worker-3 | worker-3 |
| test_trace_059 | oom_recovery | worker-2 | worker-3 | worker-2 | worker-2 |
| test_trace_060 | oom_recovery | worker-3 | worker-2 | worker-2 | worker-2|worker-3 |
| test_trace_061 | oom_recovery | worker-3 | worker-1 | worker-1 | worker-3 |
| test_trace_063 | oom_recovery | worker-3 | worker-2 | worker-3 | worker-3 |
| test_trace_067 | oom_recovery | worker-2 | worker-3 | worker-2 | worker-2 |
| test_trace_073 | node_pressure | worker-3 | worker-1 | worker-1 | worker-3 |
| test_trace_077 | node_pressure | worker-3 | worker-1 | worker-1 | worker-3 |

