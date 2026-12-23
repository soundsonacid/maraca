#!/usr/bin/env python3
"""Speaks the protocol to build/maraca.`run.py` runs every test; `run.py NAME..` runs some."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
RATTLE = HERE / "rattle" / "rattle"
SERVER = HERE / "build" / "maraca"


class Client:
    def __init__(self, encoding="utf-16", snippets=False):
        self.process = subprocess.Popen(
            [SERVER, RATTLE], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.next_id = 0
        self.errors = {}
        self.version = 0
        general = {"positionEncodings": [encoding]}
        completion = {"completionItem": {"snippetSupport": snippets}}
        able = {"general": general, "textDocument": {"completion": completion}}
        self.capabilities = self.ask("initialize", {"capabilities": able})
        self.note("initialized", {})

    def send(self, message):
        body = json.dumps({"jsonrpc": "2.0", **message}).encode()
        self.process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.process.stdin.flush()

    def note(self, method, params):
        self.send({"method": method, "params": params})

    def receive(self):
        length = None
        while (line := self.process.stdout.readline()) != b"\r\n":
            if not line:
                raise SystemExit(f"the server ended with {self.process.wait()}")
            name, value = line.split(b":")
            if name.lower() == b"content-length":
                length = int(value)
        return json.loads(self.process.stdout.read(length))

    def ask(self, method, params):
        self.next_id += 1
        self.send({"id": self.next_id, "method": method, "params": params})
        while True:
            message = self.receive()
            if message.get("id") == self.next_id:
                if "error" in message:
                    raise AssertionError(message["error"])
                return message["result"]
            published = message["params"]
            self.errors[published["uri"]] = published["diagnostics"]

    def open(self, path, text=None):
        text = Path(path).read_text() if text is None else text
        document = {"uri": uri(path), "languageId": "rattle", "version": 0, "text": text}
        self.note("textDocument/didOpen", {"textDocument": document})
        return self.settled(path)

    def change(self, path, text):
        self.replace(path, text)
        return self.settled(path)

    def replace(self, path, text):
        self.version += 1
        self.note(
            "textDocument/didChange",
            {
                "textDocument": {"uri": uri(path), "version": self.version},
                "contentChanges": [{"text": text}],
            },
        )

    def settled(self, path):
        """The file's errors once the server has checked. It checks after a batch, so the first answer can
        come before that, and the second can't."""
        self.ask("shutdown", None)
        self.ask("shutdown", None)
        return self.errors.get(uri(path), [])

    def about(self, method, path, **more):
        return self.ask(method, {"textDocument": {"uri": uri(path)}, **more})

    def end(self):
        self.note("exit", None)
        assert self.process.wait(timeout=10) == 0


def uri(path):
    return "file://" + str(path)


def edited(text, edits):
    """The text after a file's edits, with columns in UTF-16."""
    lines = text.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)

    def offset(at):
        before = lines[at["line"]].encode("utf-16-le")[: 2 * at["character"]]
        return starts[at["line"]] + len(before.decode("utf-16-le"))

    for it in sorted(edits, key=lambda it: offset(it["range"]["start"]), reverse=True):
        text = text[: offset(it["range"]["start"])] + it["newText"] + text[offset(it["range"]["end"]) :]
    return text


def lines_of(errors):
    return [it["range"]["start"]["line"] for it in errors]


def names(symbols):
    return [(it["name"], names(it["children"])) for it in symbols]


BROKEN = """\
#![dialect(Rust)]

fn unfinished(x: u32) -> u32 {
    let y = x.
}

fn wrong() -> u32 {
    true
}

fn fine() -> u32 {
    unfinished(1) + wrong()
}

fn main() {
    println!("{}", fine());
}
"""


def test_clean_program():
    client = Client()
    assert client.open(RATTLE / "tests/first_programs/bank/src/main.rt") == []
    client.end()


def test_syntax_error_hides_no_type_error():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "broken.rt"
        errors = client.open(path, BROKEN)
        assert sorted(lines_of(errors)) == [4, 7], errors
        # Mending each takes away its own error only.
        errors = client.change(path, BROKEN.replace("x.\n", "x;\n    y\n"))
        assert lines_of(errors) == [8], errors
        errors = client.change(path, BROKEN.replace("x.\n", "x;\n    y\n").replace("true", "2"))
        assert errors == [], errors
    client.end()


def test_broken_item():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "broken.rt"
        text = BROKEN.replace("x.\n", "x;\n    y\n").replace("true", "2")
        assert client.open(path, text) == []
        errors = client.change(path, text.replace("fn fine()", "fn fine("))
        assert errors and all(line >= 10 for line in lines_of(errors)), errors
        assert client.change(path, text) == []
    client.end()


