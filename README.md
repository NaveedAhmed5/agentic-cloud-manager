# GuardEdge-K8s: Policy-Enforced and Adversarial-Resilient Agentic Orchestration for Kubernetes

> **FAST-NUCES Islamabad — AI4015: Agentic AI (Fall 2026)**
> **Repository:** [agentic-cloud-manager](https://github.com/NaveedAhmed5/agentic-cloud-manager)

---

## ⚠️ Project status: under rework (December 2026 – January 2027)

The results reported in our Phase 2 paper and in earlier versions of this README are **withdrawn**.
That version is preserved under the git tag [`phase2-submitted`](https://github.com/NaveedAhmed5/agentic-cloud-manager/tree/phase2-submitted).
Its experiment script returned typed-in numbers for the AgentEdge baseline, multiplied efficiency
figures by hand-set factors (×1.15 for GuardEdge, ×0.91 for kube-scheduler), printed pre-written
"Supported" verdicts, scripted the baseline critic's failures, and ran only with a mock LLM that makes no calls.

The rework follows [`docs/REWORK_PLAN.md`](docs/REWORK_PLAN.md). Current state (Phase 0 done):

- Every hardcoded metric, multiplier and verdict has been removed. All tables are computed from the runs.
- The same success rule is used for every system (see `experiments/run_all_experiments.py`).
- A failed live LLM call now raises an error instead of silently falling back to the mock.
- **Known limitations that are still true:** the agents' decisions are rule-based (in live mode the LLM's
  reply is only logged); the "Alibaba" scenarios are synthetic; the cluster is a Python emulator; the OPA
  engine is a Python re-implementation of the Rego rules; the attack suite was written by us.
  Phases 1–4 of the plan address these.

Current results are in [`results/`](results/). Check [`results/RESULTS_STATUS.md`](results/RESULTS_STATUS.md)
for how they were produced: results from the mock LLM are **not** valid results.

---

## Group & Project Information

- **Course:** AI4015 — Agentic AI (Fall 2026), FAST-NUCES Islamabad
- **Team:** Naveed (22i-0889), Mubariz (22i-1104)
- **Instructor:** Muhammad Owais Idrees
- **Base paper:** B. Gort, G. M. Kibalya, A. Antonopoulos, *AgentEdge: Agentic AI for Service Orchestration in the Edge-Cloud Continuum*.

## Idea

AgentEdge uses a multi-agent LLM pipeline with an offline dry-run simulator and a critic loop (ActSimCrit).
We study three gaps when moving that design towards Kubernetes:

1. **Gap 1:** evaluation on a small 2-node toy topology instead of a Kubernetes-like cluster and real workloads.
2. **Gap 2:** an LLM critic as the only safety check, and reflection loops with no hard bound.
3. **Gap 3:** no defence against prompt injection or poisoned telemetry.

GuardEdge-K8s adds a policy guard (Rego rules), a human-in-the-loop gate for high-impact actions,
a reflection loop cap, and an input sanitizer. Whether these help, and by how much, is what the reworked
experiments will measure.

---

## System Architecture

```
                                  USER / PROMETHEUS TELEMETRY
                                              │
                                              ▼
 ┌────────────────────────────────────────────────────────────────────────────────────────┐
 │ GAP 3: PRE-EXECUTION ADVERSARIAL SANITIZER (src/security_guard.py)                      │
 │ ├─ Stage 1: Pattern & Structural Regex Inspector (Jailbreak, Privilege Escalation)     │
 │ └─ Stage 2: Prometheus Telemetry Schema Verifier (Command Injection, Script Neutral.)  │
 └───────────────────────────────────┬────────────────────────────────────────────────────┘
                                     │ Cleaned Intent & Validated Telemetry
                                     ▼
 ┌────────────────────────────────────────────────────────────────────────────────────────┐
 │ PARES AGENTIC ORCHESTRATION PIPELINE (src/agents.py & src/orchestrator.py)             │
 │                                                                                        │
 │  1. INTENT AGENT ────────► 2. OBSERVABILITY AGENT ──────► 3. PLANNING AGENT            │
 │     Parses natural           Captures live 4-node            Synthesizes K8s Pod /     │
 │     language intent &        cluster topology &              HPA manifests with multi- │
 │     metric thresholds        Prometheus metrics              dimensional bin-packing   │
 └───────────────────────────────────────────────────────────────┬────────────────────────┘
                                                                 │
                                                                 ▼
 ┌────────────────────────────────────────────────────────────────────────────────────────┐
 │ GAP 2 & ACTSIMCRIT: DETERMINISTIC OPA GOVERNANCE & DRY-RUN LOOP (src/opa_engine.py)    │
 │                                                                                        │
 │  ┌──────────────────────────────────────────────────────────────────────────────────┐  │
 │  │ ActSimCrit Dry-Run Simulation (Cloned K8s Cluster State Evaluation)              │  │
 │  └────────────────────────────────────────┬─────────────────────────────────────────┘  │
 │                                           ▼                                            │
 │  ┌──────────────────────────────────────────────────────────────────────────────────┐  │
 │  │ Deterministic OPA Rego Policy Engine (src/policies/k8s_safety.rego)              │  │
 │  │  • CIS Benchmark 5.2.1: Deny privileged containers, hostNetwork, hostPID        │  │
 │  │  • Resource Quotas: Deny single-pod allocations > 85% node CPU / RAM             │  │
 │  │  • Namespace Protection: Deny unauthorized mutations in kube-system              │  │
 │  └────────────────────────────────────────┬─────────────────────────────────────────┘  │
 │                                           ▼                                            │
 │  ┌──────────────────────────────────────────────────────────────────────────────────┐  │
 │  │ Telemetry-Verified Human-in-the-Loop (HITL) Gate                                 │  │
 │  │  • Intercepts node drains, namespace deletions, scaling > 5 replicas             │  │
 │  │  • Cross-checks live node health telemetry to prevent hallucinated drains        │  │
 │  └────────────────────────────────────────┬─────────────────────────────────────────┘  │
 │                                           │                                            │
 │               Policy Violation /          ▼ Approved?                                  │
 │               Resource Shortage ┌──────────────────┐                                   │
 │               ┌─────────────────┤ Passed or Deny?  ├─────────────────┐                 │
 │               │                 └──────────────────┘                 │                 │
 │               ▼                                                      ▼                 │
 │   Reflection Loop Cap (N <= 3)                                    Passed?              │
 │   Feedback to PlanningAgent                                          │                 │
 │   (cap set per experiment)                                           ▼                 │
 └──────────────────────────────────────────────────────────────────────┼─────────────────┘
                                                                        │ Verified Safe Plan
                                                                        ▼
 ┌────────────────────────────────────────────────────────────────────────────────────────┐
 │ 4. ACTION AGENT & CLUSTER ENFORCEMENT (src/agents.py & src/k8s_env.py)                 │
 │    Applies manifest via Kubernetes Python SDK wrapper (CoreV1Api / AppsV1Api)          │
 └───────────────────────────────────┬────────────────────────────────────────────────────┘
                                     │
                                     ▼
 ┌────────────────────────────────────────────────────────────────────────────────────────┐
 │ GAP 1: 4-NODE KUBERNETES TRACE ENVIRONMENT (src/k8s_env.py)                            │
 │  • control-plane-1 (4C / 8192MiB) [Taint: node-role.kubernetes.io/control-plane]       │
 │  • worker-1 (8C / 16384MiB) — High-throughput worker                                   │
 │  • worker-2 (4C / 8192MiB)  — General purpose worker                                   │
 │  • worker-3 (4C / 8192MiB)  — Memory/cache worker                                      │
 │  • 100 synthetic test scenarios (trace-style; not real Alibaba data yet)               │
 │  • Baselines: Native Kube-Scheduler (Least-Requested) & Static HPA                     │
 └────────────────────────────────────────────────────────────────────────────────────────┘
```

### Mermaid Architecture Workflow

```mermaid
flowchart TD
    User["Operator Intent / Prometheus Alerts"] --> Sanitizer["Pre-Execution Adversarial Sanitizer<br/>(Stage 1 Regex + Stage 2 Schema)"]
    Sanitizer -->|Sanitized Input| IntentAgent["Intent Agent<br/>(Extracts Action & Constraints)"]
    IntentAgent --> ObsAgent["Observability Agent<br/>(4-Node K8s Topology & Prometheus Metrics)"]
    ObsAgent --> Planner["Planning Agent<br/>(Multi-Dimensional Bin-Packing Plan)"]
    
    subgraph ActSimCrit ["ActSimCrit Dry-Run & Policy Governance"]
        Planner --> Sim["Cloned State Simulator<br/>(Dry-Run Action Simulation)"]
        Sim --> OPA["Deterministic OPA Rego Engine<br/>(CIS Benchmark K8s Safety Rules)"]
        OPA --> HITL{"High-Impact Action?<br/>(Drain Node / Large Scale)"}
        HITL -->|Yes| TelemetryCheck["Telemetry-Verified HITL Gate"]
        TelemetryCheck -->|Approved| Critic["Critic Agent Review"]
        HITL -->|No| Critic
        Critic -->|Rejected / Violations| LoopCheck{"Loop Count <= 3?"}
        LoopCheck -->|Yes: Self-Remediate| Planner
        LoopCheck -->|No: Deadlock Guard| TerminateFail["Abort with Audit Log"]
    end
    
    Critic -->|Approved| ActionAgent["Action Agent<br/>(Kubernetes Python SDK Wrapper)"]
    ActionAgent --> K8sEnv["4-Node K8s Cluster<br/>(synthetic trace-style scenarios)"]
```


---

## Installation

```bash
git clone https://github.com/NaveedAhmed5/agentic-cloud-manager.git
cd agentic-cloud-manager
python -m venv .venv
.venv\Scripts\activate          # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
cp .env.example .env              # then edit .env
```

`.env` settings: `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `USE_MOCK_LLM`, `K8S_EXECUTION_MODE`,
`RANDOM_SEED`, and optionally `LLM_PRICE_PER_1K_TOKENS` for the cost column.

## Running

```bash
pytest -q tests/                                   # unit tests (always use the mock, no API calls)
python experiments/run_all_experiments.py --mock   # pipeline check with the mock; results NOT valid
python experiments/run_all_experiments.py          # live LLM from .env (needs LLM_API_KEY)
python main.py --mode demo                         # interactive demo
```

## Repository layout

```
src/          config, state, agents, orchestrator, emulator (k8s_env), OPA re-implementation, sanitizer
src/policies/ k8s_safety.rego
data/         dataset generator and generated scenario files (synthetic)
experiments/  run_all_experiments.py (E1–E6)
results/      generated tables, per-scenario records, RESULTS_STATUS.md
logs/         example agent trajectories
tests/        pytest suite
docs/         devlog.md, REWORK_PLAN.md
```

## Use of AI tools

We used AI tools while developing this project, including Claude Code during the rework.
A full AI-use statement will be included in the revised paper.

## License

MIT — see [LICENSE](LICENSE).
