"""Validator of p-0025: inputs = [forecasts].

Original constraints: 1 <= t <= 1000; every string s has exactly 10 characters, each '1', '0' or '?'.
One function call holds the whole original input, so t = len(forecasts).
"""
import re

MIN_T = 1
MAX_T = 1000
LENGTH = 10
_FORECAST = re.compile(r"[01?]{10}")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [forecasts] with forecasts a list")
    forecasts = inputs[0]
    if not MIN_T <= len(forecasts) <= MAX_T:
        raise ValueError("1 <= t <= 1000 (t = len(forecasts))")
    for s in forecasts:
        if type(s) is not str:
            raise ValueError("forecasts[i] must be a string")
        if len(s) != LENGTH:
            raise ValueError("forecasts[i] must have exactly 10 characters")
        if _FORECAST.fullmatch(s) is None:
            raise ValueError("forecasts[i] may only contain the characters '1', '0', '?'")
