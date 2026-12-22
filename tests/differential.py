#!/usr/bin/env python3
"""Differential test against CPython's tomllib on generated documents.

    python3 tests/differential.py bazel-bin/tests/runner/runner [COUNT] [SEED]

It writes COUNT generated documents (half well-formed, half mutated copies of
those), runs both parsers on each, and reports every disagreement: one accepts
and the other refuses, or both accept with different trees.

Known differences, which are counted separately rather than failed:
  * integers outside the signed 64-bit range: TOML 1.0 says to refuse them;
    tomllib accepts them as Python ints;
  * year 0000: valid in TOML's RFC 3339 dates, refused by Python's datetime;
  * the sign of a NaN, which this crate does not keep.
"""

from __future__ import annotations

import json
import random
import re
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from toml_test import run_runner, same, tag_python  # noqa: E402

BARE = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"


class Gen:
    def __init__(self, rnd: random.Random):
        self.r = rnd

    def ws(self) -> str:
        return self.r.choice(["", "", " ", "  ", "\t", " \t"])

    def bare_key(self) -> str:
        return "".join(self.r.choice(BARE) for _ in range(self.r.randint(1, 6)))

    def key_part(self) -> str:
        c = self.r.random()
        if c < 0.7:
            return self.bare_key()
        if c < 0.85:
            return self.basic_string(short=True)
        return "'" + self.r.choice(["", "a b", "x.y", "ü", "q\"q", "#"]) + "'"

    def key(self, max_parts: int = 3) -> str:
        parts = [self.key_part() for _ in range(self.r.randint(1, max_parts))]
        return (self.ws() + "." + self.ws()).join(parts)

    def char(self) -> str:
        c = self.r.random()
        if c < 0.6:
            return self.r.choice("abcxyz XYZ019#=[]{},.'")
        if c < 0.75:
            return self.r.choice(["é", "ü", "日本", "😀", " ", " "])
        if c < 0.9:
            return self.r.choice(["\\n", "\\t", "\\\\", "\\\"", "\\b", "\\f", "\\r", "\\u00e9", "\\U0001F600", "\\u0000", "\\u007f"])
        return self.r.choice(["\\uD800", "\\U00110000", "\\x41", "\\e", "\t", "\\u12"])  # some invalid

    def basic_string(self, short: bool = False) -> str:
        n = self.r.randint(0, 3 if short else 8)
        return '"' + "".join(self.char() for _ in range(n)).replace("\t", "\t") + '"'

    def string(self) -> str:
        c = self.r.random()
        if c < 0.4:
            return self.basic_string()
        if c < 0.6:
            body = "".join(self.r.choice(["a", " ", "\\", "\"", "ü", "\t", "x"]) for _ in range(self.r.randint(0, 6)))
            return "'" + body + "'"
        if c < 0.8:
            lines = []
            for _ in range(self.r.randint(0, 3)):
                line = "".join(self.char() for _ in range(self.r.randint(0, 4)))
                if self.r.random() < 0.3:
                    line += "\\" + self.r.choice(["", " ", "  \t"])
                lines.append(line)
            nl = self.r.choice(["\n", "\n", "\r\n"])
            q = self.r.choice(['"""', '"""', '""""', '"""""'])
            return '"""' + self.r.choice(["", nl]) + nl.join(lines) + q
        body = self.r.choice(["", "a'b", "''", "x\ny", "\\n", "ü\t", "line1\r\nline2"])
        return "'''" + self.r.choice(["", "\n"]) + body + self.r.choice(["'''", "''''", "'''''"])

    def digits(self, alphabet: str, lo: int = 1, hi: int = 6) -> str:
        n = self.r.randint(lo, hi)
        out = ""
        for i in range(n):
            if i and self.r.random() < 0.15:
                out += "_"
            out += self.r.choice(alphabet)
        return out

    def integer(self) -> str:
        c = self.r.random()
        if c < 0.4:
            sign = self.r.choice(["", "", "+", "-"])
            first = self.r.choice("123456789")
            return sign + first + (self.digits("0123456789", 0, 5) if self.r.random() < 0.8 else "")
        if c < 0.5:
            return self.r.choice(["0", "+0", "-0"])
        if c < 0.6:
            return "0x" + self.digits("0123456789abcdefABCDEF")
        if c < 0.7:
            return "0o" + self.digits("01234567")
        if c < 0.8:
            return "0b" + self.digits("01", 1, 12)
        return self.r.choice([
            "9223372036854775807", "-9223372036854775808", "9223372036854775808",
            "-9223372036854775809", "0x7fffffffffffffff", "0x8000000000000000",
            "0o777777777777777777777", "0o1000000000000000000000", "1_000", "1__0", "_1", "1_",
            "01", "0x", "0X1", "+0x1", "0b2", "99999999999999999999999",
        ])

    def float(self) -> str:
        c = self.r.random()
        if c < 0.6:
            s = self.r.choice(["", "", "+", "-"]) + self.r.choice(["0", self.r.choice("123456789") + self.digits("0123456789", 0, 4)])
            if self.r.random() < 0.7:
                s += "." + self.digits("0123456789", 1, 6)
            if self.r.random() < 0.5 or "." not in s:
                s += self.r.choice("eE") + self.r.choice(["", "+", "-"]) + self.digits("0123456789", 1, 3)
            return s
        if c < 0.8:
            return self.r.choice(["inf", "+inf", "-inf", "nan", "+nan", "-nan"])
        return self.r.choice([
            "1e400", "-1e400", "4.9e-324", "2.2250738585072014e-308", "1.7976931348623157e308",
            "0.1", "3.14159265358979323846", "1.", ".5", "1.e5", "1e", "1e_5", "1_.0", "1._0", "-0.0",
            "+0.0", "00.1", "1E+05", "9007199254740993", "9007199254740993.0",
        ])

    def two(self, lo: int, hi: int) -> str:
        return f"{self.r.randint(lo, hi):02d}"

    def datetime(self) -> str:
        year = f"{self.r.choice([1, 1979, 2000, 2024, 1900, 2100, 9999, 0]):04d}"
        month = self.two(1, 12) if self.r.random() < 0.95 else self.r.choice(["00", "13"])
        day = self.two(1, 31) if self.r.random() < 0.9 else self.r.choice(["00", "32", "29", "30"])
        date = f"{year}-{month}-{day}"
        hour = self.two(0, 23) if self.r.random() < 0.95 else "24"
        minute = self.two(0, 59) if self.r.random() < 0.95 else "60"
        sec = self.two(0, 59) if self.r.random() < 0.95 else "60"
        time = f"{hour}:{minute}:{sec}"
        if self.r.random() < 0.4:
            time += "." + "".join(self.r.choice("0123456789") for _ in range(self.r.randint(1, 10)))
        offset = self.r.choice(["Z", "z", "+00:00", "-00:00", "+05:30", "-08:00", "+23:59", "+24:00", ""])
        c = self.r.random()
        if c < 0.4:
            return date + self.r.choice(["T", "t", " "]) + time + offset
        if c < 0.6:
            return date + self.r.choice(["T", " "]) + time
        if c < 0.8:
            return date
        return time

    def scalar(self) -> str:
        c = self.r.random()
        if c < 0.3:
            return self.string()
        if c < 0.5:
            return self.integer()
        if c < 0.65:
            return self.float()
        if c < 0.75:
            return self.r.choice(["true", "false"])
        return self.datetime()

    def value(self, depth: int = 0) -> str:
        c = self.r.random()
        if depth < 3 and c < 0.15:
            return self.array(depth + 1)
        if depth < 3 and c < 0.25:
            return self.inline_table(depth + 1)
        return self.scalar()

    def array(self, depth: int) -> str:
        items = [self.value(depth) for _ in range(self.r.randint(0, 4))]
        sep = self.r.choice([",", ", ", " ,\n  ", ",  # c\n"])
        body = sep.join(items)
        if items and self.r.random() < 0.3:
            body += ","
        return "[" + self.r.choice(["", " ", "\n"]) + body + self.r.choice(["", " ", "\n"]) + "]"

    def inline_table(self, depth: int) -> str:
        pairs = [f"{self.key(2)}{self.ws()}={self.ws()}{self.value(depth)}" for _ in range(self.r.randint(0, 3))]
        return "{" + self.ws() + ("," + self.ws()).join(pairs) + self.ws() + "}"

    def document(self) -> str:
        lines = []
        for _ in range(self.r.randint(1, 12)):
            c = self.r.random()
            if c < 0.55:
                line = f"{self.ws()}{self.key()}{self.ws()}={self.ws()}{self.value()}{self.ws()}"
            elif c < 0.7:
                line = f"[{self.ws()}{self.key()}{self.ws()}]"
            elif c < 0.8:
                line = f"[[{self.ws()}{self.key()}{self.ws()}]]"
            elif c < 0.9:
                line = self.ws() + "# comment " + self.r.choice(["", "ü", "\t", "#"])
            else:
                line = ""
            if self.r.random() < 0.15 and not line.lstrip().startswith("#"):
                line += " # trailing"
            lines.append(line)
        nl = self.r.choice(["\n", "\n", "\r\n"])
        return nl.join(lines) + self.r.choice(["", nl])

    def mutate(self, text: bytes) -> bytes:
        b = bytearray(text)
        for _ in range(self.r.randint(1, 3)):
            c = self.r.random()
            pos = self.r.randint(0, len(b)) if b else 0
            if c < 0.3 and b:
                del b[min(pos, len(b) - 1)]
            elif c < 0.6:
                b[pos:pos] = self.r.choice([b"=", b"[", b"]", b"{", b"}", b",", b".", b'"', b"'", b"\n", b"#", b" ", b"\\", b"\x00", b"\x7f", b"\r", b"\xff", b"\xc3", b"_", b"0", b"x"])
            elif c < 0.8 and b:
                lines = bytes(b).split(b"\n")
                i = self.r.randrange(len(lines))
                lines.insert(i, lines[i])
                b = bytearray(b"\n".join(lines))
            elif b:
                i = min(pos, len(b) - 1)
                j = self.r.randrange(len(b))
                b[i], b[j] = b[j], b[i]
        return bytes(b)


