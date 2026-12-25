// Mirror the semantic roles in CPython 3.15's _pyrepl.utils and _colorize.
// The original strings are always the source of display and clipboard text.
import { syntaxTree } from "@codemirror/language";
import { ViewPlugin, Decoration } from "@codemirror/view";
import { python, pythonLanguage } from "@codemirror/lang-python";
import { highlightTree, styleTags, tagHighlighter, tags as t } from "@lezer/highlight";

const language = pythonLanguage.configure({ props: [styleTags({ type: t.keyword })] });
const syntax = tagHighlighter([
  { tag: [t.keyword, t.bool, t.null], class: "keyword" },
  { tag: [t.definition(t.variableName), t.definition(t.className)], class: "definition" },
  { tag: t.variableName, class: "name" },
  { tag: t.modifier, class: "modifier" },
  { tag: t.number, class: "number" },
  { tag: t.comment, class: "comment" },
  { tag: [t.string, t.escape], class: "string" },
]);

function render(node, text, limit, prefix, visit) {
  // Avoid parsing large pastes or creating thousands of DOM nodes per keystroke.
  if (!text || text.length > limit) {
    node.textContent = text;
    return;
  }
  const doc = node.ownerDocument;
  const fragment = doc.createDocumentFragment();
  let end = 0,
    count = 0;
  function mark(from, to, role) {
    if (from < end || to <= from || to > text.length || count++ >= 2048) return;
    if (from > end) fragment.append(text.slice(end, from));
    const span = doc.createElement("span");
    span.className = prefix + role;
    span.textContent = text.slice(from, to);
    fragment.append(span);
    end = to;
  }
  try {
    visit(mark);
  } catch {
    // An incomplete expression or a deeply nested parse must never break input.
    node.textContent = text;
    return;
  }
  if (end < text.length) fragment.append(text.slice(end));
  node.replaceChildren(fragment);
}

// Use the very same grammar, built-in names and CSS classes in both views.
// The editor supplies its incremental syntax tree; the REPL parses short drafts.
export function pythonColors(names) {
  const builtins = new Set(names);
  for (const soft of ["_", "case", "match", "lazy"]) builtins.delete(soft);

  function highlight(tree, slice, mark, start, end) {
    highlightTree(
      tree,
      syntax,
      (from, to, role) => {
        if (role === "modifier") {
          if (slice(from, to) !== "async") return;
          role = "keyword";
        } else if (role === "name" || (role === "keyword" && slice(from, to) === "print")) {
          const word = slice(from, to);
          // A continuation prompt may contain a standalone case clause.
          const ahead = () => slice(to, Math.min(tree.length, to + 128));
          if (
            (word === "case" && /^\s+[^=\s]/.test(ahead())) ||
            (word === "_" && /\bcase\s+$/.test(slice(Math.max(0, from - 128), from))) ||
            (word === "lazy" && /^\s+(?:import|from)\b/.test(ahead()))
          )
            role = "keyword";
          else if (/^(tr?|rt)$/i.test(word) && /^["']/.test(ahead())) role = "string";
          else if (builtins.has(word)) role = "builtin";
          else return;
        }
        mark(from, to, role);
      },
      start,
      end,
    );
  }

  function paint(node, source) {
    render(node, source, 4096, "py-", (mark) => {
      highlight(language.parser.parse(source), source.slice.bind(source), mark);
    });
  }

  const styles = new Map();
  function visibleColors(view) {
    const tree = syntaxTree(view.state);
    const marks = [];
    function mark(from, to, role) {
      if (!styles.has(role)) styles.set(role, Decoration.mark({ class: "py-" + role }));
      marks.push(styles.get(role).range(from, to));
    }
    const slice = (from, to) => view.state.sliceDoc(from, to);
    for (const { from, to } of view.visibleRanges) highlight(tree, slice, mark, from, to);
    return Decoration.set(marks);
  }

  const plugin = ViewPlugin.define(
    (view) => ({
      decorations: visibleColors(view),
      update(change) {
        if (
          change.docChanged ||
          change.viewportChanged ||
          syntaxTree(change.state) !== syntaxTree(change.startState)
        )
          this.decorations = visibleColors(change.view);
      },
    }),
    { decorations: (plugin) => plugin.decorations },
  );

  return { paint, editor: [language, python().support, plugin] };
}

// Match only the structured parts of traceback.py output. Other stderr stays plain.
const frame = /^\s*(?:\|\s*)?File (".*"), line (\d+)(?:, in (.+))?$/d;
const exception = /^(?:\s*\| )?([\p{ID_Start}_][\p{ID_Continue}.]*)(?:: (.*))?$/du;
const pointers = /^\s*(?:\|\s*)?[~^]+\s*$/;

function underline(mark, offset, line, guide) {
  // CPython places carets in display columns. Never split a surrogate pair.
  let column = 0,
    start = 0,
    role;
  for (const char of line) {
    const next = guide[column];
    if (next !== role) {
      if (role === "^" || role === "~") mark(start, offset, role === "^" ? "highlight" : "range");
      role = next;
      start = offset;
    }
    offset += char.length;
    column +=
      /[\p{Extended_Pictographic}\p{Script=Han}\u3000-\u30ff\uac00-\ud7af\uff01-\uff60]/u.test(char)
        ? 2
        : 1;
  }
  if (role === "^" || role === "~") mark(start, offset, role === "^" ? "highlight" : "range");
}

export function traceback(node, text) {
  render(node, text, 32768, "repl-", (mark) => {
    const lines = text.split("\n");
    let offset = 0,
      inTrace = false,
      notes = false;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].replace(/\r$/, "");
      const file = frame.exec(line);
      const error = exception.exec(line);
      if (file) {
        inTrace = true;
        notes = false;
        for (const range of file.indices.slice(1))
          if (range) mark(offset + range[0], offset + range[1], "frame");
      } else if (line.endsWith("Traceback (most recent call last):")) {
        inTrace = true;
        notes = false;
      } else if (!line.trim() || /^\s*[+|]\s*---/.test(line)) {
        notes = false;
      } else if (notes) {
        mark(offset, offset + line.length, "note");
      } else if (
        error &&
        (inTrace ||
          /(?:Error|Exception|Warning|Interrupt|Exit|Iteration|ExceptionGroup)$/.test(error[1]))
      ) {
        mark(offset + error.indices[1][0], offset + error.indices[1][1], "exception");
        if (error[2]) mark(offset + error.indices[2][0], offset + line.length, "message");
        notes = true;
        inTrace = false;
      } else if (inTrace && pointers.test(line)) {
        underline(mark, offset, line, line);
      } else if (inTrace && pointers.test(lines[i + 1] ?? "")) {
        underline(mark, offset, line, lines[i + 1]);
      }
      offset += lines[i].length + 1;
    }
  });
}
