def check(inputs, expected, got):
    a = inputs[0]
    return isinstance(got, int) and not isinstance(got, bool) and 0 <= got < len(a) and a[got] == max(a)
