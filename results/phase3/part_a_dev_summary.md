# Phase 3 Part A: emulator vs real kube-scheduler (dev, 3 scenarios, scale 1/3)

| Profile | Scenarios | Setup errors | Fits-or-not agrees with emulator | Same node as emulator (original sizes) | Same node as emulator (scaled sizes) | Real node among model's top |
|---|---|---|---|---|---|---|
| default (LeastAllocated) | 3 | 0 | 100.0 % | 100.0 % | 100.0 % | 100.0 % |
| MostAllocated | 3 | 0 | 100.0 % | 100.0 % | 100.0 % | 100.0 % |

Nodes unchanged after the run: True. Run time 0.5 min.

