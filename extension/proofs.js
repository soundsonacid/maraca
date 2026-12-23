// Checks a crate's proofs when one of its files is saved, and shows what is open.

const { spawn } = require("child_process");
const path = require("path");
const vscode = require("vscode");

class Proofs {
  // `rattle` gives the running client, if there is one.
  constructor(rattle) {
    this.rattle = rattle;
    this.shown = vscode.languages.createDiagnosticCollection("rattle-proofs");
    this.log = vscode.window.createOutputChannel("Rattle Proofs");
    this.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left);
    this.status.command = "maraca.showProofs";
    // By the crate's root: the running check, and the files that it last had something to say of.
    this.running = new Map();
    this.files = new Map();
  }

  async check(document) {
    const client = this.rattle();
    if (!client) return;
    const found = await client.sendRequest("rattle/crates", {
      textDocument: { uri: document.uri.toString() },
    });
    if (!found) return;
    const own = found.crates[found.crates.length - 1];
    // What it checks before the crate's own proofs is slow the first time, and is kept only when done.
    const old = this.running.get(own.root);
    if (old && !old.isAtProofs) {
      old.next = document;
      return;
    }
    this.stop(own.root);
    // With an error in the code, the proofs would only say the same.
    if (found.hasErrors) {
      this.show(own.root, []);
      return;
    }
    this.start(own, found.crates);
  }

  start(own, crates) {
    const folder = vscode.workspace.getConfiguration("maraca").get("folder");
    const words = [path.join(__dirname, "prove.py"), folder, JSON.stringify(crates)];
    // It leads a group with the compiler that it runs, so that both can be ended.
    const child = spawn("python3", words, { detached: true });
    this.running.set(own.root, child);
    let output = "";
    child.stdout.setEncoding("utf8").on("data", (it) => (output += it));
    child.stderr.setEncoding("utf8").on("data", (it) => {
      this.log.append(it);
      child.isAtProofs = it.includes("checking the proofs of");
      // The files have changed since it started.
      if (child.isAtProofs && child.next) {
        this.stop(own.root);
        this.check(child.next);
        return;
      }
      this.say(`$(sync~spin) ${it.trim().split("\n").pop()}`);
    });
    child.on("error", (error) => this.fail(own, `${error}`));
    child.on("close", () => {
      if (this.running.get(own.root) !== child) return;
      this.running.delete(own.root);
      let answer;
      try {
        answer = JSON.parse(output);
      } catch {
        this.fail(own, "prove.py ended with no answer");
        return;
      }
      this.show(own.root, answer.errors);
      if (answer.failure) {
        this.fail(own, answer.failure);
      } else {
        const count = answer.errors.length;
        this.say(count ? `$(circle-large-outline) ${own.name}: ${count} open` : `$(check) ${own.name}: proofs pass`);
      }
    });
  }

  fail(own, message) {
    this.log.appendLine(`${own.name}: ${message}`);
    this.say(`$(warning) ${own.name}: proofs not checked`);
  }

  say(text) {
    this.status.text = text;
    this.status.show();
  }

  show(root, errors) {
    for (const uri of this.files.get(root) || []) this.shown.delete(uri);
    const files = new Map();
    for (const { file, line, column, message, goal } of errors) {
      const start = new vscode.Position(line - 1, Math.max(column - 1, 0));
      // An end past the line's stands for its end. A goal is about the whole line.
      const range = new vscode.Range(start, new vscode.Position(line - 1, goal ? 1000 : column + 1));
      const { Error, Warning } = vscode.DiagnosticSeverity;
      const made = new vscode.Diagnostic(range, message, goal ? Warning : Error);
      made.source = "rattle proofs";
      files.set(file, [...(files.get(file) || []), made]);
    }
    const uris = [];
    for (const [file, all] of files) {
      const uri = vscode.Uri.file(file);
      this.shown.set(uri, all);
      uris.push(uri);
    }
    this.files.set(root, uris);
  }

  stop(root) {
    const child = this.running.get(root);
    this.running.delete(root);
    if (child && child.pid) {
      try {
        process.kill(-child.pid);
      } catch {
        // It has just ended.
      }
    }
  }

  dispose() {
    for (const root of [...this.running.keys()]) this.stop(root);
    this.shown.dispose();
    this.log.dispose();
    this.status.dispose();
  }
}

module.exports = { Proofs };
