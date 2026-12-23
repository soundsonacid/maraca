#!/bin/bash
# Runs `sweep.py clean` over every crate of the checkout, with ten servers at once.
set -euo pipefail
tests=$(cd "$(dirname "$0")" && pwd)
cd "$tests/../rattle/rattle"
out=$(mktemp -d)
trap 'rm -r "$out"' EXIT
ls -d library/*/ compiler/*/ tools/*/ examples/*/ tests/*/ third_party/rust/*/ | sed 's,/$,,' > "$out/folders"
split -n r/10 "$out/folders" "$out/part."
jobs=()
for part in "$out"/part.*; do
  # Folder names have no spaces.
  python3 "$tests/sweep.py" clean $(cat "$part") > "$part.found" 2>&1 & jobs+=($!)
done
failed=0
for job in "${jobs[@]}"; do wait "$job" || failed=1; done
cat "$out"/part.*.found
exit $failed
