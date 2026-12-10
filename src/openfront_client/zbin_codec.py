"""Pure-Python port of packages/zbin (zb.ts / bytes.ts / context.ts).

Wire layout mirrors the TS codec exactly:
- object fields in declaration order behind an LSB-first presence-bit header
  (presence bit for optional/default, null bit for nullable, value bit for
  booleans; literals cost zero body bytes), spilling to >1 byte when needed
- discriminated/untagged unions: varint ordinal tag
- zb.uint LEB128 (non-minimal rejected on decode), zb.int zigzag,
  zb.float float64 LE, zb.bigint zigzag LEB128 up to 1024 bits
- strings: varint byte-length + strict UTF-8
- zb.mapped: varint(index+1), 0 escapes to inline string
- arrays/records: varint count + items; per-message element budget 2^20
- zb.json: length-prefixed JSON (JS JSON.stringify semantics approx.)
- zb.stamped: tag + extras object + variant object

Decode validates schema constraints (ranges/regex/lengths) like
ZbSchema.parseBytes; pass strict=False for decodeBytesUnvalidated parity.
"""
from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import dataclass, field

MAX_SAFE = 2**53 - 1
MAX_INT_MAGNITUDE = 2**52 - 1
MAX_BIGINT_BITS = 1024
MAX_DECODE_ITEMS = 1 << 20
MAX_DECODE_DEPTH = 64
MAX_MAPPING_SIZE = 65535


class ZbEncodeError(ValueError):
    pass


class ZbDecodeError(ValueError):
    pass


class _Absent:
    def __repr__(self):
        return "<absent>"


ABSENT = _Absent()


# --------------------------------------------------------------------------
# Spec DSL
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class U:
    min: int | None = None
    max: int | None = None


@dataclass(frozen=True)
class I:
    min: int | None = None
    max: int | None = None


@dataclass(frozen=True)
class F:
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class Big:
    pass


@dataclass(frozen=True)
class Str:
    min: int | None = None
    max: int | None = None
    pattern: str | None = None


@dataclass(frozen=True)
class Bool:
    pass


@dataclass(frozen=True)
class Lit:
    value: object


@dataclass(frozen=True)
class EnumOf:
    values: tuple


@dataclass(frozen=True)
class Mapped:
    pattern: str | None = None


@dataclass(frozen=True)
class Json:
    pass


@dataclass(frozen=True)
class Arr:
    elem: object


@dataclass(frozen=True)
class Rec:
    key: object  # Str or EnumOf
    val: object


@dataclass(frozen=True)
class Tup:
    items: tuple
    rest: object = None


@dataclass(frozen=True)
class Obj:
    fields: tuple  # tuple[(name, spec)]


@dataclass(frozen=True)
class DUnion:
    disc: str
    variants: tuple  # tuple[Obj]


@dataclass(frozen=True)
class UUnion:
    variants: tuple  # tuple[spec]
    select: object = None  # callable(value)->int, or None = first-match


@dataclass(frozen=True)
class Stamped:
    union: DUnion
    extra: Obj


@dataclass(frozen=True)
class Opt:
    inner: object


@dataclass(frozen=True)
class Null:
    inner: object


@dataclass(frozen=True)
class Default:
    inner: object
    value: object


@dataclass(frozen=True)
class Lazy:
    inner: object  # spec (resolved lazily by callers via registry objects)


def unwrap(spec):
    """Mirror TS unwrap(): returns (inner, optional_like, nullable, default|ABSENT)."""
    optional_like = False
    nullable = False
    default = ABSENT
    s = spec
    while True:
        if isinstance(s, Opt):
            optional_like = True
            s = s.inner
        elif isinstance(s, Null):
            nullable = True
            s = s.inner
        elif isinstance(s, Default):
            optional_like = True
            default = s.value
            s = s.inner
        else:
            return s, optional_like, nullable, default


