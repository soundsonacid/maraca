#!/usr/bin/env python3
"""Checks a crate's proofs as its author edits it, like `bazel run //PACKAGE:NAME.dev` but with no Bazel.

    prove.py RATTLE CRATES

CRATES is JSON from the server: the crate and those below it, with each after its dependencies.
It is a trial, which says what is open and gives no verdict. It writes JSON: the `errors`, each with its file,
line, column, message and goal, and in `failure` why it could not get that far. A goal has the column 0, for its
whole line. What it does goes to standard error.

What it makes stays in ~/.cache/maraca/proofs. The first run checks the logic and the standard library's
contracts, which takes most of a minute."""

import ast
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from cache import cache_folder, prune, use

LIBRARY = ["core", "os", "access", "heap", "global", "alloc", "std"]
# Each adds to the one before. A crate's own `logic` adds to all of them.
LOGICS = ["compiler_logic", "stated_logic", "logic", "linux_logic"]

# A file with no package has no proofs/, so it gets this.
DEFAULT_PROOFS = "pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic\n"

# How the compiler starts what it says after the goals, on how to answer them.
ADVICE = ("    to have the default", "    or answer each", "    if a goal is false", "    otherwise answer")


class Failure(Exception):
    pass


def rules_in(folder):
    """The rules of a folder's BUILD.bazel, by name, with those arguments that are plain values."""
    rules = {}
    for it in ast.parse((folder / "BUILD.bazel").read_text()).body:
        if isinstance(it, ast.Expr) and isinstance(it.value, ast.Call):
            values = {}
            for word in it.value.keywords:
                try:
                    values[word.arg] = ast.literal_eval(word.value)
                except ValueError:
                    pass
            if "name" in values:
                rules[values["name"]] = values
    return rules


def top_of(folder):
    """The folder of the Bazel module."""
    return next((it for it in [folder, *folder.parents] if (it / "MODULE.bazel").exists()), folder)


