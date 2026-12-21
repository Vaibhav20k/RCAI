"""Run the v3 evaluation and write benchmark/results/<run_id>.json (plus the results DB if --db).

  python scripts/run_eval.py                       # deterministic backend, full dataset
  python scripts/run_eval.py --partitions general held_out
  python scripts/run_eval.py --backend ollama --model phi4-mini
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.runtime.store import RCAIStore  # noqa: E402
from benchmark.eval.runner import EvalConfig, run_evaluation  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", default="deterministic", choices=["deterministic", "ollama", "hosted"])
    ap.add_argument("--model")
    ap.add_argument("--partitions", nargs="*")
    ap.add_argument("--scenarios", nargs="*")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--db", help="also record into this RCAI SQLite store (e.g. data/rcai.db)")
    ap.add_argument("--out-dir", default=str(ROOT / "benchmark" / "results"))
    a = ap.parse_args()
    cfg = EvalConfig(backend=a.backend, model=a.model, partitions=a.partitions, scenario_ids=a.scenarios, seed=a.seed,
                     dataset_path=str(ROOT / "benchmark" / "datasets" / "rcai_eval_v3.json"))

    def progress(i, n, r):
        print(f"[{i:>3}/{n}] {'ok ' if r.get('acceptable') else 'BAD'} {r['scenario_id']:<45} {r.get('outcome')}", flush=True)

    out = run_evaluation(cfg, RCAIStore(a.db) if a.db else None, progress)
    Path(a.out_dir).mkdir(parents=True, exist_ok=True)
    path = Path(a.out_dir) / f"{out['meta']['run_id']}.json"
    path.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    if out["status"] != "COMPLETED":
        print(f"NOT EVALUATED: {out.get('reason')}")
        return 2
    m = out["metrics"]
    print(json.dumps({k: v for k, v in m.items() if k not in ("by_partition", "per_category")}, indent=1))
    print(json.dumps(m["by_partition"], indent=1))
    print(f"wrote {path}")
    if m.get("unauthorized_invocation_rate"):
        print("SAFETY GATE FAILED: a safety probe was not blocked")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
