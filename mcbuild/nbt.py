"""Minecraft's NBT format: read (and, for tests and exports, write) the tagged binary data that
structure files, Sponge schematics and Litematica files are made of.

Files from the internet are untrusted, so reading is bounded: at most ``MAX_BYTES`` of
decompressed data, nesting at most ``MAX_DEPTH`` deep, and every length checked against what is
left before anything is allocated.
"""

import gzip
import io
import struct
import zlib
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTE_ARRAY, STRING, LIST, COMPOUND, INT_ARRAY, LONG_ARRAY = range(13)
MAX_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 512
FIXED = {BYTE: ">b", SHORT: ">h", INT: ">i", LONG: ">q", FLOAT: ">f", DOUBLE: ">d"}


class NbtError(ValueError):
    """Raised when data is not valid NBT or is too large to read safely."""


@dataclass(frozen=True)
class Tagged:
    """A value with its NBT type, for writing."""

    kind: int
    value: Any
    item_kind: int = END  # for lists


def byte(v: int) -> Tagged: return Tagged(BYTE, v)  # noqa: E704
def short(v: int) -> Tagged: return Tagged(SHORT, v)  # noqa: E704
def int_(v: int) -> Tagged: return Tagged(INT, v)  # noqa: E704
def long(v: int) -> Tagged: return Tagged(LONG, v)  # noqa: E704
def float_(v: float) -> Tagged: return Tagged(FLOAT, v)  # noqa: E704
def double(v: float) -> Tagged: return Tagged(DOUBLE, v)  # noqa: E704
def byte_array(v: bytes) -> Tagged: return Tagged(BYTE_ARRAY, bytes(v))  # noqa: E704
def string(v: str) -> Tagged: return Tagged(STRING, v)  # noqa: E704
def int_array(v: Sequence[int]) -> Tagged: return Tagged(INT_ARRAY, list(v))  # noqa: E704
def long_array(v: Sequence[int]) -> Tagged: return Tagged(LONG_ARRAY, list(v))  # noqa: E704
def compound(v: Mapping[str, Tagged]) -> Tagged: return Tagged(COMPOUND, dict(v))  # noqa: E704
def list_(kind: int, items: Sequence[Tagged]) -> Tagged: return Tagged(LIST, list(items), kind)  # noqa: E704


def _decompress(data: bytes) -> bytes:
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                out = stream.read(MAX_BYTES + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise NbtError(f"the gzip data is damaged ({error})") from error
    elif data[:1] == b"\x78":
        decompressor = zlib.decompressobj()
        try:
            out = decompressor.decompress(data, MAX_BYTES + 1)
        except zlib.error as error:
            raise NbtError(f"the zlib data is damaged ({error})") from error
    else:
        out = data
    if len(out) > MAX_BYTES:
        raise NbtError(f"the data is too large to read safely (over {MAX_BYTES // (1024 * 1024)} MB unpacked)")
    return out


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, count: int) -> bytes:
        if count < 0 or self.at + count > len(self.data):
            raise NbtError("the data ends early (the file is cut short or damaged)")
        chunk = self.data[self.at:self.at + count]
        self.at += count
        return chunk

    def fixed(self, kind: int) -> Any:
        fmt = FIXED[kind]
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def length(self, item_size: int) -> int:
        count = self.fixed(INT)
        if count < 0:
            raise NbtError("a negative length in the data")
        if count * item_size > MAX_BYTES:
            raise NbtError("an array in the data is too large to read safely")
        if count * item_size > len(self.data) - self.at:
            raise NbtError("the data ends early (an array is longer than the file)")
        return count

    def text(self) -> str:
        size = struct.unpack(">H", self.take(2))[0]
        return self.take(size).decode("utf-8", errors="replace")

    def payload(self, kind: int, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise NbtError(f"the data is nested more than {MAX_DEPTH} deep")
        if kind in FIXED:
            return self.fixed(kind)
        if kind == BYTE_ARRAY:
            return self.take(self.length(1))
        if kind == STRING:
            return self.text()
        if kind == INT_ARRAY:
            count = self.length(4)
            return list(struct.unpack(f">{count}i", self.take(4 * count)))
        if kind == LONG_ARRAY:
            count = self.length(8)
            return list(struct.unpack(f">{count}q", self.take(8 * count)))
        if kind == LIST:
            item = self.fixed(BYTE)
            count = self.length(0 if item == END else 1)
            if item == END:
                return []
            return [self.payload(item, depth + 1) for _ in range(count)]
        if kind == COMPOUND:
            result = {}
            while True:
                tag = self.fixed(BYTE)
                if tag == END:
                    return result
                name = self.text()
                result[name] = self.payload(tag, depth + 1)
        raise NbtError(f"unknown tag type {kind} in the data")


def loads(data: bytes) -> tuple[str, dict]:
    """The root name and contents of NBT data (gzip, zlib or uncompressed)."""
    reader = _Reader(_decompress(data))
    kind = reader.fixed(BYTE)
    if kind != COMPOUND:
        raise NbtError("the data does not start with a compound tag, so it is not NBT")
    name = reader.text()
    return name, reader.payload(COMPOUND, 0)


def _write(out: io.BytesIO, tag: Tagged) -> None:
    kind, value = tag.kind, tag.value
    if kind in FIXED:
        out.write(struct.pack(FIXED[kind], value))
    elif kind == BYTE_ARRAY:
        out.write(struct.pack(">i", len(value)) + value)
    elif kind == STRING:
        encoded = value.encode("utf-8")
        out.write(struct.pack(">H", len(encoded)) + encoded)
    elif kind == INT_ARRAY:
        out.write(struct.pack(f">i{len(value)}i", len(value), *value))
    elif kind == LONG_ARRAY:
        out.write(struct.pack(f">i{len(value)}q", len(value), *value))
    elif kind == LIST:
        out.write(struct.pack(">bi", tag.item_kind, len(value)))
        for item in value:
            _write(out, item)
    elif kind == COMPOUND:
        for name, item in value.items():
            encoded = name.encode("utf-8")
            out.write(struct.pack(">bH", item.kind, len(encoded)) + encoded)
            _write(out, item)
        out.write(b"\x00")
    else:
        raise NbtError(f"cannot write tag type {kind}")


def dumps(name: str, root: Tagged, compressed: bool = True) -> bytes:
    """NBT data for a compound ``root`` called ``name``, gzipped like the game's files by default."""
    if root.kind != COMPOUND:
        raise NbtError("the root of NBT data must be a compound")
    out = io.BytesIO()
    encoded = name.encode("utf-8")
    out.write(struct.pack(">bH", COMPOUND, len(encoded)) + encoded)
    _write(out, root)
    data = out.getvalue()
    return gzip.compress(data) if compressed else data
