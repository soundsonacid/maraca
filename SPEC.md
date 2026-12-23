# Maraca

rust-analyzer for Rattle, built against the checkout in `rattle/` and installed into Cursor from a local `.vsix`. No extension store. [`README.md`](README.md) says how, and what the limits are.

## Shape

Two pieces.

1. **`maraca`**, a server written in Rattle that links the compiler's own crates (`driver`, `resolve`, `typeck`, `syntax`) and speaks LSP over stdio. It holds one incremental `Session` per crate for as long as the editor is open. Names, types and errors are therefore the compiler's, not a second implementation's.
2. **A small VS Code extension**, which Cursor runs as is. It has the grammar, the settings and the server itself, and starts two servers: `maraca` for `.rt` and the existing `antt lsp` for `.antt`.

The server is built with `rattle build --unproved`. It gives no verdict and nothing that leads to one reads its output.

## Measured (December 2026, EPYC 9555P, probe on `driver::Session`)

| What | Time |
|---|---|
| Compile the front end and the probe from source, 32 threads | 1.2 s |
| Load `core` .. `std` from source, cold | 0.5 s |
| Load all 69 crates up to and including `driver`, cold | 4.2 s |
| First check of `driver` | 121 ms |
| Errors for `typeck` after an edit to a body, over the protocol | 4.5 ms (worst of 20: 5.5 ms) |
| Check `bank` again after a new item | 1.4 ms |
| Check `driver` again after a new item in its root | 341 ms |
| Type all of `bank`'s 12 bodies again | 2.6 ms |

So a check can run on each keystroke, and a query can type its function again instead of caching trees.

## Loop

One thread reads messages, one owns the sessions. An edit replaces the text in an overlay that implements `files::Files` over the disk, then calls `read_again`, or `load` if the module tree changed. Every message that has arrived is handled before the crates are checked, so a burst of edits is checked once.

Positions are UTF-16 unless the client offers UTF-8. `SourceFile` counts bytes, so one module converts.

## Code that doesn't parse

`Session::resolve` stops at the first syntax error in the crate, so one missing `;` would silence every type error. The server avoids that without changing the compiler:

- A function whose body doesn't parse is given to the session with that body replaced by `loop {}` and spaces, of equal length. Every other span stays right, and the rest of the crate is checked.
- The parser's own errors for that body are still shown.
- If an item's header is what doesn't parse, the session isn't told of the edit's meaning: that file shows only syntax errors, and the crate's other files keep their last errors.
- A module that has no file is given to the session as an empty one, and its `mod` line gets the error.
- Completion parses the body with a made-up name at the cursor, so `x.` becomes `x.name`.

## The change to the compiler

A body with a type error yields only errors: `try_typed_bodies` returns `Err`, and the tree is dropped. Hover and completion have to work in exactly such a body.

`Session::types_in` in `driver/src/inspect.rt` checks an item's body, stops before elaborating it, and gives the caller `typeck::Tree` and the `Inference`, whether or not there were errors. `Definitions::meanings` in `resolve` looks a path up in a module. `Session` also lends its `Definitions`, and `Tree` its variables and patterns. `Origins::calls` in `expand` lists the macro calls. The existing passes don't change. `typeck` says a tree with errors "may be ill typed", so nothing may elaborate it; the server only reads spans, types and ids.

Upstream takes no contributions, so all this is in `compiler.patch`, made against commit `3237c1496`, which the submodule `rattle/` is at. `build.sh` applies it to a copy of the four crates in `build/compiler`. The submodule and its proofs stay as they are.

## Features

| rust-analyzer | From |
|---|---|
| Diagnostics while typing, with related places | `Session::check`, `cli::messages` |
| Highlighting | TextMate grammar |
| Outline, breadcrumbs, folding, expand selection | `syntax` |
| Format on save | `tools/format` |
| Hover: type, signature, docs, and `requires`/`ensures` | typed tree, `written`, source comments |
| Go to definition, type definition and implementation, into `std` too | ids in the typed tree, `Session::written` of the owning crate |
| Inlay hints: `let` types, parameter names, chains, closure returns | typed tree |
| Semantic tokens | typed tree |
| Completion: fields, methods, paths, locals, keywords | `BodyScope`, `Items`, trait solver |
| Auto-import | `Diagnostic::imports` |
| Signature help | typed tree |
| Find references, highlight, rename, call hierarchy | typing each body whose text has the name |
| Workspace symbols | `Items` |
| Run and Test above `main` and `#[test]`, expand macro | `rattle build`, `expand` |
| Quick fixes: import, missing match arms, missing fields | errors that carry the names |
| Open goals inside contracts and proofs | `rattle theorem --trial`, on save |
| Hover and go to definition inside `requires { .. }` and other AnTT | the text of the imports and of the modules they name |

Not planned: rust-analyzer's refactoring assists (extract function, inline and so on), about 200 of them; structural search; a debugger.

## Proofs

`extension/prove.py` runs the compiler's own steps without Bazel: `logic` once, `interface` and `contracts` for each crate below, then `theorem --trial --untracked`. What it makes is kept by a hash of everything that went in. A trial gives no verdict. A new save ends the trial that is running, but never the slow first check of the standard library.

A file with no package has no `proofs/`, so it gets the default tactic, and only what that can't prove shows.

## Finding the crates

In order:

1. `BUILD.bazel`: the literal `name`, `root`, `deps`, `crate_edition`, `crate_features` and `crate_env` of `rattle_library` and `rattle_binary`. Bazel isn't run. An `alias` leads to its default, and a dependency that a package's own macro makes counts if its source is there or under `build/`.
2. Otherwise, the opened file is a crate root that depends on `core` and `std`.

A `rattle-project.json`, like `rust-project.json`, can come first in this list once a project needs one.

Crates load when a file of theirs, or of a crate above them, is opened. This repository has over a thousand BUILD files, so the workspace isn't loaded whole. Find references covers loaded crates only.

## Tests

`tests/run.py` speaks LSP to the real binary over a pipe, with a test for each behaviour. `tests/extension.js` runs the extension with a stand-in for the editor. Beyond those:

- `tests/clean.sh` opens every crate of the checkout. None may show an error, and each has to show one that is planted.
- `tests/sweep.py edits` compares the answers after random edits and their reversal with a fresh server's.
- `tests/sweep.py rename` renames random names, and the crate has to have no error afterwards.
