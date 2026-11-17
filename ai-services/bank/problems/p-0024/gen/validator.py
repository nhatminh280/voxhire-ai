MIN_TRACES, MAX_TRACES = 2, 200_000
MIN_PROBES, MAX_PROBES = 2, 300_000
SIDE = 1_000_000


def _traces(name: str, xs: object) -> set:
    if not isinstance(xs, list):
        raise ValueError(f"{name} must be a list of ints")
    if not MIN_TRACES <= len(xs) <= MAX_TRACES:
        raise ValueError(f"2 <= len({name}) <= 2*10^5")
    for v in xs:
        if type(v) is not int:
            raise ValueError(f"{name} must hold ints")
    if xs[0] != 0 or xs[-1] != SIDE:
        raise ValueError(f"{name}[0] = 0 and {name}[-1] = 10^6")
    for a, b in zip(xs, xs[1:]):
        if not a < b:
            raise ValueError(f"{name} must be strictly increasing")
    return set(xs)


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 3:
        raise ValueError("inputs must be [v_traces, h_traces, probes]")
    v_traces, h_traces, probes = inputs
    vs = _traces("v_traces", v_traces)
    hs = _traces("h_traces", h_traces)
    if not isinstance(probes, list) or not MIN_PROBES <= len(probes) <= MAX_PROBES:
        raise ValueError("probes must be a list with 2 <= len(probes) <= 3*10^5")
    seen = set()
    for p in probes:
        if not isinstance(p, list) or len(p) != 2 or type(p[0]) is not int or type(p[1]) is not int:
            raise ValueError("every probe must be [x, y] with int coordinates")
        x, y = p
        if not (0 <= x <= SIDE and 0 <= y <= SIDE):
            raise ValueError("0 <= x, y <= 10^6")
        if x not in vs and y not in hs:
            raise ValueError("every probe must lie on a trace (x in v_traces or y in h_traces)")
        key = x * (SIDE + 1) + y
        if key in seen:
            raise ValueError("all probes must be distinct")
        seen.add(key)
