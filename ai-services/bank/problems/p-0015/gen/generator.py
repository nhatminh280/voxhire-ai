"""Generator of p-0015: inputs = [n, broken_claims, healthy_claims]; 1 <= n <= 2*10^5, m = len(broken) + len(healthy) <= 5*10^5,
every claim [a, b] has 1 <= a, b <= n and a != b (pairs may repeat, also across the two lists).

A claim is built as (a, b, kind) with kind 1 = "b is broken", 0 = "b is healthy". Given hidden states s (1 = broken), the claim that
sensor a publishes about b is kind = s[a] ^ s[b], so `_consistent` logs always admit the labelling s; `_spoil` then adds ONE claim
between two sensors of the same group with the opposite kind, which makes the log contradictory (answer -1) for sure.
Any kinds on a forest (chain, star, tree) are consistent.

Capacity: the whole test set is sent in one exam request (default `json.dumps`, <= 12 MiB and <= 3*10^6 JSON values), a claim costs
about 17 bytes and 3 JSON values there, and every single test must also fit in one /run_stdin request (about 7.75 MiB) of the source
solutions, where a claim is the line "a b imposter" (about 23 bytes). So the original m <= 5*10^5 cannot be reached by one test:
three large tests keep n = 2*10^5 (the maximum) with 1.5*10^5 to 2*10^5 claims each; two more "export-size" large tests (n = 6*10^4,
about 6*10^4 claims) fit the team stdin/stdout export (stdin <= 1 MiB) and still time out an O(n^2) solution.
"""
import random

MAX_N = 200_000
MAX_M = 500_000
EXPORT_N = 60_000  # export-size large tests (team format: stdin <= 1 MiB, stdout <= 60 000 bytes)
EXPORT_M = 62_000


# ---------------------------------------------------------------- building blocks (claims are (a, b, kind) triples)

def _other(rng: random.Random, n: int, a: int) -> int:
    b = rng.randint(1, n - 1)
    return b + 1 if b >= a else b


def _states(rng: random.Random, n: int, p_broken: float = 0.5) -> list[int]:
    return [0] + [1 if rng.random() < p_broken else 0 for _ in range(n)]


def _consistent(rng: random.Random, n: int, m: int, s: list[int]) -> list[tuple]:
    out = []
    for _ in range(m):
        a = rng.randint(1, n)
        b = _other(rng, n, a)
        out.append((a, b, s[a] ^ s[b]))
    return out


def _random_kinds(rng: random.Random, n: int, m: int) -> list[tuple]:
    out = []
    for _ in range(m):
        a = rng.randint(1, n)
        out.append((a, _other(rng, n, a), rng.randint(0, 1)))
    return out


def _orient(rng: random.Random, u: int, v: int) -> tuple[int, int]:
    return (u, v) if rng.random() < 0.5 else (v, u)


def _forest(rng: random.Random, n: int, m: int) -> list[tuple]:
    """m (<= n - 1) edges of a random tree on 1..n, random directions and random kinds: always consistent."""
    perm = list(range(1, n + 1))
    rng.shuffle(perm)
    edges = [(perm[k], perm[rng.randrange(k)]) for k in range(1, n)]
    rng.shuffle(edges)
    return [(*_orient(rng, u, v), rng.randint(0, 1)) for u, v in edges[:m]]


def _chain(rng: random.Random, order: list[int], s: "list[int] | None" = None) -> list[tuple]:
    """Path order[0] - order[1] - ... in this order, random directions; kinds random (or from s)."""
    out = []
    for k in range(len(order) - 1):
        a, b = _orient(rng, order[k], order[k + 1])
        out.append((a, b, s[a] ^ s[b] if s else rng.randint(0, 1)))
    return out


def _hub(rng: random.Random, n: int, m: int, hubs: list[int], s: list[int]) -> list[tuple]:
    """Every claim joins a hub sensor and a random other sensor (random direction), kinds from s."""
    out = []
    for _ in range(m):
        h = rng.choice(hubs)
        a, b = _orient(rng, h, _other(rng, n, h))
        out.append((a, b, s[a] ^ s[b]))
    return out


def _groups(n: int, claims: list[tuple]) -> list[int]:
    """Root of every sensor in the claim graph (iterative union-find)."""
    parent = list(range(n + 1))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in claims:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return [find(x) for x in range(n + 1)]


def _spoil(rng: random.Random, n: int, claims: list[tuple], s: list[int], at: "int | None" = None) -> list[tuple]:
    """Insert one claim between two distinct sensors of the largest group, with the kind opposite to s: the log becomes contradictory."""
    root = _groups(n, claims)
    size: dict[int, int] = {}
    for x in range(1, n + 1):
        size[root[x]] = size.get(root[x], 0) + 1
    big = max(size, key=lambda r: (size[r], r))
    members = [x for x in range(1, n + 1) if root[x] == big]
    a, b = rng.sample(members, 2)
    out = list(claims)
    pos = rng.randint(0, len(out)) if at is None else at
    out.insert(pos, (a, b, 1 ^ s[a] ^ s[b]))
    return out