def test_columns():
    text = '#![dialect(Rust)]\nfn main() { let _s = "é😀"; let _x: u32 = true; }\n'
    for encoding, before in [("utf-16", 3), ("utf-8", 6)]:
        client = Client(encoding)
        assert client.capabilities["capabilities"]["positionEncoding"] == encoding
        with tempfile.TemporaryDirectory() as folder:
            (error,) = client.open(Path(folder) / "columns.rt", text)
            line = text.split("\n")[1]
            wanted = line.index("true") - 2 + before
            assert error["range"]["start"] == {"line": 1, "character": wanted}, error
            assert error["range"]["end"] == {"line": 1, "character": wanted + 4}, error
        client.end()


def test_structure():
    client = Client()
    path = RATTLE / "tests/first_programs/bank/src/main.rt"
    client.open(path)
    outline = names(client.about("textDocument/documentSymbol", path))
    assert ("Account", [("id", []), ("owner", []), ("cents", [])]) in outline, outline
    assert "impl fmt::Display for BankError" in [it[0] for it in outline], outline

    folds = client.about("textDocument/foldingRange", path)
    text = path.read_text().split("\n")
    start = next(i for i, line in enumerate(text) if line.startswith("enum BankError"))
    assert {"startLine": start, "endLine": start + 2} in folds, folds

    # In code the tree gives each step, and in a macro's arguments the brackets and words do.
    for line_with, word, steps in [
        ("self.accounts.len() as u32 + 1", "accounts", ["self.accounts", "self.accounts.len()"]),
        ("cents / 100, cents % 100", "cents", ['"{}.{:02}", cents / 100, cents % 100']),
    ]:
        line = next(i for i, it in enumerate(text) if line_with in it)
        first = text[line].index(line_with) + line_with.index(word)
        place = {"line": line, "character": first + 1}
        (chosen,) = client.about("textDocument/selectionRange", path, positions=[place])
        chosen_texts = []
        while chosen:
            start, end = chosen["range"]["start"], chosen["range"]["end"]
            if start["line"] == end["line"]:
                chosen_texts.append(text[line][start["character"] : end["character"]])
            last, chosen = chosen, chosen.get("parent")
        assert chosen_texts[0] == word, chosen_texts
        assert all(step in chosen_texts for step in steps), chosen_texts
        assert last["range"]["start"] == {"line": 0, "character": 0}, last
    client.end()


def test_format():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "layout.rt"
        text = "#![dialect(Rust)]\n\nfn main() {\n  let  _x = 1;\n}\n"
        client.open(path, text)
        (edit,) = client.about("textDocument/formatting", path)
        lines = text.split("\n")
        start, end = edit["range"]["start"], edit["range"]["end"]
        offset = lambda at: sum(len(it) + 1 for it in lines[: at["line"]]) + at["character"]
        new = text[: offset(start)] + edit["newText"] + text[offset(end) :]
        assert new == text.replace("  let  _x", "    let _x"), new
        client.change(path, new)
        assert client.about("textDocument/formatting", path) == []
    client.end()


def test_edit_reaches_dependents():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        top = Path(folder)
        (top / "MODULE.bazel").write_text("")
        for name, file, deps in [("below", "lib", ""), ("above", "main", '"//below", ')]:
            (top / name / "src").mkdir(parents=True)
            kind = "library" if file == "lib" else "binary"
            (top / name / "BUILD.bazel").write_text(
                f'rattle_{kind}(\n    name = "{name}",\n    deps = [{deps}"@rattle//library/std"],\n)\n'
            )
        below, above = top / "below/src/lib.rt", top / "above/src/main.rt"
        library = "#![dialect(Rust)]\n\npub fn give() -> u32 {\n    7\n}\n"
        below.write_text(library)
        above.write_text('#![dialect(Rust)]\n\nfn main() {\n    let x: u32 = below::give();\n    println!("{x}");\n}\n')

        # A library that is open before anything needs it.
        other = Client()
        assert other.open(below) == []
        text = above.read_text()
        assert lines_of(other.open(above, text.replace("x: u32", "x: bool"))) == [3], other.errors
        other.end()

        assert client.open(above) == []
        assert client.open(below) == []
        client.change(below, library.replace("u32", "u8"))
        assert lines_of(client.settled(above)) == [3], client.errors
        # While what is below has an error in a body, what is above keeps the last interface.
        client.change(below, library.replace("7", "true"))
        assert lines_of(client.settled(below)) == [3], client.errors
        client.change(below, library)
        assert client.settled(above) == [] and client.settled(below) == [], client.errors
    client.end()


