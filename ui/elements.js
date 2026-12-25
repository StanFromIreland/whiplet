import {
  createElement,
  Plus,
  Folder,
  FolderOpen,
  BookOpen,
  Settings2,
  RefreshCw,
  ChevronDown,
  ChevronUp,
  ChevronLeft,
  ChevronRight,
  FolderPlus,
  FileSymlink,
  FileText,
  Search,
  PanelBottom,
  Ellipsis,
  Play,
  Undo2,
  Redo2,
  IndentIncrease,
  IndentDecrease,
  Hash,
  KeyboardOff,
  Eraser,
  RotateCcw,
  Maximize2,
  Minimize2,
  ArrowUp,
  ArrowDown,
  X,
  CornerDownLeft,
  FileCode2,
  Square,
  Save,
  Copy,
  Pencil,
  Share,
  Trash2,
  ListChecks,
  TextCursorInput,
  FilePlus2,
  BadgeInfo,
  SlidersHorizontal,
  CodeXml,
  Check,
  CircleAlert,
  ArrowRight,
  BookText,
} from "lucide";

const icons = {
  Plus,
  Folder,
  FolderOpen,
  BookOpen,
  Settings2,
  RefreshCw,
  ChevronDown,
  ChevronUp,
  ChevronLeft,
  ChevronRight,
  FolderPlus,
  FileSymlink,
  FileText,
  Search,
  PanelBottom,
  Ellipsis,
  Play,
  Undo2,
  Redo2,
  IndentIncrease,
  IndentDecrease,
  Hash,
  KeyboardOff,
  Eraser,
  RotateCcw,
  Maximize2,
  Minimize2,
  ArrowUp,
  ArrowDown,
  X,
  CornerDownLeft,
  FileCode2,
  Square,
  Save,
  Copy,
  Pencil,
  Share,
  Trash2,
  ListChecks,
  TextCursorInput,
  FilePlus2,
  BadgeInfo,
  SlidersHorizontal,
  CodeXml,
  Check,
  CircleAlert,
  ArrowRight,
  BookText,
};

export const $ = (id) => document.getElementById(id);
export const modal = $("modal"),
  content = $("content");

export function el(tag, text = "", cls = "") {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}

export const icon = (name) => createElement(icons[name], { "aria-hidden": "true" });

export function init() {
  for (const node of document.querySelectorAll("[data-icon]")) {
    node.prepend(icon(node.dataset.icon));
  }
  for (const node of document.querySelectorAll("button[aria-label]")) {
    node.title = node.ariaLabel || node.getAttribute("aria-label");
  }
  $("close").onclick = () => modal.close();
  modal.onclick = (event) => {
    if (event.target !== modal) return;
    const { left, top, right, bottom } = modal.getBoundingClientRect();
    if (
      event.clientX < left ||
      event.clientX > right ||
      event.clientY < top ||
      event.clientY > bottom
    )
      modal.close();
  };
}

let timer;
export function notify(message) {
  const notice = $("notice");
  notice.hidden = false;
  notice.textContent = message;
  clearTimeout(timer);
  timer = setTimeout(() => (notice.hidden = true), 3300);
}

export function handle(error) {
  if (error?.handled) return;
  notify(error.message || String(error));
}

export function on(id, fn) {
  $(id).onclick = async (event) => {
    try {
      await fn(event);
    } catch (error) {
      handle(error);
    }
  };
}

export function show(title) {
  $("modal-heading").textContent = title;
  content.replaceChildren();
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}

export function option(label, glyph, action, disabled = false, warning = false) {
  const item = el("button", label, warning ? "warning" : "");
  item.prepend(icon(glyph));
  item.disabled = disabled;
  item.onclick = async () => {
    modal.close();
    try {
      await action();
    } catch (error) {
      handle(error);
    }
  };
  content.append(item);
}

export function form(
  title,
  button,
  action,
  { value, text, danger, placeholder, selectStem, type = "text" } = {},
) {
  show(title);
  if (text) content.append(el("p", text, "hint"));
  const form = el("form"),
    input = el("input");
  input.value = value ?? "";
  input.type = type;
  input.spellcheck = false;
  input.autocapitalize = "none";
  input.setAttribute("autocorrect", "off");
  input.setAttribute("aria-label", title);
  input.placeholder = placeholder ?? "";
  if (value !== undefined) form.append(input);
  const submit = el("button", button, danger ? "danger" : "primary");
  const error = el("p", "", "error");
  error.hidden = true;
  form.append(error, submit);
  content.append(form);
  form.onsubmit = async (event) => {
    event.preventDefault();
    submit.disabled = true;
    try {
      await action(input.value);
      if (form.isConnected) modal.close();
    } catch (exc) {
      error.textContent = exc.message;
      error.hidden = false;
      submit.disabled = false;
    }
  };
  if (input.isConnected) {
    input.focus();
    if (selectStem && input.value.lastIndexOf(".") > 0)
      input.setSelectionRange(0, input.value.lastIndexOf("."));
    else input.select();
  }
}
