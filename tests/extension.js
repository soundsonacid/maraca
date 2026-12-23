// Runs an installed extension with a stand-in for the editor: `node extension.js FOLDER`. The servers' client is a
// stand-in too, but `prove.py` and the commands that a lens would run are real.

const assert = require("assert");
const fs = require("fs");
const Module = require("module");
const os = require("os");
const path = require("path");

const EXTENSION = path.resolve(process.argv[2]);
const RATTLE = path.join(__dirname, "../rattle/rattle");
const folder = fs.mkdtempSync(path.join(os.tmpdir(), "rattle-"));
const file = path.join(folder, "goals.rt");
fs.writeFileSync(file, "pub fn one() -> u32\n    ensures { result ≡ 1 }\n{\n    2\n}\n");

const seen = { commands: {}, tasks: [], status: [], errors: [], requests: [] };
const settings = { folder: RATTLE, "proofs.onSave": true, "antt.enable": true };
let onSave;
let finished;

class Diagnostics extends Map {
  dispose() {}
}
const shown = new Diagnostics();
const disposable = { dispose() {} };

const vscode = {
  ConfigurationTarget: { Global: 1 },
  DiagnosticSeverity: { Error: 0, Warning: 1 },
  StatusBarAlignment: { Left: 1 },
  TaskScope: { Workspace: 2 },
  ViewColumn: { Beside: -2 },
  Position: class { constructor(line, character) { Object.assign(this, { line, character }); } },
  Range: class { constructor(start, end) { Object.assign(this, { start, end }); } },
  Diagnostic: class { constructor(range, message, severity) { Object.assign(this, { range, message, severity }); } },
  EventEmitter: class { event() {} fire() {} dispose() {} },
  ProcessExecution: class { constructor(process, args) { Object.assign(this, { process, args }); } },
  Task: class { constructor(definition, scope, name, source, execution) { Object.assign(this, { definition, name, execution }); } },
  Uri: { file: (it) => it, parse: (it) => it },
  commands: { registerCommand: (name, run) => ((seen.commands[name] = run), disposable) },
  languages: { createDiagnosticCollection: () => shown },
  tasks: { executeTask: async (it) => seen.tasks.push(it) },
  window: {
    createOutputChannel: () => ({ append() {}, appendLine: (it) => seen.errors.push(it), show() {}, dispose() {} }),
    createStatusBarItem: () => ({
      show() {
        seen.status.push(this.text);
        if (!this.text.includes("sync")) finished();
      },
      dispose() {},
    }),
    showErrorMessage: (it) => seen.errors.push(it),
    showInformationMessage: async (it, button) => button,
    showOpenDialog: async () => [{ fsPath: path.dirname(RATTLE) }],
  },
  workspace: {
    createFileSystemWatcher: () => disposable,
    getConfiguration: () => ({
      get: (name) => settings[name],
      update: async (name, value) => (settings[name] = value),
    }),
    onDidSaveTextDocument: (run) => ((onSave = run), disposable),
    registerTextDocumentContentProvider: () => disposable,
    saveAll: async () => {},
  },
};

const crate = (name, deps) => ({ name, root: `${RATTLE}/library/${name}/src/lib.rt`, deps });
const crates = [
  crate("core", []), crate("os", ["core"]), crate("access", ["core", "os"]), crate("global", ["core"]),
  crate("alloc", ["core", "global"]), crate("heap", ["core", "access", "os"]),
  crate("std", ["core", "access", "alloc", "global", "heap", "os"]),
  { name: "goals", root: file, deps: ["core", "std"] },
];
class LanguageClient {
  constructor(id, name, server, options) {
    seen.middleware = options.middleware;
  }
  async start() {}
  async stop() {}
  async sendRequest(method) {
    seen.requests.push(method);
    return { crates, hasErrors: false };
  }
}

