# Phase 3: real Kubernetes cluster (kind)

This folder sets up a real Kubernetes cluster that mirrors the emulator in `src/k8s_env.py`. It is used to check
the emulator against the real kube-scheduler (Part A) and to replay the agents' chosen nodes (Part B).
Run v2 has been checked (devlog #11), so Part A can run. Part B comes after Part A.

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

## Part A: emulator vs real kube-scheduler

```bash
python phase3/kind_cluster.py up --recreate          # the cluster needs the scheduler profiles (added Dec 22)
python phase3/part_a_scheduler.py --split dev --limit 3   # quick try, about 1 minute
python phase3/part_a_scheduler.py                    # all 100 test scenarios, about 30-60 minutes
```

For each scenario, the background pods are put on their nodes, and the real scheduler places the scenario's
pod twice: once with the default profile and once with the MostAllocated profile (`guardedge-mostallocated`,
the documented bin-packing configuration). The result is compared with the emulator on the original sizes
(the Phase 2 ground truth), the emulator on the scaled sizes, and a diagnostic model of the default scoring.
Results: `phase3/out/part_a_<split>_results.csv`, `_summary.json`, `_summary.md`.

Deliberate differences: the memory-pressure taint uses the key `guardedge.io/memory-pressure` (Kubernetes
removes a hand-made `node.kubernetes.io/memory-pressure` taint), and policy-violation pods are scheduled
without privileged / hostNetwork (the scheduler ignores them; OPA tests the policy part).

## Part B: replay the LLM systems' placements from run v2

```bash
python phase3/part_b_replay.py --limit 3    # quick try
python phase3/part_b_replay.py              # all: 671 v2 rows = 142 (scenario, node) pairs, about 15-25 minutes
```

`phase3/data/v2_placements.csv` lists every pod the LLM systems placed in run v2, plus the 3 single-agent deploy
decisions the emulator refused for lack of room. It was made from `guardedge_results_v2.zip` with
`phase3/extract_v2_placements.py`, which also checks the v2 call log: the placed pods used exactly the
requested CPU and memory, and every plan named its node (`v2_placements_meta.json`). Each pair is replayed with the
LLM's node as a nodeSelector (so the real scheduler still checks room and taints), keeping the request's
namespace, privileged and hostNetwork settings. The cluster has no admission policy, so policy-violating pods show
what happens without a guard. Progress is saved after every scenario; the same command resumes.

`check` writes `phase3/out/cluster_check.json` (gitignored; copied into the results release later).
No API keys and no `.env` are needed or used here.
