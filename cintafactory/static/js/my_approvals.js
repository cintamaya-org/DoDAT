// SPDX-License-Identifier: AGPL-3.0-only
(() => {
  const initializedDialogs = new WeakSet();

  function initializeHistory() {
    const trigger = document.getElementById('open-approval-history');
    const dialog = document.getElementById('approval-history');
    if (!trigger || !dialog || initializedDialogs.has(dialog)) return;

    initializedDialogs.add(dialog);
    trigger.addEventListener('click', () => dialog.showModal());
    dialog.addEventListener('close', () => trigger.focus());

    if (window.location.hash === `#${dialog.id}`) {
      dialog.showModal();
    }
  }

  initializeHistory();
  document.addEventListener('turbolinks:load', initializeHistory);
})();
