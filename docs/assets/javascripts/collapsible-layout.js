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
    return "navigation-free";
  }

  function modeLabel(mode) {
    return {
      standard: "Standard",
      wide: "Wide",
      focus: "Focus",
      "navigation-free": "Navigation-Free",
    }[mode];
  }

  function modeState(mode) {
    return {
      standard: { navigation: true, toc: true },
      wide: { navigation: true, toc: false },
      focus: { navigation: false, toc: false },
      "navigation-free": { navigation: false, toc: true },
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
            <small>Icon navigation without table of contents</small>
          </span>
          <svg class="acrme-layout__check" viewBox="0 0 24 24" aria-hidden="true">
            <path d="m5 12 4 4L19 6" fill="none" stroke="currentColor" stroke-width="2"></path>
          </svg>
        </button>
        <button class="acrme-layout__mode" type="button" data-acrme-layout-mode="navigation-free" aria-pressed="false">
          ${diagram("navigation-free")}
          <span class="acrme-layout__mode-copy">
            <strong>Navigation-Free</strong>
            <small>Icon navigation and table of contents</small>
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

  function navigationRail() {
    const sidebar = document.querySelector('.md-sidebar--primary[data-md-component="sidebar"]');
    const navigation = sidebar?.querySelector(".md-nav--primary");
    if (!navigation || sidebar.querySelector("[data-acrme-navigation-rail]")) {
      return;
    }

    const icons = {
      Home: '<path d="M3 10.5 12 3l9 7.5"></path><path d="M5 9.5V21h14V9.5M9 21v-7h6v7"></path>',
      Architecture: '<path d="M4 20h16M6 20V7l6-3 6 3v13M9 10h2m2 0h2m-6 4h2m2 0h2"></path>',
      Analysis: '<path d="M4 19V5m0 14h16M8 15l4-4 3 2 5-6"></path>',
      "GAP-17 pre-registration": '<rect x="4" y="5" width="16" height="16" rx="2"></rect><path d="M8 3v4m8-4v4M8 12h8m-8 4h5"></path>',
      "Cost model": '<circle cx="12" cy="12" r="9"></circle><path d="M12 7v10m3-8H10a2 2 0 0 0 0 4h4a2 2 0 0 1 0 4H9"></path>',
      Research: '<circle cx="10.5" cy="10.5" r="6.5"></circle><path d="m16 16 4 4"></path>',
      Diagrams: '<rect x="8" y="3" width="8" height="5" rx="1"></rect><rect x="2" y="16" width="7" height="5" rx="1"></rect><rect x="15" y="16" width="7" height="5" rx="1"></rect><path d="M12 8v4M5.5 16v-4h13v4"></path>',
      Contributing: '<path d="M12 3v18M3 12h18"></path><circle cx="12" cy="12" r="9"></circle>',
    };
    const fallbackIcon = '<rect x="4" y="3" width="16" height="18" rx="2"></rect><path d="M8 8h8M8 12h8M8 16h5"></path>';
    const rail = document.createElement("nav");
    rail.className = "acrme-navigation-rail";
    rail.dataset.acrmeNavigationRail = "";
    rail.setAttribute("aria-label", "Collapsed navigation");

    navigation.querySelectorAll(":scope > ul.md-nav__list > li.md-nav__item").forEach((item) => {
      const link = item.querySelector(":scope > a.md-nav__link");
      const label = item.querySelector(":scope > label.md-nav__link");
      const entry = link || label;
      if (!entry) {
        return;
      }

      const name = entry.querySelector(".md-ellipsis")?.textContent.trim();
      if (!name) {
        return;
      }

      const icon = `<svg viewBox="0 0 24 24" aria-hidden="true">${icons[name] || fallbackIcon}</svg>`;
      const entryIcon = document.createElement("span");
      entryIcon.className = "acrme-navigation-icon";
      entryIcon.setAttribute("aria-hidden", "true");
      entryIcon.innerHTML = icon;
      entry.prepend(entryIcon);

      const control = document.createElement(link ? "a" : "button");
      control.className = "acrme-navigation-rail__item";
      control.setAttribute("aria-label", name);
      control.title = name;
      if (item.classList.contains("md-nav__item--active")) {
        control.setAttribute("aria-current", link ? "page" : "location");
      }
      control.innerHTML = icon;
      if (link) {
        control.href = link.href;
      } else {
        control.type = "button";
        control.addEventListener("click", () => {
          setState({ ...state, navigation: true });
          const toggle = item.querySelector(":scope > input.md-nav__toggle");
          if (toggle && !toggle.checked) {
            toggle.click();
          }
          sidebar.querySelector('[data-acrme-edge="navigation"]')?.focus();
        });
      }
      rail.append(control);
    });
    sidebar.append(rail);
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

    navigationRail();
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
