import "./fonts.css";
import { call, connect } from "./transport.js";
import { Documents } from "./documents.js";
import { Editor, codeSizes } from "./editor.js";
import { pythonColors } from "./python-colors.js";
import { Shell } from "./shell.js";
import { initLayout, reveal, closeDrawer, sidebar, toggleLayout } from "./layout.js";
import { $, el, on, init, form, show, option, modal, handle, notify, content } from "./elements.js";

let editor, files, shell, settings;
const systemDark = matchMedia("(prefers-color-scheme: dark)");

function apply() {
  const dark = settings.theme === "dark" || (settings.theme === "system" && systemDark.matches);
  document.documentElement.classList.toggle("dark", dark);
  editor.configure(settings);
  shell.configure(settings);
}
systemDark.onchange = () => {
  if (settings) apply();
};

async function notices() {
  show("Open-source licenses");
  const text = el("pre", "Loading…");
  content.append(text);
  text.textContent = await call("licenses");
}

function options() {
  show("Settings");
  for (const [key, title, choices] of [
    ["theme", "Appearance", ["system", "light", "dark"]],
    ["font", "Code size", codeSizes],
    ["wrap", "Wrap long lines"],
    ["suggest", "Show completions"],
  ]) {
    const label = el("label", title);
    const field = el(choices ? "select" : "input");
    if (choices) {
      for (const value of choices) {
        const name = key === "font" ? value + " px" : value[0].toUpperCase() + value.slice(1);
        field.add(new Option(name, value));
      }
      field.value = settings[key];
    } else {
      field.type = "checkbox";
      field.checked = settings[key];
    }
    field.onchange = async () => {
      settings[key] = choices ? (key === "font" ? +field.value : field.value) : field.checked;
      apply();
      try {
        await call("settings", { ...settings });
      } catch {
        modal.close();
        notify("Unable to save settings.");
      }
    };
    label.append(field);
    content.append(label);
  }
  option("How to use Whiplet", "BookOpen", help);
  option("Open-source licenses", "BookText", notices);
  content.append(el("p", "Whiplet 0.1.0  ·  CPython " + shell.version, "hint"));
}

function help() {
  show("How to use Whiplet");
  for (const text of [
    "Run shows the current script’s results in Output. Each run starts fresh. If the script asks for input, reply there.",
    "REPL keeps its own variables between commands. Try 2 ** 10 and press Enter. A blank line completes a block. Use Shift + Enter for a new line or the arrows to recall commands.",
    "Tap the folder icon, then Open folder. Choose a folder in Files or iCloud Drive. Open file gives access to a single text file.",
    "Edits save to the original. Browse subfolders and edit UTF-8 text. Use .py for scripts to run. Close folder returns to Whiplet and forgets the folder.",
    "Drag the divider to resize. Tap the chevron or press ⌘ J to hide the panel. Tap Output or REPL to reopen it.",
    "⌘ Return runs the file. ⌘ P searches this folder, ⌘ S saves, ⌘ F searches and ⌘ N creates a file. Control + C stops Python when the selection is empty.",
    "Run only code you trust. Scripts can access your files and network. Stop can take time during native calls. Reset clears only the REPL.",
  ])
    content.append(el("p", text));
}

function goTo() {
  form(
    "Go to line",
    "Go",
    (value) => {
      reveal("editor");
      editor.jump(Number(value));
      modal.close();
      editor.view.focus();
    },
    { value: String(editor.position.line), type: "number" },
  );
}

function browse(focus = false) {
  sidebar(true);
  return files.browser.browse(focus);
}

function find() {
  closeDrawer();
  reveal("editor");
  editor.find();
}

function jump({ name, revision, location, folder }, line) {
  if (
    files.current?.name !== name ||
    files.dirty ||
    files.current.revision !== revision ||
    files.current.location !== location ||
    files.current.folder !== folder
  ) {
    notify("Open the same version of " + name + " to jump to this error.");
    return;
  }
  reveal("editor");
  try {
    editor.jump(line);
  } catch (error) {
    handle(error);
  }
}

let launching = false;
async function run(args = "", selection = null) {
  if (shell.busy || launching || files.switching || !files.runnable) return;
  const owner = files.current;
  launching = true;
  try {
    await files.flush();
    files.requireCurrent(owner);
    if (shell.busy) return;
    closeDrawer();
    document.activeElement?.blur();
    if (selection !== null) await shell.selection(selection);
    else await shell.run(files.ref, args);
  } catch (error) {
    if (error.conflict && !error.handled && files.current === owner) files.recover(error);
    else throw error;
  } finally {
    launching = false;
  }
}

