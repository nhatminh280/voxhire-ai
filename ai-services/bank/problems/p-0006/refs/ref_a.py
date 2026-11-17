# converted from solutions/correct/032.py
def solution(runs: list[int]) -> int:
    # runs[0], runs[2], ... are runs of pushes; runs[1], runs[3], ... are runs of pops.
    # open_left: pushes not yet popped, counted from the last point where the stack went below every earlier level.
    # prev_levels: stack of [level, extra] for the levels where a pop run ended (strictly increasing upwards);
    # extra = number of earlier visits of that level that can still start a window ending at this level.
    count = 0
    open_left = 0
    prev_levels = []
    for i, c_i in enumerate(runs):
        if i % 2:
            count += min(c_i, open_left)
            open_left -= c_i
            while prev_levels:
                if prev_levels[-1][0] > open_left:
                    _, num = prev_levels.pop()
                    count += num
                else:
                    break
            if prev_levels and prev_levels[-1][0] == open_left:
                count += prev_levels[-1][1]
                prev_levels[-1][1] += 1
            else:
                prev_levels.append([open_left, 1])
            if open_left < 0:
                open_left = 0
                prev_levels = []
        else:
            open_left += c_i
    return count
