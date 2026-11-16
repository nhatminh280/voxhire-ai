MAX_N = 2000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [a]")
    a = inputs[0]
    if not 1 <= len(a) <= MAX_N:
        raise ValueError("1 <= n <= 2000")
    for x in a:
        if type(x) is not int or abs(x) > MAX_V:
            raise ValueError("a[i] must be an int with |a[i]| <= 10^9")