class Prover:
    def __init__(self, rattle):
        self.rattle = rattle
        self.compiler = rattle / "build" / "rattle"
        self.folder = cache_folder("proofs")
        stat = self.compiler.stat()
        self.version = f"{stat.st_size} {stat.st_mtime_ns}"
        self.threads = str(min(16, os.cpu_count() or 1))
        self.logics = {}
        # By name: the stem of the crate's files.
        self.made = {}

    def step(self, name, *words):
        done = subprocess.run([self.compiler, name, *words], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return done.returncode, done.stdout

    def must(self, name, *words):
        status, output = self.step(name, *words)
        if status:
            raise Failure(output or f"rattle {name} ended with {status}")

    def key(self, *parts):
        return hashlib.sha256(repr([self.version, *parts]).encode()).hexdigest()[:20]

    def resolve(self, label, package):
        """The folder and the rule's name that a label in a package leads to."""
        top = self.rattle if label.startswith("@rattle//") else top_of(package)
        label = label.removeprefix("@rattle")
        if not label.startswith("//"):
            return package, label.removeprefix(":")
        inside, _, name = label.removeprefix("//").partition(":")
        return top / inside, name or inside.rsplit("/", 1)[-1]

    def library_folder(self, label, package):
        folder, name = self.resolve(label, package)
        if folder == self.rattle / "antt":
            return folder / rules_in(folder)[name]["folder"] / "src"
        if folder == self.rattle / "logic/linux/table":
            return self.rattle / "build/call-table/src"
        return folder / "src"

    def libraries(self, rule, package):
        """The antt libraries of a crate's logic: each one's name and folder."""
        if "logic" in rule:
            folder, name = self.resolve(rule["logic"], package)
            own = rules_in(folder)[name]
            base = {"logic": own["base"]} if "base" in own else {}
            found = self.libraries(base, folder)
        else:
            folder, own = self.rattle / "bazel", None
            found = []
        rules = [own] if own else [rules_in(folder)[it] for it in LOGICS]
        for it in rules:
            found += [(name, self.library_folder(label, folder)) for label, name in it["libraries"].items()]
        return found

    def logic(self, rule, package):
        """What a crate's proofs can import. It is checked once for each build of the compiler."""
        asked = str(self.resolve(rule["logic"], package)) if "logic" in rule else ""
        if asked in self.logics:
            return self.logics[asked]
        lines, roots = [], []
        for name, folder in self.libraries(rule, package):
            paths = sorted(str(it.relative_to(folder)) for it in folder.rglob("*.antt"))
            if not paths:
                raise Failure(f"the logic's library {name} has no files in {folder}, so only Bazel can prove this crate")
            content = b"".join((folder / it).read_bytes() + b"\0" for it in paths)
            digest = hashlib.sha256(len(content).to_bytes(8, "little") + content).hexdigest()
            lines.append(" ".join([name, digest, *paths]))
            roots += ["--logic", f"{name}={folder}"]
        text = "\n".join(lines) + "\n"
        stem = self.folder / f"logic-{self.key(text)}"
        hashes, checked = Path(f"{stem}.hashes"), Path(f"{stem}.checked")
        words = ["--logic-hashes", hashes, *roots]
        if not checked.exists():
            say("checking the logic")
            hashes.write_text(text)
            partial = Path(f"{stem}.{os.getpid()}")
            partial.mkdir()
            try:
                self.must("logic", "--crate-name", "logic", "--output", partial, "--threads", self.threads, *words)
                partial.rename(checked)
            finally:
                shutil.rmtree(partial, ignore_errors=True)
        use(checked)
        self.logics[asked] = [*words, "--checked-logic", checked]
        return self.logics[asked]

    def crate_words(self, it, rule, is_contracts=False):
        name = it["name"]
        library = [name] if is_library(self.rattle, it) else []
        if is_contracts:
            library += [other for other in LIBRARY if other in self.made]
        words = ["--crate-name", name]
        if library:
            words += ["--library-crates", ",".join(library)]
        if it.get("edition"):
            words += ["--edition", f"{name}/{it['edition']}"]
        for feature in it.get("features", []):
            words += ["--feature", f"{name}/{feature}"]
        for variable, value in it.get("variables", []):
            words += ["--env", f"{name}/{variable}={value}"]
        for axiom in rule.get("axioms", []):
            words += ["--axiom", axiom]
        if "needs_type_depth" in rule:
            words += ["--max-type-depth", str(rule["needs_type_depth"])]
        return words

    def interfaces(self, it):
        words = []
        for name in it["deps"]:
            words += ["--interface", f"{self.made[name]}.rti", "--codegen-interface", f"{self.made[name]}.rtc"]
        return words

    def contracts_below(self, it):
        # No crate passes on the library's.
        names = dict.fromkeys([*[name for name in LIBRARY if name in self.made], *it["deps"]])
        return [word for name in names for word in ["--contracts", f"{self.made[name]}.contracts"]]

    def contracts(self, it):
        """Checks what the proofs of other crates rely on, unless that is done."""
        package, rule = rule_of(it)
        if rule.get("proved") is False:
            raise Failure(f"{it['name']} is below this crate and isn't proved")
        specs, logic = specs_of(package), self.logic(rule, package)
        texts = [(name, file.read_bytes()) for name, file in specs]
        texts += [(str(file), file.read_bytes()) for file in sources_of(it)]
        words = self.crate_words(it, rule, is_contracts=True)
        key = self.key(texts, words, logic, [self.made[name].name for name in it["deps"]])
        stem = self.folder / f"{it['name']}-{key}"
        done = Path(f"{stem}.done")
        with open(self.folder / f"{it['name']}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not done.exists():
                say(f"checking the contracts of {it['name']}")
                interfaces = self.interfaces(it)
                made = ["--codegen-output", f"{stem}.rtc", "--output", f"{stem}.rti"]
                self.must("interface", *words, *interfaces, *made, it["root"])
                given = [word for name, file in specs for word in ["--antt", f"{name}={file}"]]
                common = ["--threads", self.threads, "--untracked", *logic, *interfaces, *self.contracts_below(it)]
                self.must("contracts", *words, *common, *given, "--output", f"{stem}.contracts", it["root"])
            done.touch()
        self.made[it["name"]] = stem

    def trial(self, it):
        package, rule = rule_of(it)
        logic = self.logic(rule, package)
        # antt keeps what it has checked beside the output, so the next run has little to do.
        state = self.folder / f"{it['name']}-trial-{self.key(it['root'], logic)}"
        state.mkdir(exist_ok=True)
        use(state)
        words = self.crate_words(it, rule)
        if rule.get("processor"):
            words += ["--processor", rule["processor"]]
        for module in rule.get("unproved", []):
            words += ["--unproved-module", module]
        if package:
            for file in sorted((package / "proofs").rglob("*.antt")):
                words += ["--antt", f"{file.relative_to(package / 'proofs')}={file}"]
            for name, file in specs_of(package):
                words += ["--spec", f"{name}={file}"]
        else:
            (state / "Lib.antt").write_text(DEFAULT_PROOFS)
            words += ["--antt", f"Lib.antt={state / 'Lib.antt'}"]
        words += ["--threads", self.threads, "--trial", "--untracked", "--output", state / "theorem"]
        with open(state / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            say(f"checking the proofs of {it['name']}")
            words += [*logic, *self.interfaces(it), *self.contracts_below(it), it["root"]]
            status, output = self.step("theorem", *words)
        errors = errors_in(output)
        if status and not errors:
            raise Failure(output or f"rattle theorem ended with {status}")
        return errors


def say(what):
    print(what, file=sys.stderr, flush=True)


def is_library(rattle, it):
    return it["name"] in LIBRARY and Path(it["root"]).is_relative_to(rattle / "library" / it["name"])


def rule_of(it):
    """The crate's package and its rule. A file on its own has neither."""
    for folder in Path(it["root"]).parents:
        if (folder / "BUILD.bazel").exists():
            rules = rules_in(folder)
            return (folder, rules[it["name"]]) if it["name"] in rules else (None, {})
    return None, {}


def specs_of(package):
    """The files that say what a crate's contracts mean, with the names that the compiler knows them by."""
    if not package:
        return []
    found = [(str(it.relative_to(package / "specs")), it) for it in sorted((package / "specs").rglob("*.antt"))]
    lemmas = package / "lemmas"
    found += [(f"Lemmas/{it.relative_to(lemmas)}", it) for it in sorted(lemmas.rglob("*.antt"))]
    impls = [package / "proofs/Impls.antt", *sorted((package / "proofs/Impls").rglob("*.antt"))]
    return found + [(f"../{it.relative_to(package)}", it) for it in impls if it.exists()]


def sources_of(it):
    root = Path(it["root"])
    if rule_of(it)[0]:
        return sorted(file for file in root.parent.rglob("*") if file.is_file())
    return [root]


def errors_in(output):
    """Each goal is an error of its own, at the line that it is about."""
    errors = []
    for block in re.split(r"^(?=error: |found \d+ error)", output, flags=re.M):
        found = re.match(r"error: (.*?)\n *--> (.*):(\d+):(\d+)\n(.*)", block, re.S)
        if not found:
            continue
        title, file, line, column, rest = found.groups()
        # The quoted source goes, since the editor shows it.
        about = [it for it in rest.rstrip().split("\n") if not re.match(r" *\d* \|", it)]
        goals = [index for index, it in enumerate(about) if re.match(r"    goal \S+, line \d+ : ", it)]
        if not goals:
            message = "\n".join([title, *about]).rstrip()
            errors.append({"file": file, "line": int(line), "column": int(column), "message": message, "goal": None})
            continue
        known = [it.strip() for it in about[: goals[0]]]
        advice = [index for index, it in enumerate(about) if it.startswith(ADVICE)]
        for start, end in zip(goals, [*goals[1:], advice[0] if advice else len(about)]):
            name, at, goal = re.match(r"    goal (\S+), line (\d+) : (.*)", about[start]).groups()
            goal = "\n".join([goal, *[it.strip() for it in about[start + 1 : end]]])
            message = "\n".join([f"open goal `{name}`: {goal}", *(["given", *[f"  {it}" for it in known]] if known else [])])
            errors.append({"file": file, "line": int(at), "column": 0, "message": message, "goal": name})
    return errors


def main():
    rattle, crates = Path(sys.argv[1]), json.loads(sys.argv[2])
    answer = {"errors": [], "failure": None}
    try:
        if rule_of(crates[-1])[1].get("proved") is not False:
            prover = Prover(rattle)
            for it in crates[:-1]:
                prover.contracts(it)
            answer["errors"] = prover.trial(crates[-1])
            prune(prover.folder)
    except Failure as failure:
        answer["failure"] = str(failure)
    except (KeyError, SyntaxError) as error:
        answer["failure"] = f"a BUILD.bazel has something that only Bazel can read: {error}"
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
