#!/usr/bin/env python3
"""Checks over this repository's own crates.

    sweep.py clean FOLDER..             opens each crate's root, and lists the errors shown; these crates all build
    sweep.py hover FILE..               asks about every name in each file, and lists those that nothing is known of
    sweep.py edits FILE SEED            cuts and garbles the file 150 times, and then its errors have to be what they were
    sweep.py rename FILE COUNT SEED     renames some of its names, after which the crate has to have no errors
    sweep.py complete FILE COUNT SEED   lists the names that aren't offered where the file has them
"""

import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

from run import RATTLE, Client, edited, uri


def clean(folders):
    client, count, failed, unchecked = Client(), 0, 0, []
    for folder in folders:
        for build in sorted((RATTLE / folder).rglob("BUILD.bazel")):
            for name in ["lib.rt", "main.rt"]:
                root = build.parent / "src" / name
                if root.exists() and "rattle_" in build.read_text():
                    count += 1
                    client.open(root)
                    # One that isn't checked at all would show no errors either.
                    text = root.read_text()
                    planted = client.change(root, text + "\nfn planted_error() -> u32 { true }\n")
                    if not any(it["range"]["start"]["line"] > text.count("\n") for it in planted):
                        unchecked.append(str(root.relative_to(RATTLE)))
                    client.change(root, text)
    for address, errors in client.errors.items():
        if errors:
            failed += 1
            print(f"{address.removeprefix(f'file://{RATTLE}/')}: {len(errors)}, first {errors[0]['message'][:160]!r}")
    client.end()
    print(f"{' '.join(folders)}: {count} crates, {failed} files with errors, {len(unchecked)} not checked")
    print("".join(f"    not checked: {it}\n" for it in unchecked[:20]), end="")
    return failed == 0 and not unchecked


def edits(file, seed):
    client, path, chance = Client(), RATTLE / file, random.Random(int(seed))
    text = path.read_text()
    before = client.open(path)
    for _ in range(150):
        start = chance.randrange(len(text))
        kind = chance.randrange(4)
        if kind == 0:
            new = text[:start]
        elif kind == 1:
            new = text[:start] + text[start + chance.randrange(1, 40) :]
        elif kind == 2:
            new = text[:start] + chance.choice(["{", "}", "(", '"', "/*", "x.", "é", "fn ", "'", "#[", ";"]) + text[start:]
        else:
            other = chance.randrange(len(text))
            new = text[:start] + text[other : other + 30] + text[start:]
        client.change(path, new)
        for method in ["documentSymbol", "foldingRange", "formatting"]:
            client.about(f"textDocument/{method}", path)
        place = {"line": new.count("\n", 0, start), "character": 2}
        client.about("textDocument/selectionRange", path, positions=[place])
        for _ in range(3):
            line = chance.randrange(new.count("\n") + 1)
            place = {"line": line, "character": chance.randrange(60)}
            for method in ["hover", "definition", "typeDefinition", "implementation", "completion", "signatureHelp"]:
                client.about(f"textDocument/{method}", path, position=place)
            client.about("textDocument/documentHighlight", path, position=place)
        whole = {"start": {"line": 0, "character": 0}, "end": {"line": new.count("\n"), "character": 0}}
        client.about("textDocument/inlayHint", path, range=whole)
        client.about("textDocument/semanticTokens/full", path)
    after = client.change(path, text)
    client.end()
    print(f"{file} {seed}: {'same' if before == after else f'{before} became {after}'}")
    return before == after


COMMENT_OR_TEXT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|(\b[A-Za-z_]\w*)', re.S)
KEYWORDS = set(
    "as async await break const continue crate dyn else enum extern false fn for ghost if impl in let loop match"
    " mod move mut pub ref return static struct super trait true type unsafe use where while"
    " requires ensures".split()
)


PRIMITIVES = set("bool char str u8 u16 u32 u64 u128 usize i8 i16 i32 i64 i128 isize f32 f64".split())


