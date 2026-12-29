// General page behaviour: toasts, the theme switch, the Shot / Code tabs, and drag-and-drop ordering.
// htmx, its SSE and morph extensions and Sortable are vendored under /static/vendor, so this works offline.
(function () {
  'use strict';

  // ----- toasts (flash messages) ----------------------------------------------------------------------
  function dismiss(toast) {
    toast.classList.add('leaving');
    setTimeout(() => toast.remove(), 200);
  }

  function showToast(data) {
    const box = document.getElementById('toasts');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (data.level || 'ok');
    const text = document.createElement('span');
    text.textContent = data.text || '';
    el.append(text);
    if (data.action && data.action.url) {
      const form = document.createElement('form');
      form.method = 'post';
      form.action = data.action.url;
      form.className = 'toast-action';
      const button = document.createElement('button');
      button.className = 'small outline';
      button.textContent = data.action.label || 'Undo';
      form.append(button);
      el.append(form);
    }
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.addEventListener('click', () => dismiss(el));
    el.append(close);
    box.append(el);
    while (box.children.length > 5) box.firstElementChild.remove();
    // A toast with an action (Undo) stays longer, there is something to click.
    setTimeout(() => el.isConnected && dismiss(el), data.action ? 12000 : 6000);
  }

  // Toasts rendered into the page (after a redirect) and ones announced by a partial response (HX-Trigger).
  document.querySelectorAll('#toasts .toast').forEach((el) => {
    el.querySelector('.toast-close').addEventListener('click', () => dismiss(el));
    setTimeout(() => el.isConnected && dismiss(el), el.querySelector('.toast-action') ? 12000 : 6000);
  });
  document.body.addEventListener('kw-toast', (e) => {
    const detail = e.detail || {};
    (detail.toasts || detail.value || []).forEach(showToast);
  });

  // A request that saved the shot form over htmx (Generate) tells the page the shot's new `rev`, so the form it
  // shows is not mistaken for one filled in from an outdated page at the next save.
  document.body.addEventListener('kw-rev', (e) => {
    const rev = e.detail && e.detail.rev;
    const input = document.querySelector('#shot-form input[name="rev"]');
    if (rev && input) input.value = rev;
  });

  // ----- light / dark theme ------------------------------------------------------------------------------
  const toggle = document.getElementById('theme-toggle');
  if (toggle) {
    toggle.addEventListener('click', () => {
      const current = document.documentElement.dataset.theme
        || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
      const next = current === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem('kwarai-theme', next); } catch (err) { /* private mode */ }
    });
  }

  // ----- Shot / Code tabs, driven by the URL hash (#code opens the editor; anything else shows the shot) ---
  function showTabs() {
    const code = location.hash === '#code';
    document.querySelectorAll('[data-panel]').forEach((p) => { p.hidden = (p.dataset.panel === 'code') !== code; });
    document.querySelectorAll('nav.tabs [data-tab]').forEach((t) => {
      t.setAttribute('aria-selected', String((t.dataset.tab === 'code') === code));
    });
    if (code) window.scrollTo(0, 0);
  }
  document.addEventListener('click', (e) => {
    const tab = e.target.closest('[data-tab]');
    if (!tab) return;
    e.preventDefault();
    history.replaceState(null, '', tab.dataset.tab === 'code' ? '#code' : location.pathname + location.search);
    showTabs();
  });
  window.addEventListener('hashchange', showTabs);
  showTabs();

  // ----- drag and drop ordering of shots and of a shot's media --------------------------------------------
  // The list is marked `data-sortable` with `data-sort-url` (where the new order is posted as `order=id,id,...`)
  // and `data-sort-id` (the attribute that carries each item's id).
  function initSortables(root) {
    (root || document).querySelectorAll('[data-sortable]:not([data-sortable-ready])').forEach((list) => {
      if (!window.Sortable) return;
      list.dataset.sortableReady = '1';
      new window.Sortable(list, {
        animation: 150,
        // The fallback (mouse/touch based) mode drags the same way in every browser; the native HTML5 drag and
        // drop is inconsistent, e.g. for automated checks and with the CSS hover effects on the cards.
        forceFallback: true,
        handle: '.drag-handle',
        draggable: '[data-shot-id], [data-media-id]',
        ghostClass: 'sortable-ghost',
        onEnd() {
          const idAttribute = list.dataset.sortId;
          const ids = Array.from(list.children).map((el) => el.getAttribute(idAttribute)).filter(Boolean);
          fetch(list.dataset.sortUrl, {
            method: 'POST',
            headers: { 'X-Fetch': '1', 'Content-Type': 'application/x-www-form-urlencoded' },
            body: new URLSearchParams({ order: ids.join(',') }),
          }).catch(() => {});
        },
      });
    });
  }
  initSortables();
  document.body.addEventListener('htmx:afterSwap', (e) => initSortables(e.target));

  // ----- The editing stage -------------------------------------------------------------------------
  // Anything marked `data-seek="<seconds>"` seeks the film's player to that moment and plays it: a block of
  // the timeline, a transcript line, a cut, a subtitle.
  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-seek]');
    if (!el) return;
    const player = document.getElementById(el.dataset.player || 'edit-player');
    if (!player) return;
    player.currentTime = parseFloat(el.dataset.seek) || 0;
    player.play().catch(() => {});
  });

  // A running job (`data-job-events="<sse url>"`) streams its progress; when it ends, the stage it belongs to
  // (`data-target`) is loaded again from `data-reload` with a DOM morph, so a video being played is not reset.
  function initJobStreams(root) {
    (root || document).querySelectorAll('[data-job-events]:not([data-streaming])').forEach((el) => {
      el.dataset.streaming = '1';
      const events = new EventSource(el.dataset.jobEvents);
      const bar = el.querySelector('[data-job-progress]');
      const note = el.querySelector('[data-job-message]');
      events.addEventListener('progress', (ev) => {
        const data = JSON.parse(ev.data);
        if (bar && data.progress != null) bar.value = data.progress;
        if (note) note.textContent = data.message || '';
      });
      const refresh = () => {
        events.close();
        htmx.ajax('GET', el.dataset.reload, { target: el.dataset.target, swap: 'morph:innerHTML' });
      };
      events.addEventListener('done', refresh);
      events.addEventListener('failed', refresh);
    });
  }
  initJobStreams();
  document.body.addEventListener('htmx:afterSwap', (e) => initJobStreams(e.target));
})();
