#!/bin/bash
# Builds build/maraca, the language server, and packs it with the extension as build/maraca.vsix.
#
#     build.sh [--for-others]     the last as for pack.py
#
# It needs the compiler, rattle/rattle/build/rattle, and changes nothing in rattle/.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
[ -e "$here/rattle/rattle/library" ] || { echo "error: rattle/ is empty. Run: git submodule update --init" >&2; exit 1; }
cd "$here/rattle/rattle"
[ -x build/rattle ] || { echo "error: there is no compiler in $PWD/build. README.md says how to get it" >&2; exit 1; }

# The server reads more from the compiler than that gives, so these crates are built from a changed copy.
copy=$here/build/compiler
rm -rf "$copy"
for crate in compiler/driver compiler/resolve compiler/syntax/expand compiler/typeck; do
  mkdir -p "$copy/$crate"
  # Some files are links to third_party/.
  cp -rL "$crate/src" "$copy/$crate/src"
done
patch --quiet --strip=1 --directory="$copy" < "$here/compiler.patch"

# The bootstrap's functions that list a crate and those below it. The rest of that file sets up Cargo.
eval "$(sed -n '/^name() {/,/^}/p; /^root() {/,/^}/p; /^crates() (/,/^)/p' bootstrap/steps.sh)"
# Its own doesn't know another repository's labels.
dependencies() {
  [ "$1" = library/core ] || echo library/core
  sed -En 's|^ *(deps = \[)?"(@rattle)?//([^"]*).*|\3|p' "${1%:*}/BUILD.bazel"
}

words=()
for crate in $(crates "$here"); do
  if [ "$crate" = "$here" ]; then word=maraca; else word=$(name "$crate"); fi
  if [ -d "$copy/${crate%:*}/src" ]; then word+="=$(root "$copy/$crate")"; else word+="=$(root "$crate")"; fi
  for below in $(dependencies "$crate"); do word+=",$(name "$below")"; done
  words+=("$word")
done
build/rattle build --unproved --crate-name maraca --output "$here/build/maraca" \
  --library-crates core,os,access,heap,global,alloc,std "${words[@]}"
"$here/pack.py" "$@"