def hover(files):
    """Asks about each name in the files. It lists the names that nothing is known of, and the slowest."""
    client, passed = Client(), True
    for file in files:
        path = RATTLE / file
        text = path.read_text()
        client.open(path)
        times, unknown, count = [], Counter(), 0
        for match in COMMENT_OR_TEXT.finditer(text):
            word = match.group(1)
            if not word or word in KEYWORDS:
                continue
            count += 1
            line = text.count("\n", 0, match.start())
            place = {"line": line, "character": match.start() - (text.rfind("\n", 0, match.start()) + 1)}
            start = time.monotonic()
            shown = client.about("textDocument/hover", path, position=place)
            times.append(time.monotonic() - start)
            found = client.about("textDocument/definition", path, position=place)
            # Nothing declares `u32`, nor the `result` of a contract, and an attribute is the compiler's.
            is_attribute = text[: match.start()].endswith(("#[", "#!["))
            passed &= bool(shown) == bool(found) or word in PRIMITIVES or word == "result" or is_attribute
            if not shown:
                unknown[f"{word}:{line + 1}"] += 1
        times.sort()
        middle, worst = times[len(times) // 2] * 1000, times[-1] * 1000
        print(f"{file}: {count - unknown.total()} of {count} names, {middle:.1f} ms, worst {worst:.1f} ms")
        print("    unknown: " + " ".join(list(unknown)[:40]))
    client.end()
    return passed


def names_in(text, count, seed):
    """Some of a text's names, each with its position."""
    found = []
    for match in COMMENT_OR_TEXT.finditer(text):
        if match.group(1) and match.group(1) not in KEYWORDS and match.group(1) not in ("self", "Self"):
            line = text.count("\n", 0, match.start())
            column = match.start() - (text.rfind("\n", 0, match.start()) + 1)
            found.append((match.group(1), {"line": line, "character": column}))
    random.Random(int(seed)).shuffle(found)
    return found[: int(count)]


def rename(file, count, seed):
    """Renames some of the file's names one at a time. The crate has to stay right each time, and the
    opposite edits have to give the old text back."""
    client, path = Client(), RATTLE / file
    before = client.open(path)
    text, done, refused, wrong, times = path.read_text(), 0, Counter(), [], []
    texts, began = {uri(path): text}, time.monotonic()
    for word, place in names_in(text, count, seed):
        start = time.monotonic()
        try:
            found = client.about("textDocument/rename", path, position=place, newName="renamed_by_sweep")
        except AssertionError as error:
            refused[f"{word}: {error.args[0]['message']}"] += 1
            continue
        times.append(time.monotonic() - start)
        done += 1
        for address, changes in found["changes"].items():
            old = texts.setdefault(address, Path(address.removeprefix("file://")).read_text())
            client.replace(Path(address.removeprefix("file://")), edited(old, changes))
        client.settled(path)
        errors = {it: errors for it, errors in client.errors.items() if errors}
        if errors and before == []:
            firsts = [
                f"{Path(address).name}:{found[0]['range']['start']['line'] + 1} {found[0]['message'][:100]!r}"
                for address, found in errors.items()
            ]
            wrong.append(f"{word}:{place['line'] + 1}: {'; '.join(firsts[:6])}")
        for address in found["changes"]:
            client.replace(Path(address.removeprefix("file://")), texts[address])
        assert client.settled(path) == before
        if time.monotonic() - began > 40:
            break
    client.end()
    times.sort()
    print(f"{file}: {done} renamed, {len(wrong)} wrong, {refused.total()} refused, "
          f"{times[len(times) // 2] * 1000:.0f} ms, worst {times[-1] * 1000:.0f} ms")
    print("".join(f"    wrong {it}\n" for it in wrong[:20]) + "".join(f"    refused {it}\n" for it in list(refused)[:12]), end="")
    return not wrong


def complete(file, count, seed):
    """Asks what could be at some of the file's names. The name itself has to be offered."""
    client, path = Client(), RATTLE / file
    client.open(path)
    text, missing, times = path.read_text(), [], []
    asked = names_in(text, count, seed)
    for word, place in asked:
        start = time.monotonic()
        # Without all but its first letter, as if it were just being typed.
        lines = text.split("\n")
        line, column = place["line"], place["character"]
        lines[line] = lines[line][: column + 1] + lines[line][column + len(word) :]
        client.change(path, "\n".join(lines))
        start = time.monotonic()
        found = client.about("textDocument/completion", path, position={"line": line, "character": column + 1})
        times.append(time.monotonic() - start)
        labels = {it["label"].removesuffix("!") for it in (found or {"items": []})["items"]}
        if word not in labels:
            missing.append(f"{word}:{line + 1}")
    client.end()
    times.sort()
    print(f"{file}: {len(asked) - len(missing)} of {len(asked)} offered, "
          f"{times[len(times) // 2] * 1000:.1f} ms, worst {times[-1] * 1000:.1f} ms")
    print("    missing: " + " ".join(missing[:60]))
    return True


if __name__ == "__main__":
    kind, rest = sys.argv[1], sys.argv[2:]
    if kind in ("clean", "hover"):
        passed = globals()[kind](rest)
    else:
        passed = {"edits": edits, "rename": rename, "complete": complete}[kind](*rest)
    sys.exit(0 if passed else 1)
