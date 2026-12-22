"""Deterministic test pattern, generated identically by the firmware (in C) and the host.

Byte i of the data for record `counter`, all arithmetic modulo 2**32:

    x = counter*0x9E3779B1 + i*0x85EBCA6B + 0x165667B1
    x ^= x >> 15;  x *= 0x2C1B3C6D
    x ^= x >> 12;  x *= 0x297A2D39
    x ^= x >> 15;  byte = x & 0xFF
"""

from functools import lru_cache

import numpy as np

_MASK = np.uint64(0xFFFFFFFF)


@lru_cache(maxsize=16)
def _index_term(n: int) -> np.ndarray:
    term = (np.arange(n, dtype=np.uint64) * np.uint64(0x85EBCA6B)) & _MASK
    term.setflags(write=False)
    return term


def pattern_bytes(counter: int, n: int) -> bytes:
    base = (np.uint64(counter & 0xFFFFFFFF) * np.uint64(0x9E3779B1) + np.uint64(0x165667B1)) & _MASK
    x = (_index_term(n) + base) & _MASK
    x ^= x >> np.uint64(15)
    x = (x * np.uint64(0x2C1B3C6D)) & _MASK
    x ^= x >> np.uint64(12)
    x = (x * np.uint64(0x297A2D39)) & _MASK
    x ^= x >> np.uint64(15)
    return (x & np.uint64(0xFF)).astype(np.uint8).tobytes()
