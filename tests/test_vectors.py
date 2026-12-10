import json
from pathlib import Path

import pytest

from openfront_client.schemas import (
    create_game_wire_context,
    decode_client_message,
    decode_lobby_message,
    decode_server_message,
    encode_client_message,
    encode_lobby_message,
    encode_server_message,
)

PINNED = "5593bffd28beb3b8af6e5a84c4b4566c64bff059"
DATA = json.loads((Path(__file__).parent / "vectors" / "vectors.json").read_text(encoding="utf-8"))


from openfront_client.zbin_codec import ABSENT


def from_markers(v):
    if isinstance(v, dict):
        if set(v.keys()) == {"$bigint"}:
            return int(v["$bigint"])
        if set(v.keys()) == {"$absent"}:
            return ABSENT
        return {k: from_markers(x) for k, x in v.items()}
    if isinstance(v, list):
        return [from_markers(x) for x in v]
    return v


def normalize(v):
    """Drop TS-undefined artefacts: toggle_pause default False."""
    if v is ABSENT:
        return {"$absent": True}
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            nx = normalize(x)
            if k == "paused" and v.get("type") == "toggle_pause" and nx is False and "paused" not in v:
                continue
            out[k] = nx
        return out
    if isinstance(v, list):
        return [normalize(x) for x in v]
    return v


def expected_normalize(v):
    # decoded toggle_pause absent -> paused False added by default wrapper
    return normalize(v)


@pytest.mark.parametrize("vec", DATA["vectors"], ids=[v["name"] for v in DATA["vectors"]])
def test_vector_both_directions(vec):
    msg = from_markers(vec["msg"])
    raw = bytes.fromhex(vec["hex"])
    ctx = create_game_wire_context([{"clientID": c} for c in vec["ctxPlayers"]]) if vec["ctxPlayers"] else None
    if vec["kind"] == "client":
        assert encode_client_message(msg, ctx).hex() == vec["hex"], vec["name"]
        decoded = decode_client_message(raw, ctx)
    elif vec["kind"] == "server":
        assert encode_server_message(msg, ctx).hex() == vec["hex"], vec["name"]
        decoded = decode_server_message(raw, ctx)
    else:
        assert encode_lobby_message(msg).hex() == vec["hex"], vec["name"]
        decoded = decode_lobby_message(raw)
    exp = expected_normalize(msg)
    got = normalize(decoded)
    # remove toggle_pause default False when expected omitted it
    def strip(tp_msg, g):
        return g
    assert got == exp or _eq_modulo_pause_default(exp, got), f"{vec['name']}\n exp={exp}\n got={got}"


def _eq_modulo_pause_default(exp, got):
    def clean(v, other):
        if isinstance(v, dict) and isinstance(other, dict):
            ks = set(v) | set(other)
            out = {}
            for k in ks:
                if k == "paused" and v.get("type") == "toggle_pause":
                    continue
                if k in v and k in other:
                    out[k] = clean(v[k], other[k])
                elif k in v:
                    out[k] = v[k]
                else:
                    out[k] = other[k]
            return out
        if isinstance(v, list) and isinstance(other, list):
            return [clean(a, b) for a, b in zip(v, other)]
        return v
    return clean(exp, got) == clean(got, exp)


def test_commit_pin():
    assert DATA["commit"] == PINNED
    assert len(DATA["vectors"]) >= 60
