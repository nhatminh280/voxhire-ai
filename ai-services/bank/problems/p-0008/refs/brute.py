# brute: enumerate every monotone path for Alice and Bob as explicit cell sets; min over Alice of max over Bob of uncollected coins
def solution(north: list[int], south: list[int]) -> int:
    m = len(north)
    grid = [list(north), list(south)]

    # Every right/down path from (0,0) to (1,m-1) in a 2-row grid: build it by simulating moves.
    def all_paths():
        paths = []
        for d in range(m):  # column where the single "down" move happens
            cells = []
            x, y = 0, 0
            cells.append((x, y))
            while (x, y) != (1, m - 1):
                if x == 0 and y == d:
                    x += 1
                else:
                    y += 1
                cells.append((x, y))
            paths.append(set(cells))
        return paths

    paths = all_paths()
    best_alice = None
    for alice in paths:
        best_bob = None
        for bob in paths:
            score = sum(grid[x][y] for (x, y) in bob if (x, y) not in alice)
            if best_bob is None or score > best_bob:
                best_bob = score
        if best_alice is None or best_bob < best_alice:
            best_alice = best_bob
    return best_alice