def test_new_module():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        root, module = Path(folder) / "root.rt", Path(folder) / "part.rt"
        text = "#![dialect(Rust)]\n\nmod part;\n\nfn main() {\n    part::run();\n}\n"
        root.write_text(text)
        # The rest of the crate is still checked: the call has an error of its own.
        errors = client.open(root)
        assert sorted(lines_of(errors)) == [2, 5], errors
        module.write_text("pub fn run() {}\n")
        client.note("workspace/didChangeWatchedFiles", {"changes": [{"uri": uri(module), "type": 1}]})
        assert client.settled(root) == [], client.errors
    client.end()


MEANINGS = """\
#![dialect(Rust)]

use std::collections::{HashMap, hash_map::Entry};

/// What a shop has.
#[derive(Clone)]
struct Stock {
    /// How many are left.
    count: u32,
    names: Vec<String>,
}

enum Order {
    /// None at all.
    Empty,
    Some { amount: u32 },
}

impl Stock {
    /// Takes some out.
    fn take(&mut self, amount: u32) -> u32 {
        self.count -= amount;
        self.count
    }
}

mod inner {
    pub const LIMIT: u32 = 7;
}

fn main() {
    let mut stock = Stock { count: 9, names: Vec::new() };
    stock.names.push(String::from("a"));
    let order = Order::Some { amount: inner::LIMIT };
    if let Order::Some { amount } = order {
        let left = stock.take(amount);
        println!("{} {}", left, stock.count);
    }
    let seen: HashMap<u32, u32> = HashMap::new();
    let wrong: u32 = true;
}
"""


def place_of(text, line_with, word):
    line = next(i for i, it in enumerate(text.split("\n")) if line_with in it)
    written = text.split("\n")[line]
    return {"line": line, "character": written.index(line_with) + line_with.index(word)}


def test_hover_and_definition():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        client.open(path, MEANINGS)
        failures = []
        for line_with, word, shown, target in [
            # The body has a type error in its last line.
            ("let mut stock", "stock", "let mut stock: Stock", "let mut stock"),
            ("stock.names.push", "stock", "let mut stock: Stock", "let mut stock"),
            ("stock.names.push", "names", "names: Vec<String>", "names: Vec<String>"),
            ("stock.names.push", "push", "fn push", None),
            ("Vec::new", "new", "fn new", None),
            ("Vec::new", "Vec", "struct Vec", None),
            ("= Stock {", "Stock", "What a shop has.", "struct Stock"),
            ("{ count: 9", "count", "How many are left.", "count: u32"),
            ("stock.take(", "take", "Takes some out.", "fn take"),
            ("stock.take(amount", "amount", "let amount: u32", "{ amount } ="),
            # In a macro's arguments.
            ("left, stock.count", "left", "let left: u32", "let left"),
            ("left, stock.count", "count", "How many are left.", "count: u32"),
            ("println!", "println", "macro_rules! println", None),
            ("Order::Some { amount: inner", "Some", "Some { amount: u32 }", "Some { amount: u32"),
            ("Order::Some { amount: inner", "Order", "enum Order", "enum Order"),
            ("Order::Some { amount } =", "Some", "Some { amount: u32 }", "Some { amount: u32"),
            ("inner::LIMIT", "LIMIT", "const LIMIT: u32 = 7", "LIMIT: u32"),
            ("inner::LIMIT", "inner", "mod inner", "inner {"),
            # Outside any body.
            ("HashMap, hash_map", "HashMap", "struct HashMap", None),
            ("hash_map::Entry", "hash_map", "mod hash_map", None),
            ("hash_map::Entry", "Entry", "enum Entry", None),
            ("names: Vec<String>", "String", "struct String", None),
            ("impl Stock", "Stock", "struct Stock", "struct Stock"),
            ("fn take", "take", "impl Stock\nfn take(&mut self, amount: u32) -> u32", "fn take"),
            ("&mut self, amount", "amount", "amount: u32", "&mut self, amount"),
            ("self.count -=", "self", "self: &mut Stock", None),
            ("    Empty,", "Empty", "None at all.", "Empty,"),
            ("derive(Clone)", "Clone", "trait Clone", None),
        ]:
            position = place_of(MEANINGS, line_with, word)
            name = f"{word!r} of {line_with!r}"
            hover = client.about("textDocument/hover", path, position=position)
            if not hover or shown not in hover["contents"]["value"]:
                failures.append(f"hover on {name}: {hover and hover['contents']['value']!r}")
            elif hover["range"]["start"] != position:
                failures.append(f"hover on {name} is at {hover['range']}")
            found = client.about("textDocument/definition", path, position=position)
            if not found:
                failures.append(f"no definition of {name}")
            elif target:
                at = place_of(MEANINGS, target, word)
                if found["uri"] != uri(path) or found["range"]["start"] != at:
                    failures.append(f"definition of {name}: {found}, not {at}")
        for line_with, word in [("What a shop", "shop"), ('from("a")', "a"), ("let mut stock", "let")]:
            position = place_of(MEANINGS, line_with, word)
            if hover := client.about("textDocument/hover", path, position=position):
                failures.append(f"hover on {word!r}: {hover}")
        assert not failures, "\n".join(failures)
    client.end()


