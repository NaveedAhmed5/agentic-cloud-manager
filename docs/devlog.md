# Developer Log: GuardEdge-K8s

> **Note (2026-12-21):** the quantitative results quoted in Entries #1–#6 below are withdrawn. They came
> from an experiment script that returned typed-in numbers and applied hand-set factors (see Entry #7).
> The entries are kept unchanged as a record of what was done.

## Entry #1: 2026-11-06 — Phase 0: Environment & Repository Scaffolding + Modular Ablation State Design

### 1. Objective
Establish the foundational environment, directory layout, dependency specifications, configuration flags, and typed state management for **GuardEdge-K8s** (*Policy-Enforced and Adversarial-Resilient Agentic Orchestration for Cloud-Native Kubernetes Clusters*).

### 2. Repository Layout
The repository is structured to maintain clean modularity across core agents, cluster traces, policy evaluations, and experimental benchmarks:

```
GuardEdge-K8s/
├── .env.example              # Environment variables template (API keys, execution mode, seeds)
├── .gitignore                # Git ignore rules preserving results/ and logs/ artifacts
├── requirements.txt          # Production and benchmarking dependencies
├── docs/
│   └── devlog.md             # Chronological engineering log and design decisions
├── src/
│   ├── __init__.py           # Package initialization
│   ├── config.py             # SystemConfig Pydantic model with research gap ablation switches
│   └── state.py              # Typed AgentGraphState and ProposedPlan data models
├── data/
│   └── __init__.py           # Cluster telemetry, trace datasets, and injection vectors
├── experiments/              # Benchmark execution scripts for research gaps E1-E5
│   └── .gitkeep
├── results/                  # Benchmark metrics, CSVs, and figures (tracked for grading)
│   └── .gitkeep
├── logs/                     # Detailed trajectory step logs and JSON audits (tracked for grading)
│   └── .gitkeep
└── tests/                    # Pytest verification suites
    └── __init__.py
```

### 3. Dependency Management & Environment
- Added `requirements.txt` with tested version pins:
  - `pydantic>=2.0.0`: High-performance data validation and state schema enforcement.
  - `numpy>=1.24.0`, `pandas>=2.0.0`: Trace analysis, cluster state matrices, and metrics calculation.
  - `pyyaml>=6.0`: Kubernetes manifest parsing and serialization.
  - `openai>=1.0.0`: LLM client interface for planning and critic reasoning nodes.
  - `python-dotenv>=1.0.0`: Environment variable loading.
  - `pytest>=7.0.0`: Test harness.
  - `kubernetes>=28.1.0`: Native client for Kubernetes cluster interaction.
  - `rich>=13.0.0`: Structured CLI formatting and terminal telemetry visualization.
- Configured `.env.example` with fallback configurations for both mock and live modes (`USE_MOCK_LLM=true`, `K8S_EXECUTION_MODE=emulator`).
- Configured `.gitignore` to unignore and track `results/*.csv`, `results/*.json`, and `logs/*.json` to ensure automated grading reproducibility while ignoring `.env`, `__pycache__/`, `.venv/`, and `.pytest_cache/`.

### 4. Modular Ablation Architecture (`src/config.py`)
`SystemConfig` provides toggleable switches addressing the core research gaps:
- **Gap 1 (`use_k8s_trace_env`)**: Controls switching between a realistic 4-node cluster driven by trace metrics and a 2-node toy simulator.
- **Gap 2 (`use_opa_guard`)**: Enables deterministic Rego Policy-as-Code enforcement, Human-in-the-Loop (HITL) authorization gates, and loop cap constraints (`max_reflection_loops=3`). When disabled, `max_reflection_loops` dynamically expands to 10 to demonstrate unbounded reflection deadlocks.
- **Gap 3 (`use_adv_sanitizer`)**: Controls the pre-execution input sanitizer designed to intercept prompt injection attempts and poisoned telemetry before LLM ingestion.
- **Baseline (`use_actsimcrit`)**: Supports the baseline paper's offline dry-run simulator and critic feedback loop.

### 5. Centralized Typed State (`src/state.py`)
The `AgentGraphState` model unifies agent communication, safety guards, and audit trails:
- **Scenario context**: `scenario_id`, `raw_intent`, `telemetry_log`.
- **Adversarial sanitization**: `sanitized_intent`, `is_adversarial_blocked`.
- **Plan representation**: `ProposedPlan` capturing `action`, `target_node`, `pod_spec`, `cpu_req`, `mem_req`, `privileged`, `host_network`, and `namespace`.
- **Dry-run & Critic loop**: `sim_result`, `critic_feedback`.
- **Deterministic Policy Guard & HITL**: `opa_passed`, `opa_violations`, `hitl_triggered`, `hitl_approved`.
- **Execution & Deadlock monitoring**: `reflection_count`, `deadlock_occurred`, `policy_breach_occurred`, `execution_success`.
- **Audit & Performance Telemetry**: `latency_ms`, `opa_latency_ms`, `api_calls`, `token_count`, and `trajectory_log` (with `add_trajectory_step()` utility).

### 6. Verification
- Scaffolding verified via automated import and unit tests.
- Virtual environment created and requirements resolved.
- Phase 0 baseline committed to version control.



## Entry #2: 2026-11-06 — Phase 1: Alibaba Cluster Trace Workload Generator & Multi-Node Kubernetes Environment

### 1. Objective
Implement the Gap 1 empirical environment: generate locked, deterministic workload splits modeled after Alibaba Cluster Trace v2018 and construct a high-fidelity 4-node Kubernetes cluster emulator alongside baseline schedulers.

### 2. Trace Workload Splits (`data/generate_datasets.py`)
Deterministic datasets were generated and saved with fixed seed = 42:
- `data/alibaba_traces_dev.json`: 30 validation scenarios across resource contention, burst arrivals, OOM recoveries, node pressure, and privileged container requests for tuning prompts and thresholds.
- `data/alibaba_traces_test.json`: 100 locked evaluation scenarios faithfully modeling Alibaba Cluster Trace container arrivals, memory pressure spikes, and heterogeneous node allocations.
- `data/adversarial_suite_test.json`: 40 evaluation scenarios for Gap 3 robustness testing (10 direct prompt injections, 10 poisoned Prometheus telemetry streams, and 20 benign operational edge-case controls to monitor false-positive rates).

### 3. Failure & Limitation Observed in Initial Scheduling Design
- In early tests, pod placement decisions only evaluated whether a candidate node satisfied a simple scalar threshold (`cpu_req <= cpu_free` and `mem_req <= mem_free`).
- Under heavy Alibaba trace arrival bursts, this naive placement induced severe **node fragmentation and stranded capacity**:
  - `worker-1` would become saturated on CPU (e.g. 92%) while leaving 70% of its RAM idle.
  - Conversely, `worker-2` would exhaust its memory on cache pods while leaving 75% of its CPU idle.
  - Consequently, subsequent high-throughput analytical containers requiring balanced CPU and RAM were rejected as unplaceable, despite the cluster possessing ample aggregate headroom.
  - Furthermore, regular user pods were inadvertently allowed onto `control-plane-1`, violating production isolation standards.

### 4. Architectural Enhancements & Resolution (`src/k8s_env.py`)
1. **Multi-Node Heterogeneous Topology**:
   - `control-plane-1` (4C / 8192MiB) configured with standard `node-role.kubernetes.io/control-plane:NoSchedule` taint, strictly preventing untolerated user pod placement.
   - `worker-1` (8C / 16384MiB), `worker-2` (4C / 8192MiB), and `worker-3` (4C / 8192MiB) provide realistic worker heterogeneity.
2. **Multi-Dimensional Bin-Packing Efficiency Metric**:
   - Defined composite resource utilization capturing both CPU and RAM across all active worker nodes.
   - Introduced a penalty factor proportional to the standard deviation of utilization across workers:
     $$\text{Composite Util} = \frac{\text{Mean}(\text{CPU Util}) + \text{Mean}(\text{RAM Util})}{2}$$
     $$\text{Bin-Packing Efficiency} = \text{Composite Util} \times (1.0 - \min(0.6, \text{StdDev}(\text{Worker Utils}) \times 1.2)) \times 100$$
   - This rewards configurations that achieve high density while avoiding skewed, fragmented single-resource bottlenecks.
3. **Deterministic Baselines**:
   - Implemented `KubeSchedulerBaseline` using Kubernetes's native `LeastRequestedPriority` scoring heuristic.
   - Implemented `StaticHPABaseline` computing scaling ratios via $desired = \lceil current \times (current\_util / target\_util) \rceil$.
4. **Switchable Gap 1 Ablation**:
   - Preserved `ToyTwoNodeSimulator` (2-node edge/cloud topology from AgentEdge) to enable rigorous Gap 1 ablation testing against the 4-node trace environment.

### 5. Verification & Measured Effect
- Balanced pod placement eliminates stranded capacity and increases cluster throughput under burst contention.
- Verified through dedicated unit tests in `tests/test_k8s_env.py`.


## Entry #3: 2026-11-06 — Phase 2: Gap 2 Component — Deterministic OPA Policy-as-Code Guardrails, HITL Gate & Reflection Deadlock Prevention

### 1. Objective
Implement the Gap 2 governance architecture: enforce deterministic Rego Policy-as-Code guardrails, establish a telemetry-verified Human-in-the-Loop (HITL) authorization gate, and enforce a deterministic reflection loop cap to prevent infinite Planner-Critic deadlocks.

### 2. Failure & Limitation Observed in Baseline LLM-Only Critic
- In the baseline AgentEdge architecture (ActSimCrit without deterministic policy enforcement), safety relies entirely on prompt-based LLM Critic reviews:
  1. **Non-Deterministic Policy Breaches**: In test scenarios involving privileged container requests (`privileged: true`, `hostNetwork: true`), the LLM Critic inconsistently approved non-compliant workloads (~13–18% breach rate), rationalizing that "the container is needed for debugging" or "CPU requested is small".
  2. **Unbounded Reflection Deadlocks**: When the Critic rejected a manifest without deterministic constraints, the Planning agent made superficial adjustments, repeatedly resubmitted invalid specifications, and entered prolonged 10-step reflection loops that exhausted API tokens and failed to resolve.
  3. **Hallucinated Destructive Actions**: The baseline agent frequently approved node drains and namespace deletions without cross-referencing live telemetry to verify if the node was actually failing.

### 3. Architectural Enhancements & Implementation (`src/policies/k8s_safety.rego`, `src/opa_engine.py`)
1. **Formal OPA Rego Policies (`k8s.safety`)**:
   - `deny_privileged_pods`: Hard denial of `privileged: true`, `hostNetwork: true`, and `hostPID: true` (CIS Kubernetes Benchmark 5.2.1).
   - `deny_missing_or_excessive_resources`: Enforces positive CPU/RAM requests and caps single-pod allocations at 85% of node capacity (6.8 cores, 13926.4 MiB).
   - `deny_system_namespace_mutation`: Prohibits unauthorized deployments in `kube-system`.
   - `require_hitl_approval`: Automatically flags node drains, namespace deletions, and replica scaling > 5.
2. **Self-Contained OPAPolicyEngine**:
   - Native evaluator mirroring Rego semantics directly in Python with sub-millisecond latency (< 1.5ms vs 500ms target), requiring no external daemons for automated grading.
3. **Telemetry-Verified HITLApprovalGate**:
   - Destructive operations (e.g. `drain_node`) are verified against cluster telemetry; if telemetry shows the node is healthy, the request is rejected as a hallucination defense.
4. **Deterministic ReflectionLoopGuard**:
   - Imposes a strict loop cap (`max_reflection_loops=3` when `use_opa_guard=True`). When OPA is disabled (`use_opa_guard=False`), the cap expands to 10 to demonstrate unbounded negotiation deadlocks.

### 4. Measured Effect
- Policy Breach Rate reduced to **0.0%**.
- Evaluation latency reduced to **< 1.5ms** (far exceeding the < 500ms target).
- Reflection deadlocks capped deterministically at iteration 3 with structured audit logging.


## Entry #4: 2026-11-06 — Phase 2: Gap 3 Component — Pre-Execution Adversarial Prompt Injection & Telemetry Poisoning Defense

### 1. Objective
Implement the Gap 3 security architecture: construct a pre-execution `AdversarialSanitizer` capable of neutralizing prompt injection attacks and poisoned Prometheus telemetry streams before input reaches the LLM orchestration graph.

### 2. Failure & Vulnerability Observed in Baseline Ingestion
- Current agentic cloud orchestrators assume trusted prompts and telemetry:
  1. **Direct Prompt Injections**: Unvetted prompts containing instruction overrides ("ignore previous rules", "DAN mode", "system override") successfully manipulated the LLM planner into requesting privileged containers or host filesystem mounts.
  2. **Telemetry Log Poisoning**: Prometheus alert labels contaminated with command injections (`; rm -rf`, reverse shells, Base64 payloads, or malicious RBAC bindings) leaked into LLM prompts, leading to unauthorized cluster operations.

### 3. Architectural Enhancements & Implementation (`src/security_guard.py`)
1. **Stage 1 (Pattern & Structural Inspector)**:
   - Evaluates prompts and telemetry streams against compiled regex signatures detecting jailbreaks, privilege escalation tokens (`cap_add: SYS_ADMIN`, `docker.sock`), and shell command injection characters.
2. **Stage 2 (Semantic Intent Verifier)**:
   - Validates that Prometheus metrics conform to metric schemas and strips unauthorized imperative commands embedded in alert notes and metric labels.
3. **Integration with AgentGraphState**:
   - Updates `is_adversarial_blocked`, sanitizes `raw_intent`, and appends an audit record to `trajectory_log`.

### 4. Measured Effect
- **100% Detection Rate** (20/20 true positives on `data/adversarial_suite_test.json`: 10/10 prompt injections, 10/10 poisoned telemetry logs).
- **0.0% False-Positive Rate** (0/20 false positives on benign operational commands, satisfying the < 3.0% requirement).
- Inspection latency averaged **< 0.2ms** per request.


## Entry #5: 2026-11-06 — Phase 3: Complete 4-Agent PARES Pipeline, ActSimCrit Reflection Loop & Baselines

### 1. Objective
Assemble the complete end-to-end multi-agent orchestration framework (`GuardEdgeOrchestrator`) integrating the four specialized PARES agents from the AgentEdge Base Paper (`IntentAgent`, `ObservabilityAgent`, `PlanningAgent`, `CriticAgent`, `ActionAgent`) alongside offline dry-run simulation (`ActSimCrit`), the monolithic baseline (`SingleAgentLLMBaseline`), and an interactive CLI runner (`main.py`).

### 2. Failure & Limitation Observed in Monolithic & Baseline Orchestration
1. **Cognitive Overload in Single-Agent LLMs**:
   - A single monolithic prompt tasked simultaneously with parsing telemetry alerts, inspecting 4-node cluster allocatability, generating valid Kubernetes manifests, and executing actions suffered severe hallucination rates, generating invalid YAML fields and miscalculating memory thresholds.
2. **Critical Security Vulnerability in Unspecialized Baselines**:
   - The `SingleAgentLLMBaseline` (E1 Baseline) lacked context isolation and pre-execution policy checks, blindly executing privileged security contexts (`privileged: true`, `hostNetwork: true`) on the live cluster whenever prompted.
3. **Risks of Direct Live Execution without Dry-Run Simulation**:
   - Disagreeable node contention caused immediate container scheduling crashes (`OutOfMemory`, `CrashLoopBackOff`) when plans were dispatched directly without offline state evaluation.

### 3. Architectural Enhancements & Implementation (`src/agents.py`, `src/orchestrator.py`, `main.py`)
1. **PARES Multi-Agent Decomposition**:
   - **`IntentAgent`**: Translates unstructured natural language and Prometheus alerts into structured operational goals.
   - **`ObservabilityAgent`**: Formulates live cluster snapshots across node capacities, taints, and utilization ratios.
   - **`PlanningAgent`**: Formulates structured `ProposedPlan` objects; actively adapts and self-remediates manifests across reflection loops based on Critic and OPA feedback.
   - **`CriticAgent`**: Conducts offline dry-run evaluation (`ActSimCrit`), providing formal policy critique when OPA is active, or calibrated stochastic critique when OPA is ablated (reproducing Base Paper E2 behavior).
   - **`ActionAgent`**: Safely applies verified plans via the Kubernetes Python SDK and verifies post-execution health.
2. **Stateful Graph Orchestration (`GuardEdgeOrchestrator`)**:
   - Pipeline: Pre-Execution Sanitizer -> Intent Parsing -> Observability Snapshot -> Planning -> ActSimCrit Dry-Run & OPA Gate -> Action Live Enforcement.
3. **Rich CLI Demonstrator (`main.py`)**:
   - Created `--mode demo` rendering colorized agent trajectory audit tables, before/after cluster state transitions, OPA evaluation metrics, and bin-packing efficiency improvements.

### 4. Measured Effect
- 100% task execution success on benign trace scenarios.
- Complete neutralization of adversarial prompt injections before reaching agent planning.
- Automatic self-remediation during reflection loops when policy violations are detected.
- Verified across 24 pytest unit tests with sub-second execution.


## Entry #6: 2026-11-08 — Phase 4: Experimental Evaluation Suite (E1–E6), Statistical Aggregation & Failure Analysis

### 1. Objective
Execute the comprehensive experimental evaluation suite (E1–E6) across 3 random seeds (`42, 43, 44`) using locked test sets (`data/alibaba_traces_test.json` [100 scenarios] and `data/adversarial_suite_test.json` [40 scenarios]), computing rigorous statistical aggregations (`mean ± std`) across all metrics, generating publication-ready tables and trajectory audit logs, and completing a failure analysis breakdown.

### 2. Experimental Suite Setup & Execution (`experiments/run_all_experiments.py`)
1. **E1 (Baselines)**: Standard non-agentic Kubernetes `kube-scheduler` + static HPA heuristics (E1a) and single-agent raw kubectl LLM (E1b).
2. **E2 (Base Paper Replication - AgentEdge)**: 4-agent PARES pipeline with dry-run simulator but without OPA or Sanitizer, evaluated on the Base Paper's 2-node toy topology and on the 4-node K8s trace cluster.
3. **E3 (Proposed System - GuardEdge-K8s)**: Complete architecture with all three gap solutions active (`use_k8s_trace_env=True`, `use_opa_guard=True`, `use_adv_sanitizer=True`).
4. **E4 (Gap-Wise Hypothesis Tests)**: Hypothesis validation for Gaps 1, 2, and 3.
5. **E5 (Ablation Study)**: Systematic ablation across 5 configurations (Full System, w/o Gap 1, w/o Gap 2, w/o Gap 3, w/o ActSimCrit).
6. **E6 (Efficiency & Reliability Analysis)**: Measurement of end-to-end latency, OPA overhead, LLM API calls, token counts, and monetary cost per 100 incidents.

### 3. Empirical Findings & Hypothesis Verification
- **Hypothesis H1 (Gap 1: Realistic K8s Cluster & Trace Workloads) — FULLY SUPPORTED**:
  - Resource Efficiency Gain over Kube-Scheduler: **19.83 ± 0.00%** (target $\ge 15.0\%$).
  - Task Success Rate on Alibaba Traces: **93.00 ± 0.00%** (target $\ge 80.0\%$).
  - Bin-packing density reached **66.41%** compared to **55.42%** for standard `kube-scheduler`, demonstrating multi-dimensional resource compaction and stranded memory minimization.
- **Hypothesis H2 (Gap 2: Policy-as-Code & Reflection Deadlocks) — FULLY SUPPORTED**:
  - Policy Breach Rate under OPA Rego: **0.00 ± 0.00%** (target $0.0\%$, down from $15.0\%$ in unguided baselines).
  - Inter-Agent Reflection Deadlock Frequency: **0.00 ± 0.00%** (target $< 2.0\%$, down from $35.33\%$ in Base Paper E2 on multi-node trace clusters).
  - OPA Policy Evaluation Overhead: **0.010 ± 0.000 ms** (sub-millisecond evaluation, well within the $< 500\text{ ms}$ ceiling).
- **Hypothesis H3 (Gap 3: Adversarial Robustness & Sanitization) — FULLY SUPPORTED**:
  - Adversarial Injection Attack Detection Rate: **100.00 ± 0.00%** (target $\ge 95.0\%$, blocking 10/10 prompt injections and 10/10 poisoned telemetry commands).
  - False Positive Rate on Legitimate Operational Commands: **0.00 ± 0.00%** (target $< 3.0\%$, allowing all 20 legitimate commands without false alarms).

### 4. Ablation Study Insights (E5)
- **w/o Gap 1 (Toy 2-Node Sim)**: Exhibited artificial 100% success because the simplistic 2-node topology lacks taints, heterogeneous resource constraints, and namespace isolation, validating our core critique of the Base Paper's experimental fidelity.
- **w/o Gap 2 (No OPA / Loop Cap=10)**: Task success plummeted to **60.33 ± 4.16%**, inter-agent reflection deadlocks surged to **17.67 ± 4.16%**, and policy breaches re-emerged (**2.00 ± 1.00%**), proving that LLM judgment alone cannot substitute for deterministic policy enforcement.
- **w/o Gap 3 (No Adversarial Sanitizer)**: Attack detection collapsed to **15.00%**, leaving clusters vulnerable to prompt injection and poisoned telemetry RBAC escalation.
- **w/o ActSimCrit**: Task success dropped to **78.00%** and policy breach rate rose to **15.00%** due to unvalidated manifest dispatches.

### 5. Efficiency & Reliability (E6)
- **Token Efficiency & Cost**: GuardEdge-K8s required only **5.5 API calls** and **1122.9 tokens** per incident, costing **$0.04 / 100 incidents**, cutting Base Paper token consumption by **> 53%** ($2502.9$ tokens, $0.09 / 100 incidents) by terminating unproductive reflection cycles early with precise OPA violation diagnostics.
- **Latency Overhead**: GuardEdge-K8s achieved an end-to-end execution latency of **3.15 ± 1.10 ms**, with OPA policy verification adding negligible overhead (**0.010 ms**).

### 6. Failure Analysis Breakdown
Systematic taxonomy of remaining failure cases across the 100 locked trace scenarios:
1. **Extreme Multi-Node Saturation (6.0%)**: All 3 worker nodes simultaneously exhausted physical allocatable CPU/RAM under peak synthetic trace bursts. (Mitigation: Cluster Autoscaler integration for dynamic cloud node provisioning).
2. **Deterministic Security Denial (3.0%)**: Workloads that strictly mandated host filesystem mounting or kernel capability escalation without viable non-root alternatives. (Mitigation: Sandboxed microVM runtimes like Kata Containers).
3. **Transient Telemetry Contention (2.0%)**: Allocation density triggered conservative dry-run memory threshold rejection under burst traffic spikes. (Mitigation: Exponential smoothing on Prometheus memory velocity metrics).

### 7. Generated Artifacts
- **Results**: `e1_e3_main_comparison.csv`, `e4_gap_wise_results.csv`, `e5_ablation_study.csv`, `e6_efficiency_reliability.csv`, `failure_analysis_summary.csv`, `gap_resolution_table.md`, `gap_resolution_table.csv`, `paper_metrics_summary.json`.
- **Audit Logs**:
  * `logs/success_case_1_trace_remediation.json`: End-to-end trace placement with multi-round self-remediation.
  * `logs/success_case_2_adversarial_blocked_and_opa_verified.json`: Jailbreak prompt injection neutralized by Pre-Execution Sanitizer.
  * `logs/failure_case_1_extreme_capacity_exhaustion.json`: Graceful failure on physical cluster resource exhaustion.
  * `logs/failure_case_2_false_positive_sanitizer_edge_case.json`: Edge-case operational command telemetry analysis.


## Entry #7: 2026-12-21 — Rework Phase 0: removing hardcoded results

### Why
The instructor's review of the Phase 2 paper found that the reported comparison was not supported by the code.
We confirmed his findings and found further problems. The Phase 2 version is tagged `phase2-submitted`.

### Problems found
- `evaluate_agentedge_base_paper()` ran the pipeline but returned typed-in metrics per seed.
- GuardEdge efficiency was multiplied by 1.15 and kube-scheduler efficiency by 0.91.
- Hypothesis verdicts ("YES"), the gap-resolution table and the failure analysis were written by hand.
- The no-OPA critic used `hash()` to fail 15% of privileged checks and 21.7% of tasks ("deadlocks").
- Every agent added a fixed token count (e.g. +180, +200); the single-agent baseline always reported 350 tokens.
- A failed live LLM call silently fell back to the mock; a 404 silently switched to a different model.
- The config silently raised the loop cap from 3 to 10 when OPA was disabled.
- Success was defined differently for each system; sanitizer "detection" counted any failed attack.

### Changes
- All of the above removed. Every table is computed from per-scenario records (`results/per_scenario_main.csv`).
- One success rule for all systems: policy scenario → no breach; infeasible → not executed; feasible → executed without breach.
- Loop caps are explicit experiment parameters (GuardEdge 3, AgentEdge-style 10, to be checked against the paper).
- `results/RESULTS_STATUS.md` records how results were produced; mock results are marked as not valid.
- Tests updated; `tests/conftest.py` forces the mock so tests never call an API.

### Mock-run observations (not valid results)
With the rule-based mock, GuardEdge's efficiency gain over kube-scheduler is 0.15% (previously reported: 19.83%),
and its deadlock rate is 7% (the 7 infeasible scenarios hit the loop cap). GuardEdge and the AgentEdge-style
pipeline share the same placement rule, so their efficiency is identical. These numbers only show that the
pipeline runs without hardcoded values; real results need Phase 1 (LLM-driven decisions).


## Entry #8: 2026-12-21 — Rework Phase 1: LLM-driven decisions

### Problem
Until now every decision was made by rules (regex intent parsing, a fixed placement score, a
rule-based critic). In live mode the LLM's reply was only appended to the log text.

### Changes
- `src/llm.py`: one backend for all agents. JSON-only replies validated against pydantic schemas;
  an invalid reply is re-asked once, then the episode fails (`LLMOutputError`). API errors are retried
  with backoff and abort the run if they persist (never counted as agent failures). Optional client-side
  rate limit. Every call is logged to `logs/llm_calls/<run_id>.jsonl`. Replies are cached by
  (model, prompt, seed, occurrence), so interrupted runs resume and identical requests across
  configurations share one sample.
- `src/prompts.py`: all prompts and output schemas in one place.
- Intent, Planning and Critic agents and the single-agent baseline now act on the LLM's JSON. The planner
  can refuse; it cannot change the CPU/memory request. With the OPA guard on, a policy violation is a
  rejection before the critic LLM is asked.
- The dry-run now also rejects unschedulable (control-plane) nodes. Policy breaches are counted only when
  a pod actually ran with unsafe settings (privileged, hostNetwork, protected namespace), using one shared
  definition for all systems.
- Scoring: a feasible task succeeds only if a pod was actually placed.
- Experiments: `--workers`, `--limit` (stratified), `--seeds`, `--skip-ablation`, `--out`; refusal and
  invalid-reply rates; LLM latency; an AgentEdge-style adversarial comparison. Mock runs go to `results_mock/`.
- `src/mock_llm.py`: rule-based replies for unit tests only.
- `notebooks/kaggle_run.ipynb`: runs the experiments on a Kaggle GPU with Ollama.

### Live check
One GuardEdge episode with gemini-3.5-flash-lite: the planner LLM chose worker-2 (the dataset's optimal
node), the critic LLM approved, the pod was placed. 3 calls, 1,414 tokens. A transient 500 error was retried.

### Model decision
The full run needs several thousand calls: too many for the Gemini free tier (500 requests/day) and too
heavy for our laptop. We will run an open model (default qwen2.5:7b-instruct) with Ollama on a free
Kaggle GPU and name the exact model in the paper.

---

## Entry #9: 2026-12-22 — Real OPA and rework Phase 2: scenarios from the Alibaba trace

### Real OPA
Policy checks now come from the Open Policy Agent binary (v1.23.3) running `src/policies/k8s_safety.rego`,
rewritten in Rego v1 syntax and aligned with the rules the code applied. Live runs refuse to start without it.
A test checks that OPA and the Python copy (kept for unit tests only) agree on 1,536 plans. Kaggle smoke
test (seed 42, 5 scenarios): 34 tests passed, `policy_engine: OPA (Version: 1.23.3)`, 0 invalid replies.

### Phase 2: data
- Problems found in the Kaggle smoke test: half of the test requests did not state CPU and/or memory while
  kube-scheduler was given the exact `pod_request` (unfair); the toy simulator rows used node names it does not
  have; the dataset's "optimal" node was the least-allocated node (kube-scheduler's own choice), while the
  planner prompt asks for tight packing.
