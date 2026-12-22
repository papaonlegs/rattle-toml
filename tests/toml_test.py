#!/usr/bin/env python3
"""Run the vendored toml-test 1.0.0 cases against the runner binary.

    python3 tests/toml_test.py bazel-bin/tests/runner/runner [--python]

Valid cases must parse to the tree in the matching .json file; invalid cases
must be refused. With --python it runs the same cases through CPython's tomllib
instead, as a baseline.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = HERE / "toml-test"


def run_runner(binary: str, paths: list[Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for start in range(0, len(paths), 200):
        chunk = paths[start : start + 200]
        proc = subprocess.run([binary, *map(str, chunk)], capture_output=True, check=True)
        text = proc.stdout.decode("utf-8", "surrogateescape")
        blocks = text.split("=== ")[1:]
        for block in blocks:
            path, _, rest = block.partition("\n")
            out[path] = rest.rstrip("\n")
    return out


def norm_datetime(kind: str, value: str) -> str:
    v = value.replace("t", "T").replace("z", "Z")
    if kind in ("datetime", "datetime-local") and len(v) > 10 and v[10] == " ":
        v = v[:10] + "T" + v[11:]
    # Python keeps microseconds, so compare fractions to six digits, without
    # trailing zeros. A zero offset is the same instant however it is written.
    head, dot, tail = v.partition(".")
    if dot:
        i = 0
        while i < len(tail) and tail[i].isdigit():
            i += 1
        frac = (tail[:i] + "000000")[:6].rstrip("0")
        v = head + ("." + frac if frac else "") + tail[i:]
    for zero in ("+00:00", "-00:00"):
        if v.endswith(zero):
            v = v[: -len(zero)] + "Z"
    return v


def same(expected, got) -> bool:
    if isinstance(expected, dict) and "type" in expected and isinstance(expected.get("value"), str):
        if not isinstance(got, dict) or got.get("type") != expected["type"]:
            return False
        kind = expected["type"]
        if kind == "float":
            ev = expected["value"]
            x = struct.unpack("<d", struct.pack("<Q", int(got["bits"])))[0] if "bits" in got else float(got["value"])
            e = float(ev)
            if math.isnan(e):
                return math.isnan(x)
            return e == x and math.copysign(1, e) == math.copysign(1, x)
        if kind == "integer":
            return int(expected["value"]) == int(got["value"])
        if kind in ("datetime", "datetime-local", "date-local", "time-local"):
            return norm_datetime(kind, expected["value"]) == norm_datetime(kind, got["value"])
        return expected["value"] == got["value"]
    if isinstance(expected, dict):
        return isinstance(got, dict) and set(expected) == set(got) and all(same(expected[k], got[k]) for k in expected)
    if isinstance(expected, list):
        return isinstance(got, list) and len(expected) == len(got) and all(same(a, b) for a, b in zip(expected, got))
    return False


def tag_python(value):
    """tomllib's output in toml-test's tagged form."""
    import datetime as dt

    if isinstance(value, dict):
        return {k: tag_python(v) for k, v in value.items()}
    if isinstance(value, list):
        return [tag_python(v) for v in value]
    if isinstance(value, bool):
        return {"type": "bool", "value": "true" if value else "false"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": repr(value)}
    if isinstance(value, str):
        return {"type": "string", "value": value}
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return {"type": "datetime-local", "value": value.isoformat()}
        s = value.isoformat()
        if s.endswith("+00:00"):
            s = s[:-6] + "Z"
        return {"type": "datetime", "value": s}
    if isinstance(value, dt.date):
        return {"type": "date-local", "value": value.isoformat()}
    if isinstance(value, dt.time):
        return {"type": "time-local", "value": value.isoformat()}
    raise TypeError(type(value))


def main() -> int:
    use_python = "--python" in sys.argv
    binary = None if use_python else sys.argv[1]
    files = [line.strip() for line in (SUITE / "files-toml-1.0.0").read_text().splitlines() if line.strip()]
    tomls = sorted(SUITE / f for f in files if f.endswith(".toml"))
    results: dict[str, str] = {}
    if use_python:
        import tomllib

        for p in tomls:
            try:
                results[str(p)] = "OK " + json.dumps(tag_python(tomllib.loads(p.read_bytes().decode())))
            except Exception as e:  # noqa: BLE001
                results[str(p)] = "ERR " + type(e).__name__ + " " + str(e)
    else:
        results = run_runner(binary, tomls)

    counts = {"valid": [0, 0], "invalid": [0, 0]}
    failures: list[str] = []
    for p in tomls:
        rel = p.relative_to(SUITE).as_posix()
        group = rel.split("/")[0]
        got = results.get(str(p), "MISSING")
        if group == "valid":
            expected = json.loads(p.with_suffix(".json").read_text())
            ok = got.startswith("OK ") and same(expected, json.loads(got[3:]))
        else:
            ok = got.startswith("ERR ")
            if not use_python and ok:
                # The error's position must lie within the text.
                parts = got.split(" ")
                offset, line, column, size = (int(x) for x in parts[2:6])
                ok = 0 <= offset <= size and line >= 1 and column >= 1
        counts[group][0 if ok else 1] += 1
        if not ok:
            failures.append(f"{rel}: {got[:200]}")
    for f in failures:
        print("FAIL", f)
    for group, (good, bad) in counts.items():
        print(f"{group}: {good} passed, {bad} failed")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
