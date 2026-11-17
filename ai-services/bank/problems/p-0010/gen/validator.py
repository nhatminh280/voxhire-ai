MIN_N = 3
MAX_N = 100


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [left, right]")
    left, right = inputs
    if not isinstance(left, str) or not isinstance(right, str):
        raise ValueError("left and right must be strings")
    n = len(left)
    if len(right) != n:
        raise ValueError("len(left) == len(right) == n")
    if not MIN_N <= n <= MAX_N:
        raise ValueError("3 <= n <= 100")
    if set(left) - {"0", "1"} or set(right) - {"0", "1"}:
        raise ValueError("every character must be '0' or '1'")
    if left[0] != "0":
        raise ValueError("start plank left[0] must be '0'")
    if right[n - 1] != "0":
        raise ValueError("goal plank right[n-1] must be '0'")
