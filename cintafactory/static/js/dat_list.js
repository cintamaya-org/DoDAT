(function () {
  "use strict";

  function initSectionTooltips() {
    if (!window.CintaTooltip) {
      return;
    }
    window.CintaTooltip.initWorkflowTooltip({
      tooltipId: "dat-list-section-tooltip",
      nodeSelector: ".dat-list__section-dot",
      chipSelector: ".dat-list__section-dot",
      placement: "top",
      offsetY: 8,
      instantText: true
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSectionTooltips);
  } else {
    initSectionTooltips();
  }
  document.addEventListener("turbolinks:load", initSectionTooltips);
})();

(function () {
  "use strict";

  function initApplicationSearch() {
    const input = document.getElementById("dat-application-search");
    if (!input || input.__applicationSearchInitialized) {
      return;
    }
    input.__applicationSearchInitialized = true;

    const form = input.form;
    const search = input.closest("[data-application-options-url]");
    const application = form.elements.application;
    const popup = search.querySelector(".dat-list__search-results");
    const list = popup.querySelector("[role='listbox']");
    const status = popup.querySelector("[role='status']");
    let timer;
    let request;
    let activeOption;
    let selectedLabel = input.defaultValue;

    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", list.id);

    function setActive(option) {
      if (activeOption) {
        activeOption.removeAttribute("data-active");
        activeOption.setAttribute("aria-selected", "false");
      }
      activeOption = option;
      if (option) {
        option.setAttribute("data-active", "");
        option.setAttribute("aria-selected", "true");
        input.setAttribute("aria-activedescendant", option.id);
        option.scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function cancelLookup() {
      window.clearTimeout(timer);
      request?.abort();
    }

    function close() {
      cancelLookup();
      setActive(null);
      popup.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.value = selectedLabel;
    }

    function showStatus(message) {
      status.hidden = !message;
      status.textContent = message;
    }

    function addOption(label, applicationId) {
      const option = document.createElement("li");
      option.id = `${list.id}-${list.children.length}`;
      option.className = "topbar-search__result-link";
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.dataset.applicationId = applicationId;

      const text = document.createElement("span");
      text.className = "topbar-search__result-label";
      text.textContent = label;
      option.append(text);
      list.append(option);
    }

    async function loadApplications(query, signal) {
      try {
        const url = new URL(search.dataset.applicationOptionsUrl, window.location.href);
        url.searchParams.set("q", query);
        const response = await fetch(url, { headers: { Accept: "application/json" }, signal });
        if (!response.ok) {
          throw new Error("Application lookup failed");
        }
        const payload = await response.json();
        if (signal.aborted) {
          return;
        }

        payload.options.forEach(({ label, value }) => addOption(label, value));
        if (payload.has_more) {
          showStatus("Affinez la recherche par code ou nom d’application.");
        } else {
          showStatus(payload.options.length ? "" : "Aucune application trouvée.");
        }
      } catch {
        if (!signal.aborted) {
          showStatus("Impossible de charger les applications.");
        }
      }
    }

    function open(delay = 0) {
      cancelLookup();
      setActive(null);
      list.replaceChildren();
      popup.hidden = false;
      input.setAttribute("aria-expanded", "true");

      const query = input.value === selectedLabel ? "" : input.value.trim();
      showStatus("Recherche d’applications…");
      request = new AbortController();
      const { signal } = request;
      timer = window.setTimeout(() => loadApplications(query, signal), delay);
    }

    function selectOption(option) {
      application.value = option.dataset.applicationId;
      selectedLabel = option.textContent;
      form.requestSubmit();
    }

    function openIfClosed() {
      if (popup.hidden) {
        open();
      }
    }

    input.addEventListener("focus", () => {
      input.select();
      openIfClosed();
    });
    input.addEventListener("click", openIfClosed);
    input.addEventListener("input", () => open(250));
    input.addEventListener("blur", close);
    form.addEventListener("submit", close);
    input.addEventListener("keydown", (event) => {
      if (event.isComposing) {
        return;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        openIfClosed();
        const next = event.key === "ArrowDown"
          ? activeOption?.nextElementSibling || list.firstElementChild
          : activeOption?.previousElementSibling || list.lastElementChild;
        setActive(next);
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (activeOption) {
          selectOption(activeOption);
        } else {
          openIfClosed();
        }
      } else if (event.key === "Escape" && !popup.hidden) {
        event.preventDefault();
        close();
      }
    });

    list.addEventListener("mousedown", (event) => event.preventDefault());
    list.addEventListener("click", (event) => {
      const option = event.target.closest("[role='option']");
      if (option) {
        selectOption(option);
      }
    });
    search.querySelector("[data-clear-application]")?.addEventListener("click", () => {
      application.value = "";
      selectedLabel = "";
      form.requestSubmit();
    });
    close();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initApplicationSearch);
  } else {
    initApplicationSearch();
  }
  document.addEventListener("turbolinks:load", initApplicationSearch);
})();

(function () {
  "use strict";

  if (window.__datListDetailsBound) {
    return;
  }
  window.__datListDetailsBound = true;

  function updateToggleLabel(button, expanded) {
    button.setAttribute(
      "aria-label",
      expanded ? button.dataset.labelExpanded : button.dataset.labelCollapsed
    );
    const icon = button.querySelector(".material-icons");
    if (icon) {
      icon.textContent = expanded ? "expand_less" : "expand_more";
    }
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-dat-detail-toggle]");
    if (!button) {
      return;
    }

    const detailsRow = document.getElementById(button.dataset.detailTarget);
    const panel = detailsRow && detailsRow.querySelector(".dat-list__detail-panel");
    if (!detailsRow || !panel) {
      return;
    }

    event.preventDefault();
    const expanded = button.getAttribute("aria-expanded") !== "true";
    const reducedMotion = window.matchMedia
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const transitionId = Number(detailsRow.dataset.transitionId || 0) + 1;
    detailsRow.dataset.transitionId = String(transitionId);
    button.setAttribute("aria-expanded", String(expanded));
    detailsRow.setAttribute("aria-hidden", String(!expanded));
    detailsRow.inert = !expanded;
    detailsRow.classList.toggle("is-expanded", expanded);
    updateToggleLabel(button, expanded);

    if (expanded) {
      detailsRow.hidden = false;
      panel.style.maxHeight = "0px";
      if (reducedMotion) {
        panel.style.maxHeight = "none";
        return;
      }
      window.requestAnimationFrame(() => {
        const stillExpanded = detailsRow.classList.contains("is-expanded");
        if (detailsRow.dataset.transitionId === String(transitionId) && stillExpanded) {
          panel.style.maxHeight = `${panel.scrollHeight}px`;
        }
      });
      return;
    }

    if (reducedMotion) {
      panel.style.maxHeight = "0px";
      detailsRow.hidden = true;
      return;
    }
    panel.style.maxHeight = `${panel.getBoundingClientRect().height}px`;
    window.requestAnimationFrame(() => {
      const stillCollapsed = !detailsRow.classList.contains("is-expanded");
      if (detailsRow.dataset.transitionId === String(transitionId) && stillCollapsed) {
        panel.style.maxHeight = "0px";
      }
    });
  });

  document.addEventListener("transitionend", (event) => {
    const panel = event.target;
    if (!panel.matches(".dat-list__detail-panel") || event.propertyName !== "max-height") {
      return;
    }
    const detailsRow = panel.closest(".dat-list__details-row");
    if (!detailsRow) {
      return;
    }
    if (detailsRow.classList.contains("is-expanded")) {
      panel.style.maxHeight = "none";
    } else {
      detailsRow.hidden = true;
    }
  });
})();
