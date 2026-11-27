def solution(north, south):
    # Harvester crosses at column k. Gleaner's best: either cross before k and
    # collect south[0..k-1], or cross after k and collect north[k+1..m-1].
    suffix_north = sum(north)
    prefix_south = 0
    best = None
    for k in range(len(north)):
        suffix_north -= north[k]  # now sum of north[k+1:]
        val = prefix_south if prefix_south > suffix_north else suffix_north
        if best is None or val < best:
            best = val
        prefix_south += south[k]
    return best