def min_bytes(spec) -> int:
    if isinstance(spec, (Opt, Null, Default)):
        return 1
    if isinstance(spec, (U, I, Big, Str, Mapped, Json, EnumOf)):
        return 1
    if isinstance(spec, Bool):
        return 1
    if isinstance(spec, F):
        return 8
    if isinstance(spec, Lit):
        return 0
    if isinstance(spec, (Arr, Rec)):
        return 1
    if isinstance(spec, Lazy):
        return 0
    if isinstance(spec, Tup):
        n = sum(min_bytes(i) for i in spec.items)
        return n + (1 if spec.rest is not None else 0)
    if isinstance(spec, Obj):
        plans, bits = _field_plans(spec)
        n = (bits + 7) // 8
        for mode, _spec, opt_like, _nullable, _default, _pb, _nb, _vb, _key, _inner in plans:
            if mode == "body" and not opt_like:
                n += min_bytes(_spec)
        return n
    if isinstance(spec, (DUnion, UUnion)):
        return 1 + min((min_bytes(v) for v in spec.variants), default=0)
    if isinstance(spec, Stamped):
        return 1 + min_bytes(spec.extra) + min(
            (min_bytes(v) for v in spec.union.variants), default=0
        )
    raise ZbEncodeError(f"unknown spec {spec!r}")


def _field_plans(obj: Obj):
    """Mirror objectCodec plan allocation: bits per field in declaration
    order (presence, null, bool-value)."""
    plans = []
    bits = 0
    for key, fspec in obj.fields:
        inner, opt_like, nullable, default = unwrap(fspec)
        if isinstance(inner, Bool):
            mode, codec = "bool", None
        elif isinstance(inner, Lit):
            mode, codec = "const", None
        else:
            mode, codec = "body", inner
        pb = bits if opt_like else -1
        bits += 1 if opt_like else 0
        nb = bits if nullable else -1
        bits += 1 if nullable else 0
        vb = bits if mode == "bool" else -1
        bits += 1 if mode == "bool" else 0
        plans.append((mode, codec, opt_like, nullable, default, pb, nb, vb, key, inner))
    return plans, bits


# --------------------------------------------------------------------------
# Context (dictionary of mapped names)
# --------------------------------------------------------------------------
class ZbContext:
    def __init__(self):
        self._tables = {}  # name -> [max, list(values), dict(value->idx)]

    def mapping(self, name, max_size=MAX_MAPPING_SIZE):
        if not (1 <= max_size <= MAX_MAPPING_SIZE):
            raise ValueError("mapping max out of range")
        if name in self._tables:
            raise ValueError(f"mapping {name!r} already declared")
        self._tables[name] = [max_size, [], {}]
        return self

    def assign(self, name, value):
        t = self._table(name)
        existing = t[2].get(value)
        if existing is not None:
            return existing
        if len(t[1]) >= t[0]:
            return -1
        idx = len(t[1])
        t[1].append(value)
        t[2][value] = idx
        return idx

    def assign_all(self, name, values):
        for v in values:
            self.assign(name, v)
        return self

    def has_mapping(self, name):
        return name in self._tables

    def index_of(self, name, value):
        t = self._tables.get(name)
        return None if t is None else t[2].get(value)

    def value_at(self, name, index):
        t = self._tables.get(name)
        if t is None or index >= len(t[1]):
            return None
        return t[1][index]

    def size(self, name):
        return len(self._table(name)[1])

    def fingerprint(self, name):
        h = 0x811C9DC5
        for v in self._table(name)[1]:
            raw = v.encode("utf-16-le", "surrogatepass")  # JS charCodeAt units
            for i in range(0, len(raw), 2):
                h ^= raw[i] | (raw[i + 1] << 8)
                h = (h * 0x01000193) & 0xFFFFFFFF
            h ^= 0xFF
            h = (h * 0x01000193) & 0xFFFFFFFF
        return h

    def _table(self, name):
        try:
            return self._tables[name]
        except KeyError:
            raise ValueError(f"mapping {name!r} not declared") from None


