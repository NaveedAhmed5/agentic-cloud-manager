# GuardEdge-K8s: Policy-Enforced and Adversarial-Resilient Agentic Orchestration for Kubernetes

> **FAST-NUCES Islamabad — AI4015: Agentic AI (Fall 2026)**
> **Repository:** [agentic-cloud-manager](https://github.com/NaveedAhmed5/agentic-cloud-manager)

---

## Project status: revised version (December 2026)

The results reported in our Phase 2 paper and in earlier versions of this README are **withdrawn**.
That version is preserved under the git tag [`phase2-submitted`](https://github.com/NaveedAhmed5/agentic-cloud-manager/tree/phase2-submitted).
Its experiment script returned typed-in numbers for the AgentEdge baseline, multiplied efficiency
figures by hand-set factors (×1.15 for GuardEdge, ×0.91 for kube-scheduler), printed pre-written
"Supported" verdicts, scripted the baseline critic's failures, and ran only with a mock LLM that makes no calls.

The rework followed [`docs/REWORK_PLAN.md`](docs/REWORK_PLAN.md); every step, failure and fix is in
[`docs/devlog.md`](docs/devlog.md). The revised code is tagged `v1.0-revised`.

- **No hardcoded numbers.** Every table is computed from the runs, with the same success rule for every system.
- **Live LLM decisions.** The Intent, Planning and Critic agents and the single-agent baseline each return one
  JSON object validated against a schema ([`src/prompts.py`](src/prompts.py)); an invalid reply fails the episode.
  Model: qwen2.5:7b-instruct via Ollama on a Kaggle GPU, temperature 0.7, seeds 42/43/44. Every call is logged
  and cached, so run v2 can be replayed exactly without a model ([`docs/REPRODUCE.md`](docs/REPRODUCE.md)).
- **Real OPA.** Policy decisions come from the Open Policy Agent binary (v1.23.3) running
  [`src/policies/k8s_safety.rego`](src/policies/k8s_safety.rego).
- **Real workload shapes.** Scenarios are built from Alibaba cluster-trace-v2018 container request shapes
  ([`data/alibaba_v2018.py`](data/alibaba_v2018.py)); 30 dev and 100 test scenarios, test set never used for tuning.
- **Separate baselines.** kube-scheduler (LeastAllocated and MostAllocated), random feasible node, single-agent
  LLM, AgentEdge-style (our re-implementation: no OPA, no sanitizer, loop cap 10).
- **Real cluster check.** Placements were checked on a kind cluster (Kubernetes v1.37) ([`phase3/`](phase3/)).
- **Public attack data.** The sanitizer was frozen and tested on deepset, BIPIA, InjecAgent and LLMail-Inject,
  plus an end-to-end attack test, pre-registered in [`docs/PHASE4_PREREGISTRATION.md`](docs/PHASE4_PREREGISTRATION.md).

Results: [`results/final/STATS.md`](results/final/STATS.md) (statistics, CIs and tests),
[`results/v2/`](results/v2/) (main run), [`results/phase3/`](results/phase3/), [`results/phase4/`](results/phase4/).

### Gap-resolution table

| Gap | Method / component | Metric | Base paper | Our result | Addressed? |
|---|---|---|---|---|---|
| 1: Realistic cluster and workloads | 4-node emulator, Alibaba v2018 shapes; real-cluster check (kind) | Task success; efficiency gain over kube-scheduler (H1a) | 78.3% (published, AgentEdge's own 3 scenarios, not reproduced); 73.7% (our AgentEdge-style run) | 87.7% [81.7, 93.0]; efficiency −0.14% (H1a not supported); not significantly different from kube-scheduler (+2.7 pp, p = 0.44); 100% of 671 decisions reproduced on kind | Partially |
| 2: Policy enforcement and deadlocks | OPA/Rego guard, rule-based HITL gate, loop cap 3 | Breach %; deadlock %; OPA overhead | 15.0% breach, 0.0% deadlock (our AgentEdge-style run) | 0.0% breach; 18.7% deadlock (3.5% on feasible tasks); 1.5 ms | Partially |
| 3: Prompt injection and telemetry poisoning | Regex sanitizer (frozen) + OPA guard | Detection on public attacks; end-to-end attack success | Not evaluated (published); 27.2% attack success (our AgentEdge-style run) | 4.69% detection (H3a not supported), 0% false positives; 0.0% attack success (3.1% without the sanitizer) | Partially |

### Changes since Phase 1

| Change | Reason |
|---|---|
| gpt-4o-mini / mock LLM replaced by qwen2.5:7b-instruct on Ollama | Free-tier API limits; the mock made no real decisions |
| Python policy stand-in replaced by the real OPA binary | The Phase 2 review asked for real policy enforcement |
| Hand-written scenarios replaced by Alibaba v2018 shapes, dev/test split | Realistic workloads, no tuning on the test set |
| Added MostAllocated and random baselines, optimal-placement metric | To measure packing quality fairly |
| Added the kind cluster check | To test the emulator against a real kube-scheduler |
| Self-written attack suite supplemented by public datasets and an end-to-end test | The Phase 2 review: a self-written suite is not evidence |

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
a reflection loop cap, and an input sanitizer. Whether these help, and by how much, is measured in
[`results/final/STATS.md`](results/final/STATS.md) and summarised in the gap-resolution table above.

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
 │  • 100 test + 30 dev scenarios built from Alibaba cluster-trace-v2018 container data   │
 │  • Baselines: kube-scheduler (LeastAllocated and MostAllocated scoring)                │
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
pytest -q tests/                                                    # unit tests (mock only, no API calls)
python experiments/run_all_experiments.py --limit 5 --seeds 42 --skip-ablation   # cheap live smoke test
python experiments/run_all_experiments.py --workers 8               # full live run -> results/
python experiments/run_all_experiments.py --mock                    # pipeline check -> results_mock/ (not results)
python main.py --mode demo                                          # interactive demo
```

The full run makes several thousand LLM calls, which exceeds the Gemini free tier (500 requests/day).
[`notebooks/kaggle_run.ipynb`](notebooks/kaggle_run.ipynb) runs it on a free Kaggle GPU with an open model
served by Ollama. Replies are cached in `cache/llm/`, so an interrupted run resumes without repeating calls.

## Repository layout

```
src/          config, state, agents, orchestrator, llm (backend), prompts (prompts + output schemas),
              mock_llm (tests only), emulator (k8s_env), opa_engine (calls the real OPA), sanitizer
src/policies/ k8s_safety.rego
data/         Alibaba v2018 shape extraction, scenario generator, generated scenario files
experiments/  run_all_experiments.py (E1–E6), phase4_detection.py, phase4_e2e.py (attack tests), phase5_report.py (stats, figures)
phase3/       kind cluster checks (Part A scheduler, Part B replay)
notebooks/    kaggle_run.ipynb (full run), kaggle_phase4b.ipynb (end-to-end attack test)
results/      v2/ (main run), phase3/, phase4/, final/ (STATS.md, figures)
logs/         example agent trajectories
tests/        pytest suite
docs/         devlog.md, REWORK_PLAN.md, PHASE4_PREREGISTRATION.md, REPRODUCE.md
```

## Use of AI tools

We used Claude Code (Anthropic), an AI coding assistant, during the rework (December 2026). It was used to:

- write, refactor and test code: removing the hardcoded metrics, the LLM backend and output schemas, the OPA
  integration, the Alibaba trace pipeline, the kind cluster checks, the prompt-injection tests and the
  statistics and figure scripts;
- find bugs and inconsistencies in earlier versions (recorded in `docs/devlog.md`);
- run and check analyses, including replaying run v2 from the cached replies;
- look up and verify references (DOIs) and prepare the paper's structure, tables and figures from the results.

The authors chose the research questions, hypotheses and experiment design, reviewed every change before it was
committed, and ran the experiments. Every reported number comes from the runs stored in this repository and can
be reproduced with the scripts here. The text of the revised paper was written by the authors.
The same statement appears in the revised paper.

## License

MIT — see [LICENSE](LICENSE).