const load = Module._load;
Module._load = (name, ...rest) =>
  name === "vscode" ? vscode : name === "vscode-languageclient/node" ? { LanguageClient } : load(name, ...rest);
const extension = require(path.join(EXTENSION, "extension.js"));

const saved = async (text) => {
  fs.writeFileSync(file, text);
  const done = new Promise((resolve) => (finished = resolve));
  await onSave({ languageId: "rattle", uri: `file://${file}` });
  await done;
};

(async () => {
  fs.accessSync(path.join(EXTENSION, "maraca"), fs.constants.X_OK);
  const context = { subscriptions: [] };
  await extension.activate(context);
  const declared = require(path.join(EXTENSION, "package.json")).contributes.commands.map((it) => it.command);
  for (const name of declared) assert(seen.commands[name], `${name} isn't registered`);

  const text = fs.readFileSync(file, "utf8");
  await saved(text);
  const [goal] = shown.get(file);
  assert.equal(goal.range.start.line, 3);
  assert.equal(goal.severity, vscode.DiagnosticSeverity.Warning);
  assert.match(goal.message, /open goal `returns`: ⟦result ≡ 1⟧/);
  await saved(text.replace("    2\n", "    1\n"));
  assert.equal(shown.size, 0);
  assert.match(seen.status.at(-1), /goals: proofs pass/);

  // A second save ends the first one's check.
  onSave({ languageId: "rattle", uri: `file://${file}` });
  await saved(text);
  assert.equal(shown.get(file).length, 1);

  settings["proofs.onSave"] = false;
  const count = seen.requests.length;
  assert(!onSave({ languageId: "rattle", uri: `file://${file}` }));
  assert.equal(seen.requests.length, count);

  await seen.commands["maraca.launch"]({ kind: "test", name: "goals::x", crates });
  const { process: program, args } = seen.tasks[0].execution;
  assert.equal(program, "python3");
  assert(fs.existsSync(args[0]), args[0]);
  assert.deepEqual([args[1], args[2], JSON.parse(args[3]), args[4]], [RATTLE, "test", crates, "goals::x"]);

  // `antt lsp` knows nothing of a crate's files, but what it says of others counts.
  const kept = (fsPath) => {
    let codes;
    const found = [{ code: "NoModule" }, { code: "Parse" }];
    seen.middleware.handleDiagnostics({ fsPath }, found, (_, it) => (codes = it.map((it) => it.code)));
    return codes;
  };
  assert.deepEqual(kept(`${RATTLE}/examples/chunks/proofs/Lib.antt`), ["Parse"]);
  assert.deepEqual(kept(`${RATTLE}/library/core/specs/Lists.antt`), ["Parse"]);
  assert.deepEqual(kept(path.join(folder, "Scratch.antt")), ["NoModule", "Parse"]);

  // With no folder set, it asks for one.
  await extension.deactivate();
  settings.folder = "";
  await seen.commands["maraca.restart"]();
  await new Promise(setImmediate);
  assert.equal(settings.folder, RATTLE);
  assert.deepEqual(seen.errors, []);

  // A checkout that isn't built has no proofs and runs nothing, and says so only when asked.
  settings.folder = path.join(folder, "unbuilt");
  fs.mkdirSync(path.join(settings.folder, "library/std"), { recursive: true });
  settings["proofs.onSave"] = true;
  await seen.commands["maraca.restart"]();
  assert(!onSave({ languageId: "rattle", uri: `file://${file}` }));
  assert.deepEqual(seen.errors, []);
  await seen.commands["maraca.launch"]({ kind: "test", name: "", crates });
  assert.equal(seen.tasks.length, 1);
  assert.match(seen.errors.pop(), /has no build\/rattle/);

  for (const it of context.subscriptions) it.dispose();
  await extension.deactivate();
  fs.rmSync(folder, { recursive: true });
  console.log("ok      extension");
})().catch((error) => {
  console.error(error, seen.status, seen.errors);
  process.exit(1);
});