async function check() {
  const owner = files.current;
  const source = editor.source;
  const result = await call("check", { name: owner.name, source });
  if (owner !== files.current || files.switching || editor.source !== source) return;
  if (result.error) {
    reveal("editor");
    if (result.line) editor.jump(Math.min(result.line, editor.view.state.doc.lines));
    notify((result.line ? "Line " + result.line + " · " : "") + result.error);
  } else notify("No syntax errors");
}

function menu() {
  const doc = !!files.current && !files.switching;
  const python = doc && files.runnable;
  show("Actions");
  option(
    "Run selection in REPL",
    "Play",
    () => run("", editor.selected),
    !python || shell.busy || !editor.selected.trim(),
  );
  option(
    "Run with arguments",
    "SlidersHorizontal",
    () =>
      form("Run with arguments", "Run", (args) => run(args), {
        value: "",
        placeholder: 'one "two words"',
        text: "Pass space-separated arguments to sys.argv. Quote values that contain spaces.",
      }),
    !python || shell.busy,
  );
  option("Check syntax", "ListChecks", check, !python);
  option("Find and replace", "Search", find, !doc);
  option("Go to line", "TextCursorInput", goTo, !doc);
  option(
    $("panes").dataset.layout === "editor" ? "Show panel" : "Focus editor",
    "PanelBottom",
    toggleLayout,
  );
  option("Settings", "Settings2", options);
  option("Help", "BadgeInfo", help);
}

function shortcuts(event) {
  if (modal.open || event.isComposing) return;
  if (event.key === "Escape") {
    sidebar(false);
    return;
  }
  const key = event.key.toLowerCase();
  let action;
  if ((event.metaKey || event.ctrlKey) && !event.altKey) {
    if (key === "s" && files.current) action = () => files.flush(true);
    if (key === "j") action = toggleLayout;
    if (key === "p") action = () => browse(true);
    if (key === "n")
      action = () =>
        files.create(
          $("show-side").getAttribute("aria-expanded") === "true" ? files.browser.path : undefined,
        );
    if (key === "f" && files.current) action = find;
    if (key === "enter")
      action = () => run("", event.shiftKey && editor.selected ? editor.selected : null);
    if (key === "c" && event.ctrlKey && shell.canInterrupt && !window.getSelection().toString())
      action = () => shell.stop();
  }
  if (action) {
    event.preventDefault();
    event.stopPropagation();
    Promise.resolve(action()).catch(handle);
  }
}

async function start() {
  init();
  initLayout();
  const early = [];
  connect(
    (event) => {
      if (!shell) early.push(event);
      else if (event.type === "files") files.receive(event).catch(handle);
      else {
        shell.receive(event);
        // Python can create or remove files without using the provider coordinator.
        if (
          event.type === "done" &&
          !event.more &&
          !files.switching &&
          !$("app").classList.contains("closed")
        ) {
          files.browser.refresh().catch(handle);
        }
      }
    },
    () => {
      files?.flush().catch(handle);
    },
  );
  // Give CodeMirror the final glyph metrics on its first layout. A damaged
  // font should still allow editing with the device's fallback fonts.
  const fonts = Promise.allSettled([...document.fonts].map((face) => face.load()));
  const state = await call("start");
  await fonts;
  settings = state.settings;
  const colors = pythonColors(state.names);
  editor = new Editor(() => files.changed(), settings, colors.editor);
  files = new Documents(
    editor,
    () => {
      closeDrawer();
      reveal("editor");
      $("position").disabled = $("find").disabled = !files.current;
      shell.status();
    },
    state,
  );
  shell = new Shell(
    { hasFile: () => files.runnable, reveal: () => reveal("shell"), jump },
    state.python,
    state.names,
    colors.paint,
  );
  shell.busy = state.busy;
  files.select(state);
  apply();
  for (const event of early) {
    if (event.type === "files") await files.receive(event);
    else shell.receive(event);
  }
  on("run", () => (shell.busy ? shell.stop() : run()));
  on("show-side", () => ($("app").classList.contains("closed") ? browse() : sidebar(false)));
  on("find", find);
  on("position", goTo);
  on("menu", menu);
  on("settings", options);
  document.addEventListener("keydown", shortcuts, true);
}

start().catch((error) => {
  show("Whiplet could not start");
  content.append(el("p", error.message, "error"));
});
