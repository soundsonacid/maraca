# Maraca

Unofficial language server for [Rattle](https://github.com/anthropics/rattle), packaged as a Cursor / VS Code extension (similar to `rust-analyzer` for Rust).

Supports Linux x86-64. On macOS or Windows, use Remote SSH, WSL, or a container.

## Install

### From a prebuilt `.vsix`

1. Clone Rattle at the pinned commit (required for the standard library source).

   ```sh
   git clone https://github.com/anthropics/rattle.git
   git -C rattle checkout 3237c1496bb7566637d2bacf51c67d8c984d4e56
   ```

2. Install the extension.

   ```sh
   cursor --install-extension maraca.vsix    # Cursor
   code --install-extension maraca.vsix      # VS Code
   ```

   You can also use *Extensions: Install from VSIX...* from the command palette (`Ctrl+Shift+P`). Over Remote SSH, run this from the connected remote window using a `.vsix` on the remote host.

3. Run *Developer: Reload Window*. When prompted for a Rattle checkout, select the `rattle` directory you cloned.

4. Open a `.rt` file and hover over a symbol to verify it works.

Proof checking, *Run* / *Run Test* lenses, and `antt lsp` also require a built Rattle compiler in that checkout (see [Rattle's build instructions](https://github.com/anthropics/rattle/blob/main/rattle/README.md#building-from-source)). All other LSP features work with source only.

### From source

1. Clone this repo with its `rattle` submodule.

   ```sh
   git clone --recurse-submodules <repo-url> maraca
   cd maraca
   ```

   If you already cloned without submodules, run `git submodule update --init`.

2. Build Rattle's compiler (requires [rustup](https://rustup.rs); takes ~4–6 hours on 12 cores / 32 GiB RAM).

   ```sh
   cd rattle/rattle
   (cd ../antt && rustup target add x86_64-unknown-linux-musl)
   ./bootstrap.sh
   cd ../..
   ```

   If you already have a build of the same commit elsewhere, copy `rattle`, `call-table`, `compiler`, and `cargo/release/antt` from its `rattle/build/` into `rattle/rattle/build/` instead.

3. Build the server and `.vsix` (requires Python 3.9+ and `patch`; no Node needed).

   ```sh
   ./build.sh
   ```

4. Install `build/maraca.vsix` and reload the window. Local builds set `maraca.folder` to the submodule path by default, so it won't prompt.

After making changes, re-run `./build.sh`, reinstall the `.vsix`, and reload the window.

To build a distributable `.vsix` without baking in your local path, run `./build.sh --for-others`.

## Features

- Live diagnostics from Rattle's compiler frontend
- Hover, inlay hints, and semantic highlighting
- Go to definition, type definition, and implementations; references, highlights, rename, and call hierarchy
- Completion with auto-import and signature help
- Quick fixes for missing imports, match arms, and struct fields
- *Run* and *Run Test* CodeLenses above `main` and `#[test]` functions, plus *Maraca: Expand macro at the cursor*
- Document symbols (outline), folding, selection ranges, workspace symbols, and formatting
- Inline open proof goals and proof errors on save

Proof checking in the editor is informational only; a proof is authoritative only once Rattle's own build verifies it.

The first proof check takes roughly a minute, and subsequent saves take a few seconds on small crates. Cached artifacts live in `~/.cache/maraca` (up to a few GB, safe to delete).

## Settings

| Setting | Description |
|---|---|
| `maraca.folder` | Path to the Rattle checkout directory containing `library/` |
| `maraca.proofs.onSave` | Check crate proofs on save (`true` by default). Run *Maraca: Check this crate's proofs* to trigger manually. |
| `maraca.antt.enable` | Run `antt lsp` for standalone AnTT libraries (`true` by default) |

## Troubleshooting

- **Nothing works in `.rt` files.** Check the *Rattle* channel in the Output panel and verify `maraca.folder`.
- **"nothing named `std` is in scope".** `maraca.folder` is missing files or checked out at the wrong commit.
- **Proofs aren't running.** Click the proof status bar item to inspect the log. If there is no status bar item, `build/rattle` wasn't found under `maraca.folder`.
- **`BUILD.bazel` changes aren't picked up.** Run *Maraca: Restart servers*.

## Known limitations

- `.rs` files are left to `rust-analyzer`. Maraca reads crate `.rs` files for analysis, but provides no diagnostics or editor features in them.
- A syntax error in an item header hides type errors in that file and leaves other files in the crate stale until it parses.
- References and rename only cover loaded crates (open files and their dependencies).
- Rename rejects standard library items, file-backed modules, and AnTT-referenced names.
- Contract lookup resolves names through imports only, so generated modules (`Rattle.<CRATE>.types`, etc.), fields, and operators don't resolve.
- Crate-local `.antt` files don't support hover or go-to-definition. Their diagnostics appear on save.
- Macro expansion expands only the outermost invocation.
- Standard library files symlinked into `third_party/` may show false errors if opened through the `third_party/` path.
- Opening Maraca's own source shows errors on symbols added by `compiler.patch`.
- No debugger; refactorings are limited to the quick fixes listed above.

## Development

Design notes are in [`SPEC.md`](SPEC.md).

`rattle/` stays unmodified. `./build.sh` copies the four patched compiler crates (`driver`, `resolve`, `syntax/expand`, `typeck`) into `build/compiler/` and applies `compiler.patch`. Updating the `rattle` submodule may require refreshing `compiler.patch`.

Tests require a built Rattle compiler.

```sh
tests/run.py                        # protocol tests against build/maraca
node tests/extension.js <ext-dir>   # extension tests against an installed VSIX
tests/clean.sh                      # verify zero false diagnostics across all Rattle crates
tests/sweep.py                      # randomized edit/hover/rename/completion sweep (see script header)
```

Installed extensions live under `~/.cursor/extensions` or `~/.vscode/extensions` (`~/.cursor-server/extensions` or `~/.vscode-server/extensions` over Remote SSH).

## License

Apache-2.0. See [`NOTICE`](NOTICE) for Rattle attributions.
