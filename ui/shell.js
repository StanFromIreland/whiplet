import { $, el, form, handle, icon, on, notify } from "./elements.js";
import { call } from "./transport.js";
import { Panel } from "./panel.js";
import { Entry } from "./entry.js";

const input = $("input");

export class Shell {
  history = [];
  index = 0;
  draft = "";
  busy = false;
  more = false;
  waiting = false;
  liveNames = [];
  script = null;
  indent = "";
  // There is one serialized worker. Its output follows the request that
  // started it, independent of which tab is visible when events arrive.
  owner = "repl";

  constructor(actions, version, names, paint) {
    this.names = names;
    this.actions = actions;
    this.version = version;
    this.paint = paint;
    this.entry = new Entry(this.paint);
    this.panel = new Panel((id) => this.select(id));
    $("version").textContent = "Python " + version;
    on("send", () => this.submit());
    on("prev", () => this.recall(-1));
    on("next", () => this.recall(1));
    on("cancel", () => this.stop());
    on("eof", () => this.submit(true));
    on("reset", () =>
      form("Reset REPL?", "Reset", () => this.reset(), {
        text: "Clear REPL variables, history and the transcript. Script output stays in place.",
      }),
    );
    input.oninput = () => {
      this.entry.resize();
      this.complete();
    };
    input.onfocus = input.onselectionchange = () => this.complete();
    $("terminal").onclick = (event) => {
      if (event.target === $("terminal") && this.entry.mode) input.focus();
    };
    input.onblur = () => {
      $("completions").hidden = true;
    };
    input.onbeforeinput = (event) => {
      if (event.inputType === "insertLineBreak" && !event.isComposing && !this.newline) {
        event.preventDefault();
        this.submit().catch(handle);
      }
    };
    input.onkeyup = () => {
      this.newline = false;
    };
    let escapeTab = false;
    input.onkeydown = (event) => {
      const leave = event.key === "Tab" && (escapeTab || this.entry.mode !== "source");
      escapeTab = event.key === "Escape";
      if (escapeTab) $("completions").hidden = true;
      if (leave) return;
      this.newline = event.key === "Enter" && event.shiftKey;
      if (event.isComposing || event.shiftKey) return;
      if (event.key === "Enter") {
        event.preventDefault();
        this.submit().catch(handle);
      } else if (event.key === "ArrowUp" && !input.value.includes("\n")) {
        event.preventDefault();
        this.recall(-1);
      } else if (event.key === "ArrowDown" && !input.value.includes("\n")) {
        event.preventDefault();
        this.recall(1);
      } else if (event.key === "Tab") {
        event.preventDefault();
        this.complete();
        const panel = $("completions");
        if (!panel.hidden && panel.firstChild) {
          panel.firstChild.click();
          return;
        }
        input.setRangeText("    ", input.selectionStart, input.selectionEnd, "end");
        this.entry.color();
        this.entry.resize();
      }
    };
    on("prompt", () => input.focus());
    this.status();
  }

  configure(settings) {
    $("console").style.setProperty("--code", settings.font + "px");
    this.entry.resize();
    this.suggest = settings.suggest;
    this.complete();
  }

  complete() {
    // Only suggest plain names. Attribute lookup could execute student code.
    const panel = $("completions");
    panel.hidden = true;
    panel.replaceChildren();
    const cursor = input.selectionStart;
    if (
      this.entry.mode !== "source" ||
      !this.suggest ||
      this.busy ||
      document.activeElement !== input ||
      cursor !== input.selectionEnd ||
      /\w/.test(input.value[cursor] ?? "")
    )
      return;
    const match = input.value.slice(0, cursor).match(/(?:^|[^\w.])([a-zA-Z_]\w+)$/);
    if (!match) return;
    const prefix = match[1];
    const names = new Set([...this.liveNames, ...this.names]);
    for (const name of names) {
      if (!name.startsWith(prefix) || name === prefix) continue;
      const button = el("button", name);
      // Touch WebKit blurs the field before click. Accept on pointer
      // down and leave click as a keyboard/assistive technology path.
      button.onpointerdown = button.onclick = (event) => {
        event.preventDefault();
        if (
          panel.hidden ||
          !button.isConnected ||
          cursor !== input.selectionStart ||
          cursor !== input.selectionEnd ||
          input.value.slice(cursor - prefix.length, cursor) !== prefix
        )
          return;
        input.setRangeText(name, cursor - prefix.length, cursor, "end");
        this.entry.color();
        input.focus();
        panel.hidden = true;
        this.entry.resize();
      };
      panel.append(button);
      if (panel.childElementCount === 5) break;
    }
    panel.hidden = !panel.childElementCount;
  }

  select(id) {
    this.actions.reveal();
    this.panel.show(id);
    this.status();
  }