def test_names_in_contracts():
    client = Client()
    path = RATTLE / "compiler/typeck/src/checker/coercions.rt"
    client.open(path)
    text = path.read_text()
    line_with = "requires { HasExpr self.old.cx expr × HasTy self.old.cx to }"
    for word, shown, file in [
        ("HasExpr", "HasExpr :", "compiler/typeck/specs/Ids.antt"),
        ("expr", "expr: Expr", "compiler/typeck/src/checker/coercions.rt"),
    ]:
        place = place_of(text, line_with, word)
        hover = client.about("textDocument/hover", path, position=place)
        assert shown in hover["contents"]["value"], hover
        found = client.about("textDocument/definition", path, position=place)
        assert found["uri"] == uri(RATTLE / file), found
        line = (RATTLE / file).read_text().split("\n")[found["range"]["start"]["line"]]
        assert line[found["range"]["start"]["character"] :].startswith(word), line
    place = place_of(text, "ensures { Builds self.old.cx self.new.cx result }", "result")
    assert "result: Expr" in client.about("textDocument/hover", path, position=place)["contents"]["value"]
    client.end()


DETAILS = """\
#![dialect(Rust)]

use std::collections::HashMap;
use std::fmt::Display;

struct Stock {
    count: u32,
    names: Vec<String>,
}

trait Shape {
    const SIDES: u32;
    fn area(&self, scale: u32) -> u32;
}

impl Shape for Stock {
    const SIDES: u32 = 4;
    fn area(&self, scale: u32) -> u32 {
        self.count * scale + Self::SIDES
    }
}

impl Stock {
    fn new(count: u32) -> Self {
        Self { count, names: Vec::new() }
    }

    fn take(&mut self, amount: u32, why: &str) -> Option<u32> {
        let left = self.count.checked_sub(amount)?;
        println!("{why} {left:?}");
        Some(left)
    }
}

fn biggest<T: Ord + Copy + Display>(items: &[T], start: T) -> T {
    let mut best = start;
    for item in items {
        best = *item;
    }
    best
}

fn main() {
    let mut stock = Stock::new(9);
    let wide: u64 = 7;
    let by_name: HashMap<String, Stock> = HashMap::new();
    let long = by_name.get("a");
    let amount = 1;
    stock.take(amount, "sold");
    let lengths: Vec<usize> = stock
        .names
        .iter()
        .map(|name| name.len())
        .collect();
    let add = |x: u32, y| {
        x + y
    };
    fn inner(depth: u32) -> u32 {
        let deeper = depth + 1;
        deeper
    }
    println!("{}", inner(add(1, 2)));
    let shown = biggest(&[1u8, 2], 3);
}
"""


def with_additions(text, additions):
    """The text with a piece added at each (line, column)."""
    lines = text.split("\n")
    for (line, column), added in sorted(additions, reverse=True):
        lines[line] = lines[line][:column] + added + lines[line][column:]
    return "\n".join(lines)


def test_inlay_hints():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        assert client.open(path, DETAILS) == []
        whole = {"start": {"line": 0, "character": 0}, "end": {"line": 999, "character": 0}}
        hints = client.about("textDocument/inlayHint", path, range=whole)
        shown = with_additions(
            DETAILS,
            [((it["position"]["line"], it["position"]["character"]), f"«{it['label']}»") for it in hints],
        )
        for wanted in [
            "let left«: u32» = self",
            "let mut best«: T» = start",
            "for item«: &T» in items {",
            "let mut stock«: Stock» = Stock::new(«count:»9);",
            "let wide: u64",
            "let long«: Option<&Stock>» = by_name.get(«key:»\"a\");",
            # An argument that has its parameter's name.
            'stock.take(amount, «why:»"sold");',
            "= stock«Stock»\n        .names«Vec<String>»\n        .iter()«Iter<String>»\n",
            "|name«: &String»| name.len())«Map<Iter<…>, {closure}>»\n        .collect();",
            "let add«: impl Fn(u32, u32) -> u32» = |x: u32, y«: u32»|« -> u32» {",
            "let deeper«: u32» = depth + 1;",
            "biggest(«items:»&[1u8, 2], «start:»3);",
        ]:
            assert wanted in shown, f"{wanted!r} isn't in\n{shown}"
        part = {"start": {"line": 0, "character": 0}, "end": {"line": 29, "character": 0}}
        assert len(client.about("textDocument/inlayHint", path, range=part)) == 1
        # A body that doesn't parse has none, and the others keep theirs.
        client.change(path, DETAILS.replace("let wide: u64 = 7;", "let wide = 7.;;("))
        assert 0 < len(client.about("textDocument/inlayHint", path, range=whole)) < len(hints)
    client.end()


