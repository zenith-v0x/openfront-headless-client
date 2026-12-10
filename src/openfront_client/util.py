"""Port of simpleHash from packages/engine-lib/src/Util.ts (exact).

JS: hash = (hash << 5) - hash + char; hash &= hash  (ToInt32 each step)
char is a UTF-16 code unit. Return Math.abs(hash).
"""
from __future__ import annotations


def _to_int32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x


def simple_hash(s: str) -> int:
    h = 0
    raw = s.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(raw), 2):
        cu = raw[i] | (raw[i + 1] << 8)
        h = _to_int32((h << 5) - h + cu)
    return abs(h)  # Math.abs(-2^31) == 2^31 in JS; Python abs matches


def short_commit(commit: str) -> str:
    return commit.lower()[:7]


import re

_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$", re.I)


def is_commit_like(v: str) -> bool:
    return bool(_COMMIT_RE.match(v)) if isinstance(v, str) else False


def commits_match(a: str, b: str) -> bool:
    if not is_commit_like(a) or not is_commit_like(b):
        return a == b
    x, y = a.lower(), b.lower()
    return y.startswith(x) if len(x) <= len(y) else x.startswith(y)


def version_matches(own_commit: str, server_version: str) -> bool:
    """Mirrors ServerList.ts: non-commit labels (DEV, desktop) match anything."""
    if not is_commit_like(own_commit):
        return True
    return commits_match(own_commit, server_version)