def _case(n: int, claims: list[tuple]) -> list:
    broken = [[a, b] for a, b, k in claims if k]
    healthy = [[a, b] for a, b, k in claims if not k]
    return [n, broken, healthy]


def _shuffled(rng: random.Random, claims: list[tuple]) -> list[tuple]:
    out = list(claims)
    rng.shuffle(out)
    return out


# ---------------------------------------------------------------- groups

def _basic(rng: random.Random) -> list[dict]:
    tests = []
    n = rng.randint(4, 8)
    tests.append({"inputs": _case(n, _consistent(rng, n, rng.randint(3, 8), _states(rng, n))), "covers": "small consistent log"})
    n = rng.randint(3, 8)
    tests.append({"inputs": _case(n, _random_kinds(rng, n, rng.randint(2, 6))), "covers": "small log with random kinds (may contradict)"})
    tests.append({"inputs": _case(12, _forest(rng, 12, 8)), "covers": "small forest with random kinds, a few untouched sensors"})
    n = 9
    s = _states(rng, n, 0.3)
    base = _consistent(rng, n, 6, s)
    tests.append({"inputs": _case(n, _shuffled(rng, base + base[:3])), "covers": "small consistent log with repeated claims"})
    n = 10
    s = _states(rng, n)
    tests.append({"inputs": _case(n, _spoil(rng, n, _consistent(rng, n, 10, s), s)), "covers": "small log with one contradicting claim"})
    n = 50
    tests.append({"inputs": _case(n, _consistent(rng, n, 60, _states(rng, n, 0.7))), "covers": "n=50 consistent log, most sensors broken in the hidden labelling"})
    n = 300
    tests.append({"inputs": _case(n, _forest(rng, n, 200)), "covers": "n=300 forest with random kinds (many groups)"})
    n = 2000
    tests.append({"inputs": _case(n, _consistent(rng, n, 3000, _states(rng, n))), "covers": "n=2000 consistent log, one big group plus small ones"})
    n = 1000
    tests.append({"inputs": _case(n, _random_kinds(rng, n, 400)), "covers": "n=1000 sparse log with random kinds"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tie = [(2 * k + 1, 2 * k + 2, 1) for k in range(5)]
    even_cycle = [(k, k % 8 + 1, 1) for k in range(1, 9)]
    odd_cycle = [(k, k % 7 + 1, 1) for k in range(1, 8)]
    closed_chain = [(k, k + 1, 0) for k in range(1, 6)] + [(6, 1, 1)]
    dups = [(1, 2, 1)] * 3 + [(2, 1, 1)] * 2 + [(3, 4, 0)] * 4 + [(4, 3, 0)]
    vouch_tree = [(*_orient(rng, k, rng.randint(1, k - 1)), 0) for k in range(2, 9)] + [(1, 8, 0), (5, 3, 0)]
    star = [(1, b, rng.randint(0, 1)) for b in range(2, 7)] + [(a, 1, rng.randint(0, 1)) for a in range(7, 11)]
    s12 = _states(rng, 12)
    good_a = _chain(rng, [1, 2, 3, 4, 5], s12)
    good_b = [(6, 7, s12[6] ^ s12[7]), (8, 6, s12[8] ^ s12[6]), (9, 7, s12[9] ^ s12[7]), (8, 9, s12[8] ^ s12[9])]
    bad_c = [(10, 11, 1), (11, 12, 1), (12, 10, 1)]
    s_deep = _states(rng, 3000)
    deep = _chain(rng, list(range(1, 3001)), s_deep)
    return [
        {"inputs": [1, [], []], "covers": "n=1 (minimum), no claims: the single sensor counts as broken (answer 1)"},
        {"inputs": [2, [[1, 2]], [[1, 2]]], "covers": "same pair in both lists: contradiction (answer -1)"},
        {"inputs": [3, [[2, 3]], [[3, 2]]], "covers": "two sensors judging each other with different kinds: contradiction (answer -1)"},
        {"inputs": _case(10, tie), "covers": "five separate pairs with one broken claim each: every group is a tie (answer n/2)"},
        {"inputs": _case(9, even_cycle), "covers": "even cycle of broken claims plus an untouched sensor (consistent)"},
        {"inputs": _case(7, odd_cycle), "covers": "odd cycle of broken claims: contradiction (answer -1)"},
        {"inputs": _case(6, closed_chain), "covers": "chain of healthy claims closed by one broken claim: contradiction"},
        {"inputs": _case(5, dups), "covers": "many duplicate claims, in both directions, plus an untouched sensor"},
        {"inputs": _case(8, vouch_tree), "covers": "only healthy claims (with a cycle): every sensor can be broken (answer n)"},
        {"inputs": _case(10, star), "covers": "hub sensor 1 judges sensors 2..6 and is judged by 7..10 (random kinds)"},
        {"inputs": _case(12, good_a + good_b + bad_c), "covers": "two consistent groups first, the contradiction only in the last group (highest sensors)"},
        {"inputs": _case(12, bad_c[::-1] + good_b + good_a), "covers": "contradiction in the first claims, consistent groups after it"},
        {"inputs": _case(3000, deep), "covers": "chain 1-2-...-3000 in order: depth 3000 for a recursive DFS (Python recursion limit 1000)"},
        {"inputs": [MAX_N, [], []], "covers": "n=2*10^5 (maximum), no claims: answer n"},
    ]


def _large(rng: random.Random) -> list[dict]:
    n = MAX_N
    s1 = _states(rng, n)
    random_log = _consistent(rng, n, 200_000, s1)
    s2 = _states(rng, n, 0.4)
    order = list(range(1, n + 1))  # path in label order: the deepest recursion and long union-find chains
    chain_log = _chain(rng, order, s2)
    s3 = _states(rng, n, 0.6)
    spoiled = _spoil(rng, n, _consistent(rng, n, 150_000, s3), s3, at=None)
    # export-size tests (team stdin/stdout format: stdin <= 1 MiB, a claim is the row "2 a b" = 5 + digits(a) + digits(b) bytes):
    # still about 4.5*10^4 merges over 6*10^4 sensors, so an O(n^2) solution times out
    ne = EXPORT_N
    s5 = _states(rng, ne, 0.4)
    export_chain = _chain(rng, list(range(1, ne + 1)), s5)
    s6 = _states(rng, ne)
    export_random = _consistent(rng, ne, EXPORT_M, s6)
    return [
        {"inputs": _case(n, random_log), "covers": "n=2*10^5, 2*10^5 random consistent claims: a giant group plus many small groups and untouched sensors"},
        {"inputs": _case(n, chain_log), "covers": "n=2*10^5, path 1-2-...-n with n-1 claims (depth 2*10^5 for recursion, long chains for naive union-find)"},
        {"inputs": _case(n, spoiled), "covers": "n=2*10^5, 1.5*10^5 consistent claims plus one contradicting claim inside the giant group (answer -1)"},
        {"inputs": _case(ne, export_chain), "covers": "export-size"},  # path 1-2-...-6*10^4 in label order (depth 6*10^4), about 0.85 MB of team stdin
        {"inputs": _case(ne, export_random), "covers": "export-size"},  # n=6*10^4, 6.2*10^4 random consistent claims (giant group), about 0.88 MB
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
    n = rng.randint(1, 7)
    if n == 1:
        return [1, [], []]
    m = rng.randint(0, 8)
    kind = rng.randrange(5)
    if kind == 0:
        claims = _random_kinds(rng, n, m)
    elif kind == 1:
        claims = _consistent(rng, n, m, _states(rng, n, rng.choice((0.2, 0.5, 0.8))))
    elif kind == 2:
        claims = _forest(rng, n, min(m, n - 1))
    elif kind == 3:  # consistent, then one contradicting claim
        s = _states(rng, n)
        claims = _spoil(rng, n, _consistent(rng, n, max(1, m - 1), s), s)
    else:  # repeated and mirrored claims
        base = _random_kinds(rng, n, max(1, m // 2))
        claims = _shuffled(rng, base + [(b, a, k) for a, b, k in base[: rng.randint(0, len(base))]])
    return _case(n, claims)


def stress_large(rng: random.Random) -> list:
    # m <= 2*10^5 like the large tests (a single input must also fit in one /run_stdin request of the source solutions: about 23 bytes per claim)
    n = rng.randint(150_000, MAX_N)
    m = rng.randint(100_000, 200_000)
    kind = rng.randrange(5)
    s = _states(rng, n, rng.uniform(0.2, 0.8))
    if kind == 0:
        claims = _consistent(rng, n, m, s)
    elif kind == 1:
        claims = _forest(rng, n, min(m, n - 1))
    elif kind == 2:
        order = list(range(1, n + 1))
        rng.shuffle(order)
        claims = _chain(rng, order, s)
    elif kind == 3:
        claims = _spoil(rng, n, _consistent(rng, n, m, s), s)
    else:
        claims = _hub(rng, n, m, [rng.randint(1, n) for _ in range(rng.randint(1, 5))], s)
    return _case(n, claims)