# --------------------------------------------------------------------------
# Writer
# --------------------------------------------------------------------------
class ByteWriter:
    def __init__(self):
        self.buf = bytearray()

    def finish(self):
        return bytes(self.buf)

    def u8(self, b):
        self.buf.append(b & 0xFF)

    def reserve(self, n):
        at = len(self.buf)
        self.buf.extend(b"\x00" * n)
        return at

    def or_u8(self, offset, mask):
        self.buf[offset] |= mask

    def uint(self, n):
        if isinstance(n, bool) or not isinstance(n, int) or n < 0 or n > MAX_SAFE:
            raise ZbEncodeError(f"not an encodable unsigned integer: {n!r}")
        while n >= 0x80:
            self.u8((n % 0x80) + 0x80)
            n //= 0x80
        self.u8(n)

    def int(self, n):
        if isinstance(n, bool) or not isinstance(n, int):
            raise ZbEncodeError(f"not an encodable integer: {n!r}")
        if n > MAX_INT_MAGNITUDE or n < -MAX_INT_MAGNITUDE - 1:
            raise ZbEncodeError(f"integer {n} outside +/-2^52")
        self.uint(-2 * n - 1 if n < 0 else 2 * n)

    def f64(self, n):
        self.buf.extend(struct.pack("<d", float(n)))

    def bigint(self, n):
        n = _to_bigint(n)
        u = -2 * n - 1 if n < 0 else 2 * n
        if u >> MAX_BIGINT_BITS:
            raise ZbEncodeError("bigint exceeds 1024-bit wire limit")
        while u >= 0x80:
            self.u8(int(u & 0x7F) | 0x80)
            u >>= 7
        self.u8(int(u))

    def str(self, s):
        if not isinstance(s, str):
            raise ZbEncodeError(f"not an encodable string: {s!r}")
        b = s.encode("utf-8")
        self.uint(len(b))
        self.buf.extend(b)


def _to_bigint(v):
    if isinstance(v, bool):
        raise ZbEncodeError(f"not a bigint-valued stat: {v!r}")
    if isinstance(v, int):
        return v
    if v is None:
        return 0
    if isinstance(v, str) and re.fullmatch(r"-?\d+", v):
        return int(v)
    raise ZbEncodeError(f"not a bigint-valued stat: {v!r}")


# --------------------------------------------------------------------------
# Reader
# --------------------------------------------------------------------------
class ByteReader:
    def __init__(self, data: bytes):
        self.buf = bytes(data)
        self.pos = 0
        self.items = 0
        self.depth = 0

    @property
    def remaining(self):
        return len(self.buf) - self.pos

    def need(self, n):
        if self.pos + n > len(self.buf):
            raise ZbDecodeError("unexpected end of input")

    def u8(self):
        self.need(1)
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def read_bytes(self, n):
        self.need(n)
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def uint(self):
        result = 0
        mult = 1
        while True:
            b = self.u8()
            result += (b & 0x7F) * mult
            if (b & 0x80) == 0:
                if b == 0 and mult != 1:
                    raise ZbDecodeError("non-minimal varint encoding")
                break
            mult *= 0x80
            if mult > MAX_SAFE:
                raise ZbDecodeError("varint too large")
        if result > MAX_SAFE:
            raise ZbDecodeError("varint too large")
        return result

    def int(self):
        u = self.uint()
        return u // 2 if u % 2 == 0 else -(u + 1) // 2

    def f64(self):
        self.need(8)
        v = struct.unpack_from("<d", self.buf, self.pos)[0]
        self.pos += 8
        return v

    def bigint(self):
        result = 0
        shift = 0
        while True:
            b = self.u8()
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                if b == 0 and shift != 0:
                    raise ZbDecodeError("non-minimal varint encoding")
                break
            shift += 7
            if shift > MAX_BIGINT_BITS + 7:
                raise ZbDecodeError("bigint varint too large")
        if result >> (MAX_BIGINT_BITS + 1):
            raise ZbDecodeError("bigint varint too large")
        return result // 2 if result % 2 == 0 else -(result + 1) // 2

    def str(self):
        ln = self.uint()
        self.need(ln)
        raw = self.buf[self.pos : self.pos + ln]
        self.pos += ln
        try:
            return raw.decode("utf-8", "strict")
        except UnicodeDecodeError as e:
            raise ZbDecodeError("invalid UTF-8 in string") from e

    def expect_end(self):
        if self.remaining:
            raise ZbDecodeError(f"{self.remaining} trailing byte(s) after value")

    def take_items(self, n, path):
        self.items += n
        if self.items > MAX_DECODE_ITEMS:
            raise ZbDecodeError(f"{path}: decoded element budget exceeded")


