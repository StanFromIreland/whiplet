import { $ } from "./elements.js";

const input = $("input"),
  ink = $("repl-ink");

// Keep the native textarea for selection, dictation and the iOS keyboard.
// The unselectable layer below it only mirrors the colors of Python input.
export class Entry {
  mode = null;
  saved = { source: "", reply: "" };

  constructor(paint) {
    this.paint = paint;
    new ResizeObserver(() => requestAnimationFrame(() => this.resize())).observe(input);
    input.onscroll = () => this.syncScroll();
    input.oncompositionstart = () => this.color(true);
    input.oncompositionend = () => this.color();
    input.addEventListener("input", (event) => this.color(event.isComposing));
  }

  syncScroll() {
    ink.scrollTop = input.scrollTop;
    ink.scrollLeft = input.scrollLeft;
  }

  color(composing = false) {
    const colored = this.mode === "source" && input.value && !composing;
    ink.hidden = !colored;
    input.classList.toggle("colored", !!colored);
    if (colored) {
      this.paint(ink, input.value);
      // A textarea reserves the final empty line after a trailing newline.
      if (input.value.endsWith("\n")) ink.append("\u200b");
      this.syncScroll();
    } else ink.replaceChildren();
  }

  resize() {
    if (!input.clientWidth) return;
    input.style.height = "auto";
    input.style.height = input.scrollHeight + "px";
    this.syncScroll();
  }

  show(mode) {
    if (mode === this.mode) return;
    if (this.mode) this.saved[this.mode] = input.value;
    this.mode = mode;
    $("command").hidden = !mode;
    input.setAttribute("aria-label", mode === "reply" ? "Reply to input" : "Python input");
    input.value = this.saved[mode] ?? "";
    this.color();
    this.resize();
  }

  set(mode, text) {
    this.saved[mode] = text;
    if (mode !== this.mode) return;
    input.value = text;
    this.color();
    this.resize();
  }

  get source() {
    return this.mode === "source" ? input.value : this.saved.source;
  }
}
