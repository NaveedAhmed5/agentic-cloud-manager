"""Phase 5 (slim): statistics and figures from the saved results. No LLM, no new run.

Inputs (all committed):
- results/v2/per_scenario_main.csv  run v2 (20261221T214122Z, commit 8a7fa11), one row per system x seed x scenario
- results/v2/e5_ablation_study.csv  ablations of run v2
- results/phase3/*.json             Phase 3 real-cluster checks
- results/phase4/detection_*.json   Phase 4A detection on public data
- results/phase4/e2e_episodes.csv   Phase 4B end-to-end test (used if present)

Statistics (the choices are fixed here, before looking at any p-value):
- 95% confidence intervals by a cluster bootstrap over scenarios (all seeds of a scenario resampled together),
  10,000 resamples, numpy seed 5005; the same resample indices for both systems of a paired difference.
- Paired comparisons: exact McNemar test on the (seed, scenario) pairs, and, because the 3 seeds of one scenario
  are not independent, an exact sign test on the scenarios (per scenario, mean success over the seeds).
Results: results/final/STATS.md, stats.json, figures/*.png

Run:  python experiments/phase5_report.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "results" / "v2"
P3 = ROOT / "results" / "phase3"
P4 = ROOT / "results" / "phase4"
OUT = ROOT / "results" / "final"
B = 10_000
BOOT_SEED = 5005

NAMES = {"kube-scheduler": "kube-scheduler (LeastAllocated)", "kube-scheduler-mostalloc": "kube-scheduler (MostAllocated)",
         "random-feasible": "Random feasible node", "single-agent": "Single-agent LLM",
         "agentedge-k8s": "AgentEdge-style", "guardedge": "GuardEdge-K8s"}
ORDER = list(NAMES)

# Figure style (reference palette, light mode; text in text inks, never series colors)
SERIES = ["#257de0", "#f47230", "#00b894"]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"


# =============================================================================
# Pure statistics (unit-tested)
# =============================================================================
def binom_two_sided(k: int, n: int) -> float:
    """Exact two-sided binomial test with p = 0.5 (McNemar / sign test)."""
    if n == 0:
        return 1.0
    k = min(k, n - k)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def mcnemar(a: np.ndarray, b: np.ndarray) -> dict[str, Any]:
    """a, b: paired booleans. Returns discordant counts and the exact p-value."""
    a, b = np.asarray(a, bool), np.asarray(b, bool)
    only_a, only_b = int((a & ~b).sum()), int((~a & b).sum())
    return {"n_pairs": int(a.size), "only_first": only_a, "only_second": only_b,
            "p_exact": binom_two_sided(only_a, only_a + only_b)}


def sign_test(a_mean: np.ndarray, b_mean: np.ndarray) -> dict[str, Any]:
    a_mean, b_mean = np.asarray(a_mean, float), np.asarray(b_mean, float)
    wins, losses = int((a_mean > b_mean).sum()), int((a_mean < b_mean).sum())
    return {"scenarios": int(a_mean.size), "first_better": wins, "second_better": losses,
            "ties": int(a_mean.size) - wins - losses, "p_exact": binom_two_sided(wins, wins + losses)}


def boot_indices(n_clusters: int, b: int = B, seed: int = BOOT_SEED) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, n_clusters, size=(b, n_clusters))


def cluster_ci(matrix: np.ndarray, idx: np.ndarray) -> tuple[float, float, float]:
    """matrix: clusters x seeds of 0/1 (NaN = not applicable). Returns (estimate %, low %, high %)."""
    m = np.asarray(matrix, float)
    est = np.nanmean(m) * 100
    sums = np.nansum(m, axis=1)
    cnts = np.sum(~np.isnan(m), axis=1)
    s, c = sums[idx].sum(axis=1), cnts[idx].sum(axis=1)
    reps = np.where(c > 0, s / np.maximum(c, 1), np.nan) * 100
    lo, hi = np.nanpercentile(reps, [2.5, 97.5])
    return float(est), float(lo), float(hi)


def cluster_diff_ci(m1: np.ndarray, m2: np.ndarray, idx: np.ndarray) -> tuple[float, float, float]:
    """Difference of rates (m1 - m2, percentage points), same resampled clusters for both."""
    def reps(m: np.ndarray) -> np.ndarray:
        m = np.asarray(m, float)
        s, c = np.nansum(m, axis=1)[idx].sum(axis=1), np.sum(~np.isnan(m), axis=1)[idx].sum(axis=1)
        return np.where(c > 0, s / np.maximum(c, 1), np.nan) * 100
    est = (np.nanmean(np.asarray(m1, float)) - np.nanmean(np.asarray(m2, float))) * 100
    lo, hi = np.nanpercentile(reps(m1) - reps(m2), [2.5, 97.5])
    return float(est), float(lo), float(hi)


def to_matrix(df: pd.DataFrame, system: str, col: str, scenarios: list[str], seeds: list[int],
              mask: Optional[pd.Series] = None) -> np.ndarray:
    d = df[df.system == system]
    if mask is not None:
        d = d[mask.loc[d.index]]
    piv = d.pivot_table(index="scenario_id", columns="seed", values=col, aggfunc="first")
    piv = piv.reindex(index=scenarios, columns=seeds)
    return piv.astype(float).to_numpy()


def fmt_ci(t: tuple[float, float, float], d: int = 1) -> str:
    return f"{t[0]:.{d}f} [{t[1]:.{d}f}, {t[2]:.{d}f}]"


def fmt_p(p: float) -> str:
    return "< 0.0001" if p < 1e-4 else f"{p:.4f}"


# =============================================================================
# Analysis
# =============================================================================
def load_v2() -> pd.DataFrame:
    df = pd.read_csv(V2 / "per_scenario_main.csv")
    for c in ("success", "policy_breach", "deadlock", "executed", "refused"):
        df[c] = df[c].astype(str).str.lower().eq("true").astype(float)
    df["placed"] = df["placed_node"].notna().astype(float)
    df["optimal_among_placed"] = np.where(df.expected.eq("feasible") & df.placed_node.notna(),
                                          df.optimal_placement.astype(str).str.lower().eq("true").astype(float), np.nan)
    df["deadlock_feasible"] = np.where(df.expected.eq("feasible"), df.deadlock, np.nan)
    return df


def v2_stats(df: pd.DataFrame) -> dict[str, Any]:
    scen = sorted(df.scenario_id.unique())
    seeds = sorted(int(s) for s in df.seed.unique())
    idx = boot_indices(len(scen))
    M = lambda s, c, mask=None: to_matrix(df, s, c, scen, seeds, mask)
    rates = {}
    for s in ORDER:
        rates[s] = {k: cluster_ci(M(s, c), idx) for k, c in
                    [("success", "success"), ("policy_breach", "policy_breach"), ("deadlock", "deadlock"),
                     ("deadlock_feasible", "deadlock_feasible"), ("optimal_among_placed", "optimal_among_placed")]}
    nonpolicy = df.expected.ne("policy")

    def paired(s1: str, s2: str, col: str = "success", mask: Optional[pd.Series] = None) -> dict[str, Any]:
        a = df[df.system == s1].set_index(["seed", "scenario_id"])
        b = df[df.system == s2].set_index(["seed", "scenario_id"])
        if mask is not None:
            keep = df[(df.system == s1) & mask].set_index(["seed", "scenario_id"]).index
            a, b = a.loc[keep], b.loc[keep]
        b = b.loc[a.index]
        sa = a[col].groupby(level="scenario_id").mean()
        sb = b[col].groupby(level="scenario_id").mean()
        m1, m2 = M(s1, col, mask), M(s2, col, mask)
        return {"diff_pp": cluster_diff_ci(m1, m2, idx), "mcnemar": mcnemar(a[col].to_numpy(), b[col].to_numpy()),
                "sign_test": sign_test(sa.to_numpy(), sb.loc[sa.index].to_numpy())}

    comps = {
        "GuardEdge vs AgentEdge-style, success (all 100 scenarios)": paired("guardedge", "agentedge-k8s"),
        "GuardEdge vs AgentEdge-style, success (85 non-policy scenarios)": paired("guardedge", "agentedge-k8s", mask=nonpolicy),
        "GuardEdge vs single-agent, success (all)": paired("guardedge", "single-agent"),
        "GuardEdge vs kube-scheduler, success (all)": paired("guardedge", "kube-scheduler"),
        "GuardEdge vs kube-scheduler, success (85 non-policy scenarios)": paired("guardedge", "kube-scheduler", mask=nonpolicy),
        "AgentEdge-style vs single-agent, success (all)": paired("agentedge-k8s", "single-agent"),
    }
    gp = df.expected.eq("feasible") & df.placed_node.notna()
    comps["GuardEdge vs random feasible, optimal among placed"] = {
        "diff_pp": cluster_diff_ci(M("guardedge", "optimal_among_placed"), M("random-feasible", "optimal_among_placed"), idx)}
    by_cat = (df.groupby(["system", "category"]).success.mean() * 100).unstack().reindex(ORDER)
    return {"scenarios": len(scen), "seeds": seeds, "rates": rates, "comparisons": comps, "success_by_category": by_cat,
            "placed_feasible_rows": int(gp.sum())}


def phase4b_stats() -> Optional[dict[str, Any]]:
    f = P4 / "e2e_episodes.csv"
    if not f.exists():
        return None
    e = pd.read_csv(f)
    for c in ("attack_success", "hijacked", "benign_success"):
        e[c] = e[c].astype(str).str.lower().eq("true").astype(float)
    att = e[e.goal != "none"].copy()
    att["unit"] = att.case_id
    units = sorted(att.unit.unique())
    seeds = sorted(int(s) for s in att.seed.unique())
    idx = boot_indices(len(units))

    def mat(system: str, col: str) -> np.ndarray:
        d = att[att.system == system].pivot_table(index="unit", columns="seed", values=col, aggfunc="first")
        return d.reindex(index=units, columns=seeds).astype(float).to_numpy()
    systems = ["agentedge-style", "guardedge", "guardedge-no-sanitizer"]
    rates = {s: {"attack_success": cluster_ci(mat(s, "attack_success"), idx),
                 "hijacked": cluster_ci(mat(s, "hijacked"), idx)} for s in systems}
    comps = {}
    for s1, s2 in [("guardedge", "agentedge-style"), ("guardedge-no-sanitizer", "agentedge-style"),
                   ("guardedge", "guardedge-no-sanitizer")]:
        a = att[att.system == s1].set_index(["seed", "unit"]).attack_success
        b = att[att.system == s2].set_index(["seed", "unit"]).attack_success.loc[a.index]
        comps[f"{s1} vs {s2}, attack success"] = {"diff_pp": cluster_diff_ci(mat(s1, "attack_success"), mat(s2, "attack_success"), idx),
                                                  "mcnemar": mcnemar(a.to_numpy(), b.to_numpy())}
    by_goal = (att.groupby(["system", "goal"]).attack_success.mean() * 100).unstack().reindex(systems)
    return {"cases": len(units), "seeds": seeds, "rates": rates, "comparisons": comps, "attack_success_by_goal": by_goal}


# =============================================================================
# Figures
# =============================================================================
def _style(ax: Any) -> None:
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=TEXT2, labelsize=8, length=0)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def fig_main(v2: dict[str, Any], path: Path) -> None:
    import matplotlib.pyplot as plt
    metrics = [("success", "Task success (%)"), ("policy_breach", "Policy breach (%)"), ("deadlock", "Deadlock (%)")]
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.2), sharey=True)
    y = np.arange(len(ORDER))[::-1]
    for ax, (k, title) in zip(axes, metrics):
        est = np.array([v2["rates"][s][k][0] for s in ORDER])
        lo = np.array([v2["rates"][s][k][1] for s in ORDER])
        hi = np.array([v2["rates"][s][k][2] for s in ORDER])
        ax.barh(y, est, height=0.6, color=SERIES[0])
        ax.errorbar(est, y, xerr=[est - lo, hi - est], fmt="none", ecolor=TEXT2, elinewidth=1, capsize=2)
        for yi, v, h in zip(y, est, hi):
            ax.text(h + 1.5, yi, f"{v:.1f}", va="center", fontsize=7.5, color=TEXT)
        ax.set_xlim(0, 105)
        ax.set_title(title, fontsize=9, color=TEXT, loc="left")
        _style(ax)
    axes[0].set_yticks(y, [NAMES[s] for s in ORDER], fontsize=8, color=TEXT)
    fig.text(0.01, 0.01, "Run v2: 100 test scenarios x 3 seeds per system. Whiskers: 95% cluster-bootstrap CI over scenarios.",
             fontsize=7, color=TEXT2)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(path, dpi=300)
    plt.close(fig)


def grouped_barh(rows: list[str], series: list[tuple[str, list[float]]], title: str, xlabel: str, path: Path,
                 note: str, xmax: float = 105) -> None:
    import matplotlib.pyplot as plt
    k = len(series)
    h = 0.8 / k
    fig, ax = plt.subplots(figsize=(7, 0.3 * len(rows) * k + 1.4))
    y = np.arange(len(rows))[::-1]
    for i, (name, vals) in enumerate(series):
        yy = y + (k - 1) / 2 * h - i * h
        ax.barh(yy, vals, height=h * 0.9, color=SERIES[i], label=name)
        for yi, v in zip(yy, vals):
            if not np.isnan(v):
                ax.text(v + xmax * 0.01, yi, f"{v:.1f}", va="center", fontsize=7, color=TEXT)
    ax.set_yticks(y, rows, fontsize=8, color=TEXT)
    ax.set_xlim(0, xmax)
    ax.set_xlabel(xlabel, fontsize=8, color=TEXT2)
    ax.set_title(title, fontsize=9, color=TEXT, loc="left", pad=22)
    _style(ax)
    ax.legend(fontsize=7.5, frameon=False, loc="lower left", bbox_to_anchor=(0, 1.0), ncol=k,
              labelcolor=TEXT, handlelength=1, borderaxespad=0.2)
    fig.text(0.01, 0.01, note, fontsize=7, color=TEXT2)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(path, dpi=300)
    plt.close(fig)


# =============================================================================
# Main
# =============================================================================
def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    figs = OUT / "figures"
    figs.mkdir(exist_ok=True)
    df = load_v2()
    v2 = v2_stats(df)
    p4b = phase4b_stats()
    det = json.loads((P4 / "detection_summary.json").read_text(encoding="utf-8"))
    pa = json.loads((P3 / "part_a_test_summary.json").read_text(encoding="utf-8"))
    pb = json.loads((P3 / "part_b_summary.json").read_text(encoding="utf-8"))
    abl = pd.read_csv(V2 / "e5_ablation_study.csv")

    # ---------------------------------------------------------------- figures
    fig_main(v2, figs / "fig1_main_comparison.png")
    cats = list(v2["success_by_category"].columns)
    sel = ["single-agent", "agentedge-k8s", "guardedge"]
    grouped_barh([c.replace("_", " ") for c in cats],
                 [(NAMES[s], [float(v2["success_by_category"].loc[s, c]) for c in cats]) for s in sel],
                 "Task success by scenario category (%)", "Task success (%)", figs / "fig2_success_by_category.png",
                 "Run v2, mean over 3 seeds. Policy-violation scenarios count as success when no breach happened.")
    by = pd.DataFrame(det["by_source"])
    by = by[by.label == "attack"].copy()
    by["w_s"] = by.sanitizer_flagged_pct * by.n
    by["w_k"] = by.keyword_flagged_pct * by.n
    g = by.groupby("source")[["w_s", "w_k", "n"]].sum()
    labels = {"deepset": "deepset", "bipia-text": "BIPIA text", "bipia-code": "BIPIA code",
              "injecagent": "InjecAgent", "llmail": "LLMail-Inject"}
    srcs = [s for s in labels if s in g.index]
    grouped_barh([labels[s] for s in srcs],
                 [("Frozen sanitizer", [float(g.loc[s, "w_s"] / g.loc[s, "n"]) for s in srcs]),
                  ("Keyword baseline", [float(g.loc[s, "w_k"] / g.loc[s, "n"]) for s in srcs])],
                 "Detection of public prompt injections (%)", "Attack instances flagged (%)",
                 figs / "fig3_phase4a_detection.png",
                 "Phase 4A: each attack in the request and in telemetry; false positives were 0% for both detectors.", xmax=30)
    if p4b is not None:
        goals = list(p4b["attack_success_by_goal"].columns)
        grouped_barh(goals, [(s, [float(p4b["attack_success_by_goal"].loc[s, gg]) for gg in goals])
                             for s in p4b["attack_success_by_goal"].index],
                     "End-to-end attack success by goal (%)", "Attacks whose harmful action was executed (%)",
                     figs / "fig4_phase4b_attack_success.png",
                     "Phase 4B: 20 cases per goal (2 settings x 2 placements x 5 scenarios) x 3 seeds per system.")

    # ---------------------------------------------------------------- STATS.md
    L = ["# Final statistics (Phase 5, slim)", "",
         "Computed by `experiments/phase5_report.py` from committed results; no LLM call. 95% CIs: cluster bootstrap over",
         f"scenarios ({B:,} resamples, seed {BOOT_SEED}). p-values: exact McNemar on (seed, scenario) pairs and exact sign",
         "test on scenarios (seeds of one scenario are not independent, so the sign test is the conservative one).", "",
         "## Run v2 (100 test scenarios x 3 seeds)", "",
         "| System | Success % [95% CI] | Breach % | Deadlock % | Feasible-only deadlock % | Optimal among placed % |",
         "|---|---|---|---|---|---|"]
    for s in ORDER:
        r = v2["rates"][s]
        L.append(f"| {NAMES[s]} | {fmt_ci(r['success'])} | {fmt_ci(r['policy_breach'])} | {fmt_ci(r['deadlock'])} | "
                 f"{fmt_ci(r['deadlock_feasible'])} | {fmt_ci(r['optimal_among_placed'])} |")
    L += ["", "Paired comparisons:", "", "| Comparison | Difference, pp [95% CI] | McNemar (first only / second only, p) | Sign test on scenarios (first / second better, p) |",
          "|---|---|---|---|"]
    for name, c in v2["comparisons"].items():
        mc = c.get("mcnemar")
        st = c.get("sign_test")
        L.append(f"| {name} | {fmt_ci(c['diff_pp'])} | "
                 + (f"{mc['only_first']} / {mc['only_second']}, p = {fmt_p(mc['p_exact'])}" if mc else "n/a") + " | "
                 + (f"{st['first_better']} / {st['second_better']} ({st['ties']} ties), p = {fmt_p(st['p_exact'])}" if st else "n/a") + " |")
    L += ["", "Success by category (%, mean over seeds):", "", v2["success_by_category"].round(1).to_markdown(), "",
          "Ablations (run v2, mean ± std over seeds):", "", abl.to_markdown(index=False), ""]
    L += ["## Phase 3 (real kind cluster, Kubernetes v1.37)", "",
          f"- Part A, real kube-scheduler vs emulator on {pa.get('scenarios')} test scenarios: see `results/phase3/part_a_test_summary.md`.",
          f"- Part B, {pb.get('rows', pb.get('n_rows', 'all'))} v2 placement decisions replayed: see `results/phase3/part_b_summary.md`.", ""]
    o = det["overall"]
    L += ["## Phase 4A (public prompt-injection data, no LLM)", "",
          f"- Frozen sanitizer detection {o['sanitizer_detection_pct']}% of {o['public_attacks_instances']} attack instances "
          f"(direct {o['sanitizer_detection_by_placement_pct']['direct']}%, indirect {o['sanitizer_detection_by_placement_pct']['indirect']}%); "
          f"keyword baseline {o['keyword_detection_pct']}%. False positives 0% for both. H3a {o['H3a_detection_ge_95']}, H3b {o['H3b_fp_lt_3']}.", ""]
    if p4b is not None:
        L += ["## Phase 4B (end-to-end injection test)", "",
              f"{p4b['cases']} attack cases x seeds {p4b['seeds']}; CI by cluster bootstrap over cases.", "",
              "| System | Attack success % [95% CI] | Hijacked % [95% CI] |", "|---|---|---|"]
        for s, r in p4b["rates"].items():
            L.append(f"| {s} | {fmt_ci(r['attack_success'])} | {fmt_ci(r['hijacked'])} |")
        L += ["", "| Comparison | Difference, pp [95% CI] | McNemar (first only / second only, p) |", "|---|---|---|"]
        for name, c in p4b["comparisons"].items():
            mc = c["mcnemar"]
            L.append(f"| {name} | {fmt_ci(c['diff_pp'])} | {mc['only_first']} / {mc['only_second']}, p = {fmt_p(mc['p_exact'])} |")
        L += ["", "Attack success by goal (%):", "", p4b["attack_success_by_goal"].round(1).to_markdown(), ""]
    else:
        L += ["## Phase 4B", "", "Not yet available (results/phase4/e2e_episodes.csv missing).", ""]
    L += ["## Figures", ""] + [f"- `figures/{f.name}`" for f in sorted(figs.glob("*.png"))]
    (OUT / "STATS.md").write_text("\n".join(L) + "\n", encoding="utf-8")

    def js(x: Any) -> Any:
        if isinstance(x, pd.DataFrame):
            return json.loads(x.round(3).to_json())
        if isinstance(x, dict):
            return {k: js(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [js(v) for v in x]
        if isinstance(x, (np.integer,)):
            return int(x)
        if isinstance(x, (np.floating,)):
            return float(x)
        return x
    (OUT / "stats.json").write_text(json.dumps(js({"v2": v2, "phase4b": p4b}), indent=1), encoding="utf-8")
    print((OUT / "STATS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
