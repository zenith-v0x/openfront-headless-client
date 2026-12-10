"""Codec unit tests. Primitive hex expectations are copied from the clone's
tests/zbin/golden.test.ts at 5593bff (see tests/vectors/README.md)."""
import math
import struct

import pytest

from openfront_client import intents as I
from openfront_client.schemas import (
    CLIENT_INFO,
    create_game_wire_context,
    decode,
    decode_client_message,
    encode,
    encode_client_message,
)
from openfront_client.util import simple_hash
from openfront_client.zbin_codec import (
    Arr,
    Bool,
    F,
    I as Int,
    Lit,
    Obj,
    Opt,
    Str,
    U,
    ZbContext,
    ZbDecodeError,
    ZbEncodeError,
)


def hx(spec, v, ctx=None):
    return encode(spec, v, ctx).hex()


def test_golden_primitives():
    S = Obj((("a", Bool()), ("b", U()), ("c", Opt(Str())), ("d", Opt(U()))))
    # golden.test.ts uses nullable c; emulate with Null via spec below instead:
    from openfront_client.zbin_codec import Null
    S2 = Obj((("a", Bool()), ("b", U()), ("c", Null(Str())), ("d", Opt(U()))))
    assert hx(S2, {"a": True, "b": 300, "c": None}) == "03ac02"
    assert hx(S2, {"a": False, "b": 1, "c": "hi", "d": 7}) == "040102686907"
    Uo = Obj((("n", U()),))
    assert hx(Uo, {"n": 0}) == "00"
    assert hx(Uo, {"n": 127}) == "7f"
    assert hx(Uo, {"n": 128}) == "8001"
    assert hx(Uo, {"n": 16384}) == "808001"
    Io = Obj((("n", Int()),))
    assert hx(Io, {"n": 0}) == "00"
    assert hx(Io, {"n": -1}) == "01"
    assert hx(Io, {"n": 1}) == "02"
    assert hx(Io, {"n": -64}) == "7f"
    Fo = Obj((("f", F()),))
    assert hx(Fo, {"f": 1.0}) == "000000000000f03f"
    assert hx(Fo, {"f": -0.0}) == "0000000000000080"
    So = Obj((("s", Str()),))
    assert hx(So, {"s": ""}) == "00"
    assert hx(So, {"s": "hi"}) == "026869"
    assert hx(So, {"s": "ü"}) == "02c3bc"
    assert hx(So, {"s": "🎉"}) == "04f09f8e89"
    Ao = Obj((("xs", Arr(U())),))
    assert hx(Ao, {"xs": []}) == "00"
    assert hx(Ao, {"xs": [1, 2, 3]}) == "03010203"


def test_golden_clientinfo_header():
    v = {"clientID": "ab", "username": "Al", "clanTag": None, "levelBadge": 5}
    # username "Al" violates min-length 3 on strict decode; encode strict=False parity with golden (zb.object shape only, no zod parse in golden serialize)
    got = encode(CLIENT_INFO, v, None, strict=False).hex()
    assert got == "41" + "026162" + "02416c" + "05"
    v2 = {**v, "cardBackground": "bg"}
    assert encode(CLIENT_INFO, v2, None, strict=False).hex() == "c1" + "026162" + "02416c" + "05" + "026267"


def test_golden_spillover_header():
    shape = Obj(tuple((f"b{i}", Opt(Bool())) for i in range(10)))
    got = encode(shape, {"b0": True, "b9": True}).hex()
    assert got == "03000c"


def test_mapped_context():
    ctx = ZbContext().mapping("clientId").assign_all("clientId", ["aa", "bb"])
    spec = Obj((("id", __import__("openfront_client.zbin_codec", fromlist=["Mapped"]).Mapped()),))
    assert hx(spec, {"id": "aa"}, ctx) == "01"
    assert hx(spec, {"id": "bb"}, ctx) == "02"
    assert hx(spec, {"id": "zz"}, ctx) == "00027a7a"
    assert decode(spec, bytes.fromhex("02"), ctx) == {"id": "bb"}
    with pytest.raises(ZbDecodeError):
        decode(spec, bytes.fromhex("05"), ctx)  # unknown index 4
    with pytest.raises(ZbEncodeError):
        encode(spec, {"id": "aa"}, ZbContext())  # ctx without mapping


