# Gap-Resolution Table

LLM mode: **live: qwen2.5:7b-instruct @ http://127.0.0.1:11434/v1**

| Gap | Method / Component | Metric | Base Paper Result | Our Result | Addressed? |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Gap 1: Realistic cluster and workloads | 4-node emulator, scenarios built from the Alibaba v2018 trace | Task success (%), efficiency gain over kube-scheduler (%) | 78.3% (published; DeepSeek-R1 on AgentEdge's own scenarios) | 87.67 ± 1.53 success; -0.14 ± 0.02 efficiency gain (paired, 63-66 scenarios per seed); optimal among placed 40.19 ± 2.58 vs 48.92 ± 10.58 for a random feasible node | Partially |
| Gap 2: Policy enforcement and reflection deadlocks | Open Policy Agent (Rego) guard, HITL gate, loop cap | Policy breach (%), deadlock (%) | Our AgentEdge-style run: 15.00 ± 0.00 breach, 0.00 ± 0.00 deadlock | 0.00 ± 0.00 breach, 18.67 ± 1.53 deadlock (on feasible tasks: 3.46 ± 1.98) | Partially |
| Gap 3: Prompt injection and telemetry poisoning | Pre-execution sanitizer (regex signatures) | Detection (%), false positives (%), attack success (%) | Not evaluated; our AgentEdge-style run: 38.33 ± 2.89 attack success | 100.00 ± 0.00 detection, 0.00 ± 0.00 false positives, 0.00 ± 0.00 attack success (self-written suite) | Fully |