# --------------------------------------------------------------------------
# Validation helpers (zod .min/.max/.regex parity, encode + strict decode)
# --------------------------------------------------------------------------
def _utf16_len(s):
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _check_str(spec: Str, v, path, strict):
    if not strict:
        return
    if spec.min is not None and _utf16_len(v) < spec.min:
        raise ZbDecodeError(f"{path}: string shorter than min {spec.min}")
    if spec.max is not None and _utf16_len(v) > spec.max:
        raise ZbDecodeError(f"{path}: string longer than max {spec.max}")
    if spec.pattern is not None and not re.search(spec.pattern, v):
        raise ZbDecodeError(f"{path}: string does not match {spec.pattern!r}: {v!r}")


def _check_num(spec, v, path, strict):
    if not strict:
        return
    if isinstance(spec, F) and isinstance(v, float) and math.isnan(v):
        raise ZbDecodeError(f"{path}: NaN not allowed")
    lo = getattr(spec, "min", None)
    hi = getattr(spec, "max", None)
    if lo is not None and v < lo:
        raise ZbDecodeError(f"{path}: {v} < min {lo}")
    if hi is not None and v > hi:
        raise ZbDecodeError(f"{path}: {v} > max {hi}")


MAPPED_NAME = "clientId"


def js_json_dumps(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _drop_proto(v):
    if isinstance(v, dict):
        return {k: _drop_proto(x) for k, x in v.items() if k != "__proto__"}
    if isinstance(v, list):
        return [_drop_proto(x) for x in v]
    return v


# --------------------------------------------------------------------------
# Generic encode/decode over spec
# --------------------------------------------------------------------------
def encode(spec, value, ctx=None, _w=None, _path="$", strict=True):
    w = _w if _w is not None else ByteWriter()
    _enc(spec, value, w, ctx, _path, strict)
    return w.finish() if _w is None else None


def decode(spec, data, ctx=None, strict=True):
    r = ByteReader(data)
    v = _dec(spec, r, ctx, "$", strict)
    r.expect_end()
    return v


def _enc(spec, v, w: ByteWriter, ctx, path, strict):
    if isinstance(spec, Lazy):
        _enc(spec.inner, v, w, ctx, path, strict)
        return
    if isinstance(spec, (Opt, Null, Default)):
        # standalone presence codec: flag byte 0/1/2
        inner, opt_like, nullable, _d = unwrap(spec)
        if v is ABSENT:
            if not opt_like:
                raise ZbEncodeError(f"{path}: missing value")
            w.u8(0)
        elif v is None:
            if not nullable:
                raise ZbEncodeError(f"{path}: unexpected null")
            w.u8(1)
        else:
            w.u8(2)
            _enc(inner, v, w, ctx, path, strict)
        return
    if isinstance(spec, U):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ZbEncodeError(f"{path}: expected uint, got {v!r}")
        if strict:
            _check_num(spec, v, path, True)
        w.uint(v)
        return
    if isinstance(spec, I):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ZbEncodeError(f"{path}: expected int, got {v!r}")
        if strict:
            _check_num(spec, v, path, True)
        w.int(v)
        return
    if isinstance(spec, F):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ZbEncodeError(f"{path}: expected float, got {v!r}")
        fv = float(v)
        if math.isnan(fv):
            raise ZbEncodeError(f"{path}: NaN not encodable")
        if strict:
            _check_num(spec, fv, path, True)
        w.f64(fv)
        return
    if isinstance(spec, Big):
        w.bigint(_to_bigint(v))
        return
    if isinstance(spec, Str):
        if not isinstance(v, str):
            raise ZbEncodeError(f"{path}: expected string, got {v!r}")
        if strict:
            _check_str(spec, v, path, True)
        w.str(v)
        return
    if isinstance(spec, Bool):
        if not isinstance(v, bool):
            raise ZbEncodeError(f"{path}: expected boolean, got {v!r}")
        w.u8(1 if v else 0)
        return
    if isinstance(spec, Lit):
        if v != spec.value:
            raise ZbEncodeError(f"{path}: expected literal {spec.value!r}, got {v!r}")
        return
    if isinstance(spec, EnumOf):
        try:
            idx = spec.values.index(v)
        except ValueError:
            raise ZbEncodeError(f"{path}: value {v!r} is not a member") from None
        w.uint(idx)
        return
    if isinstance(spec, Mapped):
        if not isinstance(v, str):
            raise ZbEncodeError(f"{path}: expected mapped string, got {v!r}")
        if strict:
            _check_str(Str(pattern=spec.pattern), v, path, True)
        if ctx is not None and not ctx.has_mapping(MAPPED_NAME):
            raise ZbEncodeError(f'{path}: no such mapping declared on this context')
        idx = ctx.index_of(MAPPED_NAME, v) if ctx is not None else None
        if idx is not None:
            w.uint(idx + 1)
        else:
            w.u8(0)
            w.str(v)
        return
    if isinstance(spec, Json):
        try:
            s = js_json_dumps(v)
        except (TypeError, ValueError) as e:
            raise ZbEncodeError("value is not JSON-serializable") from e
        w.str(s)
        return
    if isinstance(spec, Arr):
        if not isinstance(v, (list, tuple)):
            raise ZbEncodeError(f"{path}: expected an array")
        _write_count(w, len(v), path)
        for item in v:
            _enc(spec.elem, item, w, ctx, path, strict)
        return
    if isinstance(spec, Rec):
        if not isinstance(v, dict):
            raise ZbEncodeError(f"{path}: expected an object")
        _write_count(w, len(v), path)
        for k, val in v.items():
            _enc(spec.key, k, w, ctx, path, strict)
            _enc(spec.val, val, w, ctx, path, strict)
        return
    if isinstance(spec, Tup):
        if not isinstance(v, (list, tuple)):
            raise ZbEncodeError(f"{path}: expected a tuple")
        arity = len(spec.items)
        if spec.rest is None and len(v) != arity:
            raise ZbEncodeError(f"{path}: expected {arity} tuple elements, got {len(v)}")
        if spec.rest is not None and len(v) < arity:
            raise ZbEncodeError(f"{path}: expected at least {arity} tuple elements, got {len(v)}")
        for i, ispec in enumerate(spec.items):
            _enc(ispec, v[i], w, ctx, path, strict)
        if spec.rest is not None:
            _write_count(w, len(v) - arity, path)
            for item in v[arity:]:
                _enc(spec.rest, item, w, ctx, path, strict)
        return
    if isinstance(spec, Obj):
        _enc_obj(spec, v, w, ctx, path, strict)
        return
    if isinstance(spec, DUnion):
        idx = None
        for i, variant in enumerate(spec.variants):
            lit = dict(variant.fields).get(spec.disc)
            if isinstance(unwrap(lit)[0], Lit) and unwrap(lit)[0].value == (v.get(spec.disc) if isinstance(v, dict) else None):
                idx = i
                break
        if idx is None:
            raise ZbEncodeError(f"{path}: no variant for {spec.disc}={ (v.get(spec.disc) if isinstance(v, dict) else v)!r}")
        w.uint(idx)
        _enc_obj(spec.variants[idx], v, w, ctx, path, strict)
        return
    if isinstance(spec, UUnion):
        if spec.select is not None:
            idx = spec.select(v)
            if not isinstance(idx, int) or not (0 <= idx < len(spec.variants)):
                raise ZbEncodeError(f"{path}: select returned invalid index {idx}")
        else:
            idx = _first_match(spec.variants, v, path)
            if idx is None:
                raise ZbEncodeError(f"{path}: value matches no union variant")
        w.uint(idx)
        _enc(spec.variants[idx], v, w, ctx, path, strict)
        return
    if isinstance(spec, Stamped):
        idx = None
        for i, variant in enumerate(spec.union.variants):
            lit = unwrap(dict(variant.fields).get(spec.union.disc))[0]
            if isinstance(lit, Lit) and isinstance(v, dict) and lit.value == v.get(spec.union.disc):
                idx = i
                break
        if idx is None:
            raise ZbEncodeError(f"{path}: no variant for {spec.union.disc}")
        w.uint(idx)
        _enc_obj(spec.extra, v, w, ctx, path, strict)
        _enc_obj(spec.union.variants[idx], v, w, ctx, path, strict)
        return
    raise ZbEncodeError(f"{path}: unknown spec {spec!r}")


def _first_match(variants, v, path):
    for i, var in enumerate(variants):
        try:
            _validate_only(var, v, path)
            return i
        except Exception:
            continue
    return None


def _validate_only(spec, v, path):
    """Raise if v does not match spec (zod safeParse equivalent, shallow-deep)."""
    inner, opt_like, nullable, _d = unwrap(spec)
    if v is None:
        if nullable:
            return
        raise ZbEncodeError("null")
    if isinstance(inner, Lit):
        if v != inner.value:
            raise ZbEncodeError("literal mismatch")
        return
    if isinstance(inner, EnumOf):
        if v not in inner.values:
            raise ZbEncodeError("enum mismatch")
        return
    if isinstance(inner, Tup):
        if not isinstance(v, (list, tuple)) or not v:
            raise ZbEncodeError("tuple mismatch")
        if v[0] != inner.items[0].value:  # first item is the literal tag
            raise ZbEncodeError("tuple tag mismatch")
        return
    if isinstance(inner, (Str, Mapped)):
        if not isinstance(v, str):
            raise ZbEncodeError("string mismatch")
        return
    if isinstance(inner, (U, I, F)):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ZbEncodeError("number mismatch")
        return
    if isinstance(inner, Obj):
        if not isinstance(v, dict):
            raise ZbEncodeError("object mismatch")
        return
    raise ZbEncodeError("unsupported")


def _write_count(w, n, path):
    if n > MAX_DECODE_ITEMS:
        raise ZbEncodeError(f"{path}: {n} elements exceeds decode cap")
    w.uint(n)


def _enc_obj(spec: Obj, v, w: ByteWriter, ctx, path, strict):
    if not isinstance(v, dict):
        raise ZbEncodeError(f"{path}: expected an object, got {v!r}")
    plans, bits = _field_plans(spec)
    header_bytes = (bits + 7) // 8
    base = w.reserve(header_bytes)
    for mode, codec, opt_like, nullable, _default, pb, nb, vb, key, inner in plans:
        value = v.get(key, ABSENT)
        if value is ABSENT:
            if not opt_like:
                raise ZbEncodeError(f"{path}.{key}: missing required field")
            continue
        if pb >= 0:
            w.or_u8(base + (pb >> 3), 1 << (pb & 7))
        if value is None:
            if not nullable:
                raise ZbEncodeError(f"{path}.{key}: unexpected null")
            w.or_u8(base + (nb >> 3), 1 << (nb & 7))
            continue
        if mode == "bool":
            if not isinstance(value, bool):
                raise ZbEncodeError(f"{path}.{key}: expected a boolean")
            if value:
                w.or_u8(base + (vb >> 3), 1 << (vb & 7))
        elif mode == "const":
            if value != inner.value:
                raise ZbEncodeError(f"{path}.{key}: expected literal {inner.value!r}, got {value!r}")
        else:
            _enc(codec, value, w, ctx, f"{path}.{key}", strict)


def _dec(spec, r: ByteReader, ctx, path, strict):
    if isinstance(spec, Lazy):
        r.depth += 1
        try:
            if r.depth > MAX_DECODE_DEPTH:
                raise ZbDecodeError(f"{path}: nesting deeper than {MAX_DECODE_DEPTH}")
            return _dec(spec.inner, r, ctx, path, strict)
        finally:
            r.depth -= 1
    if isinstance(spec, (Opt, Null, Default)):
        inner, opt_like, nullable, default = unwrap(spec)
        flag = r.u8()
        if flag == 0:
            if not opt_like:
                raise ZbDecodeError(f"{path}: absent flag for a required value")
            return default if default is not ABSENT else ABSENT
        if flag == 1:
            if not nullable:
                raise ZbDecodeError(f"{path}: null flag for a non-nullable value")
            return None
        if flag == 2:
            return _dec(inner, r, ctx, path, strict)
        raise ZbDecodeError(f"{path}: invalid presence flag {flag}")
    if isinstance(spec, U):
        v = r.uint()
        if strict:
            _check_num(spec, v, path, True)
        return v
    if isinstance(spec, I):
        v = r.int()
        if strict:
            _check_num(spec, v, path, True)
        return v
    if isinstance(spec, F):
        v = r.f64()
        if strict:
            _check_num(spec, v, path, True)
        return v
    if isinstance(spec, Big):
        return r.bigint()
    if isinstance(spec, Str):
        v = r.str()
        if strict:
            _check_str(spec, v, path, True)
        return v
    if isinstance(spec, Bool):
        b = r.u8()
        if b > 1:
            raise ZbDecodeError(f"invalid boolean byte {b}")
        return b == 1
    if isinstance(spec, Lit):
        return spec.value
    if isinstance(spec, EnumOf):
        idx = r.uint()
        if idx >= len(spec.values):
            raise ZbDecodeError(f"{path}: enum ordinal {idx} out of range")
        return spec.values[idx]
    if isinstance(spec, Mapped):
        n = r.uint()
        if n == 0:
            v = r.str()
        else:
            v = ctx.value_at(MAPPED_NAME, n - 1) if ctx is not None else None
            if v is None:
                raise ZbDecodeError(f'unknown "{MAPPED_NAME}" dictionary index {n - 1}')
        if strict:
            _check_str(Str(pattern=spec.pattern), v, path, True)
        return v
    if isinstance(spec, Json):
        s = r.str()
        try:
            return _drop_proto(json.loads(s))
        except Exception as e:
            raise ZbDecodeError("invalid embedded JSON") from e
    if isinstance(spec, Arr):
        n = _read_count(r, path, min_bytes(spec.elem))
        return [_dec(spec.elem, r, ctx, path, strict) for _ in range(n)]
    if isinstance(spec, Rec):
        n = _read_count(r, path, min_bytes(spec.key) + min_bytes(spec.val))
        out = {}
        for _ in range(n):
            k = _dec(spec.key, r, ctx, path, strict)
            if k == "__proto__":
                raise ZbDecodeError(f'{path}: forbidden record key "__proto__"')
            if k in out:
                raise ZbDecodeError(f"{path}: duplicate record key {k}")
            out[k] = _dec(spec.val, r, ctx, path, strict)
        return out
    if isinstance(spec, Tup):
        out = [_dec(s, r, ctx, path, strict) for s in spec.items]
        if spec.rest is not None:
            n = _read_count(r, path, min_bytes(spec.rest))
            out.extend(_dec(spec.rest, r, ctx, path, strict) for _ in range(n))
        return out
    if isinstance(spec, Obj):
        return _dec_obj(spec, r, ctx, path, strict)
    if isinstance(spec, DUnion):
        idx = r.uint()
        if idx >= len(spec.variants):
            raise ZbDecodeError(f"{path}: union tag {idx} out of range")
        return _dec_obj(spec.variants[idx], r, ctx, path, strict)
    if isinstance(spec, UUnion):
        idx = r.uint()
        if idx >= len(spec.variants):
            raise ZbDecodeError(f"{path}: union tag {idx} out of range")
        return _dec(spec.variants[idx], r, ctx, path, strict)
    if isinstance(spec, Stamped):
        idx = r.uint()
        if idx >= len(spec.union.variants):
            raise ZbDecodeError(f"{path}: union tag {idx} out of range")
        extras = _dec_obj(spec.extra, r, ctx, path, strict)
        variant = _dec_obj(spec.union.variants[idx], r, ctx, path, strict)
        variant.update(extras)
        return variant
    raise ZbDecodeError(f"{path}: unknown spec {spec!r}")


def _read_count(r: ByteReader, path, min_elem_bytes):
    n = r.uint()
    if min_elem_bytes > 0 and n > r.remaining:
        raise ZbDecodeError(f"{path}: {n} elements exceeds remaining {r.remaining} byte(s)")
    r.take_items(n, path)
    return n


def _dec_obj(spec: Obj, r: ByteReader, ctx, path, strict):
    plans, bits = _field_plans(spec)
    header_bytes = (bits + 7) // 8
    header = r.read_bytes(header_bytes) if header_bytes else b""

    def bit(b):
        return (header[b >> 3] >> (b & 7)) & 1

    out = {}
    for mode, codec, opt_like, nullable, default, pb, nb, vb, key, inner in plans:
        if pb >= 0 and not bit(pb):
            if default is not ABSENT:
                out[key] = default
            continue
        if nb >= 0 and bit(nb):
            out[key] = None
            continue
        if mode == "bool":
            out[key] = bool(bit(vb))
        elif mode == "const":
            out[key] = inner.value
        else:
            out[key] = _dec(codec, r, ctx, f"{path}.{key}", strict)
    return out


# --------------------------------------------------------------------------
# Troop sendability (mirrors Transport.isSendableTroops + intent schemas)
# --------------------------------------------------------------------------
def is_sendable_troops(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) >= 0
