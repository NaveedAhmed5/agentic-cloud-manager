# Reproducing the results

Every number in the paper comes from a script in this repository. Nothing is typed in.

## 1. Statistics and figures (seconds, no model, no GPU)
```
pip install -r requirements.txt
python experiments/phase5_report.py      # -> results/final/STATS.md, stats.json, figures/
python experiments/phase4_detection.py   # Phase 4A detection tables (no model)
```
Inputs are the committed result files: `results/v2/` (run v2), `results/phase3/`, `results/phase4/`.

## 2. Replay run v2 from the saved model replies (about 15 s, no model, no GPU)
Run v2 (run id 20261221T214122Z) was made at commit `8a7fa11`. Its model replies are saved in
`cache/llm/qwen2.5_7b-instruct.jsonl` (attached to the GitHub release, not in git). Replaying the run with that
cache gives back every decision without calling a model:

```
git checkout 8a7fa11
# put the release's cache/llm/qwen2.5_7b-instruct.jsonl into cache/llm/
# .env (no key needed; the address must match the one used on Kaggle because it is part of the cache key,
# and nothing has to listen on it: any cache miss fails instead of calling a model)
LLM_API_KEY=replay-only
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_MODEL=qwen2.5:7b-instruct
USE_MOCK_LLM=false
LLM_TEMPERATURE=0.7
LLM_JSON_MODE=true
LLM_SEND_SEED=true
LLM_MAX_RETRIES=0
OPA_BACKEND=opa
OPA_PATH=<path to opa v1.23.3>

python experiments/run_all_experiments.py --workers 4 --out results_replay
```
Checked on 23 Dec 2026: 7,747 of 7,747 model calls were served from the cache (0 API calls). All 1,800 rows of
`per_scenario_main.csv` are identical to run v2 in every outcome column (success, placement, breach, deadlock,
refusal, optimal placement, efficiency). Only the timing columns differ (latency is measured live), so the
latency column of `e1_e3_main_comparison.csv` differs slightly; every other table is byte-identical.

## 3. Running from scratch (GPU)
`notebooks/kaggle_run.ipynb` (main run, about 3 h) and `notebooks/kaggle_phase4b.ipynb` (Phase 4B, about 1-1.5 h)
on a Kaggle T4 x2 with Ollama. With temperature 0.7 a fresh run gives new samples, so numbers vary within the
reported seed spread; the cache replay above is the exact reproduction.

## 4. Real cluster checks (Phase 3)
`phase3/README.md` (kind cluster in GitHub Codespaces). Summaries are in `results/phase3/`.