def python_result(data: bytes):
    try:
        return ("OK", tag_python(tomllib.loads(data.decode("utf-8"))))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        return ("ERR", f"{type(e).__name__}: {e}")
    except (ValueError, OverflowError, RecursionError) as e:
        return ("ERR", f"{type(e).__name__}: {e}")


BIG_INT = re.compile(rb"(?<![0-9A-Za-z_.:-])[+-]?(?:0x[0-9a-fA-F_]{16,}|0o[0-7_]{21,}|[0-9_]{19,})(?![0-9A-Za-z_])")


def known(data: bytes, py, rt: str) -> str | None:
    """Name the documented difference behind a disagreement, if it is one."""
    if py[0] == "OK" and rt.startswith("ERR IntegerOverflow"):
        return "integer-overflow"
    if py[0] == "ERR" and "Invalid date or datetime" in py[1] and rt.startswith("OK") and b"0000-" in data:
        return "year-zero"
    return None


def main() -> int:
    binary = sys.argv[1]
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    rnd = random.Random(seed)
    g = Gen(rnd)
    docs: list[bytes] = []
    for i in range(count):
        base = g.document().encode("utf-8")
        docs.append(base if i % 2 == 0 else g.mutate(base))
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, d in enumerate(docs):
            p = Path(tmp) / f"d{i:06d}.toml"
            p.write_bytes(d)
            paths.append(p)
        rt = run_runner(binary, paths)
        agree_ok = agree_err = 0
        known_counts: dict[str, int] = {}
        bad: list[str] = []
        internal = 0
        for p, d in zip(paths, docs):
            got = rt[str(p)]
            if got.startswith("ERR Internal"):
                internal += 1
            py = python_result(d)
            if py[0] == "OK" and got.startswith("OK "):
                if same(py[1], json.loads(got[3:])):
                    agree_ok += 1
                    continue
                verdict = "trees differ"
            elif py[0] == "ERR" and got.startswith("ERR "):
                parts = got.split(" ")
                offset, line, column, size = (int(x) for x in parts[2:6])
                if 0 <= offset <= size and line >= 1 and column >= 1:
                    agree_err += 1
                    continue
                verdict = "error position out of range"
            else:
                verdict = "accept/refuse differ"
            k = known(d, py, got)
            if k:
                known_counts[k] = known_counts.get(k, 0) + 1
                continue
            bad.append(f"--- {verdict}\n{d!r}\npython: {str(py)[:300]}\nrattle: {got[:300]}")
    for b in bad[:25]:
        print(b)
    print(f"documents: {count} (seed {seed})")
    print(f"both accept, same tree: {agree_ok}")
    print(f"both refuse: {agree_err}")
    print(f"known differences: {known_counts}")
    print(f"Internal errors: {internal}")
    print(f"unexplained disagreements: {len(bad)}")
    return 0 if not bad and not internal else 1


if __name__ == "__main__":
    sys.exit(main())