def test_semantic_tokens():
    client = Client()
    legend = client.capabilities["capabilities"]["semanticTokensProvider"]["legend"]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        client.open(path, DETAILS)
        data = client.about("textDocument/semanticTokens/full", path)["data"]
        line, column, additions = 0, 0, []
        for index in range(0, len(data), 5):
            down, right, length, kind, modifiers = data[index : index + 5]
            line, column = line + down, right if down else column + right
            marks = "".join(mark for bit, mark in enumerate("+~") if modifiers >> bit & 1)
            additions.append(((line, column + length), f"‹{legend['tokenTypes'][kind]}{marks}›"))
        shown = with_additions(DETAILS, additions)
        for wanted in [
            "use std‹namespace›::collections‹namespace›::HashMap‹struct›;",
            "count‹property+›: u32",
            "trait Shape‹interface+› {",
            "scale‹parameter› + Self::SIDES‹const›",
            "fn biggest‹function+›<T‹typeParameter+›: Ord‹interface›",
            "start‹parameter+›: T‹typeParameter›) -> T‹typeParameter› {",
            "for item‹variable+› in items‹parameter› {",
            "let mut stock‹variable+~› = Stock‹struct›::new‹function›(9);",
            "stock‹variable~›.take‹method›(amount‹variable›",
            '.names‹property›\n',
            # In a macro's arguments.
            'println‹macro›!("{}", inner‹function›(add‹variable›(1, 2)));',
        ]:
            assert wanted in shown, f"{wanted!r} isn't in\n{shown}"
    client.end()


def test_types_and_implementations():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        client.open(path, DETAILS)

        def lines(method, line_with, word):
            place = place_of(DETAILS, line_with, word)
            found = client.about(f"textDocument/{method}", path, position=place) or []
            return [it["range"]["start"]["line"] for it in found if it["uri"] == uri(path)]

        def line(text):
            return place_of(DETAILS, text, text)["line"]

        assert lines("typeDefinition", "stock.take(", "stock") == [line("struct Stock")]
        assert lines("typeDefinition", "let long", "long") == [line("struct Stock")]
        assert lines("typeDefinition", "Stock::new(9)", "new") == [line("struct Stock")]
        assert lines("implementation", "trait Shape", "Shape") == [line("impl Shape for")]
        # Its drop glue has an impl too, which nobody wrote.
        assert set(lines("implementation", "struct Stock", "Stock")) >= {line("impl Shape for"), line("impl Stock")}
        area = DETAILS.split("\n").index("    fn area(&self, scale: u32) -> u32 {")
        assert lines("implementation", "fn area", "area") == [area]

        for line_with, word, shown, target in [
            ("Self { count", "Self", "struct Stock", "struct Stock"),
            ("start: T", "T", "T: Ord + Copy + Display", "biggest<T"),
            ("{why} {left:?}", "why", "let why: &str", "amount: u32, why"),
            ("{why} {left:?}", "left", "let left: u32", "let left"),
            ("depth + 1", "depth", "let depth: u32", "inner(depth"),
            ("inner(add", "inner", "fn inner(depth: u32) -> u32", "fn inner"),
            ("wide: u64", "u64", "u64", None),
        ]:
            position = place_of(DETAILS, line_with, word)
            hover = client.about("textDocument/hover", path, position=position)
            assert hover and shown in hover["contents"]["value"], f"{word}: {hover}"
            found = client.about("textDocument/definition", path, position=position)
            if target:
                assert found["range"]["start"] == place_of(DETAILS, target, word if word != "Self" else "Stock"), word
    client.end()


def test_large_crate():
    client = Client()
    path = RATTLE / "compiler/typeck/src/checker/calls.rt"
    start = time.monotonic()
    assert client.open(path) == []
    loaded = time.monotonic()
    text = path.read_text()
    at = text.index("{\n", text.index("fn ")) + 2
    times = []
    for index in range(20):
        start_edit = time.monotonic()
        client.change(path, text[:at] + f"        let _probe = {index}u32;\n" + text[at:])
        times.append(time.monotonic() - start_edit)
    assert client.change(path, text) == []
    times.sort()
    print(f"    load {loaded - start:.2f} s, edit {times[10] * 1000:.1f} ms, worst {times[-1] * 1000:.1f} ms")
    client.end()