  status() {
    const repl = this.panel.active === "repl";
    const reply = this.waiting && this.panel.active === this.owner;
    this.entry.show(reply ? "reply" : repl ? "source" : null);
    this.complete();
    const run = $("run");
    run.disabled = !this.busy && !this.actions.hasFile();
    run.classList.toggle("busy", this.busy);
    run.replaceChildren(icon(this.busy ? "Square" : "Play"), this.busy ? "Stop" : "Run");
    for (const id of ["output", "repl"])
      $(id + "-tab").classList.toggle("running", this.busy && this.owner === id);
    const more = repl && this.more;
    $("state").classList.toggle("idle", !this.busy && !more);
    $("state").textContent = this.waiting
      ? "Input"
      : this.busy
        ? "Running"
        : more
          ? "More"
          : "Ready";
    $("prompt").textContent = reply ? "…" : more ? "..." : ">>>";
    $("prompt").classList.toggle("repl-prompt", !reply);
    $("cancel").hidden = !more || this.busy;
    $("eof").hidden = !reply;
    $("prev").hidden = $("next").hidden = reply || !this.history.length;
    $("prev").disabled = this.index <= 0;
    $("next").disabled = this.index >= this.history.length;
    $("reset").disabled = this.busy;
    $("send").disabled = this.busy && !reply;
    input.placeholder = reply
      ? "Type a reply"
      : this.busy
        ? "Running…"
        : more
          ? "Continue"
          : "Enter Python";
  }

  recall(delta) {
    if (this.entry.mode !== "source") return;
    if (this.index === this.history.length) this.draft = input.value;
    this.index = Math.min(this.history.length, Math.max(0, this.index + delta));
    this.entry.set("source", this.history[this.index] ?? this.draft);
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
    this.entry.resize();
    this.status();
  }

  async execute(action, data) {
    if (action !== "reply") this.owner = action === "run" ? "output" : "repl";
    this.busy = true;
    this.waiting = false;
    this.status();
    try {
      await call(action, data);
    } catch (error) {
      if (action === "reply") this.waiting = this.busy;
      else this.busy = false;
      this.status();
      throw error;
    }
  }

  async submit(eof = false) {
    const mode = this.entry.mode;
    if (!mode || (this.busy && mode !== "reply")) return;
    const text = input.value;
    this.entry.set(mode, "");
    input.focus();
    if (mode === "reply") {
      this.panel[this.owner].append((eof ? "<EOF>" : text) + "\n", "echo");
      await this.execute("reply", { text: eof ? null : text });
      return;
    }
    const source = text.trim() ? text : "";
    if (source && source !== this.history.at(-1)) {
      this.history.push(source);
      let budget = 512 * 1024;
      for (let i = this.history.length - 1; i >= 0; i--) {
        budget -= this.history[i].length;
        if (budget < 0 || this.history.length - i > 100) {
          this.history.splice(0, i + 1);
          break;
        }
      }
    }
    this.index = this.history.length;
    this.draft = "";
    const last = source.split("\n").at(-1);
    this.indent = last.match(/^\s*/)[0] + (last.trimEnd().endsWith(":") ? "    " : "");
    this.echoCommand(source);
    await this.execute("submit", { source });
  }

  echoCommand(source) {
    this.panel.repl.follow = true;
    this.panel.repl.append(this.more ? "... " : ">>> ", "repl-prompt");
    this.panel.repl.append(source + "\n", "source", this.paint);
  }

  get canInterrupt() {
    // A hidden REPL continuation must survive shortcuts in Output.
    return (
      this.busy ||
      (this.more && this.panel.active === "repl" && $("panes").dataset.layout !== "editor")
    );
  }

  async stop() {
    // Capture the target before the stop reply races with a done event.
    const continuation = !this.busy && this.more;
    this.waiting = false;
    this.status();
    await call("stop", { continuation });
    if (continuation) {
      this.more = false;
      this.entry.set("source", "");
      this.panel.repl.append("KeyboardInterrupt\n", "error");
      this.status();
    }
  }

  async run(script, args) {
    this.script = script;
    this.select("output");
    const log = this.panel.output;
    log.clear();
    log.append("▶  " + script.name + (args ? " " + args : "") + "\n", "run-title");
    try {
      await this.execute("run", { ...script, args });
    } catch (error) {
      this.script = null;
      log.append(error.message + "\n", "error");
      throw error;
    }
  }

  async selection(source) {
    this.select("repl");
    if (this.more) throw Error("Finish the current REPL command first.");
    this.echoCommand(source);
    await this.execute("selection", { source });
  }

  async reset() {
    this.panel.repl.clear();
    this.history = [];
    this.index = 0;
    this.draft = "";
    this.entry.set("source", "");
    await this.execute("reset");
  }

  receive(event) {
    const log = this.panel[this.owner];
    switch (event.type) {
      case "stdout":
      case "stderr":
        log.receive(event);
        return;
      case "input":
        this.entry.set("reply", "");
        this.waiting = true;
        this.select(this.owner);
        log.follow = true;
        log.scroll();
        return;
      case "done":
        this.busy = this.waiting = false;
        log.finish();
        if (this.owner === "repl") {
          this.more = event.more;
          this.liveNames = event.names;
          if (event.more && !this.entry.source) this.entry.set("source", this.indent);
        } else if (event.line && this.script) {
          const script = this.script;
          const jump = el("button", script.name + " · line " + event.line);
          jump.append(icon("ArrowRight"));
          jump.onclick = () => this.actions.jump(script, event.line);
          log.add(jump);
        }
        this.script = null;
        this.status();
        this.entry.resize();
        return;
      default:
        notify("Unexpected Python event");
    }
  }
}
