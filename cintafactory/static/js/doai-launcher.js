(() => {
  if (window.doaiLauncherInitialized) return;
  window.doaiLauncherInitialized = true;

  let mounted;

  function moveMascot(instance, destination, sourceRect) {
    const mascotHost = instance.mascotHost;
    if (!mascotHost) return Promise.resolve();

    const from = sourceRect || mascotHost.getBoundingClientRect();
    destination.append(mascotHost);
    const to = mascotHost.getBoundingClientRect();
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches
      || typeof mascotHost.animate !== 'function') return Promise.resolve();

    const dx = from.left + from.width / 2 - to.left - to.width / 2;
    const dy = from.top + from.height / 2 - to.top - to.height / 2;
    if (Math.hypot(dx, dy) < 1) return Promise.resolve();

    const animation = mascotHost.animate(
      [{ translate: `${dx}px ${dy}px` }, { translate: '0px 0px' }],
      { duration: 420, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)', fill: 'both' },
    );
    instance.mascotAnimation = animation;
    let motion;
    motion = animation.finished.catch(() => undefined).finally(() => {
      animation.cancel();
      if (instance.mascotAnimation === animation) instance.mascotAnimation = null;
      if (instance.mascotMotion === motion) instance.mascotMotion = null;
    });
    instance.mascotMotion = motion;
    return motion;
  }

  function restoreLauncher(instance) {
    instance.mascotAnimation?.cancel();
    instance.mascotAnimation = null;
    if (instance.mascotHost) instance.launcher.append(instance.mascotHost);
    instance.launcher.hidden = false;
    instance.launcher.setAttribute('aria-expanded', 'false');
  }

  function closeDialog(instance) {
    if (!instance.dialog.open || instance.closing) return;
    instance.closing = true;
    const sourceRect = instance.mascotHost?.getBoundingClientRect();
    instance.mascotAnimation?.cancel();
    instance.mascotAnimation = null;
    instance.launcher.hidden = false;
    instance.launcher.setAttribute('aria-expanded', 'false');
    instance.dialog.close();
    void moveMascot(instance, instance.launcher, sourceRect).finally(() => {
      if (mounted === instance) instance.closing = false;
    });
  }

  function unmount() {
    if (!mounted) return;
    const instance = mounted;
    mounted = undefined;
    instance.events.abort();
    if (instance.dialog.open) instance.dialog.close();
    restoreLauncher(instance);
    instance.mascot?.destroy();
  }

  function initialize() {
    const widget = document.querySelector('[data-doai-launcher]');
    if (mounted?.widget === widget) return;
    unmount();
    if (!widget) return;
    const launcher = widget.querySelector('button');
    const dialog = widget.querySelector('dialog');
    const frame = dialog.querySelector('iframe');
    const mascotSlot = dialog.querySelector('[data-doai-mascot-slot]');
    const sizeToggle = dialog.querySelector('[data-doai-size-toggle]');
    const events = new AbortController();
    const options = { signal: events.signal };
    const instance = {
      widget, launcher, dialog, mascotSlot, events, mascot: null, mascotHost: null,
      mascotAnimation: null, mascotMotion: null, launchRect: null, closing: false,
    };
    mounted = instance;

    function setDialogExpanded(expanded) {
      dialog.classList.toggle('doai-dialog--expanded', expanded);
      sizeToggle.setAttribute('aria-expanded', String(expanded));
      const label = expanded ? sizeToggle.dataset.labelExpanded : sizeToggle.dataset.labelCollapsed;
      sizeToggle.setAttribute('aria-label', label);
      sizeToggle.title = label;
      sizeToggle.querySelector('.material-icons').textContent = expanded
        ? 'keyboard_arrow_down'
        : 'keyboard_arrow_up';
    }

    setDialogExpanded(sizeToggle.getAttribute('aria-expanded') === 'true');
    sizeToggle.addEventListener('click', () => {
      setDialogExpanded(sizeToggle.getAttribute('aria-expanded') !== 'true');
    }, options);

    launcher.addEventListener('click', () => {
      if (!frame.hasAttribute('src')) frame.src = frame.dataset.doaiSrc;
      if (dialog.open) return;
      const launchRect = instance.mascotHost?.getBoundingClientRect() ?? launcher.getBoundingClientRect();
      instance.mascotAnimation?.cancel();
      instance.mascotAnimation = null;
      instance.closing = false;
      instance.launchRect = launchRect;
      dialog.show();
      launcher.hidden = true;
      launcher.setAttribute('aria-expanded', 'true');
      void moveMascot(instance, mascotSlot, launchRect);
    }, options);
    dialog.querySelector('[data-doai-close]').addEventListener('click', () => {
      void closeDialog(instance);
    }, options);
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      void closeDialog(instance);
    }, options);
    dialog.addEventListener('close', () => {
      if (dialog.open) return;
      if (!instance.closing) restoreLauncher(instance);
      launcher.focus();
    }, options);
    window.addEventListener('message', (event) => {
      if (event.origin !== location.origin || event.source !== frame.contentWindow) return;
      if (event.data?.type === 'doai:close' && dialog.open) void closeDialog(instance);
      if (event.data?.type === 'doai:state' && ['passive', 'thinking', 'idea', 'error'].includes(event.data.state)) {
        // The launcher itself remains a button. The chat frame owns the interactive Idea state.
        instance.mascot?.setState(event.data.state === 'idea' ? 'passive' : event.data.state);
      }
    }, options);

    import(widget.dataset.doaiMascotUrl).then(() => {
      if (mounted !== instance || !widget.isConnected || typeof window.DoAi !== 'function') return;
      const mascotHost = document.createElement('span');
      mascotHost.setAttribute('aria-hidden', 'true');
      launcher.replaceChildren(mascotHost);
      instance.mascotHost = mascotHost;
      instance.mascot = new window.DoAi(mascotHost);
      if (dialog.open) void moveMascot(instance, mascotSlot, instance.launchRect);
    }).catch(() => {
      // The Material icon still works while the optional asset is unavailable.
    });
  }

  document.addEventListener('turbolinks:before-cache', unmount);
  document.addEventListener('turbolinks:load', initialize);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initialize, { once: true });
  } else {
    initialize();
  }
})();
