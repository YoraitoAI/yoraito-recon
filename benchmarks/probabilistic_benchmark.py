"""Does the Splink pass help? Compare the rules engine with rules + probabilistic on synthetic data with known truth.

    pip install -e ".[probabilistic]"
    python benchmarks/probabilistic_benchmark.py

Prints precision / recall / F1 of the resulting 1:1 matches (exact + fuzzy [+ probabilistic]) and the time of the
probabilistic pass. Partial / combination matching is excluded: it is arithmetic, not similarity.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import synthetic  # noqa: E402

from yoraito_recon.matching import exact_match_nway, fuzzy_match_nway, probabilistic_match_nway  # noqa: E402

CONFIGS = [
    ("small, default noise", dict(n=60, seed=1)),
    ("medium, default noise", dict(n=200, seed=2)),
    ("1,000 rows, default noise", dict(n=1000, seed=3)),
    ("1,000 rows, no references, noisy names", dict(n=1000, seed=4, ref_rate=0.0, vendor_noise=0.8)),
    ("1,000 rows, extreme noise", dict(n=1000, seed=5, ref_rate=0.3, ref_typo=0.4, vendor_noise=0.9, round_amounts=0.6)),
]


def pairs_of(groups):
    return {tuple(sorted(g.transaction_ids, key=lambda x: x[0] == "b")) for g in groups}


def score(found: set, truth: set) -> tuple[int, int, int, float, float, float]:
    tp, fp, fn = len(found & truth), len(found - truth), len(truth - found)
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return tp, fp, fn, round(p, 3), round(r, 3), round(2 * p * r / (p + r), 3) if p + r else 0.0


def run(n: int, seed: int, tol: float = 0.01, days: int = 3, min_probability: float = 0.7, **noise):
    gl, bank, truth = synthetic.make(n, seed, **noise)
    sources = [gl, bank]
    used = [set(), set()]
    exact, _ = exact_match_nway(sources, tol, days, used)
    after_exact = [set(u) for u in used]
    fuzzy, _ = fuzzy_match_nway(sources, tol, days, 0.8, used)
    rules = pairs_of(exact) | pairs_of(fuzzy)
    notes: list[str] = []
    started = time.time()
    extra, _ = probabilistic_match_nway(sources, tol, days, min_probability, used, after_exact, notes=notes)
    return len(truth), score(rules, truth), score(rules | pairs_of(extra), truth), round(time.time() - started, 1), notes


if __name__ == "__main__":
    print(f"{'scenario':42s} {'true':>5s}  {'rules F1':>9s}  {'+splink F1':>10s}  {'precision':>9s}  {'recall':>7s}  {'time':>5s}")
    for label, cfg in CONFIGS:
        cfg = dict(cfg)
        truth_n, rules, both, secs, notes = run(cfg.pop("n"), cfg.pop("seed"), **cfg)
        print(f"{label:42s} {truth_n:5d}  {rules[5]:9.3f}  {both[5]:10.3f}  {both[3]:9.3f}  {both[4]:7.3f}  {secs:4.1f}s"
              + (f"   ({notes[0]})" if notes and "skipped" in notes[0] else ""))
