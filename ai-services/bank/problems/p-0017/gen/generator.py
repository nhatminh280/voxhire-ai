"""Generator of p-0017: inputs = [n, links, events].

1 <= n <= 2*10^5, 0 <= len(links) <= 2*10^5, 1 <= len(events) <= 2*10^5; links are distinct unordered pairs of
different towers; events are [1, a, b] (pair not linked at that moment), [2, a, b] (pair linked at that moment) or [3];
at least one [3]. Every generated input respects these guarantees (the network is tracked while events are produced).

Capacity: one input with both len(links) and len(events) at 2*10^5 is ~7.5 MB of JSON, so the large group puts n at the
limit everywhere, len(links) at the limit in one test and len(events) at the limit in another.
"""
import random

MAX_N = 200_000
MAX_M = 200_000
MAX_Q = 200_000


class _Net:
    """Current set of links (unordered pairs), with O(1) insert / delete / uniform random pick."""

    def __init__(self, n: int, rng: random.Random):
        self.n = n
        self.rng = rng
        self.edges: list[tuple[int, int]] = []
        self.idx: dict[tuple[int, int], int] = {}

    @staticmethod
    def key(a: int, b: int) -> tuple[int, int]:
        return (a, b) if a < b else (b, a)

    def has(self, a: int, b: int) -> bool:
        return self.key(a, b) in self.idx

    def add(self, a: int, b: int) -> None:
        k = self.key(a, b)
        self.idx[k] = len(self.edges)
        self.edges.append(k)

    def remove(self, a: int, b: int) -> None:
        k = self.key(a, b)
        i = self.idx.pop(k)
        last = self.edges.pop()
        if i < len(self.edges):
            self.edges[i] = last
            self.idx[last] = i

    def random_edge(self) -> "tuple[int, int] | None":
        return self.rng.choice(self.edges) if self.edges else None

    def random_pair(self, local: int = 0) -> tuple[int, int]:
        """A pair of different towers; `local` > 0 keeps them at label distance <= local."""
        n, rng = self.n, self.rng
        a = rng.randint(1, n)
        if local:
            d = rng.randint(1, min(local, n - 1))
            b = a + d if a + d <= n else a - d
        else:
            b = rng.randint(1, n - 1)
            if b >= a:
                b += 1
        return a, b

    def random_non_edge(self, local: int = 0, tries: int = 60) -> "tuple[int, int] | None":
        if self.n < 2 or len(self.edges) >= self.n * (self.n - 1) // 2:
            return None
        for _ in range(tries):
            a, b = self.random_pair(local)
            if not self.has(a, b):
                return a, b
        return None


def _orient(rng: random.Random, a: int, b: int) -> list[int]:
    return [a, b] if rng.random() < 0.5 else [b, a]


def _initial(rng: random.Random, net: _Net, m: int, local: int = 0) -> list[list[int]]:
    """m distinct random links (fewer only if the network is complete), randomly oriented."""
    links = []
    for _ in range(m):
        p = net.random_non_edge(local)
        if p is None and local:
            p = net.random_non_edge(0)
        if p is None:
            break
        net.add(*p)
        links.append(_orient(rng, *p))
    return links


def _events(rng: random.Random, net: _Net, q: int, w_add: float, w_rem: float, w_ask: float, local: int = 0) -> list[list[int]]:
    """q valid events drawn with the given weights (an impossible update falls back to the other kind, then to [3])."""
    out = []
    for _ in range(q):
        r = rng.random() * (w_add + w_rem + w_ask)
        if r < w_add + w_rem:
            first, second = ("add", "rem") if r < w_add else ("rem", "add")
            ev = None
            for kind in (first, second):
                if kind == "add":
                    p = net.random_non_edge(local if rng.random() < 0.5 else 0)
                    if p is not None:
                        net.add(*p)
                        ev = [1] + _orient(rng, *p)
                        break
                else:
                    p = net.random_edge()
                    if p is not None:
                        net.remove(*p)
                        ev = [2] + _orient(rng, *p)
                        break
            out.append(ev if ev is not None else [3])
        else:
            out.append([3])
    if not any(len(ev) == 1 for ev in out):
        out[-1] = [3]  # the last event can always become a drill
    return out


def _random_case(rng: random.Random, n: int, m: int, q: int, weights=(0.3, 0.3, 0.4), local: int = 0) -> list:
    net = _Net(n, rng)
    links = _initial(rng, net, m, local)
    events = _events(rng, net, q, *weights, local=local)
    return [n, links, events]


