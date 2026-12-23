// Starts maraca, which is beside this file, for .rt files, and the `antt lsp` of Rattle's checkout for .antt files.

const fs = require("fs");
const path = require("path");
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");
const { Proofs } = require("./proofs");

const EXPANSION = "rattle-expansion";

let clients = [];
let expansion = "";

function setting(name) {
  return vscode.workspace.getConfiguration("maraca").get(name);
}

// Whether an .antt file is a crate's. It imports modules that only the compiler can make, so `antt lsp` finds
// no library that has it, and what checks it is `prove.py`.
function isOfCrate(file) {
  for (let inner = file, folder = path.dirname(file); folder !== inner; inner = folder, folder = path.dirname(folder)) {
    if (fs.existsSync(path.join(folder, "BUILD.bazel"))) {
      return ["specs", "lemmas", "proofs"].includes(path.basename(inner));
    }
  }
  return false;
}

const middleware = {
  handleDiagnostics(uri, diagnostics, next) {
    const isNoise = (it) => it.code === "NoModule" && isOfCrate(uri.fsPath);
    next(uri, diagnostics.filter((it) => !isNoise(it)));
  },
};

function client(id, name, command, args, pattern) {
  if (!fs.existsSync(command)) {
    vscode.window.showErrorMessage(`${name}: there is no ${command}.`);
    return;
  }
  const watcher = vscode.workspace.createFileSystemWatcher(pattern);
  const made = new LanguageClient(
    id,
    name,
    { command, args },
    {
      documentSelector: [{ scheme: "file", language: id }],
      synchronize: { fileEvents: watcher },
      middleware,
    },
  );
  clients.push({ id, made, watcher });
  return made.start();
}

async function chooseFolder() {
  const choose = "Choose folder";
  const message = "Maraca needs a checkout of Rattle, for its standard library. Which folder is it in?";
  if ((await vscode.window.showInformationMessage(message, choose)) !== choose) return;
  const chosen = await vscode.window.showOpenDialog({ canSelectFiles: false, canSelectFolders: true });
  if (!chosen) return;
  // The repository has it in a folder of the same name.
  const inner = path.join(chosen[0].fsPath, "rattle");
  const folder = hasLibrary(inner) ? inner : chosen[0].fsPath;
  await vscode.workspace.getConfiguration("maraca").update("folder", folder, vscode.ConfigurationTarget.Global);
  await start();
}

function hasLibrary(folder) {
  return fs.existsSync(path.join(folder, "library/std"));
}

// Whether Rattle has been built. Only proofs, running and `antt lsp` need that.
function hasCompiler() {
  return fs.existsSync(path.join(setting("folder"), "build/rattle"));
}

function needsCompiler() {
  if (hasCompiler()) return true;
  vscode.window.showErrorMessage(`This needs Rattle's compiler, and ${setting("folder")} has no build/rattle.`);
  return false;
}

async function start() {
  const folder = setting("folder");
  if (!folder || !hasLibrary(folder)) {
    // Nothing waits for the answer.
    chooseFolder();
    return;
  }
  const starting = [client("rattle", "Rattle", path.join(__dirname, "maraca"), [folder], "**/*.{rt,rs}")];
  if (setting("antt.enable") && hasCompiler()) {
    const antt = path.join(folder, "build/cargo/release/antt");
    starting.push(client("antt", "AnTT", antt, ["lsp"], "**/*.antt"));
  }
  await Promise.all(starting);
}

async function stop() {
  const old = clients;
  clients = [];
  for (const { made, watcher } of old) {
    watcher.dispose();
    // One that has crashed can't stop.
    await made.stop().catch(() => {});
  }
}

// What a lens asks for: to build a crate and run it or its tests in a terminal.
async function launch({ kind, name, crates }) {
  if (!needsCompiler()) return;
  await vscode.workspace.saveAll(false);
  const title = `${kind} ${name || crates[crates.length - 1].name}`;
  const words = [path.join(__dirname, "launch.py"), setting("folder"), kind, JSON.stringify(crates), name];
  const task = new vscode.Task(
    { type: "rattle", title },
    vscode.TaskScope.Workspace,
    title,
    "rattle",
    new vscode.ProcessExecution("python3", words),
  );
  task.presentationOptions = { clear: true, echo: false };
  await vscode.tasks.executeTask(task);
}

async function expandMacro(changed) {
  const editor = vscode.window.activeTextEditor;
  const rattle = clients.find((it) => it.id === "rattle");
  if (!editor || !rattle) return;
  const found = await rattle.made.sendRequest("rattle/expandMacro", {
    textDocument: { uri: editor.document.uri.toString() },
    position: { line: editor.selection.active.line, character: editor.selection.active.character },
  });
  if (!found) {
    vscode.window.showInformationMessage("There is no macro call here.");
    return;
  }
  expansion = `// What ${found.name}! became\n\n${found.expansion}\n`;
  const uri = vscode.Uri.parse(`${EXPANSION}:expansion.rt`);
  changed.fire(uri);
  await vscode.window.showTextDocument(uri, { viewColumn: vscode.ViewColumn.Beside, preserveFocus: true });
}

exports.activate = async (context) => {
  const changed = new vscode.EventEmitter();
  const proofs = new Proofs(() => clients.find((it) => it.id === "rattle")?.made);
  context.subscriptions.push(
    changed,
    proofs,
    vscode.workspace.onDidSaveTextDocument((document) => {
      const isOurs = document.languageId === "rattle" || document.languageId === "antt";
      if (isOurs && setting("proofs.onSave") && hasCompiler()) return proofs.check(document);
    }),
    vscode.commands.registerCommand("maraca.checkProofs", () => {
      const editor = vscode.window.activeTextEditor;
      if (editor && needsCompiler()) return proofs.check(editor.document);
    }),
    vscode.commands.registerCommand("maraca.showProofs", () => proofs.log.show()),
    vscode.workspace.registerTextDocumentContentProvider(EXPANSION, {
      onDidChange: changed.event,
      provideTextDocumentContent: () => expansion,
    }),
    vscode.commands.registerCommand("maraca.restart", async () => {
      await stop();
      await start();
    }),
    vscode.commands.registerCommand("maraca.launch", launch),
    vscode.commands.registerCommand("maraca.expandMacro", () => expandMacro(changed)),
  );
  await start();
};

exports.deactivate = stop;
