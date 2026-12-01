(function () {
  "use strict";

  const DETAIL_HEIGHT_LIMIT = 280;

  function updateDetailDisclosure(content, expanded) {
    const container = content.closest(".wf-notification__details");
    const bottomButton = container.querySelector("[data-notification-expand]");
    const topButton = container.querySelector("[data-notification-collapse-top]");
    const panels = content.querySelectorAll("[data-notification-before-after]");
    panels.forEach((panel) => {
      panel.hidden = !expanded;
    });

    const collapsible = panels.length > 0 || content.scrollHeight > DETAIL_HEIGHT_LIMIT;
    content.classList.toggle("is-expanded", expanded);
    content.classList.toggle("is-collapsed", !expanded && collapsible);
    topButton.hidden = !expanded;
    topButton.setAttribute("aria-expanded", String(expanded));
    bottomButton.hidden = !expanded && !collapsible;
    bottomButton.setAttribute("aria-expanded", String(expanded));
    bottomButton.textContent = expanded ? "Afficher moins" : "Afficher tout";
    return bottomButton;
  }

  function refreshDetailDisclosure() {
    document.querySelectorAll("[data-notification-details]").forEach((content) => {
      updateDetailDisclosure(content, content.classList.contains("is-expanded"));
    });
  }

  document.addEventListener("click", (event) => {
    const detailButton = event.target.closest("[data-notification-expand], [data-notification-collapse-top]");
    if (detailButton) {
      const content = document.getElementById(detailButton.getAttribute("aria-controls"));
      if (!content) return;
      const bottomButton = updateDetailDisclosure(content, !content.classList.contains("is-expanded"));
      if (detailButton.hidden && !bottomButton.hidden) bottomButton.focus();
      return;
    }

    const rawButton = event.target.closest("[data-notification-raw-toggle]");
    if (!rawButton) return;
    const rawBlock = document.getElementById(rawButton.getAttribute("aria-controls"));
    if (!rawBlock) return;
    const opening = rawBlock.hidden;
    rawBlock.hidden = !opening;
    rawButton.setAttribute("aria-expanded", String(opening));
    const label = opening ? "Masquer le JSON brut" : "Afficher le JSON brut";
    rawButton.setAttribute("aria-label", label);
    rawButton.title = label;
  });

  document.addEventListener("DOMContentLoaded", refreshDetailDisclosure);
  document.addEventListener("turbolinks:load", refreshDetailDisclosure);
  window.addEventListener("resize", refreshDetailDisclosure);
  refreshDetailDisclosure();
})();
