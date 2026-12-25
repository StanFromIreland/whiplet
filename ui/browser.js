import { $, el, icon, handle, form, on } from "./elements.js";
import { projectSidebar } from "./layout.js";
import { call } from "./transport.js";

const join = (folder, name) => (folder ? folder + "/" + name : name);

// Browsing a folder must never redirect autosaves for the active document.
export class FileBrowser {
  location = null;
  folder = "";
  entries = [];
  index = 0;
  generation = 0;

  constructor(documents, { nativeFiles, projectRoot }) {
    this.projectRoot = projectRoot;
    this.documents = documents;
    const filter = $("filter");
    filter.setAttribute("role", "combobox");
    filter.setAttribute("aria-controls", "files");
    filter.setAttribute("aria-expanded", "true");
    filter.setAttribute("aria-autocomplete", "list");
    $("files").setAttribute("role", "listbox");
    filter.oninput = () => this.list();
    filter.onfocus = () => this.pick(0);
    filter.onblur = () => this.pick(null);
    filter.onkeydown = (event) => {
      if (event.isComposing) return;
      if (event.key === "Enter") $("files").querySelector(".picked")?.click();
      else if (event.key === "ArrowDown") this.pick(this.index + 1);
      else if (event.key === "ArrowUp") this.pick(this.index - 1);
      else return;
      event.preventDefault();
    };
    on("new", () => documents.create(this.path));
    on("up", () => this.navigate(this.folder.split("/").slice(0, -1).join("/")));
    on("home", () => documents.open("home", this.path));
    on("new-folder", () => this.mkdir());
    on("refresh", () => documents.refresh());
    $("native-files").hidden = !nativeFiles;
    on("open-file", () => this.systemPicker(false));
    on("open-folder", () => this.systemPicker(true));
  }

  get root() {
    if (this.location?.single) return "Files";
    return this.location?.label ?? this.projectRoot ?? "Whiplet";
  }

  get path() {
    return { location: this.location?.id ?? "", folder: this.folder };
  }

  async systemPicker(folder) {
    if (this.documents.switching) return;
    await this.documents.flush();
    await call("pick", { folder });
  }

  mkdir() {
    const path = this.path;
    form(
      "New folder",
      "Create",
      async (raw) => {
        const name = raw.trim();
        await call("mkdir", { ...path, name });
        await this.navigate(join(path.folder, name));
      },
      { value: "", placeholder: "Folder name" },
    );
  }

  select(result) {
    this.location = result.location ?? null;
    $("home").hidden = !this.location;
    $("home").querySelector("span").textContent = this.location?.single
      ? "Close file"
      : "Close folder";
    projectSidebar(!!this.projectRoot || (!!this.location && !this.location.single));
    $("create-row").hidden = !!this.location?.single;
    this.display(result.folder ?? "", result.files);
  }

  display(folder, files) {
    this.generation++;
    this.folder = folder;
    const label = this.root;
    const parents = $("ancestors");
    parents.replaceChildren();
    parents.hidden = !folder;
    // Keep the full hierarchy reachable even after a nested folder is removed.
    if (folder) {
      const parts = folder.split("/");
      for (let i = 0; i < parts.length; i++) {
        const path = parts.slice(0, i).join("/");
        const button = el("button");
        button.append(el("span", i ? parts[i - 1] : label));
        button.onclick = () => this.navigate(path).catch(handle);
        parents.append(icon(i ? "ChevronRight" : "Folder"), button);
      }
      parents.scrollLeft = parents.scrollWidth;
    }
    $("up").hidden = !folder;
    $("folder-title").textContent = folder ? folder.split("/").at(-1) : label;
    $("folder-title").title = folder ? label + "/" + folder : label;
    $("filter").value = "";
    this.list(files);
    $("files").scrollTop = 0;
  }

  async navigate(folder) {
    const ticket = ++this.generation;
    const files = await call("list", { ...this.path, folder });
    if (ticket === this.generation && !this.documents.switching) this.display(folder, files);
  }

  async browse(focus) {
    $("filter").value = "";
    this.list();
    if (focus) $("filter").focus();
    await this.refresh();
  }

  async refresh() {
    const ticket = this.generation;
    const files = await call("list", this.path);
    if (ticket !== this.generation || this.documents.switching) return;
    // Keep an in-progress tap or keyboard selection if no names changed.
    if (
      files.length !== this.entries.length ||
      files.some((f, i) => f.name !== this.entries[i].name || f.folder !== this.entries[i].folder)
    )
      this.list(files);
  }

  list(files = this.entries) {
    this.entries = files;
    const nav = $("files");
    const path = this.path;
    const query = $("filter").value.trim().toLowerCase();
    const current = this.documents.current;
    nav.replaceChildren();
    for (const { name, folder } of files) {
      if (!name.toLowerCase().includes(query)) continue;
      const row = el("button");
      row.id = "file-" + nav.childElementCount;
      row.tabIndex = -1;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", "false");
      const active = !folder && name === current?.name && path.folder === current.folder;
      row.setAttribute("aria-current", String(active));
      row.append(
        icon(folder ? "Folder" : name.endsWith(".py") ? "FileCode2" : "FileText"),
        el("span", name),
      );
      if (folder) {
        row.append(icon("ChevronRight"));
        row.setAttribute("aria-label", "Open folder " + name);
        row.onclick = () => this.navigate(join(path.folder, name)).catch(handle);
      } else {
        row.onclick = () => this.documents.open("open", { ...path, name }).catch(handle);
      }
      nav.append(row);
    }
    if (!nav.childElementCount)
      nav.append(el("p", query ? "No matching files" : "Empty folder", "hint"));
    if (document.activeElement === $("filter")) this.pick(0);
  }

  pick(index) {
    const rows = $("files").querySelectorAll("button");
    const filter = $("filter");
    filter.removeAttribute("aria-activedescendant");
    const old = rows[this.index];
    old?.classList.remove("picked");
    old?.setAttribute("aria-selected", "false");
    if (index === null || !rows.length) return;
    this.index = (index + rows.length) % rows.length;
    const row = rows[this.index];
    row.classList.add("picked");
    row.setAttribute("aria-selected", "true");
    filter.setAttribute("aria-activedescendant", row.id);
    row.scrollIntoView({ block: "nearest" });
  }
}