def test_context_seed_order_and_fingerprint():
    players = [{"clientID": "Ab3dEf7H"}, {"clientID": "Xy9Kw2Pq"}]
    ctx = create_game_wire_context(players)
    assert ctx.index_of("clientId", "Ab3dEf7H") == 0
    assert ctx.index_of("clientId", "Xy9Kw2Pq") == 1
    ctx2 = create_game_wire_context(list(reversed(players)))
    assert ctx.fingerprint("clientId") != ctx2.fingerprint("clientId")


def test_rejections():
    ping = encode_client_message({"type": "ping", "sentAt": 300})
    assert ping.hex() == "02ac02"
    with pytest.raises(ZbDecodeError):
        decode_client_message(ping + b"\x00")  # trailing bytes
    with pytest.raises(ZbDecodeError):
        decode_client_message(ping[:2])  # truncated varint
    with pytest.raises(ZbDecodeError):
        decode_client_message(bytes.fromhex("028000"))  # non-minimal varint for 0? sentAt bytes 80 00 -> non-minimal
    with pytest.raises(ZbDecodeError):
        decode_client_message(bytes.fromhex("63"))  # bad union tag 99
    with pytest.raises(ZbDecodeError):
        decode_client_message(b"")  # empty


def test_nonminimal_and_huge_counts():
    with pytest.raises(ZbDecodeError):
        decode(Arr(U()), bytes.fromhex("ffffffffffffffffff7f"))  # count huge > remaining
    with pytest.raises(ZbDecodeError):
        decode(Str(), bytes([3]) + b"\xff\xff\xff")  # invalid utf8


def test_float_bit_exact():
    for v in [0.1, -0.0, 1e308, 123456789.123456789]:
        b = encode(F(), v)
        assert struct.pack("<d", v) == b
        assert decode(F(), b) == v


def test_bigint_roundtrip():
    from openfront_client.zbin_codec import Big
    for v in [0, -1, 1, 2**70, -(2**70), 10**30]:
        assert decode(Big(), encode(Big(), v)) == v
    assert decode(Big(), encode(Big(), "12345")) == 12345
    with pytest.raises(ZbEncodeError):
        encode(Big(), 2**1100)


def test_simple_hash():
    # derived by hand from Util.ts: h=(h<<5)-h+code (int32), abs
    assert simple_hash("") == 0
    assert simple_hash("a") == 97
    assert simple_hash("ab") == 97 * 31 + 98
    assert simple_hash("aAb3dEf7H9") > 0
    # cross-check one value computed independently here
    h = 0
    for ch in "aAb3dEf7H9":
        h = ((h << 5) - h + ord(ch)) & 0xFFFFFFFF
        if h >= 0x80000000:
            h -= 0x100000000
    assert simple_hash("aAb3dEf7H9") == abs(h)


def test_intent_builders_validate_troops():
    assert I.attack("Ab3dEf7H", 10.5)["troops"] == 10.5
    with pytest.raises((ZbEncodeError, ValueError)):
        I.attack("Ab3dEf7H", float("nan"))
    with pytest.raises((ZbEncodeError, ValueError)):
        I.attack("Ab3dEf7H", -1)
    with pytest.raises((ZbEncodeError, ValueError)):
        I.boat_attack(float("inf"), 5)
    with pytest.raises((ZbEncodeError, ValueError)):
        I.emoji("AllPlayers", 60)
    with pytest.raises((ZbEncodeError, ValueError)):
        I.spawn(-1)
    m = {"type": "intent", "intent": I.spawn(42)}
    assert decode_client_message(encode_client_message(m))["intent"]["tile"] == 42


def test_troops_encode_rejected_by_codec():
    with pytest.raises((ZbEncodeError, ValueError)):
        encode_client_message({"type": "intent", "intent": {"type": "attack", "targetID": None, "troops": -5.0}})


def test_username_and_clan_validation_on_encode():
    base = {"type": "join", "token": "11111111-1111-4111-8111-111111111111",
            "gameID": "aAb3dEf7H9", "username": "Al", "clanTag": None, "turnstileToken": None}
    with pytest.raises((ZbEncodeError, ValueError)):
        encode_client_message(base)  # username too short (join min 3)
    bad_clan = {**base, "username": "Alice", "clanTag": "TOOLONGTAG"}
    with pytest.raises((ZbEncodeError, ValueError)):
        encode_client_message(bad_clan)
