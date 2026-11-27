"""Validator of p-0018: inputs = [layout]; n = len(layout), m = len(layout[i]); 1 <= n, m <= 10^6, n*m <= 10^6;
every row has length m; cells are '.', '#' or 'C'; exactly one 'C' in the whole layout."""
MAX_SIDE = 10**6
MAX_CELLS = 10**6
ALLOWED = frozenset(".#C")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [layout]")
    layout = inputs[0]
    if not isinstance(layout, list) or not all(isinstance(row, str) for row in layout):
        raise ValueError("layout must be a list of strings")
    n = len(layout)
    if not 1 <= n <= MAX_SIDE:
        raise ValueError("1 <= n <= 10^6")
    m = len(layout[0])
    if not 1 <= m <= MAX_SIDE:
        raise ValueError("1 <= m <= 10^6")
    if n * m > MAX_CELLS:
        raise ValueError("n*m <= 10^6")
    stations = 0
    for row in layout:
        if len(row) != m:
            raise ValueError("every row must have the same length m")
        if not set(row) <= ALLOWED:
            raise ValueError("cells must be '.', '#' or 'C'")
        stations += row.count("C")
    if stations != 1:
        raise ValueError("the layout must contain exactly one 'C'")
