"""Validator of p-0004: inputs = [flowers].

Original constraints: 1 <= t <= 1000; every test case is one non-empty string of lowercase Latin letters whose length
does not exceed 50. One function call is one original test case (there is no t in the function form).
"""
import re

MIN_LEN = 1
MAX_LEN = 50
_WORD = re.compile(r"[a-z]+")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [flowers]")
    s = inputs[0]
    if type(s) is not str:
        raise ValueError("flowers must be a string")
    if not MIN_LEN <= len(s) <= MAX_LEN:
        raise ValueError("1 <= len(flowers) <= 50 (the string is non-empty and has at most 50 characters)")
    if _WORD.fullmatch(s) is None:
        raise ValueError("flowers may only contain lowercase Latin letters 'a'..'z'")
