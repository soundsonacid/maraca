"""The folders where launch.py and prove.py keep what they make. A name there is CRATE-KEY, and perhaps an ending."""

import os
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

IN_USE_SECONDS = 3600


def cache_folder(name):
    """It is made if it isn't there."""
    folder = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "maraca" / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def use(path):
    """Marks it as used now."""
    os.utime(path)


def prune(folder):
    """Leaves the last version of each crate, and any that another run may be using."""
    crates = defaultdict(lambda: defaultdict(list))
    for it in os.scandir(folder):
        if found := re.fullmatch(r"(.+)-([0-9a-f]{20})(\..*)?", it.name):
            crates[found[1]][found[2]].append(it)
    for versions in crates.values():
        used = {key: max(modified(it) for it in all) for key, all in versions.items()}
        for key in sorted(used, key=used.get, reverse=True)[1:]:
            if used[key] < time.time() - IN_USE_SECONDS:
                for it in versions[key]:
                    remove(it)


def modified(entry):
    try:
        return entry.stat().st_mtime
    except FileNotFoundError:
        return 0


def remove(entry):
    if entry.is_dir(follow_symlinks=False):
        shutil.rmtree(entry.path, ignore_errors=True)
    else:
        try:
            os.unlink(entry.path)
        except FileNotFoundError:
            # Another run is pruning too.
            pass
