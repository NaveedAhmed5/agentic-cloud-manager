# Phase 3: real Kubernetes cluster (kind)

This folder sets up a real Kubernetes cluster that mirrors the emulator in `src/k8s_env.py`. It is used to check
the emulator against the real kube-scheduler (Part A) and to replay the agents' chosen nodes (Part B).
**This folder currently holds only the environment.** No experiment runs here until the run v2 results have been checked.

## Cluster

- kind v0.33.0, Kubernetes v1.37.0 (node image pinned by digest), kubectl v1.37.4, OPA v1.23.3. All are installed
  by `setup_tools.sh`, which checks each one's sha256.
- 1 control-plane (tainted NoSchedule, as in the emulator) and 3 workers labelled
  `guardedge.io/emulator-node=worker-1|2|3`.
- The machine (GitHub Codespaces, 4 CPUs / 16 GB) is smaller than the emulated cluster, so every worker is
  **scaled down by 3**:

| Emulator node | Emulator size | kind node | Free for our pods |
|---|---|---|---|
| worker-1 | 8 cores / 16384 MiB | guardedge-worker | 2667m / 5461 MiB |
| worker-2 | 4 cores / 8192 MiB | guardedge-worker2 | 1333m / 2731 MiB |
| worker-3 | 4 cores / 8192 MiB | guardedge-worker3 | 1333m / 2731 MiB |

"Free" means allocatable minus the requests of Kubernetes' own pods on that node. It is set through the
kubelet's `systemReserved`, and CoreDNS is moved to the control-plane. Pod requests in later experiments are
divided by the same factor, rounded to whole millicores and MiB (the rounding is reported).

The scaling only affects how much fits on each node. The scheduler's decisions (fits or not, which node scores
higher) depend on ratios, so they are the same apart from rounding. Part A measures exactly this.

## Run (in the codespace)

```bash
git pull                                   # branch phase3-kind
bash phase3/setup_tools.sh                 # once per codespace (the devcontainer does it automatically)
python phase3/kind_cluster.py up           # about 2-4 minutes
python phase3/kind_cluster.py check        # every worker must say OK
python phase3/kind_cluster.py smoke        # exact fit runs, 1 more millicore / MiB is refused
python phase3/kind_cluster.py down         # when finished; then stop the codespace
```

`check` writes `phase3/out/cluster_check.json` (gitignored; copied into the results release later).
No API keys and no `.env` are needed or used here.
