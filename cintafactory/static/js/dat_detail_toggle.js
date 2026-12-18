(function () {
  "use strict";

  if (window.__datDetailToggleBound) {
    return;
  }
  window.__datDetailToggleBound = true;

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
    const rawButton = event.target.closest("[data-dat-history-raw-toggle]");
    if (rawButton) {
      const codeBlock = document.getElementById(rawButton.getAttribute("aria-controls"));
      if (!codeBlock) {
        return;
      }

      const expanded = codeBlock.hidden;
      codeBlock.hidden = !expanded;
      rawButton.setAttribute("aria-expanded", String(expanded));
      const label = expanded ? rawButton.dataset.labelExpanded : rawButton.dataset.labelCollapsed;
      rawButton.setAttribute("aria-label", label);
      rawButton.title = label;

      const panel = rawButton.closest(".dat-list__detail-panel");
      if (panel && panel.style.maxHeight !== "none") {
        panel.style.maxHeight = `${panel.scrollHeight}px`;
      }
      return;
    }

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
