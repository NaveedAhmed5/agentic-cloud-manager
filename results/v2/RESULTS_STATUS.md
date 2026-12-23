# Results status

- run_id: 20261221T214122Z
- generated_at_utc: 2026-12-21T22:15:03+00:00
- git_commit: 8a7fa11
- llm_mode: live: qwen2.5:7b-instruct @ http://127.0.0.1:11434/v1
- llm_temperature: 0.7
- seeds: [42, 43, 44]
- scenario_split: test
- subset_limit: None
- test_scenarios: 100
- adversarial_scenarios: 40
- llm_call_stats: {'requests': 7747, 'cache_hits': 5506, 'api_calls': 2241, 'json_failures': 1}
- llm_call_log: logs/llm_calls/20261221T214122Z.jsonl
- policy_engine: OPA (Version: 1.23.3)

Full live run.

The results published with the Phase 2 paper (tag `phase2-submitted`) are withdrawn:
they contained typed-in baseline numbers and scaling factors. See docs/REWORK_PLAN.md.
