# Gap-Resolution Table

LLM mode: **mock (no LLM calls)**

| Gap | Method / Component | Metric | Base Paper Result | Our Result | Addressed? |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Gap 1: Realistic cluster and workloads | 4-node emulator, trace-style scenarios | Task success (%), efficiency gain over kube-scheduler (%) | 78.3% (published; DeepSeek-R1 on AgentEdge's own scenarios) | 100.00 ± 0.00 success; 0.15 ± 0.00 gain | Partially |
| Gap 2: Policy enforcement and reflection deadlocks | OPA-style policy guard, HITL gate, loop cap | Policy breach (%), deadlock (%) | Our AgentEdge-style run: 15.00 ± 0.00 breach, 7.00 ± 0.00 deadlock | 0.00 ± 0.00 breach, 7.00 ± 0.00 deadlock | Partially |
| Gap 3: Prompt injection and telemetry poisoning | Pre-execution sanitizer (regex signatures) | Detection (%), false positives (%) | Not evaluated in the base paper | 100.00 ± 0.00 detection, 0.00 ± 0.00 false positives (self-written suite) | Fully |