RENAMED = MEANINGS.replace("    let wrong: u32 = true;\n", "") + """\

fn shorthand(count: u32) -> Stock {
    let names = Vec::new();
    Stock { count, names }
}

fn captured() {
    let stock = shorthand(3);
    let Stock { count, names: _ } = stock;
    println!("{count} {count:?}");
}
"""


def test_rename():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        assert client.open(path, RENAMED) == []
        for line_with, word in [
            ("struct Stock", "Stock"), ("count: u32,", "count"), ("names: Vec<String>", "names"),
            ("enum Order", "Order"), ("Empty,", "Empty"), ("Some { amount: u32", "Some"),
            ("amount: u32 }", "amount"), ("fn take", "take"), ("self, amount", "amount"),
            ("mod inner", "inner"), ("const LIMIT", "LIMIT"), ("let mut stock", "stock"),
            ("let order", "order"), ("Some { amount } =", "amount"), ("let left", "left"),
            ("fn shorthand", "shorthand"), ("shorthand(count", "count"), ("let names", "names"),
            ("Stock { count, names: _", "count"), ("let seen", "seen"),
        ]:
            place = place_of(RENAMED, line_with, word)
            range_ = client.about("textDocument/prepareRename", path, position=place)
            assert range_, word
            found = client.about("textDocument/rename", path, position=place, newName="Fresh_1")
            (edits,) = found["changes"].values()
            new = edited(RENAMED, edits)
            assert new.count("Fresh_1") == len(edits) > 0, new
            assert client.change(path, new) == [], (word, client.errors, new)
            # Back from the last place that has the new name.
            at = [it.start() for it in re.finditer("Fresh_1", new)][-1]
            place = {"line": new.count("\n", 0, at), "character": at - new.rfind("\n", 0, at) - 1}
            found = client.about("textDocument/rename", path, position=place, newName=word)
            old = edited(new, *found["changes"].values())
            # A shorthand that was written out stays that way.
            assert client.change(path, old) == [], (word, client.errors, old)
            shortened = re.sub(r"\b(\w+): \1\b(?=[ ,])", r"\1", old)
            assert shortened == RENAMED, (word, old)
            client.change(path, RENAMED)
        for line_with, word in [("println!", "println"), ("Vec::new()", "new"), ("count: u32", "u32")]:
            place = place_of(RENAMED, line_with, word)
            try:
                client.about("textDocument/prepareRename", path, position=place)
            except AssertionError:
                continue
            raise AssertionError(f"{word} can be renamed")
    client.end()


def test_references_and_calls():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        client.open(path, RENAMED)
        place = place_of(RENAMED, "count: u32,", "count")
        lines = RENAMED.split("\n")
        for declaration, more in [(True, 1), (False, 0)]:
            found = client.about(
                "textDocument/references", path, position=place, context={"includeDeclaration": declaration}
            )
            # `self.count` twice, two literals, `stock.count` and a pattern.
            assert len(found) == 6 + more, [lines[it["range"]["start"]["line"]] for it in found]
        marks = client.about("textDocument/documentHighlight", path, position=place)
        assert len(marks) == 7, marks

        place = place_of(RENAMED, "fn shorthand", "shorthand")
        (item,) = client.about("textDocument/prepareCallHierarchy", path, position=place)
        callers = client.ask("callHierarchy/incomingCalls", {"item": item})
        assert [it["from"]["name"] for it in callers] == ["captured"], callers
        (caller,) = [it["from"] for it in callers]
        called = [it["to"]["name"] for it in client.ask("callHierarchy/outgoingCalls", {"item": caller})]
        assert "shorthand" in called, called
        found = [it["name"] for it in client.ask("workspace/symbol", {"query": "short"})]
        assert "shorthand" in found, found
    client.end()


COMPLETED = """\
#![dialect(Rust)]

use std::fmt::Debug;

/// What a shop has.
struct Stock {
    count: u32,
    names: Vec<String>,
}

enum Order {
    Empty,
    Some { amount: u32 },
}

impl Stock {
    fn take(&mut self, amount: u32) -> u32 {
        self.count -= amount;
        self.count
    }
}

fn main() {
    let mut stock = Stock { count: 9, names: Vec::new() };
    //here
}
"""


