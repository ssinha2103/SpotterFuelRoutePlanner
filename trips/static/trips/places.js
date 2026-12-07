"use strict";

(() => {
  const states = new Map();
  const debounceMs = 150;
  const coordinatePair = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[ns]?\s*,\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[ew]?$/i;

  function announce(state, message) {
    if (state.status && document.activeElement === state.input) state.status.textContent = message;
  }

  function close(state) {
    clearTimeout(state.timer);
    state.timer = null;
    state.controller?.abort();
    state.controller = null;
    state.items = [];
    state.active = -1;
    state.list.replaceChildren();
    state.list.hidden = true;
    if (state.message) state.message.hidden = true;
    state.input.setAttribute("aria-expanded", "false");
    state.input.removeAttribute("aria-activedescendant");
    announce(state, "");
  }

  function closeAll() {
    for (const state of states.values()) close(state);
  }

  function refresh(input) {
    const state = states.get(input);
    if (!state) return;
    state.selection = null;
    close(state);
  }

  function read(input) {
    const value = input.value.trim();
    return selectedPlace(input)?.coordinates ?? value;
  }

  function selectedPlace(input) {
    const selection = states.get(input)?.selection;
    return selection?.label === input.value.trim() ? selection : null;
  }

  function swap(left, right) {
    const leftSelection = selectedPlace(left);
    const rightSelection = selectedPlace(right);
    [left.value, right.value] = [right.value, left.value];
    if (states.has(left)) states.get(left).selection = rightSelection;
    if (states.has(right)) states.get(right).selection = leftSelection;
    closeAll();
  }

  function activate(state, index) {
    if (state.active >= 0) state.list.children[state.active].setAttribute("aria-selected", "false");
    state.active = index;
    const option = state.list.children[index];
    option.setAttribute("aria-selected", "true");
    state.input.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  }

  function select(input, choice, { focus = false } = {}) {
    if (typeof choice?.label !== "string") return;
    const state = states.get(input);
    const { latitude, longitude } = choice.coordinates ?? {};
    input.value = choice.label;
    if (state) {
      state.selection = {
        label: choice.label,
        coordinates: choice.requires_coordinates && Number.isFinite(latitude) && Number.isFinite(longitude)
          ? { latitude, longitude }
          : null,
      };
      close(state);
    }
    if (focus) input.focus();
  }

  function choose(state, index) {
    const choice = state.items[index];
    if (!choice) return;
    select(state.input, choice, { focus: true });
    state.input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function render(state, suggestions, direction) {
    const valid = suggestions.filter((item) => typeof item?.label === "string" && item.label.length > 0);
    const labelCounts = new Map();
    for (const item of valid) labelCounts.set(item.label, (labelCounts.get(item.label) ?? 0) + 1);
    state.items = valid.map((item) => ({
      ...item,
      requires_coordinates: Boolean(item.requires_coordinates || labelCounts.get(item.label) > 1),
    }));
    const options = state.items.map((item, index) => {
      const option = document.createElement("li");
      option.className = "place-option";
      option.id = state.list.id + "-option-" + index;
      option.dataset.index = String(index);
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      const label = document.createElement("span");
      label.className = "place-option-label";
      label.textContent = item.label;
      option.append(label);
      const { latitude, longitude } = item.coordinates ?? {};
      if (item.requires_coordinates && Number.isFinite(latitude) && Number.isFinite(longitude)) {
        const detail = document.createElement("span");
        detail.className = "place-option-detail";
        detail.textContent = latitude.toFixed(5) + ", " + longitude.toFixed(5);
        option.append(detail);
      }
      return option;
    });
    const count = options.length;
    if (!count) {
      const message = "No matching cities. Try another name or add a state.";
      if (state.message) {
        state.message.textContent = message;
        state.message.hidden = false;
      }
      announce(state, message);
      return;
    }
    state.list.replaceChildren(...options);
    state.list.hidden = false;
    state.input.setAttribute("aria-expanded", "true");
    announce(state, count + (count === 1 ? " location suggestion." : " location suggestions."));
    if (direction) activate(state, direction === 1 ? 0 : count - 1);
  }

  async function search(state, query, direction) {
    state.timer = null;
    const controller = new AbortController();
    state.controller = controller;
    try {
      const response = await fetch("/api/v1/places?" + new URLSearchParams({ q: query }), {
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
      if (!response.ok) return;
      const data = await response.json();
      if (state.controller !== controller || state.input.value.trim() !== query
          || document.activeElement !== state.input || state.input.readOnly) return;
      if (Array.isArray(data.suggestions)) render(state, data.suggestions, direction);
    } catch {
      // The field remains usable as typed text if suggestions cannot load.
    } finally {
      if (state.controller === controller) state.controller = null;
    }
  }

  function canSearch(state, query) {
    return !state.input.readOnly && /\p{L}/u.test(query) && !coordinatePair.test(query);
  }

  function schedule(state, direction = 0) {
    close(state);
    const query = state.input.value.trim();
    if (!canSearch(state, query)) return;
    state.timer = setTimeout(() => search(state, query, direction), direction ? 0 : debounceMs);
  }

  function handleKey(state, event) {
    if (event.isComposing) return;
    if (event.key === "Tab" || event.key === "Escape") {
      if (event.key === "Escape" && !state.list.hidden) event.preventDefault();
      close(state);
      return;
    }
    if (event.key === "Enter" && state.active >= 0) {
      event.preventDefault();
      choose(state, state.active);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const direction = event.key === "ArrowDown" ? 1 : -1;
    if (state.list.hidden) {
      if (!canSearch(state, state.input.value.trim())) return;
      event.preventDefault();
      schedule(state, direction);
      return;
    }
    event.preventDefault();
    const count = state.items.length;
    const next = state.active < 0 ? (direction === 1 ? 0 : count - 1) : (state.active + direction + count) % count;
    activate(state, next);
  }

  function attach(form) {
    const status = document.getElementById("place-search-status");
    for (const input of form.querySelectorAll('input[role="combobox"][aria-controls]')) {
      if (states.has(input)) continue;
      const list = document.getElementById(input.getAttribute("aria-controls"));
      if (!list) continue;
      const message = list.nextElementSibling;
      const state = { input, list, message, status, timer: null, controller: null, items: [], active: -1, selection: null };
      states.set(input, state);
      close(state);
      input.setAttribute("autocomplete", "off");
      input.addEventListener("input", (event) => {
        state.selection = null;
        if (!event.isComposing) schedule(state);
      });
      input.addEventListener("compositionstart", () => close(state));
      input.addEventListener("compositionend", () => schedule(state));
      input.addEventListener("keydown", (event) => handleKey(state, event));
      input.addEventListener("blur", () => close(state));
      list.addEventListener("pointerdown", (event) => {
        if (event.target.closest(".place-option")) event.preventDefault();
      });
      list.addEventListener("click", (event) => {
        const option = event.target.closest(".place-option");
        if (option) choose(state, Number(option.dataset.index));
      });
    }
  }

  window.SpotterPlaces = { attach, closeAll, refresh, read, select, swap };
})();
