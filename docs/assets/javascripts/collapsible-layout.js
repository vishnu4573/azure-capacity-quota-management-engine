(() => {
  "use strict";

  const storageKey = "acrme.docs.layout";
  const defaultState = { navigation: true, toc: true };
  let state = readState();

  function readState() {
    try {
      const stored = localStorage.getItem(storageKey);
      if (stored === null) {
        return { ...defaultState };
      }

      const parsed = JSON.parse(stored);
      if (typeof parsed.navigation !== "boolean" || typeof parsed.toc !== "boolean") {
        console.warn("Ignoring the saved ACRME layout because its shape is invalid.");
        return { ...defaultState };
      }

      return parsed;
    } catch (error) {
      console.warn("Unable to read the saved ACRME layout; using Standard mode.", error);
      return { ...defaultState };
    }
  }

  function saveState() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(state));
    } catch (error) {
      console.warn("Unable to save the ACRME layout on this device.", error);
    }
  }

  function modeFor(currentState) {
    if (currentState.navigation && currentState.toc) {
      return "standard";
    }
    if (currentState.navigation && !currentState.toc) {
      return "wide";
    }
    if (!currentState.navigation && !currentState.toc) {
      return "focus";
    }
    return "custom";
  }

  function modeLabel(mode) {
    return {
      standard: "Standard",
      wide: "Wide",
      focus: "Focus",
      custom: "Custom",
    }[mode];
  }

  function modeState(mode) {
    return {
      standard: { navigation: true, toc: true },
      wide: { navigation: true, toc: false },
      focus: { navigation: false, toc: false },
    }[mode];
  }

  function setState(nextState, persist = true) {
    state = {
      navigation: nextState.navigation,
      toc: nextState.toc,
    };
    applyState();
    if (persist) {
      saveState();
    }
  }

  function applyState() {
    const mode = modeFor(state);
    document.documentElement.dataset.acrmeNavigation = state.navigation ? "visible" : "hidden";
    document.documentElement.dataset.acrmeToc = state.toc ? "visible" : "hidden";
    document.documentElement.dataset.acrmeLayout = mode;

    const label = document.querySelector("[data-acrme-layout-label]");
    if (label) {
      label.textContent = modeLabel(mode);
    }

    const trigger = document.querySelector("[data-acrme-layout-trigger]");
    if (trigger) {
      trigger.setAttribute("aria-label", `Choose reading layout; current layout: ${modeLabel(mode)}`);
    }

    document.querySelectorAll("[data-acrme-layout-mode]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.acrmeLayoutMode === mode));
    });

    document.querySelectorAll("[data-acrme-sidebar-toggle]").forEach((button) => {
      const visible = state[button.dataset.acrmeSidebarToggle];
      button.setAttribute("aria-pressed", String(visible));
      const status = button.querySelector("[data-acrme-toggle-state]");
      if (status) {
        status.textContent = visible ? "Visible" : "Hidden";
      }
    });

    document.querySelectorAll("[data-acrme-edge]").forEach((button) => {
      const sidebar = button.dataset.acrmeEdge;
      const visible = state[sidebar];
      const title = `${visible ? "Hide" : "Show"} ${sidebar === "toc" ? "table of contents" : "navigation"}`;
      button.dataset.collapsed = String(!visible);
      button.setAttribute("aria-expanded", String(visible));
      button.setAttribute("aria-label", title);
      button.title = title;
    });
  }

  function diagram(mode) {
    return `
      <span class="acrme-layout__diagram acrme-layout__diagram--${mode}" aria-hidden="true">
        <i></i><i></i><i></i>
      </span>`;
  }

  function layoutControls() {
    const controls = document.createElement("div");
    controls.className = "acrme-layout";
    controls.dataset.acrmeLayoutControls = "";
    controls.innerHTML = `
      <button class="acrme-layout__trigger"
              type="button"
              data-acrme-layout-trigger
              aria-controls="acrme-layout-menu"
              aria-expanded="false"
              title="Choose a reading layout">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2"></rect>
          <path d="M8 4v16M16 4v16"></path>
        </svg>
        <span class="acrme-layout__trigger-prefix">Layout:</span>
        <span data-acrme-layout-label>Standard</span>
        <svg class="acrme-layout__trigger-chevron" viewBox="0 0 24 24" aria-hidden="true">
          <path d="m6 9 6 6 6-6"></path>
        </svg>
      </button>
      <div class="acrme-layout__menu" id="acrme-layout-menu" data-acrme-layout-menu hidden>
        <div class="acrme-layout__menu-heading">
          <strong>Reading layout</strong>
          <small>Saved automatically on this device</small>
        </div>
        <button class="acrme-layout__mode" type="button" data-acrme-layout-mode="standard" aria-pressed="true">
          ${diagram("standard")}
          <span class="acrme-layout__mode-copy">
            <strong>Standard</strong>
            <small>Navigation and table of contents</small>
          </span>
          <svg class="acrme-layout__check" viewBox="0 0 24 24" aria-hidden="true">
            <path d="m5 12 4 4L19 6" fill="none" stroke="currentColor" stroke-width="2"></path>
          </svg>
        </button>
        <button class="acrme-layout__mode" type="button" data-acrme-layout-mode="wide" aria-pressed="false">
          ${diagram("wide")}
          <span class="acrme-layout__mode-copy">
            <strong>Wide</strong>
            <small>Navigation with a wider page</small>
          </span>
          <svg class="acrme-layout__check" viewBox="0 0 24 24" aria-hidden="true">
            <path d="m5 12 4 4L19 6" fill="none" stroke="currentColor" stroke-width="2"></path>
          </svg>
        </button>
        <button class="acrme-layout__mode" type="button" data-acrme-layout-mode="focus" aria-pressed="false">
          ${diagram("focus")}
          <span class="acrme-layout__mode-copy">
            <strong>Focus</strong>
            <small>Hide both sidebars</small>
          </span>
          <svg class="acrme-layout__check" viewBox="0 0 24 24" aria-hidden="true">
            <path d="m5 12 4 4L19 6" fill="none" stroke="currentColor" stroke-width="2"></path>
          </svg>
        </button>
        <div class="acrme-layout__divider" aria-hidden="true"></div>
        <button class="acrme-layout__toggle"
                type="button"
                data-acrme-sidebar-toggle="navigation"
                aria-pressed="true">
          <span>Navigation</span>
          <span class="acrme-layout__toggle-state" data-acrme-toggle-state>Visible</span>
        </button>
        <button class="acrme-layout__toggle"
                type="button"
                data-acrme-sidebar-toggle="toc"
                aria-pressed="true">
          <span>Table of contents</span>
          <span class="acrme-layout__toggle-state" data-acrme-toggle-state>Visible</span>
        </button>
      </div>`;
    return controls;
  }

  function edgeControl(sidebar, selector) {
    const element = document.querySelector(selector);
    if (!element) {
      return;
    }

    if (!element.id) {
      element.id = `acrme-${sidebar === "toc" ? "toc" : "navigation"}-sidebar`;
    }

    if (element.querySelector("[data-acrme-edge]")) {
      return;
    }

    const button = document.createElement("button");
    button.className = `acrme-layout-edge acrme-layout-edge--${sidebar}`;
    button.type = "button";
    button.dataset.acrmeEdge = sidebar;
    button.setAttribute("aria-controls", element.id);
    button.setAttribute("aria-expanded", "true");
    button.innerHTML = `
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="m15 18-6-6 6-6"></path>
      </svg>`;
    button.addEventListener("click", () => {
      setState({ ...state, [sidebar]: !state[sidebar] });
    });
    element.append(button);
  }

  function closeMenu() {
    const controls = document.querySelector("[data-acrme-layout-controls]");
    const trigger = controls?.querySelector("[data-acrme-layout-trigger]");
    const menu = controls?.querySelector("[data-acrme-layout-menu]");
    if (trigger && menu) {
      trigger.setAttribute("aria-expanded", "false");
      menu.hidden = true;
    }
  }

  function setup() {
    const header = document.querySelector(".md-header__inner");
    if (header && !document.querySelector("[data-acrme-layout-controls]")) {
      const controls = layoutControls();
      const anchor = header.querySelector('[for="__search"]') || header.querySelector(".md-header__source");
      header.insertBefore(controls, anchor);

      const trigger = controls.querySelector("[data-acrme-layout-trigger]");
      const menu = controls.querySelector("[data-acrme-layout-menu]");

      trigger.addEventListener("click", () => {
        const expanded = trigger.getAttribute("aria-expanded") === "true";
        trigger.setAttribute("aria-expanded", String(!expanded));
        menu.hidden = expanded;
      });

      controls.addEventListener("click", (event) => {
        const modeButton = event.target.closest("[data-acrme-layout-mode]");
        if (modeButton) {
          const nextState = modeState(modeButton.dataset.acrmeLayoutMode);
          if (nextState) {
            setState(nextState);
            closeMenu();
            trigger.focus();
          }
          return;
        }

        const toggle = event.target.closest("[data-acrme-sidebar-toggle]");
        if (toggle) {
          const sidebar = toggle.dataset.acrmeSidebarToggle;
          setState({ ...state, [sidebar]: !state[sidebar] });
        }
      });

      document.addEventListener("click", (event) => {
        if (!controls.contains(event.target)) {
          closeMenu();
        }
      });

      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && trigger.getAttribute("aria-expanded") === "true") {
          closeMenu();
          trigger.focus();
        }
      });
    }

    edgeControl("navigation", '.md-sidebar--primary[data-md-component="sidebar"]');
    edgeControl("toc", '.md-sidebar--secondary[data-md-component="sidebar"]');
    applyState();
  }

  window.addEventListener("storage", (event) => {
    if (event.key === storageKey) {
      state = readState();
      applyState();
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup, { once: true });
  } else {
    setup();
  }
})();
