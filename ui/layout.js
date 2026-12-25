import { $, icon, on, modal } from "./elements.js";

const app = $("app"),
  panes = $("panes");
// Base pane direction on the window, not the height left by a software keyboard.
const wide = matchMedia("(min-width: 980px) and (orientation: landscape)");
const canDock = matchMedia("(min-width: 1180px)");
const singlePane = () => !wide.matches && (window.visualViewport?.height ?? innerHeight) < 510;
let preference = "split",
  active = "editor";

function layout() {
  const mode = preference === "split" && singlePane() ? active : preference;
  if (panes.dataset.layout === mode) return;
  panes.dataset.layout = mode;
  const collapsed = mode === "editor";
  $("collapse").setAttribute("aria-expanded", String(!collapsed));
  for (const [id, glyph, label] of [
    [
      "collapse",
      collapsed ? "ChevronUp" : "ChevronDown",
      collapsed ? "Show panel" : "Collapse panel",
    ],
    [
      "expand",
      mode === "shell" ? "Minimize2" : "Maximize2",
      mode === "shell" ? "Show editor" : "Expand panel",
    ],
  ]) {
    const button = $(id);
    button.replaceChildren(icon(glyph));
    button.title = label;
    button.setAttribute("aria-label", label);
  }
}

export function reveal(target) {
  active = target;
  if (preference !== "split" && preference !== target) preference = "split";
  layout();
}

export function toggleLayout() {
  const opening = panes.dataset.layout === "editor";
  if (!opening && $("console").contains(document.activeElement)) document.activeElement.blur();
  active = opening ? "shell" : "editor";
  preference = opening || singlePane() ? "split" : "editor";
  layout();
}

function dock() {
  const docked = canDock.matches && app.classList.contains("project");
  app.classList.toggle("docked", docked);
  document.querySelector("main").inert = !docked && !app.classList.contains("closed");
}
canDock.addEventListener("change", () => {
  // Avoid covering the editor during rotation or split-view resizing.
  if (
    !canDock.matches &&
    app.classList.contains("docked") &&
    !document.activeElement?.closest("aside")
  )
    sidebar(false);
  else dock();
});

export function projectSidebar(project) {
  app.classList.toggle("project", project);
  dock();
}

export function sidebar(open) {
  app.classList.toggle("closed", !open);
  $("show-side").setAttribute("aria-expanded", String(open));
  dock();
  if (open) $("close-side").focus();
}

export function closeDrawer() {
  if (!app.classList.contains("docked")) sidebar(false);
}

export function initLayout() {
  sidebar(false);
  on("close-side", () => sidebar(false));
  on("shade", closeDrawer);
  on("collapse", toggleLayout);
  on("expand", () => {
    if (panes.dataset.layout === "shell") {
      preference = "split";
      active = "editor";
    } else {
      preference = active = "shell";
    }
    layout();
  });
  const grip = $("splitter");
  // A preferred shell height and width are independent across rotations.
  const stacked = { percent: 34, min: 22, max: 75 };
  const columns = { percent: 38, min: 34, max: 66 };
  let split;
  function resize(percent) {
    split.percent = Math.max(split.min, Math.min(split.max, percent));
    panes.style.setProperty("--shell", split.percent + "%");
    grip.setAttribute("aria-valuenow", Math.round(split.percent));
  }
  function orient() {
    split = wide.matches ? columns : stacked;
    panes.classList.toggle("columns", wide.matches);
    grip.setAttribute("aria-orientation", wide.matches ? "vertical" : "horizontal");
    grip.setAttribute("aria-valuemin", split.min);
    grip.setAttribute("aria-valuemax", split.max);
    resize(split.percent);
    layout();
  }
  wide.addEventListener("change", orient);
  orient();
  grip.onpointerdown = (event) => grip.setPointerCapture(event.pointerId);
  grip.onpointermove = (event) => {
    if (!grip.hasPointerCapture(event.pointerId)) return;
    const rect = panes.getBoundingClientRect();
    const fraction = wide.matches
      ? (rect.right - event.clientX) / rect.width
      : (rect.bottom - event.clientY) / rect.height;
    resize(fraction * 100);
  };
  grip.onkeydown = (event) => {
    const [more, less] = wide.matches ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"];
    if (event.key !== more && event.key !== less) return;
    event.preventDefault();
    resize(split.percent + (event.key === more ? 5 : -5));
  };
  for (const button of document.querySelectorAll(".dismiss")) {
    button.onpointerdown = (event) => {
      event.preventDefault();
      document.activeElement?.blur();
    };
  }
  function viewport() {
    const vv = window.visualViewport;
    if (vv && vv.scale === 1) {
      app.style.height = vv.height + "px";
      app.classList.toggle("short", vv.height < 270);
      app.style.top = vv.offsetTop + "px";
      app.classList.toggle("typing", vv.height < innerHeight - 80);
      if (modal.open) modal.style.maxHeight = Math.max(120, vv.height - 65) + "px";
    }
    layout();
  }
  document.addEventListener("focusin", (event) => {
    if (event.target.closest("#editor-pane")) active = "editor";
    if (event.target.closest("#command")) active = "shell";
  });
  window.visualViewport?.addEventListener("resize", viewport);
  window.visualViewport?.addEventListener("scroll", viewport);
  window.addEventListener("resize", viewport);
  viewport();
}
