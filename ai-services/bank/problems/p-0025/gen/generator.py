"""Generator of p-0025: inputs = [forecasts], 1 <= t = len(forecasts) <= 1000, each forecast exactly 10 characters of '1', '0', '?'.

One call holds a whole batch (a forecast has a fixed size of 10, so t is the only size knob). Distributions are left natural.
Edge tests target: the strict "more than the other could reach" rule (a possible draw keeps the round going, both at
question 5 and at question 9), forecasts where only Red's or only Blue's '?' give the early end, fully known forecasts that
the host still has to play out, every possible answer 6..10, and duplicates.
Large tests all use t = 1000 (the maximum). Team stdin is about 11 bytes per forecast (about 11 KB) and stdout at most
3 bytes per answer (at most 3 KB), so every large test is far under the export caps (stdin <= 1 MiB, stdout <= 60 000 bytes);
two of them are marked "export-size" and, like the all-'?' test, have many '?' per forecast (2^q outcomes for a brute force).
"""
import random

MAX_T = 1000


def _forecast(rng: random.Random, p_unknown: float = 1 / 3, p_goal: float = 0.5) -> str:
    out = []
    for _ in range(10):
        if rng.random() < p_unknown:
            out.append("?")
        else:
            out.append("1" if rng.random() < p_goal else "0")
    return "".join(out)


def _batch(rng: random.Random, t: int, p_unknown: float = 1 / 3, p_goal: float = 0.5) -> list[str]:
    return [_forecast(rng, p_unknown, p_goal) for _ in range(t)]


def _one_side(rng: random.Random, side: int) -> str:
    """'?' only on one team's questions (side 0 = Red: 0-based even positions, side 1 = Blue: odd positions)."""
    return "".join(rng.choice("?01") if i % 2 == side else rng.choice("01") for i in range(10))


def _many_unknown(rng: random.Random, at_least: int) -> str:
    """A forecast with at least `at_least` '?' (random positions), the other characters random '0' / '1'."""
    q = rng.randint(at_least, 10)
    pos = set(rng.sample(range(10), q))
    return "".join("?" if i in pos else rng.choice("01") for i in range(10))


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        tests.append({"inputs": [_batch(rng, rng.randint(1, 12))], "covers": "random small batch, uniform '1' / '0' / '?'"})
    tests.append({"inputs": [_batch(rng, 20, 0.7)], "covers": "t=20, mostly '?'"})
    tests.append({"inputs": [_batch(rng, 20, 0.0)], "covers": "t=20, fully known forecasts (no '?')"})
    tests.append({"inputs": [[_one_side(rng, rng.randrange(2)) for _ in range(30)]], "covers": "t=30, '?' only on one team's questions"})
    tests.append({"inputs": [[_forecast(rng, rng.choice((0.1, 0.4, 0.8)), rng.choice((0.2, 0.5, 0.8))) for _ in range(60)]],
                  "covers": "t=60, mixed densities of '?' and of sure points"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    distinct = ["1?0?1?0?1?", "??01??10??", "0000011111"]
    return [
        {"inputs": [["??????????"]], "covers": "t=1 (minimum), all '?': the earliest possible end (6)"},
        {"inputs": [["0000000000"]], "covers": "all '0': 0-0 draw, the round lasts all 10 questions"},
        {"inputs": [["1111111111"]], "covers": "all '1': 5-5 draw, never decided early"},
        {"inputs": [["1010101010"]], "covers": "fully known, Red answers everything and Blue nothing: ends after question 6"},
        {"inputs": [["0101010101"]], "covers": "fully known, Blue answers everything and Red nothing: ends after question 6"},
        {"inputs": [["1?1?1?????"]], "covers": "Red 3-0 after question 5 is NOT decided (Blue can still draw 3-3): answer 6, not 5"},
        {"inputs": [["1000000000"]], "covers": "fully known 1-0 for Red, but Blue's last question could draw: answer 10, not 9"},
        {"inputs": [["0001000000"]], "covers": "fully known 0-1 for Blue: Red has nothing left after question 9: answer 9"},
        {"inputs": [["?0?0?0?0?0"]], "covers": "only Red's '?' can end the round early (Red-favoured scenario)"},
        {"inputs": [["0?0?0?0?0?"]], "covers": "only Blue's '?' can end the round early (Blue-favoured scenario)"},
        {"inputs": [["1?0?1?0???", "?1?0??0?1?", "11?0??????", "0?1???1?0?", "1?1?0?1?0?", "?0?1?1?0?1"]],
         "covers": "mixed '?' on both teams; several forecasts in one call"},
        {"inputs": [["1010101010", "1010001000", "1101000100", "0000000100", "1000000000"]],
         "covers": "fully known forecasts with answers 6, 7, 8, 9, 10 in one call"},
        {"inputs": [["??????????", "00????????", "0000??????", "000000????", "00000000??"]],
         "covers": "leading misses then '?': answers 6, 7, 8, 9, 10 (the most '?' each answer allows)"},
        {"inputs": [["1111111110", "0111111111", "1101111111"]], "covers": "almost all '1': close scores to the very end"},
        {"inputs": [[rng.choice(distinct) for _ in range(40)]], "covers": "duplicates: 40 forecasts drawn from 3 distinct strings"},
        {"inputs": [["?" * 10] * 25], "covers": "duplicates: 25 identical all-'?' forecasts"},
    ]


def _large(rng: random.Random) -> list[dict]:
    return [
        {"inputs": [["?" * 10] * MAX_T], "covers": "t=1000 (maximum), every forecast all '?' (2^10 outcomes each for a brute force)"},
        {"inputs": [_batch(rng, MAX_T)], "covers": "t=1000, uniform random '1' / '0' / '?'"},
        {"inputs": [_batch(rng, MAX_T, 0.0, rng.choice((0.5, 0.6)))], "covers": "t=1000, fully known forecasts (no '?')"},
        {"inputs": [_batch(rng, MAX_T, 0.8)], "covers": "t=1000, about 80 % '?'"},
        {"inputs": [[_many_unknown(rng, 8) for _ in range(MAX_T)]],
         "covers": "export-size: t=1000, every forecast has 8..10 '?' (about 11 KB of team stdin, under 3 KB of stdout)"},
        {"inputs": [[_forecast(rng, 0.9, rng.choice((0.0, 1.0))) for _ in range(MAX_T)]],
         "covers": "export-size: t=1000, about 90 % '?', the known questions all '1' or all '0' within a forecast"},
    ]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    t = rng.randint(1, 4)
    p = rng.choice((0.0, 0.3, 0.6, 1.0))
    return [_batch(rng, t, p, rng.choice((0.3, 0.5, 0.7)))]


def stress_large(rng: random.Random) -> list:
    t = rng.randint(MAX_T - 100, MAX_T)
    kind = rng.randrange(4)
    if kind == 0:
        return [_batch(rng, t)]
    if kind == 1:
        return [_batch(rng, t, rng.choice((0.7, 0.9, 1.0)))]
    if kind == 2:
        return [[_one_side(rng, rng.randrange(2)) for _ in range(t)]]
    return [[_forecast(rng, rng.random(), rng.random()) for _ in range(t)]]
