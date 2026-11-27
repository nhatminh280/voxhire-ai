import sys


def main():
    data = sys.stdin.read().split()
    t = int(data[0])
    pos = 1
    out = []
    for _ in range(t):
        n = int(data[pos])
        pos += 1
        best = cur = int(data[pos])
        for x in map(int, data[pos + 1 : pos + n]):
            cur = max(x, cur + x)
            best = max(best, cur)
        pos += n
        out.append(str(best))
    print("\n".join(out))


main()
