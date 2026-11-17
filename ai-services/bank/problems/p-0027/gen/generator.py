"""Generator of p-0027: inputs = [rooms, slots], n sessions, session i = (rooms[i], slots[i]).

Constraints: 3 <= n <= 2*10^5, 1 <= rooms[i], slots[i] <= n, all pairs (rooms[i], slots[i]) distinct.

Sessions are drawn as distinct cells of an r x c timetable (r rooms, c slots, r*c >= n, r, c <= n), optionally with the
room / slot codes relabelled to random distinct codes in 1..n. Edge tests cover n = 3, a single room / a single slot,
trios where both conditions hold (no double counting), only two rooms, a "cross" around one hub session, codes equal to
n, and answers / intermediate products beyond 32 bits.

Capacity: a test at n = 2*10^5 with codes up to 2*10^5 is ~3.2 MB of JSON and ~2.6 MB of stdin, so the large group keeps
four tests at n = 2*10^5 (two of them with small codes) and adds two "export-size" tests (n = 75 000 random, n = 120 000
complete 300 x 400 timetable) whose team stdin stays under 1 MiB; the stdout is a single integer.
"""
import random

MAX_N = 200_000


def _cells(rng: random.Random, n: int, rows: int, cols: int) -> tuple[list[int], list[int]]:
    """n distinct cells of a rows x cols timetable (codes 1..rows and 1..cols), in random order."""
    picked = rng.sample(range(rows * cols), n)
    return [v // cols + 1 for v in picked], [v % cols + 1 for v in picked]


def _relabel(rng: random.Random, codes: list[int], n: int) -> list[int]:
    """Map the distinct codes to random distinct codes in 1..n (keeps the equal / different structure)."""
    distinct = sorted(set(codes))
    new = dict(zip(distinct, rng.sample(range(1, n + 1), len(distinct))))
    return [new[c] for c in codes]


def _random_case(rng: random.Random, n: int, rows: "int | None" = None, cols: "int | None" = None, relabel: bool = False) -> list:
    rows = n if rows is None else rows
    cols = n if cols is None else cols
    rooms, slots = _cells(rng, n, rows, cols)
    if relabel:
        rooms, slots = _relabel(rng, rooms, n), _relabel(rng, slots, n)
    return [rooms, slots]


def _small_case(rng: random.Random, n: int) -> list:
    rows = rng.randint(1, n)
    cols = rng.randint(-(-n // rows), n)
    return _random_case(rng, n, rows, cols, relabel=rng.random() < 0.5)


def _grid(rng: random.Random, rows: int, cols: int) -> list:
    """Complete rows x cols timetable (every room used in every slot), shuffled."""
    return _random_case(rng, rows * cols, rows, cols)


def _skewed(rng: random.Random, n: int, k_rooms: int, k_slots: int) -> list:
    """Distinct sessions whose codes concentrate on a few busy rooms / slots (codes 1..k, small codes much more likely).
    Callers keep k_rooms * k_slots >= 20 * n (and k <= n) so that rejecting repeated cells stays fast."""
    seen: set[tuple[int, int]] = set()
    rooms, slots = [], []
    while len(rooms) < n:
        a = int(k_rooms * rng.random() ** 3) + 1
        b = int(k_slots * rng.random() ** 3) + 1
        if (a, b) not in seen:
            seen.add((a, b))
            rooms.append(a)
            slots.append(b)
    return [rooms, slots]


def _cross(rng: random.Random, k: int) -> list:
    """Hub session (h, s); k more sessions in room h and k more in slot s, all other codes different. n = 2k + 1."""
    n = 2 * k + 1
    codes = rng.sample(range(1, n + 1), k + 1)
    h, s = codes[0], codes[0]
    others = codes[1:]
    pairs = [(h, s)] + [(h, x) for x in others] + [(x, s) for x in others]
    rng.shuffle(pairs)
    return [[a for a, _ in pairs], [b for _, b in pairs]]


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        n = rng.randint(3, 12)
        tests.append({"inputs": _small_case(rng, n), "covers": f"random small n={n}, dense timetable (many shared rooms / slots)"})
    tests.append({"inputs": _random_case(rng, 40), "covers": "random n=40, codes over 1..n (few shared rooms / slots)"})
    tests.append({"inputs": _random_case(rng, 60, 6, 12, relabel=True), "covers": "random n=60 from a 6 x 12 timetable, codes relabelled in 1..n"})
    tests.append({"inputs": _random_case(rng, 200, 10, 40), "covers": "random n=200 from a 10 x 40 timetable"})
    tests.append({"inputs": _skewed(rng, 150, 150, 150), "covers": "n=150, a few very busy rooms and slots (skewed codes)"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [[1, 1, 2], [3, 1, 3]], "covers": "n = 3 (minimum): the only trio shares a room AND a slot: answer 0"})
    tests.append({"inputs": [[3, 1, 2], [2, 2, 2]], "covers": "n = 3: three different rooms, one slot: answer 1"})
    tests.append({"inputs": [[3, 3, 3], [1, 3, 2]], "covers": "n = 3: one room, three different slots: answer 1"})
    tests.append({"inputs": [[1, 2, 3], [3, 1, 2]], "covers": "n = 3: rooms and slots both all different: counted once (answer 1)"})
    n = 12
    perm = list(range(1, n + 1))
    rng.shuffle(perm)
    tests.append({"inputs": [[1] * n, perm], "covers": "a single room for everyone (code 1), slots a permutation: answer C(n,3)"})
    perm = list(range(1, n + 1))
    rng.shuffle(perm)
    tests.append({"inputs": [perm, [n] * n], "covers": "a single slot for everyone (code n, maximum), rooms a permutation: answer C(n,3)"})
    tests.append({"inputs": [list(range(1, 16)), list(range(1, 16))], "covers": "sorted diagonal: every trio satisfies both conditions (no double counting)"})
    tests.append({"inputs": [list(range(1, 16)), list(range(15, 0, -1))], "covers": "rooms ascending, slots descending (reverse-sorted anti-diagonal)"})
    tests.append({"inputs": _grid(rng, 3, 3), "covers": "complete 3 x 3 timetable: answer 48"})
    two = _grid(rng, 2, 8)
    two[0] = [1 if a == 1 else 16 for a in two[0]]
    tests.append({"inputs": two, "covers": "only two rooms (codes 1 and n): only trios with three different slots count"})
    tests.append({"inputs": _cross(rng, 10), "covers": "cross: one hub session, 10 more in its room and 10 more in its slot"})
    cyc = list(range(1, 21))
    tests.append({"inputs": [cyc + cyc, cyc[1:] + cyc[:1] + cyc], "covers": "every room and every slot used exactly twice (duplicate codes, a 40-cycle)"})
    rooms, slots = _random_case(rng, 30, 5, 10, relabel=True)
    order = sorted(range(30), key=lambda i: (rooms[i], slots[i]))
    tests.append({"inputs": [[rooms[i] for i in order], [slots[i] for i in order]], "covers": "sessions listed sorted by room then slot"})
    tests.append({"inputs": [[10, 10, 3, 10, 7, 1, 3, 7, 10, 5], [10, 2, 10, 6, 10, 10, 6, 2, 1, 5]],
                  "covers": "n = 10, code n used 4 times in both lists, including the session (n, n) (arrays of size n are one short)"})
    tests.append({"inputs": _random_case(rng, 1300), "covers": "n = 1300 random: n*(n-1)*(n-2) exceeds 2^31 although the answer fits in 32 bits"})
    tests.append({"inputs": _grid(rng, 50, 60), "covers": "n = 3000 complete 50 x 60 timetable: answer and the bad-trio count exceed 2^32"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": _random_case(rng, MAX_N), "covers": "n = 2*10^5 (maximum), random distinct sessions, codes over 1..n"})
    tests.append({"inputs": _grid(rng, 400, 500), "covers": "n = 2*10^5, complete 400 x 500 timetable: ~4*10^10 bad trios"})
    perm = list(range(1, MAX_N + 1))
    rng.shuffle(perm)
    tests.append({"inputs": [perm, [1] * MAX_N], "covers": "n = 2*10^5, one slot, rooms a permutation: maximum answer C(2*10^5, 3) ~ 1.33*10^15"})
    tests.append({"inputs": _skewed(rng, MAX_N, 2000, 2000), "covers": "n = 2*10^5, codes 1..2000 concentrated on a few very busy rooms and slots"})
    tests.append({"inputs": _random_case(rng, 75_000), "covers": "export-size: n = 75000 random distinct sessions, codes over 1..n (stdin < 1 MiB)"})
    tests.append({"inputs": _grid(rng, 300, 400), "covers": "export-size: n = 120000 complete 300 x 400 timetable (stdin < 1 MiB)"})
    return tests


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    return _small_case(rng, rng.randint(3, 8))


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 50_000, MAX_N)
    kind = rng.randrange(6)
    if kind == 0:
        return _random_case(rng, n)
    if kind == 1:  # dense timetable: r x c with n <= r*c <= 2n
        rows = rng.choice((1, 2, 3, 10, 100, 450, 2000))
        cols = min(n, -(-n // rows) + rng.randint(0, n // rows))
        rooms, slots = _random_case(rng, n, rows, cols, relabel=rng.random() < 0.5)
        return [rooms, slots] if rng.random() < 0.5 else [slots, rooms]
    if kind == 2:  # one slot (or one room) for everyone: maximum answer
        perm = list(range(1, n + 1))
        rng.shuffle(perm)
        one = [rng.randint(1, n)] * n
        return [perm, one] if rng.random() < 0.5 else [one, perm]
    if kind == 3:  # k*k >= 20*n keeps the rejection sampling of distinct skewed cells fast
        k = rng.choice((2000, 3000, 20_000))
        return _skewed(rng, n, k, k)
    if kind == 4:  # cross around a hub plus random sessions
        k = rng.randint(1000, n // 4)
        rooms, slots = _cross(rng, k)
        seen = set(zip(rooms, slots))
        while len(rooms) < n:
            a, b = rng.randint(1, n), rng.randint(1, n)
            if (a, b) not in seen:
                seen.add((a, b))
                rooms.append(a)
                slots.append(b)
        return [rooms, slots]
    return _grid(rng, *rng.choice(((2, n // 2), (n // 1000, 1000), (400, n // 400))))
