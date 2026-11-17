# brute: literal simulation — append on type 1, scan the whole array and replace every x by y on type 2
def solution(log: list[list[int]]) -> list[int]:
    a = []
    for entry in log:
        if entry[0] == 1:
            a.append(int(entry[1]))
        else:
            x, y = int(entry[1]), int(entry[2])
            for i in range(len(a)):
                if a[i] == x:
                    a[i] = y
    return a