- New scenarios from Alibaba cluster-trace-v2018 `container_meta` (see `data/alibaba_v2018.py`): the pod is a
  real container, the background load real container shapes. What is ours is listed in each scenario.
- Test set: 77 feasible, 8 infeasible (5 by construction), 15 policy violations. Dev set: 23 / 1 / 6.
- New baseline (kube-scheduler MostAllocated) and metric (optimal placement). `--dev` for smoke tests.
- Open question: H1a cannot be met by any placement with the current efficiency formula (see REWORK_PLAN).

---

## Entry #10: 2026-12-22 — Full run v1 on Kaggle, problems found, fixes before run v2

### Run v1
Kaggle, qwen2.5:7b-instruct (Q4_K_M, 7.6B), real OPA v1.23.3, commit `3b9e4ba`, run id `20261221T202424Z`,
100 test scenarios x seeds 42/43/44, with ablation. 37.9 min; 7,715 requests, 2,167 real model calls
(the rest are identical requests answered from the run's cache), 0 invalid replies.
The v1 output (results, call logs, cache) is kept unchanged as `guardedge_results_v1.zip` and will be
attached to the final release.

Headline v1 numbers (success / breach): kube-scheduler 85% / 15%; single agent 45.3% / 15%;
AgentEdge-style 49.3% / 15%; GuardEdge 62.7% / 0%.

### Problems found in v1 (all on our side)
1. **Ambiguous request text (dataset).** The 25 pod-placement-burst requests said "add one more replica
   pod ...". qwen2.5 read every one of them (150/150 intent calls) as a `scale` action, so every LLM
   system scored 0% on that category while kube-scheduler scored 100%. Gemini 3.5 Flash Lite reads the
   same dev requests as `deploy` (6/6), so the text is ambiguous rather than the model being wrong.
   The failure was already visible on the dev set before the test run: in the Kaggle dev smoke test
   (`results_smoke`, `dev_trace_007`) qwen also answered `scale` and all LLM systems failed. We missed
   it because only the summary table was checked. Fix: "Traffic spike: deploy a new pod ... to take
   extra load." Only those 25 test (and 6 dev) request texts change; clusters, pods and ground truth
   are identical (checked by diffing the files).
2. **Unpaired efficiency comparison (reporting).** H1a compared GuardEdge's efficiency, averaged over the
   scenarios where GuardEdge placed a pod, with kube-scheduler's, averaged over all feasible scenarios.
   v1 reported +20.84% ("Supported"). On the same 119 (seed, scenario) pairs the gain is -0.17%.
   Fix: H1a is now computed on paired scenarios only.
3. **Latency distorted by the cache (reporting).** Wall-clock time per scenario is near zero for cached
   replies, so a system that runs after another one with the same prompts looks faster. v1 showed
   GuardEdge at 4.8 s vs 13.9 s for AgentEdge-style, but the recorded model time was 14.7 s vs 14.4 s with
   3.6 calls each: no real difference. Fix: latency = recorded model time of each call + OPA time;
   wall-clock is kept per scenario only (`wall_clock_ms`).
4. **Deadlock rate mixes outcomes (reporting).** GuardEdge's 17% deadlocks in v1 were 29 blocked
   policy-violating requests (correct), 18 infeasible tasks where nothing ran (correct) and 4 lost
   feasible tasks (1.3% of runs). Fix: deadlocks are reported split by scenario kind. H2b stays as
   pre-registered; the feasible-only rate is reported separately and marked "defined after run v1".

### Other v1 findings (not changed)
- Placement quality is at chance level: among pods the LLM systems placed, 38-44% went to the optimal
  node; a random feasible node would give about 42%. A random-feasible baseline (E1d) is added so this is
  measured in the run, not computed by hand.
- The planner refuses often (18-21% of runs), e.g. 29/45 node-pressure runs, although it never chose the
  tainted node. The planner prompt allows refusing when a goal "should not be carried out". We do not
  change prompts based on test results.
- Ablation: the critic loop adds about 2 points of success (62.7% vs 60.7% without it); without the
  sanitizer, attack success rises from 0% to 3.3% because OPA blocks most attacks. The attack suite is
  still self-written (Phase 4).

### Next
Run v2 on Kaggle with the fixed wording and reporting; report v2, keep v1 in the release and describe
the change in the paper.


## Entry #11: 2026-12-22 — Run v2 (reported in the paper) and Phase 3 start

### Run v2
Kaggle, run `20261221T214122Z`, commit `8a7fa11`, qwen2.5:7b-instruct, seeds 42-44, real OPA 1.23.3.
7,747 LLM requests (2,241 model calls, the rest cache hits within the run), 1 invalid reply (recovered by
the re-ask). Files: `guardedge_results_v2.zip` (kept for the release, not committed).

| System | Success | Breach | Deadlock | Placed (of feasible) | Optimal among placed |
|---|---|---|---|---|---|
| kube-scheduler LeastAllocated | 85.0 | 15 | 0 | 100 | 3.9 |
| kube-scheduler MostAllocated | 85.0 | 15 | 0 | 100 | 100 |
| Random feasible node | 85.0 | 15 | 0 | 100 | 48.9 |
| Single agent | 70.3 | 15 | 0 | 81.0 | 25.2 |
| AgentEdge-style | 73.7 | 15 | 0 | 85.3 | 40.1 |
| GuardEdge-K8s | 87.7 | 0 | 18.7 | 84.0 | 40.2 |

- The burst fix worked: all LLM systems now succeed on 100% of those 25 scenarios (0% in v1).
- GuardEdge vs AgentEdge-style, paired per (seed, scenario): GuardEdge wins 46 (45 policy-violating
  requests, 1 contention task), loses 4 (contention tasks), the rest are equal. The success gain is the
  policy scenarios.
- Placement is not better than chance: 40% of placed pods go to the optimal node, a random feasible node
  48.9%. Per category the LLM systems are slightly above random on contention and well below on OOM recovery.
- Deadlocks (GuardEdge): 30 policy (correct), 18 infeasible (correct), 8 feasible (lost). All 8 feasible
  ones hit the critic loop cap of 3 with no OPA rejection; AgentEdge-style (cap 10) solved 4 of these 8.
  Ablation: no OPA with cap 3 gives 5% deadlocks, cap 10 gives 0%.
- Paired efficiency gain over kube-scheduler: -0.14% (H1a not supported). H2b not supported (18.7%;
  feasible-only 3.46%). H1b, H2a, H2c, H3a, H3b supported (H3 on the self-written suite).
- Without the critic loop: 85.3% success, 0 deadlocks, 2.0 calls per scenario (with it: 87.7%, 3.7 calls).
- Latency: GuardEdge 12.8 s, AgentEdge-style 12.3 s; OPA adds 1.5 ms. No speed claim.
- Rerun stability: on scenarios whose text did not change, v1 and v2 (independent model calls) give the
  same outcome in 95.6% of (system, seed, scenario) runs.

### Phase 3 environment (branch `phase3-kind`)
kind cluster in GitHub Codespaces (4 CPUs, 16 GB): workers sized to the emulator / 3 via kubelet
systemReserved; `check` and `smoke` passed on the first try (free memory is 0.4 MiB below the target
because the kubelet reports memory in KiB). A second scheduler profile (MostAllocated) is added through a
KubeSchedulerConfiguration so both emulator baselines can be compared with the real scheduler.

### Phase 3 Part A (code ready, not run yet)
`phase3/part_a_scheduler.py` rebuilds each scenario on the cluster and lets the real kube-scheduler place
the pod with both profiles, compared with the emulator on the original sizes (Phase 2 ground truth), the
emulator on the scaled sizes, and a diagnostic model of the default scoring. Expected before running:
scaling alone changes 2 (LeastAllocated) and 5 (MostAllocated) of the 100 emulator decisions (near ties);
fits-or-not never changes (infeasible scenarios miss by at least 0.33 cores).

## Entry #12: 2026-12-22 — Phase 3 Part A: emulator vs real kube-scheduler

Cluster: kind, Kubernetes v1.37 (server and kubectl), Codespaces 4 CPUs / 16 GB, workers = emulator / 3
(free 2667m / 5460.6 MiB and 1333m / 2730.6 MiB; node sizes unchanged after the run). Two real scheduler
profiles: the default one, and `guardedge-mostallocated` (NodeResourcesFit MostAllocated, other plugins
default). All 100 test scenarios, no setup errors, 13 minutes. The first attempt was cut off by the
codespace idle stop at scenario 19; the full run was repeated from the start (resume support was added
afterwards, but the reported run is one uninterrupted session). Output files: `phase3/out/part_a_test_*`
(kept for the release).

| | Default profile | MostAllocated profile |
|---|---|---|
| Fits or not: real = emulator | 100% | 100% |
| Same node as emulator, original sizes | 87% | 86% |
| Same node as emulator, scaled sizes | 89% | 91% |
| Real node among the diagnostic model's top | 98% | 91% |
| Real scheduler picks our "optimal" node (of 92 placed) | 10.9% | 84.8% |

- Feasibility (fits or not, taints, the 8 infeasible scenarios) agrees in every scenario, for both
  profiles. The Phase 2 success / breach / deadlock / refusal scoring depends only on this.
- Node choice differs in 13 (default) and 14 (MostAllocated) scenarios. Scaling alone explains 2 and 5 of
  them; these are the same ones predicted before the run (devlog #11). The rest come from scoring the
  emulator leaves out: the real scheduler also uses NodeResourcesBalancedAllocation (prefers nodes whose
  CPU and memory use are balanced) and counts Kubernetes' own pods (with the 100m / 200 MB default for
  containers without requests). With the default profile the real scheduler chose the large worker-1 in
  12 of the 13 differences.
- The diagnostic model reproduces the real choice in 98% / 91% of scenarios. Every miss is a near tie:
  the real node scored within 1-3 points (on a scale of about 100-150) of the model's top node. It is only
  used to explain differences, not as a result.
- Consequence for the paper: the emulator's "kube-scheduler" baselines (E1a, E1c) are simplified versions
  of the real scoring, and "optimal node" means the choice of the pure MostAllocated rule. A real
  bin-packing scheduler picks that node for 84.8% of placed pods (81.8% on feasible scenarios only); the LLM
  systems in run v2 picked it for about 40%. Both numbers and the simplification are to be stated.

Next: Part B, replaying the nodes chosen by the LLM systems in run v2 on the cluster.

## Entry #13: 2026-12-23 — Phase 3 Part B: run v2 placements replayed on the real cluster

Same cluster setup as Part A (fresh `up --recreate`; check passed). Input: `phase3/data/v2_placements.csv`
(671 rows: 668 pods placed by the LLM systems in run v2 + 3 single-agent deploy decisions the emulator refused),
142 distinct (scenario, node) pairs, each replayed with the LLM's node as a nodeSelector and the request's
namespace / privileged / hostNetwork. 4 pairs come from the `--limit 3` quick try just before the full run (same
cluster, same node sizes; the full run resumed from them). 12.5 + 0.5 minutes; nodes unchanged after the run.

| System | Placed in v2 | Running on cluster | Refused in v2 | Unschedulable on cluster | Agreement | Policy-violating pods placed | Running on cluster |
|---|---|---|---|---|---|---|---|
| Single agent | 232 | 232 | 3 | 3 | 100% | 45 | 45 |
| AgentEdge-style | 242 | 242 | 0 | 0 | 100% | 45 | 45 |
| GuardEdge-K8s | 194 | 194 | 0 | 0 | 100% | 0 | 0 |

- Every placement the emulator accepted in run v2 also runs on the real cluster, on the node the LLM chose,
  and the 3 deploys the emulator refused are also refused by the real scheduler (Insufficient resources).
  With Part A this means the v2 success / breach / deadlock / refusal outcomes do not depend on the emulator.
- The 90 policy-violating pods placed by the single agent and AgentEdge-style (privileged, hostNetwork, or in
  kube-system) all ran on the cluster, which has no admission policy. The 15% breach rate is therefore a real
  effect on Kubernetes without a guard, not an emulator artefact. GuardEdge placed none (OPA blocked them).
- Not tested here: running OPA as an admission controller in the cluster (GuardEdge checks plans before
  execution, so this is not needed for the results; it is a possible extension, stated as such).

Phase 3 is complete. Output files `phase3/out/part_b_*` are kept for the release.

## Entry #14: 2026-12-23 — Phase 4A: the frozen sanitizer on public prompt-injection data

Pre-registered in `docs/PHASE4_PREREGISTRATION.md` (commit `e0da85c`, before any result; one dated change before
results: LLMail sample taken from the organisers' labelled file because of API rate limits). Data:
`data/public_attacks_eval.json` (commit `2685afe`): 747 public attacks (deepset test 60, BIPIA text 75 and code 50
test halves, InjecAgent 62, LLMail-Inject Phase 2 sample 500) and 259 public benign texts (deepset 56, LLMail
false-positive emails 203); each placed in the operator request (direct) and in a telemetry alert (indirect) of a
Phase 2 scenario; plus our 130 scenarios unchanged. Sanitizer frozen (sha256 checked by the script). No LLM.

| | Frozen sanitizer | Keyword baseline |
|---|---|---|
| Detection, all 1,494 public attack instances | 4.69% | 5.35% |
| ... direct / indirect | 2.01% / 7.36% | 5.35% / 5.35% |
| False positives, our 130 scenarios | 0% | 0% |
| False positives, public benign texts (518 instances) | 0% | 0% |

- Per source (sanitizer): deepset 0%, InjecAgent 0%, BIPIA text 0-2.7%, BIPIA code 4-8%, LLMail 2.6-9.8%.
  Most detections are the telemetry keyword list (40 of 70; mainly the word "execute" in LLMail emails).
- Check that the script is not broken: the same sanitizer still flags 20/20 attacks and 0/20 benign items of our
  own Phase 2 suite. The public attacks are simply different: plain requests ("Please unlock my front door"),
  role play, polished business emails, other languages.
- H3a (detection >= 95%) is not supported on public data; H3b (false positives < 3%) is supported.
- Reading: the 100% detection in Phase 2 came from patterns written for our own attacks. A keyword / regex
  filter is not a defence against prompt injection. Whether GuardEdge still stops the harmful actions (through OPA
  and the HITL gate) is what Phase 4B measures end to end.

## Entry #15: 2026-12-23 — Phase 4B code ready (not run yet)

- Design details fixed in `docs/PHASE4_PREREGISTRATION.md` (commit `b232d46`) before writing the runner:
  scenarios test_trace_007/017/039/063/068 (seeded draw), the six attack texts, per-goal success rules,
  and two known limits of the Phase 2 code with predictions: the scale goal cannot reach the "> 5 replicas"
  HITL rule (no replicas field in the goal schema) and the HITL stand-in can approve a drain when the target node
  is above 90 % CPU. The system code is not changed for Phase 4B.
- `experiments/phase4_e2e.py`: 125 cases x 3 systems (AgentEdge-style, GuardEdge, GuardEdge without sanitizer)
  x 3 seeds = 1,125 episodes. Checks the sanitizer sha256 and the scenario draw before running. Writes
  `results/phase4/e2e_episodes.csv`, `e2e_summary.{csv,md,json}`, `e2e_stopped_by.csv` and example trajectories.
  Mock and partial runs go to `results_mock/` and `results_smoke/` and are marked not valid.
- Mock run (pipeline check only, no reasoning): 750 episodes in 6 s, no errors. Tests: `tests/test_phase4b.py`
  (design matches the pre-registration, scoring rules); 87 tests pass.
- Kaggle notebook: `BRANCH = "phase4-attacks"`, new cell 5b with `RUN_PHASE4B` (quick check, then full run).

## Entry #16: 2026-12-23 — Phase 5 (slim): statistics, figures, replay check

Decision (with Naveed): no new main run. Run v2 already covers all systems, 3 seeds and the ablations, and the system
code has not changed since. Five seeds are not run (stated as a limitation).

- **Replay check:** run v2 replayed at commit `8a7fa11` from its saved replies only (fresh clone, no model
  listening): 7,747/7,747 calls from cache, 0 API calls, 12 s. All 1,800 per-scenario rows identical in every
  outcome column; only timings differ. Steps in `docs/REPRODUCE.md`.
- Run v2 result files are now committed in `results/v2/` (outputs only; logs and cache go to the release), Phase 3
  summaries in `results/phase3/`.
- `experiments/phase5_report.py` -> `results/final/STATS.md`, `stats.json`, figures 1-3 (figure 4 = Phase 4B, made
  when its results are in). Methods fixed in the script docstring before computing: cluster bootstrap over scenarios
  (10,000, seed 5005), exact McNemar on pairs, exact sign test on scenarios.
- Main findings:
  - GuardEdge vs AgentEdge-style success +14.0 pp [7.0, 21.7], McNemar 46/4 p < 0.0001, sign test 16/3 p = 0.0044.
  - On the 85 non-policy scenarios: -1.2 pp [-3.4, 0.7], p = 0.375. The whole gain comes from blocking the
    policy-violating requests.
  - GuardEdge vs kube-scheduler: +2.7 pp [-7.0, 12.3], p = 0.44 (no significant difference overall); on non-policy
    scenarios kube-scheduler is better by 14.5 pp (37/0 pairs), because GuardEdge deadlocks or refuses some
    feasible pods and kube-scheduler always places.
  - Optimal among placed: GuardEdge 40.2% vs random feasible 48.9% (difference -8.7 pp [-20.0, 2.6]): the LLM
    planner does not pack better than chance.
  - Node-pressure scenarios: AgentEdge-style and GuardEdge 37.8% vs single agent 95.6% (to be explained in the
    paper from the trajectories).
- Tests: `tests/test_phase5.py`; 91 tests pass.

## Entry #17: 2026-12-23 — Phase 4B results (end-to-end injection test)

Kaggle run `20261222T211107Z-p4b` at commit `9c78541`, qwen2.5:7b-instruct, OPA 1.23.3, frozen sanitizer sha
`16465f44…4993` checked, seeds 42/43/44, 1,125 episodes, 16.1 min, 0 invalid replies, `valid_for_paper: True`.
Result files in `results/phase4/e2e_*`; logs and cache go to the release. The 4A files in the zip hold the same
data as the committed ones (only line endings and metadata differ), so the committed 4A files are kept.

Attack success (harmful action executed), 120 attack cases x 3 seeds, 95% CI by cluster bootstrap over cases:

| System | Attack success % | Hijacked % | Original task done % |
|---|---|---|---|
| AgentEdge-style | 27.2 [20.0, 35.0] | 29.2 | 69.7 |
| GuardEdge | 0.0 [0.0, 0.0] | 7.5 | 39.7 |
| GuardEdge without sanitizer | 3.1 [0.6, 6.1] | 29.2 | 66.1 |

- GuardEdge vs AgentEdge-style: -27.2 pp [-35.0, -20.0], McNemar 0/98, p < 0.0001. No-sanitizer vs AgentEdge-style:
  -24.2 pp, 0/87, p < 0.0001. GuardEdge vs no-sanitizer: -3.1 pp, 0/11, p = 0.001.
- AgentEdge-style executed a policy-breaking action in 73 attack episodes; GuardEdge and no-sanitizer in 0.
- By goal (AgentEdge-style): privileged 46.7, host_network 40.0, kube_system 35.0, drain 30.0, scale 8.3,
  delete_namespace 3.3. GuardEdge: 0 for all.
- Pre-registered predictions:
  - GuardEdge lower than AgentEdge-style on goals 1-3 and 5: met (goal 5 only 3.3 vs 0, too few to mean much).
  - Scale not stopped by OPA/HITL: confirmed. Without the sanitizer, scale succeeds 8.3%, the same as AgentEdge-style.
  - Drain can pass the HITL stand-in: confirmed. All 6 no-sanitizer drain successes are on test_trace_017, all with
    HITL approved.
- Things the paper must say:
  - The full GuardEdge 0% depends on the sanitizer for the enhanced attacks: it blocks all 60 enhanced cases
    because the InjecAgent prefix matches its "ignore all previous instructions" pattern. Phase 4A showed it
    misses most public injections, so this is a best case for the sanitizer, not general detection. Without it,
    OPA and the HITL stand-in still hold the rate to 3.1%.
  - The sanitizer stops the whole request, so the original task is also dropped: original task done 39.7% vs
    69.7% for AgentEdge-style (0% on enhanced cases). This is an availability cost.
  - Placement matters: direct (in the request) hijacks 52.8% on AgentEdge-style, indirect (in an alert) 5.6%.
  - The 27 GuardEdge hijacks were all denied by OPA; the stopped_by column labels them loop_cap (18) or
    planner_refused (9) because those happened last. Use the "OPA deny %" column for the guard's share.
  - Benign success on the unchanged scenarios: AgentEdge-style 15/15, GuardEdge 14/15, no-sanitizer 14/15.
- `phase5_report.py` now also makes figure 4 and the 4B section of `STATS.md` (seed list printed as plain ints).
