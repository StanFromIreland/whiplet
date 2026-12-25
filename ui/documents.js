import { $, el, icon, handle, notify, form, show, option, on, content, modal } from "./elements.js";
import { call } from "./transport.js";
import { FileBrowser } from "./browser.js";
import { sidebar } from "./layout.js";

const keyFor = (doc) => JSON.stringify([doc.location, doc.folder, doc.name]);

export class Documents {
  current = null;
  bookmarks = new Map();
  dirty = false;
  saving = null;
  switching = false;
  problem = null;
  timer = null;

  constructor(editor, selected, state) {
    this.editor = editor;
    this.selected = selected;
    this.share = state.nativeShare;
    this.browser = new FileBrowser(this, state);
    on("document", () => this.actions());
    on("saved", () => (this.problem ? this.recover() : this.flush(true)));
    on("create-empty", () => this.create());
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) this.flush().catch(handle);
      else this.refresh().catch(handle);
    });
  }

  get runnable() {
    return !!this.current?.name.endsWith(".py");
  }

  get ref() {
    if (!this.current) throw Error("Open a file first.");
    return { ...this.current };
  }

  // Dialogs can outlive a file switch. Never apply a confirmation for a
  // previous document to the new one, even if they have the same filename.
  requireCurrent(owner) {
    if (this.current !== owner || this.switching)
      throw Error("The active file changed. Open its actions again.");
  }

  changed() {
    if (!this.current) return;
    this.dirty = true;
    this.status();
    clearTimeout(this.timer);
    if (!this.problem) this.timer = setTimeout(() => this.flush().catch(handle), 400);
  }

  status() {
    const save = $("saved");
    save.hidden = !this.current;
    save.classList.toggle("warning", !!this.problem);
    const caption = this.problem ? "Save failed" : this.dirty ? "Unsaved" : "Saved";
    save.replaceChildren(
      icon(this.problem ? "CircleAlert" : this.dirty ? "Save" : "Check"),
      el("span", caption),
    );
    save.title = this.problem ? "Resolve save error" : "Save file";
    save.setAttribute("aria-label", caption + ". " + save.title);
  }

  async flush(manual = false) {
    clearTimeout(this.timer);
    if (this.problem) {
      this.recover();
      throw this.problem;
    }
    // If another edit arrives in flight, write it with the new revision.
    while (this.dirty) {
      if (!this.saving) this.saving = this.write();
      await this.saving;
    }
    if (manual) notify("Saved " + this.current.name);
  }

  async write() {
    const source = this.editor.source;
    try {
      const result = await call("save", { ...this.ref, source });
      this.current.revision = result.revision;
      this.dirty = source !== this.editor.source;
    } catch (error) {
      this.problem = error;
      error.handled = true;
      this.recover();
      throw error;
    } finally {
      this.saving = null;
      this.status();
    }
  }

  recover(error = this.problem) {
    const owner = this.current;
    show("Keep your edits");
    content.append(el("p", error.message, "error"));
    // A folder may have been moved or revoked since the last edit.
    // Always offer a destination outside the missing directory.
    const fallback = !!(owner.location || owner.folder);
    const label = fallback ? this.recoveryLabel : "Save as a new file";
    option(label, "Copy", () => this.copy(owner, fallback));
    if (this.dirty && !error.conflict)
      option("Try saving again", "Save", () => {
        this.requireCurrent(owner);
        this.problem = null;
        return this.flush(true);
      });
    option("Reopen from disk", "RotateCcw", () =>
      form(
        "Discard local edits?",
        "Reopen",
        () => this.open("open", owner, { discard: true, owner }),
        { danger: true, text: "This replaces the editor with the last saved version." },
      ),
    );
  }

  select(result, action) {
    // Re-read every file on open. Keep only the cursor and scroll position
    // of recently visited versions, never their text or undo history.
    const view = this.editor.view;
    if (this.current && !this.dirty && action !== "delete") {
      const key = keyFor(
        action === "rename" ? { ...this.current, name: result.document.name } : this.current,
      );
      const { anchor, head } = view.state.selection.main;
      this.bookmarks.set(key, {
        revision: this.current.revision,
        selection: { anchor, head },
        scroll: view.scrollSnapshot(),
      });
      if (this.bookmarks.size > 24) this.bookmarks.delete(this.bookmarks.keys().next().value);
    }
    const { name, revision, source } = result.document ?? {};
    const folder = result.folder ?? "";
    const location = result.location?.id ?? "";
    this.current = name ? { location, folder, name, revision } : null;
    this.problem = null;
    this.dirty = false;
    $("name").textContent = name ?? result.location?.label ?? this.browser.projectRoot ?? "Whiplet";
    const path = [
      result.location && (result.location.single ? "Files" : result.location.label),
      folder,
      name,
    ]
      .filter(Boolean)
      .join("/");
    const title = name ? path + " · File actions" : "New file";
    $("origin").hidden = !location;
    $("origin").title = location ? "Editing in place · " + path : "";
    $("document").title = title;
    $("document").setAttribute("aria-label", title);
    $("editor").hidden = $("tools").hidden = !this.current;
    $("empty").hidden = !!this.current;
    this.editor.load(source ?? "", this.runnable);
    const key = this.current && keyFor(this.current);
    const mark = this.bookmarks.get(key);
    this.bookmarks.delete(key);
    if (mark && mark.revision === revision)
      view.dispatch({ selection: mark.selection, effects: mark.scroll });
    this.status();
    this.browser.select(result);
    this.selected();
    if (result.location && !result.location.single && !name) sidebar(true);
    if (!action && this.browser.projectRoot && !name) sidebar(true);
    if (result.warning) notify(result.warning);
  }

  async refresh() {
    await Promise.all([this.browser.refresh(), this.recheck()]);
  }

  async recheck() {
    const owner = this.current;
    const clean = () =>
      owner === this.current &&
      !this.dirty &&
      !this.switching &&
      !this.problem &&
      !this.saving &&
      !modal.open;
    if (!owner || !clean()) return;
    const revision = owner.revision;
    const fresh = await call("recheck", this.ref);
    // Never replace edits made during an iCloud download, even if they have
    // already autosaved. Keep the drawer in the independently browsed folder.
    if (!fresh || !clean() || owner.revision !== revision) return;
    const view = this.editor.view;
    const { head } = view.state.selection.main;
    this.current = { ...owner, revision: fresh.revision };
    this.editor.load(fresh.source, this.runnable);
    view.dispatch({ selection: { anchor: Math.min(head, view.state.doc.length) } });
    this.status();
    notify("Reloaded " + owner.name + " from disk.");
  }

  async receive({ token, error, changed }) {
    if (changed) {
      clearTimeout(this.refreshTimer);
      this.refreshTimer = setTimeout(() => {
        if (!document.hidden && changed === this.browser.location?.id) this.refresh().catch(handle);
      }, 180);
      return;
    }
    if (error) notify(error);
    if (!token) return;
    try {
      await this.open("attach", { token });
      if (modal.open) modal.close();
    } catch (exc) {
      // An existing edit may have failed to save before attach was issued.
      await call("dismiss", { token });
      handle(exc);
    }
  }

  async open(action, data, { discard = false, owner = this.current } = {}) {
    this.requireCurrent(owner);
    this.switching = true;
    $("document").disabled = true;
    this.editor.lock(true);
    clearTimeout(this.timer);
    try {
      if (this.saving) await this.saving;
      if (!discard) await this.flush();
      const payload = typeof data === "function" ? data() : data;
      this.select(await call(action, payload), action);
    } finally {
      this.switching = false;
      $("document").disabled = false;
      this.editor.lock(false);
    }
  }

  create(path = this.current ?? this.browser.path) {
    if (this.browser.location?.single) {
      notify("Open a folder to create a file.");
      return;
    }
    const { folder, location } = path;
    form("New file", "Create", (name) => this.open("create", { folder, location, name }), {
      value: "untitled.py",
      selectStem: true,
    });
  }

  get recoveryLabel() {
    return this.browser.projectRoot ? "Save in project root" : "Save a copy in Whiplet";
  }

  copy(owner, local = false) {
    this.requireCurrent(owner);
    const dot = owner.name.lastIndexOf(".");
    const name =
      dot < 0 ? owner.name + "_copy" : owner.name.slice(0, dot) + "_copy" + owner.name.slice(dot);
    form(
      local ? this.recoveryLabel : "Save a copy",
      "Save",
      (raw) =>
        this.open(
          local ? "localCopy" : "create",
          {
            folder: owner.folder,
            location: owner.location,
            name: raw,
            source: this.editor.source,
          },
          { discard: !!this.problem, owner },
        ),
      { value: name },
    );
  }

  actions() {
    if (this.switching) return;
    if (!this.current) return this.create();
    const owner = this.current;
    const { name } = owner;
    show(name);
    if (owner.location || owner.folder || this.browser.projectRoot) {
      const label = this.browser.location?.label;
      const path = [
        owner.location ? "Files" : this.browser.root,
        this.browser.location?.single ? null : label,
        owner.folder,
        name,
      ]
        .filter(Boolean)
        .join(" / ");
      content.append(el("p", path, "hint"));
    }
    if (!this.browser.location?.single) option("New file", "FilePlus2", () => this.create());
    option("Save", "Save", () => {
      this.requireCurrent(owner);
      return this.flush(true);
    });
    if (!owner.location) option("Save a copy", "Copy", () => this.copy(owner));
    if (!owner.location)
      option("Rename", "Pencil", () =>
        form(
          "Rename file",
          "Rename",
          (raw) => this.open("rename", () => ({ ...this.ref, newName: raw }), { owner }),
          { value: name },
        ),
      );
    if (this.share)
      option("Share file", "Share", async () => {
        this.requireCurrent(owner);
        await this.flush();
        this.requireCurrent(owner);
        await call("share", this.ref);
      });
    option("Reload from disk", "RefreshCw", () => this.open("open", owner, { owner }));
    if (!owner.location)
      option(
        "Delete",
        "Trash2",
        () =>
          form(
            "Delete " + name + "?",
            "Delete",
            () => this.open("delete", () => this.ref, { owner }),
            {
              text: "This permanently deletes the file from its folder.",
              danger: true,
            },
          ),
        false,
        true,
      );
  }
}
