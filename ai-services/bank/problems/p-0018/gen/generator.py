"""Generator of p-0018: inputs = [layout], layout = n strings of length m over '.', '#', 'C' (exactly one 'C'),
1 <= n, m <= 10^6, n*m <= 10^6.

Structures: random floors (uniform walls), serpentine corridors (one long chain), spirals (a chain that turns in all
four directions), mazes carved from a spanning tree with some extra openings (branches + loops), rings and small
hand-made shapes. Long chains are what make both a slow fixed-point iteration and a recursive DFS fail.
"""
import random

MAX_CELLS = 10**6


# ---------------------------------------------------------------- building blocks (grids are lists of lists)

def _rows(g: list[list[str]]) -> list[str]:
    return ["".join(r) for r in g]


def _filled(n: int, m: int, ch: str) -> list[list[str]]:
    return [[ch] * m for _ in range(n)]


def _random_floor(rng: random.Random, n: int, m: int, p_wall: float) -> list[list[str]]:
    g = [["#" if rng.random() < p_wall else "." for _ in range(m)] for _ in range(n)]
    g[rng.randrange(n)][rng.randrange(m)] = "C"
    return g


def _serpentine(n: int, m: int) -> tuple[list[list[str]], list[tuple[int, int]]]:
    """Even rows are corridors, odd rows are walls with one opening at alternating ends. Returns (grid, path in order)."""
    g = _filled(n, m, "#")
    path: list[tuple[int, int]] = []
    last = n - 1 if n % 2 == 1 else n - 2  # an even n leaves the bottom row as a full wall
    for r in range(0, last + 1, 2):
        cols = range(m) if (r // 2) % 2 == 0 else range(m - 1, -1, -1)
        for c in cols:
            g[r][c] = "."
            path.append((r, c))
        if r + 2 <= last:
            c = m - 1 if (r // 2) % 2 == 0 else 0
            g[r + 1][c] = "."
            path.append((r + 1, c))
    return g, path


def _spiral(n: int, m: int) -> tuple[list[list[str]], list[tuple[int, int]]]:
    """A clockwise spiral corridor from (0, 0) inwards, separated from itself by walls of width 1. Returns (grid, path)."""
    g = _filled(n, m, "#")
    dirs = ((0, 1), (1, 0), (0, -1), (-1, 0))
    r = c = d = 0
    g[0][0] = "."
    path = [(0, 0)]

    def can(r: int, c: int, d: int) -> bool:
        dr, dc = dirs[d]
        r1, c1, r2, c2 = r + dr, c + dc, r + 2 * dr, c + 2 * dc
        if not (0 <= r1 < n and 0 <= c1 < m) or g[r1][c1] != "#":
            return False
        return not (0 <= r2 < n and 0 <= c2 < m) or g[r2][c2] == "#"

    while True:
        if not can(r, c, d):
            d = (d + 1) % 4
            if not can(r, c, d):
                break
        r, c = r + dirs[d][0], c + dirs[d][1]
        g[r][c] = "."
        path.append((r, c))
    return g, path


def _maze(rng: random.Random, n: int, m: int, extra: float) -> list[list[str]]:
    """Spanning-tree maze on the cells with even coordinates (iterative DFS), then each remaining wall between two
    corridor cells is opened with probability `extra` (loops)."""
    g = _filled(n, m, "#")
    rows, cols = (n + 1) // 2, (m + 1) // 2
    seen = bytearray(rows * cols)
    start = rng.randrange(rows * cols)
    seen[start] = 1
    g[2 * (start // cols)][2 * (start % cols)] = "."
    stack = [start]
    while stack:
        v = stack[-1]
        vr, vc = divmod(v, cols)
        nxt = []
        if vr > 0 and not seen[v - cols]:
            nxt.append(v - cols)
        if vr + 1 < rows and not seen[v + cols]:
            nxt.append(v + cols)
        if vc > 0 and not seen[v - 1]:
            nxt.append(v - 1)
        if vc + 1 < cols and not seen[v + 1]:
            nxt.append(v + 1)
        if not nxt:
            stack.pop()
            continue
        w = nxt[rng.randrange(len(nxt))]
        seen[w] = 1
        wr, wc = divmod(w, cols)
        g[2 * wr][2 * wc] = "."
        g[vr + wr][vc + wc] = "."  # the wall cell between v and w (coordinates 2vr + (wr - vr) etc.)
        stack.append(w)
    if extra > 0:
        for r in range(n):
            for c in range(m):
                if g[r][c] == "#" and (r % 2) != (c % 2) and rng.random() < extra:
                    g[r][c] = "."
    return g


def _chain_into_field(rng: random.Random, n: int, m: int, p_wall: float = 0.4) -> list[list[str]]:
    """Top part: a serpentine with the station in the middle of its path; its far end opens through a single gap
    in a wall row into a random floor that fills the bottom part."""
    top = n // 2 - 1 if (n // 2) % 2 == 0 else n // 2  # odd height: the serpentine ends on a corridor row
    g, path = _serpentine(top, m)
    g[path[len(path) // 2][0]][path[len(path) // 2][1]] = "C"
    g.append(["#"] * m)
    g.extend(["#" if rng.random() < p_wall else "." for _ in range(m)] for _ in range(n - top - 1))
    end_c = path[-1][1]
    g[top][end_c] = "."
    g[top + 1][end_c] = "."
    return g


def _put_station(rng: random.Random, g: list[list[str]], cell: "tuple[int, int] | None" = None) -> list[list[str]]:
    if cell is None:
        free = [(r, c) for r in range(len(g)) for c in range(len(g[0])) if g[r][c] == "."]
        cell = free[rng.randrange(len(free))] if free else (rng.randrange(len(g)), rng.randrange(len(g[0])))
    g[cell[0]][cell[1]] = "C"
    return g


def _test(g: list[list[str]], covers: str) -> dict:
    return {"inputs": [_rows(g)], "covers": covers}


# ---------------------------------------------------------------- groups

def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for p in (0.15, 0.3, 0.4, 0.5):
        n, m = rng.randint(1, 7), rng.randint(2, 7)
        tests.append(_test(_random_floor(rng, n, m, p), f"random small floor, wall density {p}"))
    g, path = _serpentine(7, 6)
    tests.append(_test(_put_station(rng, g, path[rng.randrange(len(path))]), "small serpentine corridor, station somewhere on it"))
    tests.append(_test(_put_station(rng, _maze(rng, 9, 11, 0.15)), "small maze with a few loops"))
    tests.append(_test(_random_floor(rng, 12, 15, 0.35), "random 12x15 floor"))
    tests.append(_test(_put_station(rng, _maze(rng, 25, 31, 0.3)), "25x31 maze with many loops"))
    tests.append(_test(_random_floor(rng, 30, 40, 0.42), "random 30x40 floor near the percolation density"))
    return tests


def _edge(rng: random.Random) -> list[dict]:
    tests = [_test([["C"]], "1x1: the station only")]
    row = ["."] * 11
    row[rng.randint(2, 8)] = "C"
    tests.append(_test([row], "single row, no walls: every tile can be forced"))
    col = [["."], ["#"], ["."], ["C"], ["."], ["."], ["#"], ["."], ["."]]
    tests.append(_test(col, "single column with walls: only the station's segment is safe"))
    tests.append(_test([["C", "."], [".", "."]], "2x2 open block: a tile with both neighbours safe is safe"))
    g = _filled(4, 6, ".")
    g[1][2] = "C"
    tests.append(_test(g, "open floor, no walls: no tile can be forced"))
    g = _filled(5, 6, ".")
    for r, c in ((0, 2), (1, 1), (1, 3), (2, 2)):
        g[r][c] = "#"
    g[1][2] = "C"
    tests.append(_test(g, "station walled in on all four sides"))
    g = _filled(4, 5, "#")
    g[rng.randrange(4)][rng.randrange(5)] = "C"
    tests.append(_test(g, "only walls and the station (no free tile)"))
    tests.append(_test([list("#.#"), list(".C."), list("#.#")], "dead-end tiles whose only exit is the station"))
    g = _filled(5, 7, ".")
    for r in range(1, 4):
        for c in range(1, 6):
            g[r][c] = "#"
    g[4][3] = "C"
    tests.append(_test(g, "ring around a pillar: a cycle, every ring tile safe"))
    g = [list("..#...."), list(".##.##."), list("C......"), list("##.##.#"), list("##.....")]
    tests.append(_test(g, "branching corridors: junctions stop the propagation"))
    g, path = _serpentine(9, 10)
    g[3][4] = "."  # a one-tile pocket off the second corridor: the chain is cut there
    tests.append(_test(_put_station(rng, g, path[0]), "serpentine with a dead-end pocket that cuts the chain"))
    g = _filled(2, 10, ".")
    g[0][0] = "C"
    tests.append(_test(g, "corridor two tiles wide"))
    g = _random_floor(rng, 8, 9, 0.3)
    for r in range(8):
        g[r][4] = "#"
    for r in range(8):
        for c in range(9):
            if g[r][c] == "C":
                g[r][c] = "."
    g[rng.randrange(8)][rng.randrange(4)] = "C"
    tests.append(_test(g, "free tiles cut off from the station stay unmarked"))
    g, path = _spiral(41, 41)
    tests.append(_test(_put_station(rng, g, path[-1]), "spiral corridor, station at the centre (propagation in all four directions)"))
    g = _filled(5000, 1, ".")
    g[0][0] = "C"
    tests.append(_test(g, "tall single column, n=5000: chain of depth 4999 (recursive DFS overflows)"))
    g, path = _serpentine(60, 61)
    tests.append(_test(_put_station(rng, g, path[-1]), "60x61 serpentine, station at the far end (chain longer than 1000)"))
    return tests


def _large(rng: random.Random) -> list[dict]:
    tests = []
    g, path = _serpentine(1000, 1000)
    tests.append(_test(_put_station(rng, g, path[0]), "n*m = 10^6: 1000x1000 serpentine from the station, chain of ~5*10^5 safe tiles"))
    row = ["."] * MAX_CELLS
    row[rng.randint(400_000, 600_000)] = "C"
    for x in (rng.randint(0, 50_000), rng.randint(950_000, MAX_CELLS - 1)):
        row[x] = "#"
    tests.append(_test([row], "n = 1, m = 10^6: single row, ~9*10^5 safe tiles"))
    tests.append(_test(_chain_into_field(rng, 500, 2000), "n*m = 10^6: 500x2000, serpentine from a mid-chain station opening into a random field (mixed safe / unsafe / unreachable)"))
    g, path = _serpentine(220, 250)
    tests.append(_test(_put_station(rng, g, path[0]), "export-size: 220x250 serpentine from the station (stdout ~55 KB)"))
    g, path = _spiral(230, 230)
    tests.append(_test(_put_station(rng, g, path[0]), "export-size: 230x230 spiral, station at the outer entrance (stdout ~53 KB)"))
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
    n, m = rng.randint(1, 5), rng.randint(1, 5)
    if rng.randrange(4) == 0 and n >= 3 and m >= 2:
        g, _ = _serpentine(n, m)
        if rng.random() < 0.5:  # one toggled tile: a pocket, a shortcut or a break
            r, c = rng.randrange(n), rng.randrange(m)
            g[r][c] = "." if g[r][c] == "#" else "#"
    else:
        g = _random_floor(rng, n, m, rng.choice((0.0, 0.2, 0.35, 0.5)))
        for row in g:
            for c, ch in enumerate(row):
                if ch == "C":
                    row[c] = "."
    g[rng.randrange(n)][rng.randrange(m)] = "C"
    return [_rows(g)]


def stress_large(rng: random.Random) -> list:
    kind = rng.randrange(4)
    if kind == 0:
        m = rng.choice((1000, 800, 1250, 100, 50))
        n = MAX_CELLS // m
        g, path = _serpentine(n, m)
        for _ in range(rng.randint(0, 3)):  # a few pockets / breaks
            r, c = rng.randrange(n), rng.randrange(m)
            g[r][c] = "." if g[r][c] == "#" else "#"
        return [_rows(_put_station(rng, g, path[rng.randrange(len(path))]))]
    if kind == 1:
        n = rng.choice((1000, 700, 1300))
        m = MAX_CELLS // n
        g, path = _spiral(n, m)
        return [_rows(_put_station(rng, g, path[rng.choice((0, len(path) - 1, rng.randrange(len(path))))]))]
    if kind == 2:
        n = rng.choice((1000, 400, 2500))
        return [_rows(_put_station(rng, _maze(rng, n, MAX_CELLS // n, rng.choice((0.0, 0.1, 0.3)))))]
    n = rng.choice((1, 10, 1000, 5000))
    return [_rows(_random_floor(rng, n, MAX_CELLS // n, rng.choice((0.1, 0.3, 0.45))))]
