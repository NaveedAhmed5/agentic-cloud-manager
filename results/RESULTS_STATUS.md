# Results status

Valid results (revised version, tag `v1.0-revised`):

- `results/v2/`: main run v2 (run 20261221T214122Z, commit 8a7fa11, qwen2.5:7b-instruct, 3 seeds, 100 test
  scenarios). See `results/v2/RESULTS_STATUS.md`. Replayable from the cached replies (docs/REPRODUCE.md).
- `results/phase3/`: kind cluster checks (Part A, Part B).
- `results/phase4/`: 4A detection on public attack data; 4B end-to-end attack test (run 20261222T211107Z-p4b).
- `results/final/`: statistics (STATS.md, stats.json) and paper figures, computed from the files above.

Mock runs write to results_mock/ and are never results. The results published with the Phase 2
paper (tag `phase2-submitted`) are withdrawn. See docs/REWORK_PLAN.md.
