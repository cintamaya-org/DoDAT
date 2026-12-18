// SPDX-License-Identifier: AGPL-3.0-only
function initializeWorkflowReview() {
  const root = document.querySelector('.approval-workspace');
  if (!root || root.classList.contains('review-enhanced')) return;

  const find = selector => root.querySelector(selector);
  let canvas;
  const scroll = find('.review-scroll');
  const workbench = find('.review-workbench');
  const floatingDetails = root.hasAttribute('data-floating-review-details');
  const details = find('.review-details');
  const dialog = find('.review-fullscreen');
  const search = find('.review-search input');
  const results = find('.review-results');
  const nodes = new Map();
  let layout;
  let selected;
  let detailsOpen;
  let zoom = 1;
  let fit = false;

  for (const panel of root.querySelectorAll('[data-step]')) {
    const {step: id, lane, roleLabel, tone} = panel.dataset;
    const after = panel.dataset.after.split(' ').filter(Boolean);
    const name = panel.querySelector('h3').textContent;
    const node = {id, lane, roleLabel, tone, after, name, panel, links: new Map()};
    nodes.set(id, node);
    if (floatingDetails) {
      const close = panel.querySelector('.review-details-close');
      close.hidden = false;
      close.addEventListener('click', () => closeDetails());
    } else {
      const back = panel.querySelector('.review-back');
      back.hidden = false;
      back.addEventListener('click', () => node.links.get(layout).focus());
    }
  }
  if (!nodes.size) return;
  for (const link of root.querySelectorAll('a[data-node]')) {
    const node = nodes.get(link.dataset.node);
    node.links.set(link.closest('[data-layout]').dataset.layout, link);
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      select(node, {updateHash: true, center: !floatingDetails});
    });
  }
  const steps = [...nodes.values()];
  const fromHash = () => steps.find(node => '#' + node.panel.id === location.hash);
  const summary = find('.review-summary');
  if (summary) {
    const completed = steps.filter(node => ['completed', 'skipped'].includes(node.tone)).length;
    find('[data-count="done"]').textContent = completed + '/' + steps.length;
    for (const tone of ['ready', 'waiting', 'blocked']) {
      find('[data-count="' + tone + '"]').textContent = steps.filter(node => node.tone === tone).length;
    }
    const progress = find('progress');
    progress.max = steps.length;
    progress.value = completed;
    summary.hidden = false;
  }

  function applyZoom() {
    if (fit) zoom = Math.min(1, scroll.clientWidth / canvas.offsetWidth);
    canvas.style.transform = 'scale(' + zoom + ')';
    const size = canvas.parentElement;
    size.style.width = Math.ceil(canvas.offsetWidth * zoom) + 'px';
    size.style.height = Math.ceil(canvas.offsetHeight * zoom) + 'px';
    find('output').textContent = Math.round(zoom * 100) + ' %';
  }

  function showLayout() {
    layout = find('[name="review-layout"]:checked').value;
    canvas = find('.review-size[data-layout="' + layout + '"] .review-canvas');
    applyZoom();
    highlight();
    reveal();
  }

  function highlight() {
    if (floatingDetails) details.hidden = !detailsOpen;
    for (const node of steps) {
      const link = node.links.get(layout);
      link.setAttribute('aria-current', String(node === selected));
      link.classList.toggle('review-neighbor', selected.after.includes(node.id) || node.after.includes(selected.id));
      const expanded = detailsOpen && node === selected;
      node.panel.hidden = !expanded;
      if (floatingDetails) {
        for (const trigger of node.links.values()) trigger.setAttribute('aria-expanded', String(expanded));
      }
    }
    for (const edge of canvas.querySelectorAll('path[data-from]')) {
      edge.classList.toggle('review-direct', edge.dataset.from === selected.id || edge.dataset.to === selected.id);
    }
  }

  function reveal() {
    const button = selected.links.get(layout);
    scroll.scrollLeft = (button.offsetLeft + button.offsetWidth / 2) * zoom - scroll.clientWidth / 2;
    scroll.scrollTop = (button.offsetTop + button.offsetHeight / 2) * zoom - scroll.clientHeight / 2;
  }

  function select(node, {updateHash = false, center = true} = {}) {
    const focusPreviousPanel = floatingDetails && node !== selected && selected.panel.contains(document.activeElement);
    selected = node;
    detailsOpen = true;
    highlight();
    if (center) reveal();
    if (updateHash) history.replaceState(history.state, '', '#' + node.panel.id);
    if (focusPreviousPanel) node.links.get(layout).focus({preventScroll: true});
    if (!floatingDetails && updateHash) node.panel.querySelector('h3').focus();
  }

  function closeDetails({clearHash = true} = {}) {
    const restoreFocus = details.contains(document.activeElement);
    detailsOpen = false;
    highlight();
    if (clearHash && fromHash()) {
      history.replaceState(history.state, '', location.pathname + location.search);
    }
    if (restoreFocus) selected.links.get(layout).focus({preventScroll: true});
  }

  if (floatingDetails) {
    find('.review-canvas-area').append(details);
    root.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.key !== 'Escape' || !detailsOpen) return;
      if (!details.contains(event.target) && !event.target.closest('.review-node')) return;
      event.preventDefault();
      closeDetails();
    });
  }

  for (const radio of root.querySelectorAll('[name="review-layout"]')) {
    radio.addEventListener('change', showLayout);
  }
  for (const control of root.querySelectorAll('[data-zoom]')) {
    control.addEventListener('click', () => {
      fit = control.dataset.zoom === 'fit';
      if (!fit) zoom = Math.max(0.25, Math.min(3, zoom + (control.dataset.zoom === 'in' ? 0.1 : -0.1)));
      applyZoom();
      reveal();
    });
  }
  function selectFromHash() {
    const node = fromHash();
    if (node) select(node, {updateHash: !floatingDetails});
    else if (floatingDetails && detailsOpen) closeDetails({clearHash: false});
  }
  window.addEventListener('hashchange', selectFromHash);
  for (const link of root.querySelectorAll('.workflow-refusal-link')) {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      select(nodes.get(link.hash.slice('#review-'.length)), {updateHash: true});
    });
  }

  function clearSearch() {
    search.value = '';
    results.replaceChildren();
    results.hidden = true;
  }
  const normalize = value => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('fr');
  search.addEventListener('input', () => {
    const query = normalize(search.value.trim());
    results.replaceChildren();
    results.hidden = !query;
    if (!query) return;
    for (const node of steps) {
      if (!normalize([node.name, node.lane, node.roleLabel].join(' ')).includes(query)) continue;
      const result = document.createElement('button');
      result.type = 'button';
      result.textContent = node.name + ' · ' + node.lane;
      result.addEventListener('click', () => {
        if (floatingDetails && results.contains(document.activeElement)) search.focus({preventScroll: true});
        clearSearch();
        select(node, {updateHash: true});
      });
      results.append(result);
    }
    if (!results.childElementCount) results.textContent = 'Aucune étape trouvée.';
  });
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter') results.querySelector('button')?.click();
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      results.querySelector('button')?.focus();
    }
  });
  const fullscreen = find('[data-fullscreen]');
  fullscreen.addEventListener('click', () => {
    if (dialog.open) return dialog.close();
    dialog.append(workbench);
    find('.review-search').hidden = false;
    fullscreen.textContent = 'Quitter le plein écran';
    dialog.showModal();
    applyZoom();
    reveal();
    search.focus();
  });
  dialog.addEventListener('close', () => {
    dialog.before(workbench);
    find('.review-search').hidden = true;
    clearSearch();
    fullscreen.textContent = 'Plein écran';
    applyZoom();
    reveal();
    fullscreen.focus();
  });

  const linkedNode = fromHash();
  selected = linkedNode || steps.find(node => node.panel.querySelector('form'))
    || steps.find(node => node.tone === 'ready' || node.tone === 'blocked') || steps[0];
  detailsOpen = !floatingDetails || Boolean(linkedNode);
  root.classList.add('review-enhanced');
  showLayout();
  const observer = new ResizeObserver(() => { if (fit) applyZoom(); });
  observer.observe(scroll);
  document.addEventListener('turbolinks:before-render', () => {
    observer.disconnect();
    window.removeEventListener('hashchange', selectFromHash);
  }, {once: true});
}

document.addEventListener('turbolinks:load', initializeWorkflowReview);
initializeWorkflowReview();
