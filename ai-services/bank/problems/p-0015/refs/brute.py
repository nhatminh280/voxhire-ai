# brute: enumerate all 2^n role assignments, keep those where every claim's truth matches the speaker's role, return max imposter count or -1
from itertools import product


def solution(n: int, broken_claims: list[list[int]], healthy_claims: list[list[int]]) -> int:
    best = -1
    # role[p] is True when player p (1-based) is an imposter (broken)
    for roles in product((False, True), repeat=n):
        role = (None,) + roles
        valid = True
        for i, j in broken_claims:
            # i says "j is imposter"; claim is true iff j is imposter
            claim_true = role[j]
            speaker_truthful = not role[i]
            if claim_true != speaker_truthful:
                valid = False
                break
        if valid:
            for i, j in healthy_claims:
                # i says "j is crewmate"; claim is true iff j is crewmate
                claim_true = not role[j]
                speaker_truthful = not role[i]
                if claim_true != speaker_truthful:
                    valid = False
                    break
        if valid:
            best = max(best, sum(roles))
    return best
