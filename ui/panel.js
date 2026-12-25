import { $, el, on } from "./elements.js";
import { traceback } from "./python-colors.js";

// Each stream owns its retention budget and scroll position, even while hidden.
class Log {
  size = 0;
  follow = true;
  offset = 0;

  constructor(node, paintError) {
    this.paintError = paintError;
    this.node = node;
    // Chromium can dispatch a scroll from a layout change before notifying
    // ResizeObserver. Only a scroll at a stable size should change follow mode.
    let width, height;
    node.onscroll = () => {
      if (!height || node.clientHeight !== height || node.clientWidth !== width) return;
      this.offset = node.scrollTop;
      this.follow = this.offset + height >= node.scrollHeight - 24;
    };
    new ResizeObserver(() => {
      width = node.clientWidth;
      height = node.clientHeight;
      this.scroll();
    }).observe(node);
  }

  scroll() {
    // WebKit can reset scrollTop to zero when display:none hides a log.
    if (this.node.clientHeight)
      this.node.scrollTop = this.follow ? this.node.scrollHeight : this.offset;
  }

  clear() {
    this.size = this.offset = 0;
    this.follow = true;
    this.node.replaceChildren();
  }

  add(node) {
    this.size += node.textContent.length;
    this.node.append(node);
    while (this.size > 260000 || this.node.childElementCount > 3000) {
      this.size -= this.node.firstChild.textContent.length;
      this.node.firstChild.remove();
    }
    if (this.follow) this.scroll();
  }

  append(text, cls, paint) {
    if (!text) return;
    const node = el("span", text, cls);
    if (paint) paint(node, text);
    this.add(node);
  }

  receive(event) {
    if (event.type === "stdout") this.append(event.text, "output");
    else this.append(event.text, "error", this.paintError);
  }

  finish() {
    if (this.node.lastChild && !this.node.lastChild.textContent.endsWith("\n"))
      this.append("\n", "output");
  }
}

export class Panel {
  output = new Log($("output"));
  repl = new Log($("transcript"), traceback);
  active = "output";

  constructor(select) {
    for (const id of ["output", "repl"]) {
      on(id + "-tab", () => select(id));
    }
    $("panel-tabs").onkeydown = (event) => {
      const other = this.active === "repl" ? "output" : "repl";
      const next = { ArrowLeft: other, ArrowRight: other, Home: "output", End: "repl" }[event.key];
      if (!next) return;
      event.preventDefault();
      select(next);
      $(next + "-tab").focus();
    };
    on("clear", () => this[this.active].clear());
  }

  show(id) {
    this.active = id;
    for (const name of ["output", "repl"]) {
      const tab = $(name + "-tab");
      tab.tabIndex = name === id ? 0 : -1;
      tab.setAttribute("aria-selected", String(name === id));
      this[name].node.hidden = name !== id;
    }
    $("terminal").setAttribute("aria-labelledby", id + "-tab");
    $("reset").hidden = id !== "repl";
    const label = id === "repl" ? "Clear REPL transcript" : "Clear output";
    $("clear").title = label;
    $("clear").setAttribute("aria-label", label);
    this[id].scroll();
  }
}
