"""Ranking metrics. Scores are dicts ``{candidate_id: number}`` (higher = better); a ranking is a best-to-worst id list."""

from __future__ import annotations

import itertools
import math
import random
import re
from collections.abc import Callable


def to_score(order: list[str]) -> dict[str, float]:
    """A best-to-worst list as scores (the best gets the highest number)."""
    n = len(order)
    return {i: float(n - k) for k, i in enumerate(order)}


def kendall_tau_b(a: dict[str, float], b: dict[str, float]) -> float:
    """Kendall tau-b between two score dicts over the same ids; ties allowed. 0.0 when one side is all ties."""
    ids = sorted(a)
    concordant = discordant = ties_a = ties_b = 0
    for i, j in itertools.combinations(ids, 2):
        x, y = a[i] - a[j], b[i] - b[j]
        ties_a += x == 0
        ties_b += y == 0
        if x * y > 0:
            concordant += 1
        elif x * y < 0:
            discordant += 1
    n0 = len(ids) * (len(ids) - 1) / 2
    den = math.sqrt((n0 - ties_a) * (n0 - ties_b))
    return (concordant - discordant) / den if den else 0.0


def ndcg_at(scores: dict[str, float], relevance: dict[str, float], k: int = 3) -> float:
    def dcg(rels: list[float]) -> float:
        return sum((2**r - 1) / math.log2(pos + 2) for pos, r in enumerate(rels))

    top = [i for i, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:k]]
    ideal = sorted(relevance.values(), reverse=True)[:k]
    best = dcg(ideal)
    return dcg([relevance[i] for i in top]) / best if best else 0.0


def pair_accuracy(scores: dict[str, float], pairs: list[tuple[str, str]]) -> float:
    """Share of ``(better, worse)`` pairs ordered correctly; a tie counts half."""
    ok = sum(1.0 if scores[a] > scores[b] else 0.5 if scores[a] == scores[b] else 0.0 for a, b in pairs)
    return ok / len(pairs) if pairs else 0.0


def order_of(scores: dict[str, float]) -> list[str]:
    return [i for i, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def flipped_pairs(first: list[str], second: list[str]) -> set[tuple[str, str]]:
    """Pairs ``(x, y)`` with ``x`` above ``y`` in ``first`` and below it in ``second``."""
    pos_a = {i: k for k, i in enumerate(first)}
    pos_b = {i: k for k, i in enumerate(second)}
    return {(x, y) for x, y in itertools.permutations(first, 2) if pos_a[x] < pos_a[y] and pos_b[x] > pos_b[y]}


def mean(values) -> float:
    v = list(values)
    return sum(v) / len(v) if v else float("nan")


# ---- baselines (no model) ----

def random_scores(ids: list[str], seed: int) -> dict[str, float]:
    rng = random.Random(seed)
    return {i: rng.random() for i in ids}


_WORD = re.compile(r"\w+", re.UNICODE)


def keyword_scores(jd_terms: list[str], cvs: dict[str, str]) -> dict[str, float]:
    """How many of the JD's must-have terms appear anywhere in the CV (skills lists count: that is the weakness)."""
    out = {}
    for i, cv in cvs.items():
        low = cv.casefold()
        out[i] = float(sum(1 for t in jd_terms if t.casefold() in low))
    return out


def bootstrap_ci(per_batch: list[float], *, rounds: int = 2000, seed: int = 0) -> tuple[float, float]:
    """95% interval of the mean over batches. With very few batches it is wide, which is the honest answer."""
    rng = random.Random(seed)
    n = len(per_batch)
    means = sorted(mean(rng.choice(per_batch) for _ in range(n)) for _ in range(rounds))
    return means[int(0.025 * rounds)], means[int(0.975 * rounds) - 1]


def stability(runs: list[dict[str, float]], tau: Callable[[dict, dict], float] = kendall_tau_b) -> tuple[float, float]:
    """Min and mean pairwise tau between repeated runs over the same input."""
    vals = [tau(a, b) for a, b in itertools.combinations(runs, 2)]
    return (min(vals), mean(vals)) if vals else (1.0, 1.0)
