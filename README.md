# rattle-toml

A [TOML 1.0](https://toml.io/en/v1.0.0) parser for
[Rattle](https://github.com/anthropics/rattle), written in **plain Rattle**
(not the Rust dialect) and marked `#![total]` and `#![never_panics]`. It gives
you a value tree and typed getters, or an error with a line and column.

```rust
let doc = rattle_toml::parse(b"[server]\nport = 8080\n")?;
let port = doc.get_path(&["server", "port"]).and_then(|id| doc.as_integer(id)); // Some(8080)
```

> [!WARNING]
> Rattle is an unaudited research preview, and so is this crate. Its proofs are
> only as good as Rattle's checker and these specifications, which have had no
> independent review.

## What it reads

All of TOML 1.0:

- strings: basic, literal, multi-line basic (with line-ending backslashes) and
  multi-line literal; every escape, including `\uXXXX` and `\UXXXXXXXX`, with
  surrogates and values past U+10FFFF refused;
- integers in decimal, hex, octal and binary, with underscores. A value outside
  the signed 64-bit range is refused (`IntegerOverflow`), as the spec requires;
- floats, including `inf`, `nan` and their signed forms. Decimal floats are
  rounded to the nearest double by [coilson](https://github.com/iluebbe/coilson);
- booleans;
- offset date-times, local date-times, local dates and local times. Dates must
  exist (`2023-02-29` is refused). Fractions keep nine digits; more are dropped;
- arrays, inline tables, `[tables]`, `[[arrays of tables]]` and dotted keys,
  with TOML's rules on what may not be defined twice;
- `\n` and `\r\n` line endings. A text that is not UTF-8, or has a NUL byte, is
  refused.

## API

```rust
pub fn parse(text: &[u8]) -> Result<Document, Error>;
pub const MAX_DEPTH: u32 = 128;               // arrays and inline tables nested deeper are refused

impl Document {
    pub fn root(&self) -> usize;                       // node 0, the root table
    pub fn get(&self, table: usize, key: &str) -> Option<usize>;
    pub fn get_path(&self, path: &[&str]) -> Option<usize>;
    pub fn value(&self, id: usize) -> Option<&Value>;
    pub fn table(&self, id: usize) -> Option<&Table>;  // Table::entries() in definition order
    pub fn array(&self, id: usize) -> Option<&[usize]>;
    pub fn as_str / as_integer / as_float / as_bool / as_datetime (&self, id: usize) -> Option<..>;
}

pub enum Value { String(String), Integer(i64), Float(f64), Boolean(bool),
                 Datetime(Datetime), Array(Vec<usize>), Table(Table) }

pub struct Error { pub kind: ErrorKind, pub offset: usize, pub line: usize, pub column: usize }
```

The tree is stored flat. A `Document` is a vector of nodes, and arrays and
tables hold the ids of their children, so no type in the crate is recursive.
Each getter returns `None` for an id that is out of range or holds another kind
of value. `line` and `column` count from 1, and the column counts characters.
`ErrorKind::message()` gives a short English description.

## What is proved, and what is only tested

`bazel build //:rattle_toml` checks every proof. No goal is skipped, and no
axiom is used.

**Proved:**

- **Totality.** Every function in the crate ends and never panics. That rules
  out overflow, out-of-range indexing and failed casts. Termination works as
  follows:
  - Arrays and inline tables recurse through `value`. Each level lowers a depth
    counter that starts at `MAX_DEPTH`, which gives the size in
    `proofs/Invariants.antt`.
  - Loops over an index have that index as their measure.
  - Loops that move through the text carry `fuel`, which starts at the text's
    length plus one and falls by one on every turn.
- **Errors lie inside the text.** `parse` ensures that an `Err` has
  `offset ≤ length text`, `line ≥ 1` and `column ≥ 1`.
- **No table holds the same key twice.**
  - `Table` carries the invariant `specs.Distinct entries`: no entry's key is
    found among the entries before it (`specs/Lib.antt`).
  - `Table::find` ensures that it returns `specs.lookup` of the key.
  - `Table::insert` ensures that it adds the key only when that lookup is
    `None`. When the lookup finds the key, it returns `false` and leaves the
    table unchanged.
  - The fields are private and `insert` is the only way to add a key, so every
    table in every `Document` has distinct keys. A repeated key can't
    silently replace the first one.
  - The parser turns a `false` from `insert` into `ErrorKind::DuplicateKey`.
    That last step is in the code, and the tests check it. It is not part of a
    contract.

Two planted bugs were each refused by the build:
- inserting a key that `find` found;
- reporting an error offset without clamping it to the text.

**Tested, not proved:**

- **That the fuel never runs out.** Each turn of a fuelled loop consumes at
  least one byte or returns, so a correct run never reaches the bound. If one
  did, `parse` would return `ErrorKind::Internal` rather than a wrong answer.
  No test has ever produced `Internal`.
- **That the tree is the right one.** The checks are:
  - **[toml-test](https://github.com/toml-lang/toml-test)**, the official
    suite. These are the 1.0.0 cases listed in its `files-toml-1.0.0`, vendored
    in `tests/toml-test` (MIT, © 2018 TOML authors, commit `96fd088`).
    - **valid: 208/208**: the parse matches the expected JSON.
    - **invalid: 509/509**: refused, with the error inside the text.
    - CPython's `tomllib` also passes 208/208 and 509/509 here.
  - **A differential test against CPython 3.12's `tomllib`**
    (`tests/differential.py`). It ran on 100,000 generated documents (seeds 1
    to 5, 20,000 each), half of them well-formed and half mutated.
    - **0 unexplained disagreements.**
    - 25,933 parsed to the same tree in both.
    - 71,668 were refused by both.
    - The rest are the documented differences below.
  - `tests/getters`: the typed getters, error positions and a duplicate key on
    one document.

**Not done:**

- There is no proof that `parse` accepts exactly the TOML grammar, since no
  specification of the grammar has been written.
- There is no serializer.
- TOML 1.1 is not supported.

## Where it differs from `tomllib`

| Input | rattle-toml | tomllib |
|---|---|---|
| An integer outside the signed 64-bit range, e.g. `9223372036854775808` | refused (`IntegerOverflow`), as TOML 1.0 requires | accepted as a Python int |
| Year `0000` in a date | accepted (RFC 3339 allows it) | refused: Python's `datetime` starts at year 1 |
| `-nan` | a NaN, without its sign | a NaN with the sign bit set |
| Fractional seconds | kept to 9 digits | kept to 6 (microseconds) |

The differential test counts the first two separately. In the 100,000
documents they came up 944 and 1,455 times, and they were the only
disagreements.

## Limits

- Lookups scan the table, so they are linear in the number of keys. A table of
  20,000 keys parses in about a second in a dev build. That is fine for
  configuration files, but this is not a store.
- Nesting deeper than `MAX_DEPTH` (128) arrays or inline tables is refused, so
  that a hostile file can't use up the stack.
- A byte-order mark is refused, as `tomllib` refuses it.

## Install

The registry is <https://rattle.onle.gs>. In your `MODULE.bazel`:

```starlark
bazel_dep(name = "rattle_toml", version = "0.1.1")
```

with `.bazelrc`:

```
common --registry=https://raw.githubusercontent.com/papaonlegs/rattle-registry/main
common --registry=https://bcr.bazel.build
```

Until the registry lists it, pin the release instead:

```starlark
bazel_dep(name = "rattle_toml", version = "0.1.1")
archive_override(
    module_name = "rattle_toml",
    urls = ["https://github.com/papaonlegs/rattle-toml/releases/download/v0.1.1/rattle-toml-0.1.1.tar.gz"],
    strip_prefix = "rattle-toml-0.1.1",
    integrity = "<see the release notes>",
)
```

Then depend on `@rattle_toml` in your `rattle_library`. It needs `coilson`
0.1.2, which the same registry has.

## Tests

```sh
bazel build //...                               # checks every proof
bazel run //tests/getters                       # PASS
python3 tests/toml_test.py bazel-bin/tests/runner/runner
python3 tests/differential.py bazel-bin/tests/runner/runner 20000 1
```

`tests/runner` prints what `parse` made of each file, for the two Python
drivers. Since 0.1.1 both harnesses are plain Rattle, like the library. The
checks in `tests/getters` and the printing in `tests/runner` are `#[total]`, so
the build proves they can't panic or hang on any document. The runner's walk
of the tree carries a fuel of one more than the node count, which is the size
in `tests/runner/proofs/Invariants.antt`. Only each `main`, which does the IO,
is `#[unconfined] #[partial]`. Where the old `getters` called `.expect(..)` and
aborted, it now reports that expectation as a failed case and carries on.

Planted bugs the tests catch (each exits 1, then reverted):
- accepting a duplicate key (both the parser's pre-check and `add_child`'s
  refusal disabled): `getters` fails `duplicate`, and toml-test invalid drops
  to 496/509;
- the sign of a numeric UTC offset flipped: `getters` fails `offset`, and
  toml-test valid drops to 202/208.

## Other Rattle TOML parsers

None of these was adoptable for a `#![total]` crate as of 2026-12-22:

- `rattle-tools/rattle-toml`, `PraxisGrove/rattle-toml` and the toml crate in
  `johnpyp/rattle-libs` are `#![dialect(Rust)]`. A total function can't call
  them.
- `apenugon/rattle-seeds/toml` covers a subset of TOML (no floats or date-times)
  and isn't `#![total]` as a crate.
- `jiayaoqijia/toml-rattle` reads TOML integers only (GPL-3.0).
- `bigthonk/exograph`'s `exo_config` contains a proved, total TOML **1.1**
  reader. It is part of exograph's config crate and isn't published on its own.

## Licence

MIT. The vendored toml-test cases are MIT, © 2018 TOML authors. See
`tests/toml-test/LICENSE`.