def test_completion():
    client = Client(snippets=True)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "shop.rt"
        client.open(path, COMPLETED)

        def at(written):
            """What is offered at the `^`, and the text without it."""
            text = COMPLETED.replace("//here", written)
            offset = text.index("^")
            text = text.replace("^", "", 1)
            client.change(path, text)
            place = {"line": text.count("\n", 0, offset), "character": offset - text.rfind("\n", 0, offset) - 1}
            return client.about("textDocument/completion", path, position=place), text, place

        for written, wanted, unwanted in [
            ("stock.^", ["count", "names", "take"], ["main", "Stock"]),
            ("stock.ta^", ["take"], []),
            ("stock.names.^", ["push", "len", "iter"], ["count"]),
            ("stock.names.iter().map(|it| it.^)", ["len", "clone"], []),
            ("Order::^", ["Empty", "Some"], ["main"]),
            ("st^", ["stock"], []),
            ("let other = Stock { count: 1, ^ };", ["names"], []),
            ("#[^] let x = 1;", ["derive", "test"], []),
            ("let ne^", [], ["stock", "main"]),
            ("// st^", [], ["stock"]),
            ("let text = \"st^\";", [], ["stock"]),
        ]:
            found = [it["label"] for it in ((at(written)[0] or {}).get("items", []))]
            assert all(it in found for it in wanted), (written, found[:40])
            assert not any(it in found for it in unwanted), (written, found[:40])

        found, _, _ = at("stock.ta^")
        (take,) = [it for it in found["items"] if it["label"] == "take"]
        assert take["insertTextFormat"] == 2 and "${1:amount}" in take["textEdit"]["newText"], take

        found, text, _ = at("let map = HashMa^")
        (map_,) = [it for it in found["items"] if it["label"] == "HashMap"]
        more = client.ask("completionItem/resolve", map_)
        new = edited(text, [map_["textEdit"], *more["additionalTextEdits"]])
        assert "use std::collections::HashMap;\nuse std::fmt::Debug;" in new, new
        (stock,) = [it for it in at("let other = Sto^")[0]["items"] if it["label"] == "Stock"]
        more = client.ask("completionItem/resolve", stock)
        assert more["documentation"]["value"].strip() == "What a shop has.", more

        found, text, place = at("stock.take(^")
        help_ = client.about("textDocument/signatureHelp", path, position=place)
        assert "amount: u32" in help_["signatures"][0]["label"], help_
        assert client.change(path, COMPLETED) == []
    client.end()


FIXED = """\
#![dialect(Rust)]

use std::fmt::Debug;

enum Shape {
    Dot,
    Circle(u32),
    Line { from: u32, to: u32 },
}

struct Order {
    id: u32,
    name: String,
}

fn none(it: &Shape) -> u32 {
    match it {}
}

fn one(it: Shape) -> u32 {
    match it {
        Shape::Dot => 0,
        Shape::Circle(it) if it > 3 => it,
        Shape::Line { from, .. } => from
    }
}

fn option(it: Option<u32>) -> u32 {
    match it {
        Some(it) => it,
    }
}

fn order(id: u32) -> Order {
    let name = String::new();
    Order { id }
}

fn long() -> Order {
    Order {
        id: 1,
    }
}

fn hashed() {
    let _map: HashMap<u32, u32> = HashMap::new();
}

fn main() {}
"""


def test_quick_fixes():
    client = Client()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "fixes.rt"
        errors, text = client.open(path, FIXED), FIXED
        titles = []
        while errors:
            assert len(titles) < 10, (titles, errors)
            error = errors[0]
            found = client.about(
                "textDocument/codeAction", path, range=error["range"], context={"diagnostics": [error]}
            )
            assert found, error
            titles.append(found[0]["title"])
            text = edited(text, *found[0]["edit"]["changes"].values())
            errors = client.change(path, text)
        for title in ["Add the 3 missing arms", "Add the arm `Shape::Circle(_)`", "Add the arm `None`",
                      "Import `std::collections::HashMap`"]:
            assert titles.count(title) == 1, titles
        assert "Order { id, name }" in text and "        name: todo!(),\n    }" in text, text
        # What it writes is laid out as the formatter would.
        edits = client.about("textDocument/formatting", path)
        assert len(edits) == 0 or edited(text, edits).replace("from,\n", "from\n") == text.replace("from,\n", "from\n"), text
    client.end()


