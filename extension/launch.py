#!/usr/bin/env python3
"""Runs a program or its tests, for the lenses of the extension. Nothing is proved.

    launch.py RATTLE run CRATES
    launch.py RATTLE test CRATES [NAME]     the test of this name, or those in this module, or else all

CRATES is JSON from the server: the crate and those below it, with each after its dependencies.
What it builds stays in ~/.cache/maraca/runs, and a crate is only built again after a change."""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cache import cache_folder, prune, use

LIBRARY = "core,os,access,heap,global,alloc,std"
HARNESS = ["core", "std"]


class Builder:
    def __init__(self, rattle):
        self.rattle, self.built = rattle, {}
        self.compiler = rattle / "build" / "rattle"
        self.folder = cache_folder("runs")
        stat = self.compiler.stat()
        self.version = f"{stat.st_size} {stat.st_mtime_ns}"

    def step(self, name, crate, output, *words):
        """Writes the output under another name until it is whole, since another run may want it too."""
        partial = output.with_name(f"{output.name}.{os.getpid()}")
        command = [self.compiler, name, "--crate-name", crate, "--library-crates", LIBRARY, "--output", partial, *words]
        done = subprocess.run(command, stderr=subprocess.PIPE, text=True)
        errors = "".join(it for it in done.stderr.splitlines(True) if "this build checks no proof" not in it)
        if done.returncode:
            sys.exit(errors or f"rattle {name} failed")
        sys.stderr.write(errors)
        partial.rename(output)

    def crate(self, it, has_tests=False, tag=""):
        """Makes a crate's interfaces, its object and its list of tests, unless they are there."""
        below = [self.built[name] for name in it["deps"]]
        options = options_of(it) + (["--tests"] if has_tests else [])
        key = hashlib.sha256(repr([self.version, it["root"], options, tag, [stem.name for stem in below]]).encode())
        folder = Path(it["root"]).parent
        for file in sorted(it for it in folder.rglob("*") if it.is_file()):
            key.update(f"{file.relative_to(folder)}\0".encode() + hashlib.sha256(file.read_bytes()).digest())
        stem = self.folder / f"{it['name']}-{key.hexdigest()[:20]}"
        self.built[it["name"]] = stem
        # An `include!` may lead out of the folder, so the crate asked for is always built.
        if not has_tests and not tag and stem.with_suffix(".rti").exists():
            use(stem.with_suffix(".rti"))
            return stem
        for file in below:
            options += ["--interface", file.with_suffix(".rti"), "--codegen-interface", file.with_suffix(".rtc")]
        steps = [("object", stem.with_suffix(".rto"), "--baseline", *options, it["root"])]
        if has_tests:
            steps.append(("test-list", stem.with_suffix(".tests"), *options, it["root"]))
        # The interface is last, so the rest is there if it is.
        self.together([(name, it["name"], *rest) for name, *rest in steps])
        layouts = stem.with_suffix(".rtc")
        self.step("interface", it["name"], stem.with_suffix(".rti"), *options, "--codegen-output", layouts, it["root"])
        return stem

    def together(self, steps):
        with ThreadPoolExecutor() as pool:
            for _ in pool.map(lambda it: self.step(*it), steps):
                pass

    def harness(self, crate, root, name):
        """A program that runs the crate's tests one at a time."""
        plan = {"name": name, "root": str(self.rattle / "bazel/harness" / root), "deps": [*HARNESS, crate["name"]]}
        stem = self.crate(plan, tag=name)
        objects = [it.with_suffix(".rto") for other, it in self.built.items() if not other.endswith("harness")]
        self.step("link", name, stem.with_suffix(".run"), "--unproved", *objects, stem.with_suffix(".rto"))
        stem.with_suffix(".run").chmod(0o755)
        return stem.with_suffix(".run")


def options_of(it):
    name, words = it["name"], []
    if it.get("edition"):
        words += ["--edition", f"{name}/{it['edition']}"]
    for feature in it.get("features", []):
        words += ["--feature", f"{name}/{feature}"]
    for variable, value in it.get("variables", []):
        words += ["--env", f"{name}/{variable}={value}"]
    return words


def run(rattle, crates):
    name = crates[-1]["name"]
    output = cache_folder("runs") / name
    words = [f"{it['name']}={','.join([it['root'], *it['deps']])}" for it in crates]
    options = [word for it in crates for word in options_of(it)]
    command = [rattle / "build" / "rattle", "build", "--unproved", "--crate-name", name, "--output", output]
    done = subprocess.run([*command, "--library-crates", LIBRARY, *options, *words])
    if done.returncode:
        sys.exit(done.returncode)
    os.execv(output, [str(output)])


def test(rattle, crates, wanted):
    builder = Builder(rattle)
    for it in crates[:-1]:
        builder.crate(it)
    crate = crates[-1]
    stem = builder.crate(crate, has_tests=True)
    lines = stem.with_suffix(".tests").read_text().splitlines()
    chosen = [it for it in lines if not wanted or is_wanted(it.split(" ")[1], wanted)]
    if not chosen:
        sys.exit(f"{crate['name']} has no test {wanted}".rstrip())
    if wanted and len(chosen) == 1:
        # A test that is asked for by name runs even if it is ignored.
        chosen = [it.replace(" ignored", " ", 1) if it.split(" ")[2:3] == ["ignored"] else it for it in chosen]
    listed = stem.with_suffix(".chosen")
    listed.write_text("\n".join(chosen) + "\n")
    plain = builder.harness(crate, "plain.rt", "harness")
    with_io = builder.harness(crate, "with_io.rt", "io_harness")
    prune(builder.folder)
    sys.exit(subprocess.run([rattle / "bazel" / "run_tests.sh", plain, with_io, listed]).returncode)


def is_wanted(name, wanted):
    return name == wanted or name.startswith(wanted + "::")


if __name__ == "__main__":
    folder, kind, plan, *rest = sys.argv[1:]
    if kind == "run":
        run(Path(folder), json.loads(plan))
    else:
        test(Path(folder), json.loads(plan), rest[0] if rest else "")
