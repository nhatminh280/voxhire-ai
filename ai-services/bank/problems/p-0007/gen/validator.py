"""Validator of p-0007: inputs = [aisle, picks].

Original constraints: 1 <= t <= 1000; the keyboard is a string of length 26 in which every letter 'a'..'z' appears exactly
once; the word s has length 1..50 and consists of lowercase Latin letters. One function call is one original test case
(aisle = keyboard, picks = s), so t does not exist in the function form.
"""
import re

ALPHABET = "abcdefghijklmnopqrstuvwxyz"
MIN_LEN = 1
MAX_LEN = 50
_WORD = re.compile(r"[a-z]+")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [aisle, picks]")
    aisle, picks = inputs
    if type(aisle) is not str:
        raise ValueError("aisle must be a string")
    if len(aisle) != 26:
        raise ValueError("len(aisle) == 26")
    if "".join(sorted(aisle)) != ALPHABET:
        raise ValueError("aisle must contain every letter 'a'..'z' exactly once")
    if type(picks) is not str:
        raise ValueError("picks must be a string")
    if not MIN_LEN <= len(picks) <= MAX_LEN:
        raise ValueError("1 <= len(picks) <= 50")
    if _WORD.fullmatch(picks) is None:
        raise ValueError("picks may only contain the lowercase letters 'a'..'z'")