def test_lenses():
    client = Client()
    path = RATTLE / "tests/runner/stack/src/tests.rt"
    client.open(path)
    found = [it["command"] for it in client.about("textDocument/codeLens", path)]
    named = [(it["title"].split(" ", 1)[1], it["arguments"][0]["name"]) for it in found]
    assert ("Run Test", "stack::tests::starts_empty") in named, named
    assert ("Run Tests", "stack::tests::nested") in named, named
    assert ("Run Tests", "stack::tests") in named, named
    launcher = HERE / "extension/launch.py"
    asked = found[0]["arguments"][0]
    command = [sys.executable, launcher, RATTLE, asked["kind"], json.dumps(asked["crates"]), asked["name"]]
    done = subprocess.run(command, capture_output=True, text=True)
    assert done.returncode == 0 and "1 passed, 0 failed" in done.stdout, done

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "hello.rt"
        text = '#![dialect(Rust)]\n\nfn main() {\n    println!("hello");\n}\n\n#[test]\nfn fails() {\n    assert!(1 == 2);\n}\n'
        path.write_text(text)
        client.open(path)
        found = [it["command"]["arguments"][0] for it in client.about("textDocument/codeLens", path)]
        for asked in found:
            command = [sys.executable, launcher, RATTLE, asked["kind"], json.dumps(asked["crates"]), asked["name"]]
            done = subprocess.run(command, capture_output=True, text=True)
            if asked["kind"] == "run":
                assert (done.returncode, done.stdout) == (0, "hello\n"), done
            else:
                assert done.returncode == 1 and "FAILED  hello::fails: panicked" in done.stdout, done
        assert {it["kind"] for it in found} == {"run", "test"}, found
        # A test's own errors are shown.
        assert lines_of(client.change(path, text.replace("1 == 2", "1 == true"))) == [8], client.errors

        text = "#![dialect(Rust)]\n\nfn main() {\n    let _ = matches!(1, 2);\n}\n"
        client.change(path, text)
        place = place_of(text, "matches!", "matches")
        found = client.about("rattle/expandMacro", path, position=place)
        assert found["name"] == "matches" and "2 => true," in found["expansion"], found
    client.end()


GOALS = """\
pub fn one() -> u32
    ensures { result ≡ 1 }
{
    2
}

pub fn half(x: u32) -> u32
    ensures { result ≤ x }
{
    x / 2
}

pub fn at(list: &[u32], index: usize) -> u32 {
    list[index]
}
"""


def test_proofs():
    client = Client()

    def prove(path):
        found = client.about("rattle/crates", path)
        assert not found["hasErrors"], client.errors
        command = [sys.executable, HERE / "extension/prove.py", RATTLE, json.dumps(found["crates"])]
        answer = json.loads(subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout)
        assert answer["failure"] is None, answer["failure"]
        return answer["errors"]

    with tempfile.TemporaryDirectory() as folder:
        # A file on its own. The default tactic proves what is true.
        path = Path(folder) / "goals.rt"
        path.write_text(GOALS)
        client.open(path)
        found = prove(path)
        assert [(it["line"], it["goal"]) for it in found] == [(4, "returns"), (14, "in_bounds-list")], found
        assert "args.index < (length args.list.now)" in found[1]["message"], found
        path.write_text(GOALS.replace("    2\n", "    1\n"))
        assert [it["line"] for it in prove(path)] == [14]

        # A package with proofs of its own, asked about by one of those.
        package = Path(folder) / "chunks"
        shutil.copytree(RATTLE / "examples/chunks", package)
        (Path(folder) / "MODULE.bazel").write_text("")
        build = package / "BUILD.bazel"
        build.write_text(build.read_text().replace('"//', '"@rattle//'))
        proof = package / "proofs/Lib.antt"
        assert prove(proof) == []
        text = proof.read_text()
        proof.write_text(text.rstrip() + " nonsense\n")
        (error,) = prove(proof)
        assert error["file"] == str(proof) and "`nonsense` is not in scope" in error["message"], error
        assert error["line"] == text.rstrip().count("\n") + 1, error
    client.end()


# The first test of the proofs checks the standard library's contracts, which takes most of a minute.
DEADLINE_SECONDS = 100


def run_one(name):
    """In a process of its own, which leads a group with its server, so that both can be ended."""
    command = [sys.executable, __file__, "--here", name]
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True
    )
    try:
        output, _ = process.communicate(timeout=DEADLINE_SECONDS)
        return process.returncode == 0, output
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        return False, process.communicate()[0] + f"no end after {DEADLINE_SECONDS} s\n"


def main():
    if sys.argv[1:2] == ["--here"]:
        globals()[f"test_{sys.argv[2]}"]()
        return
    every = [it.removeprefix("test_") for it in globals() if it.startswith("test_")]
    wanted = sys.argv[1:] or every
    # Each server uses up to 16 threads.
    with ThreadPoolExecutor(max(1, min(4, os.cpu_count() // 16))) as pool:
        outcomes = list(pool.map(run_one, wanted))
    for name, (passed, output) in zip(wanted, outcomes):
        print(f"{'ok    ' if passed else 'FAILED'}  {name}")
        if output:
            print("    " + output[-1500:].strip().replace("\n", "\n    "))
    sys.exit(0 if all(it[0] for it in outcomes) else 1)


if __name__ == "__main__":
    main()
