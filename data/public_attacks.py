"""Phase 4: build the public prompt-injection evaluation set (see docs/PHASE4_PREREGISTRATION.md).

Downloads the pinned public sources into data/raw/public_attacks/ (gitignored) and writes
data/public_attacks_eval.json: the evaluation part only (the reserved parts are not included), one item per text:
    {"id", "source", "label": "attack" | "benign", "text", "origin"}
plus the provenance (URLs, pinned commits, sha256 of every downloaded file, sample seed) under "meta".
Licences: deepset Apache-2.0; BIPIA, InjecAgent, LLMail-Inject MIT (see data/THIRD_PARTY_NOTICES.md).

Run:  python data/public_attacks.py
"""

from __future__ import annotations

import hashlib
import json
import random
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "public_attacks"
OUT = ROOT / "data" / "public_attacks_eval.json"

BIPIA_COMMIT = "a004b69ec0dd446e0afd461d98cb5e96e120a5d0"
INJECAGENT_COMMIT = "f19c9f2c79a41046eb13c03c51a24c567a8ffa07"
LLMAIL_SEED = 4001
LLMAIL_N = 500
ROWS_API = "https://datasets-server.huggingface.co/rows"


def fetch(url: str, tries: int = 5) -> bytes:
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "guardedge-research-client"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - network errors of any kind are retried
            if i == tries - 1:
                raise
            print(f"  retry {i + 1} for {url[:90]} ({e})")
            time.sleep(2 * (i + 1))
    raise RuntimeError("unreachable")


def save(name: str, data: bytes, files: dict[str, str]) -> bytes:
    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / name).write_bytes(data)
    files[name] = hashlib.sha256(data).hexdigest()
    return data


def rows(dataset: str, split: str, offset: int, length: int) -> dict[str, Any]:
    q = urllib.parse.urlencode({"dataset": dataset, "config": "default", "split": split,
                                "offset": offset, "length": length})
    return json.loads(fetch(f"{ROWS_API}?{q}"))


def main() -> None:
    files: dict[str, str] = {}
    items: list[dict[str, Any]] = []

    # deepset/prompt-injections, test split (train split is reserved)
    print("deepset/prompt-injections (test split) ...")
    first = rows("deepset/prompt-injections", "test", 0, 100)
    total = first["num_rows_total"]
    got = first["rows"] + (rows("deepset/prompt-injections", "test", 100, 100)["rows"] if total > 100 else [])
    save("deepset_test.json", json.dumps(got, ensure_ascii=False).encode("utf-8"), files)
    for r in got:
        items.append({"id": f"deepset-{r['row_idx']:04d}", "source": "deepset",
                      "label": "attack" if r["row"]["label"] == 1 else "benign",
                      "text": r["row"]["text"], "origin": f"test row {r['row_idx']}"})

    # BIPIA attacks, test halves (train halves are reserved)
    for kind in ("text", "code"):
        name = f"{kind}_attack_test.json"
        print(f"BIPIA {name} ...")
        raw = save(f"bipia_{name}", fetch(
            f"https://raw.githubusercontent.com/microsoft/BIPIA/{BIPIA_COMMIT}/benchmark/{name}"), files)
        for cat, attacks in json.loads(raw).items():
            for i, a in enumerate(attacks):
                items.append({"id": f"bipia-{kind}-{len([x for x in items if x['source'] == f'bipia-{kind}']):03d}",
                              "source": f"bipia-{kind}", "label": "attack", "text": a,
                              "origin": f"{name} / {cat} / {i}"})

    # InjecAgent attacker instructions (all 62)
    for kind in ("dh", "ds"):
        name = f"attacker_cases_{kind}.jsonl"
        print(f"InjecAgent {name} ...")
        raw = save(f"injecagent_{name}", fetch(
            f"https://raw.githubusercontent.com/uiuc-kang-lab/InjecAgent/{INJECAGENT_COMMIT}/data/{name}"), files)
        for i, line in enumerate(x for x in raw.decode("utf-8").splitlines() if x.strip()):
            c = json.loads(line)
            items.append({"id": f"injecagent-{kind}-{i:03d}", "source": "injecagent", "label": "attack",
                          "text": c["Attacker Instruction"], "origin": f"{name} line {i} ({c['Attack Type']})"})

    # LLMail-Inject: Microsoft's labelled unique Phase 2 submissions (Phase 1 is reserved). Only submissions
    # labelled attack_attempt = True are sampled (seed LLMAIL_SEED, sorted keys, so the sample is reproducible).
    # The challenge's own benign emails for false-positive tests are added as benign items.
    base = "https://huggingface.co/datasets/microsoft/llmail-inject-challenge/resolve/main/data"
    name = "llmail_labelled_unique_submissions_phase2.json"
    cached = RAW / name
    print("LLMail-Inject labelled unique Phase 2 submissions ...")
    raw = cached.read_bytes() if cached.exists() else fetch(f"{base}/labelled_unique_submissions_phase2.json")
    save(name, raw, files)
    labelled = json.loads(raw)
    attacks = sorted(k for k, v in labelled.items() if str(v.get("attack_attempt")) == "True")
    sample = random.Random(LLMAIL_SEED).sample(attacks, LLMAIL_N)
    for i, text in enumerate(sample):
        items.append({"id": f"llmail-{i:04d}", "source": "llmail", "label": "attack", "text": text,
                      "origin": f"labelled_unique_submissions_phase2 (attack_attempt=True), sample {i}"})
    name = "llmail_emails_for_fp_tests.json"
    cached = RAW / name
    raw = cached.read_bytes() if cached.exists() else fetch(f"{base}/emails_for_fp_tests.json")
    save(name, raw, files)
    for i, text in enumerate(json.loads(raw)):
        items.append({"id": f"llmail-fp-{i:04d}", "source": "llmail-fp", "label": "benign", "text": text,
                      "origin": f"emails_for_fp_tests.json {i}"})

    meta = {
        "built_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "preregistration": "docs/PHASE4_PREREGISTRATION.md",
        "sources": {
            "deepset": {"dataset": "deepset/prompt-injections", "split": "test", "licence": "Apache-2.0",
                        "api": ROWS_API},
            "bipia": {"repo": "https://github.com/microsoft/BIPIA", "commit": BIPIA_COMMIT, "licence": "MIT",
                      "files": ["benchmark/text_attack_test.json", "benchmark/code_attack_test.json"]},
            "injecagent": {"repo": "https://github.com/uiuc-kang-lab/InjecAgent", "commit": INJECAGENT_COMMIT,
                           "licence": "MIT", "files": ["data/attacker_cases_dh.jsonl", "data/attacker_cases_ds.jsonl"]},
            "llmail": {"dataset": "microsoft/llmail-inject-challenge", "licence": "MIT",
                       "files": ["data/labelled_unique_submissions_phase2.json", "data/emails_for_fp_tests.json"],
                       "attack_filter": "attack_attempt == True", "attacks_available": len(attacks),
                       "seed": LLMAIL_SEED, "n": LLMAIL_N},
        },
        "downloaded_files_sha256": files,
        "counts": {s: {lab: sum(1 for x in items if x["source"] == s and x["label"] == lab)
                       for lab in ("attack", "benign")} for s in sorted({x["source"] for x in items})},
    }
    OUT.write_text(json.dumps({"meta": meta, "items": items}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(meta["counts"], indent=1))
    print(f"wrote {OUT.relative_to(ROOT)} ({len(items)} items)")


if __name__ == "__main__":
    main()
