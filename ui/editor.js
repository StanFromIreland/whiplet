import { EditorState, Compartment } from "@codemirror/state";
import {
  EditorView,
  keymap,
  lineNumbers,
  highlightActiveLine,
  highlightActiveLineGutter,
} from "@codemirror/view";
import {
  defaultKeymap,
  history,
  historyKeymap,
  indentMore,
  indentLess,
  indentWithTab,
  undo,
  redo,
  undoDepth,
  redoDepth,
  toggleLineComment,
} from "@codemirror/commands";
import { bracketMatching, indentUnit } from "@codemirror/language";
import { closeBrackets, closeBracketsKeymap, autocompletion } from "@codemirror/autocomplete";
import {
  openSearchPanel,
  searchKeymap,
  search,
  highlightSelectionMatches,
} from "@codemirror/search";
import { $, on } from "./elements.js";

// Changing a theme tells CodeMirror to remeasure even a short document whose
// outer height didn't change. Reuse the themes across scripts and settings.
export const codeSizes = Array.from({ length: 13 }, (_, n) => 12 + n);
const typeSizes = new Map(
  codeSizes.map((px) => [px, EditorView.theme({ "&": { "--code": px + "px" } })]),
);

export class Editor {
  typeSize = new Compartment();
  wrap = new Compartment();
  suggest = new Compartment();
  locked = new Compartment();

  constructor(changed, settings, colors) {
    this.colors = colors;
    this.changed = changed;
    this.settings = settings;
    this.view = new EditorView({ parent: $("editor") });
    for (const [id, command] of Object.entries({
      undo,
      redo,
      indent: indentMore,
      outdent: indentLess,
      comment: toggleLineComment,
    })) {
      on(id, () => {
        command(this.view);
        this.view.focus();
      });
    }
    for (const button of document.querySelectorAll("[data-key]")) {
      button.onclick = () => this.insert(button.dataset.key);
    }
    // A paste or iOS dictation may send input without a keyup. CodeMirror's
    // search panel otherwise commits its value after the first Enter press.
    $("editor").addEventListener("input", (event) => {
      if (event.target.matches(".cm-search .cm-textfield") && !event.isComposing)
        event.target.dispatchEvent(new Event("change"));
    });
    // Keep the keyboard and selection while using the shortcut row.
    $("tools").addEventListener("mousedown", (event) => event.preventDefault());
  }

  get source() {
    return this.view.state.doc.toString();
  }
  get selected() {
    const { from, to } = this.view.state.selection.main;
    return this.view.state.sliceDoc(from, to);
  }
  get position() {
    const { doc, selection } = this.view.state;
    const line = doc.lineAt(selection.main.head);
    return { line: line.number, col: selection.main.head - line.from + 1 };
  }
  get wrapping() {
    return this.settings.wrap ? EditorView.lineWrapping : [];
  }
  get completion() {
    return this.isPython && this.settings.suggest ? autocompletion() : [];
  }

  load(doc, isPython) {
    this.isPython = isPython;
    $("comment").hidden = !isPython;
    this.view.setState(
      EditorState.create({
        doc,
        extensions: [
          isPython ? [this.colors, bracketMatching(), closeBrackets()] : [],
          history(),
          lineNumbers(),
          highlightActiveLineGutter(),
          highlightActiveLine(),
          indentUnit.of("    "),
          this.typeSize.of(typeSizes.get(this.settings.font)),
          this.suggest.of(this.completion),
          this.wrap.of(this.wrapping),
          this.locked.of([]),
          search({ top: true }),
          highlightSelectionMatches(),
          keymap.of([
            ...closeBracketsKeymap,
            ...defaultKeymap,
            ...historyKeymap,
            ...searchKeymap,
            indentWithTab,
          ]),
          EditorView.contentAttributes.of({
            "aria-label": isPython ? "Python editor" : "Text editor",
            spellcheck: "false",
            autocorrect: "off",
            autocapitalize: "off",
            "data-gramm": "false",
          }),
          EditorView.updateListener.of((update) => {
            if (update.selectionSet || update.docChanged) this.status();
            if (update.docChanged) this.changed();
          }),
        ],
      }),
    );
    this.view.scrollDOM.scrollTop = 0;
    this.status();
  }

  configure(settings) {
    this.settings = settings;
    this.view.dispatch({
      effects: [
        this.typeSize.reconfigure(typeSizes.get(settings.font)),
        this.wrap.reconfigure(this.wrapping),
        this.suggest.reconfigure(this.completion),
      ],
    });
  }

  lock(locked) {
    this.view.dispatch({
      effects: this.locked.reconfigure(
        locked ? [EditorState.readOnly.of(true), EditorView.editable.of(false)] : [],
      ),
    });
    $("tools").inert = locked;
  }

  status() {
    const { line, col } = this.position;
    $("position").textContent = "Ln " + line + ", Col " + col;
    $("undo").disabled = undoDepth(this.view.state) === 0;
    $("redo").disabled = redoDepth(this.view.state) === 0;
  }

  insert(key) {
    const { from, to } = this.view.state.selection.main;
    const pair = key.length === 2;
    const insert = pair ? key[0] + this.selected + key[1] : key;
    this.view.dispatch({
      changes: { from, to, insert },
      selection: { anchor: from + 1, head: pair ? to + 1 : from + 1 },
      scrollIntoView: true,
    });
    this.view.focus();
  }

  jump(number) {
    const { doc } = this.view.state;
    if (!Number.isInteger(number) || number < 1 || number > doc.lines)
      throw Error("Choose a line from 1 to " + doc.lines + ".");
    const anchor = doc.line(number).from;
    this.view.dispatch({
      selection: { anchor },
      effects: EditorView.scrollIntoView(anchor, { y: "center" }),
    });
    this.view.focus();
  }
  find() {
    openSearchPanel(this.view);
  }
}