def _path(rng: random.Random, n: int) -> tuple[_Net, list[list[int]]]:
    """Links 1-2, 2-3, ..., (n-1)-n, shuffled and randomly oriented."""
    net = _Net(n, rng)
    links = []
    for i in range(1, n):
        net.add(i, i + 1)
        links.append(_orient(rng, i, i + 1))
    rng.shuffle(links)
    return net, links


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(5):
        n = rng.randint(2, 8)
        m = rng.randint(0, min(8, n * (n - 1) // 2))
        tests.append({"inputs": _random_case(rng, n, m, rng.randint(3, 10)), "covers": "random small network, mixed events"})
    tests.append({"inputs": _random_case(rng, 10, 30, 25, weights=(0.15, 0.45, 0.4)), "covers": "dense small network, mostly dismantling"})
    tests.append({"inputs": _random_case(rng, 30, 40, 40), "covers": "random n=30, 40 links, 40 events"})
    tests.append({"inputs": _random_case(rng, 200, 300, 300, local=4), "covers": "random n=200, links between nearby labels (long cascades)"})
    tests.append({"inputs": _random_case(rng, 2000, 3000, 3000, local=0), "covers": "random n=2000, 3000 links, 3000 events"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = []
    tests.append({"inputs": [1, [], [[3]]], "covers": "n=1 (minimum), no links, a single drill: answer [1]"})
    tests.append({"inputs": [2, [[2, 1]], [[3], [2, 1, 2], [3], [1, 2, 1], [3]]],
                  "covers": "n=2: link written stronger-first, dismantled in the other order, then rebuilt"})
    _, path = _path(rng, 60)
    tests.append({"inputs": [60, path, [[3]]], "covers": "path 1-2-...-60: cascade of 59 rounds, only the strongest tower survives"})
    star_top = [_orient(rng, 40, i) for i in range(1, 40)]
    rng.shuffle(star_top)
    tests.append({"inputs": [40, star_top, [[3], [2, 40, 7], [3], [2, 3, 40], [3]]],
                  "covers": "star centred at the strongest tower (answer 1), then leaves are cut off and survive"})
    star_low = [_orient(rng, 1, i) for i in range(2, 41)]
    rng.shuffle(star_low)
    tests.append({"inputs": [40, star_low, [[3], [2, 17, 1], [3]]],
                  "covers": "star centred at the weakest tower: only it is switched off, the leaves end isolated and survive"})
    tests.append({"inputs": [50, [], [[3]] * 10], "covers": "no links at all: isolated towers are never redundant; repeated drills, same answer"})
    tests.append({"inputs": [5, [[1, 4], [5, 1], [2, 3]], [[3], [2, 5, 1], [3], [2, 1, 4], [3], [1, 4, 1], [3]]],
                  "covers": "a tower with two stronger neighbours loses one of them and is still switched off (counter, not flag)"})
    toggle = []
    for i in range(30):
        toggle.append([1, 9, 4] if i % 2 == 0 else [2, 4, 9])
        toggle.append([3])
    tests.append({"inputs": [12, [[4, 2], [11, 12]], toggle], "covers": "the same pair is built and dismantled 15 times, a drill after each event"})
    k = 25
    clique = [_orient(rng, a, b) for a in range(1, k + 1) for b in range(a + 1, k + 1)]
    rng.shuffle(clique)
    cut = [[2] + _orient(rng, a, k) for a in range(1, k)]
    rng.shuffle(cut)
    tests.append({"inputs": [40, clique, [[3]] + cut[:12] + [[3]] + cut[12:] + [[3]]],
                  "covers": "complete network on towers 1..25 plus 15 isolated towers; then every link of tower 25 is dismantled"})
    net = _Net(30, rng)
    hi_first = []
    for _ in range(45):
        a, b = net.random_non_edge()
        net.add(a, b)
        hi_first.append([max(a, b), min(a, b)])
    evs = []
    for _ in range(40):
        if rng.random() < 0.5:
            p = net.random_non_edge()
            net.add(*p)
            evs.append([1, min(p), max(p)])
        else:
            p = net.random_edge()
            net.remove(*p)
            evs.append([2, max(p), min(p)])
        evs.append([3])
    tests.append({"inputs": [30, hi_first, evs], "covers": "orientation: links written stronger-first, removals stronger-first, additions weaker-first"})
    tests.append({"inputs": [MAX_N, [], [[3]]], "covers": "n = 2*10^5 (maximum) with no links: answer [n]"})
    tests.append({"inputs": [MAX_N, [[MAX_N, 1], [1, MAX_N - 1], [MAX_N - 1, MAX_N]], [[3], [2, MAX_N, MAX_N - 1], [3]]],
                  "covers": "extreme labels 1, n-1, n with n = 2*10^5"})
    net = _Net(20, rng)
    links = _initial(rng, net, 30)
    order = [[2] + _orient(rng, *e) for e in net.edges]
    rng.shuffle(order)
    tests.append({"inputs": [20, links, order + [[3]]],
                  "covers": "every link is dismantled and the only drill is the last event: answer climbs back to n"})
    tests.append({"inputs": [6, [[1, 3], [3, 2], [6, 3], [4, 5]], [[3], [2, 3, 6], [3]]],
                  "covers": "a tower with a weaker and a stronger neighbour is switched off only in round 2; cutting its stronger link saves it"})
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    net, links = _path(rng, MAX_N)
    p = net.random_non_edge()
    net.add(*p)
    links.append(_orient(rng, *p))  # len(links) = 2*10^5
    events = _events(rng, net, 10_000, 0.25, 0.25, 0.5, local=3)
    tests.append({"inputs": [MAX_N, links, events],
                  "covers": "n = len(links) = 2*10^5: the path 1-2-...-n plus one link (cascade over the whole path), 10^4 mixed events"})
    tests.append({"inputs": _random_case(rng, MAX_N, 0, MAX_Q, weights=(0.45, 0.15, 0.40), local=5),
                  "covers": "n = len(events) = 2*10^5, no initial links: links are built and dismantled, ~40% drills"})
    tests.append({"inputs": _random_case(rng, MAX_N, 30_000, 100_000, weights=(0.05, 0.05, 0.90), local=3),
                  "covers": "n = 2*10^5, 3*10^4 links, 10^5 events of which ~90% are drills"})
    tests.append({"inputs": _random_case(rng, MAX_N, 40_000, 40_000, weights=(0.3, 0.3, 0.4)),
                  "covers": "n = 2*10^5, 4*10^4 links between random labels, 4*10^4 mixed events"})
    # export-size: fit the team stdin/stdout format (stdin <= 1 MiB, stdout <= 60 000 bytes, i.e. at most ~7000 drills
    # with 6-digit answers) while n stays at 2*10^5, so rescanning every tower at each drill still times out
    tests.append({"inputs": _random_case(rng, MAX_N, 25_000, 15_000, weights=(0.27, 0.27, 0.46)),
                  "covers": "export-size: n = 2*10^5, 2.5*10^4 random links, 1.5*10^4 events (~6900 drills)"})
    net, links = _path(rng, 45_001)
    net.n = MAX_N
    events = _events(rng, net, 12_000, 0.25, 0.25, 0.5, local=2)
    tests.append({"inputs": [MAX_N, links, events],
                  "covers": "export-size: n = 2*10^5, path 1-2-...-45001 (long cascade), 1.2*10^4 events (~6000 drills)"})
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
    n = rng.randint(1, 6)
    m = rng.randint(0, min(6, n * (n - 1) // 2))
    return _random_case(rng, n, m, rng.randint(1, 8), weights=(0.35, 0.3, 0.35))


def stress_large(rng: random.Random) -> list:
    n = rng.randint(MAX_N - 50_000, MAX_N)
    kind = rng.randrange(4)
    if kind == 0:  # many links, fewer events
        return _random_case(rng, n, rng.randint(MAX_M - 50_000, MAX_M), rng.randint(1, 40_000), local=rng.choice((0, 3)))
    if kind == 1:  # long path plus extra links
        net, links = _path(rng, n)
        links += _initial(rng, net, rng.randint(0, min(20_000, MAX_M - (n - 1))), local=rng.choice((0, 2)))
        events = _events(rng, net, rng.randint(1, 40_000), 0.3, 0.3, 0.4, local=2)
        return [n, links, events]
    if kind == 2:  # many events from an empty network
        return _random_case(rng, n, 0, rng.randint(MAX_Q - 50_000, MAX_Q), weights=(0.45, 0.15, 0.40), local=rng.choice((0, 5)))
    # drill-heavy
    return _random_case(rng, n, rng.randint(0, 50_000), rng.randint(MAX_Q // 2, MAX_Q), weights=(0.05, 0.05, 0.90), local=3)
