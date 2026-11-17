def solution(runs: list[int]) -> int:
    # Walk of prefix heights; stack of [lo, hi, cnt]: heights lo..hi each have
    # cnt still-valid earlier positions (no lower point since). Increasing heights.
    stack = [[0, 0, 1]]
    h = 0
    ans = 0
    for i, k in enumerate(runs):
        if i % 2 == 0:
            stack.append([h + 1, h + k, 1])
            h += k
        else:
            target = h - k
            top_h = h - 1
            while stack and stack[-1][0] > target:
                lo, hi, c = stack.pop()
                if lo <= top_h:
                    ans += c * (min(hi, top_h) - lo + 1)
            if stack and stack[-1][1] >= target:
                lo, hi, c = stack.pop()
                ans += c * (min(hi, top_h) - target + 1)
                if lo < target:
                    stack.append([lo, target - 1, c])
                stack.append([target, target, c + 1])
            else:
                stack.append([target, target, 1])
            h = target
    return ans
