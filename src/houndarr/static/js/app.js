// houndarrClientHelpers (including formatLocalTimestamp) is defined in base.html <head>
// so it is available on both initial page load and HTMX navigation.
// The overlay scrollbar module lives in hx-scrollbar.js.

// HTMX re-runs this script on every history restore, at times before an
// earlier restore's run; abort the previous run's listeners so the
// latest run alone handles the page.
window.__houndarrAppController?.abort();
window.__houndarrAppController = new AbortController();

(function () {
  function getCsrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)houndarr_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  if (document.body) {
    document.body.setAttribute('hx-headers', JSON.stringify({ 'X-CSRF-Token': getCsrfToken() }));
  }
})();

(function () {
  // Cancel any HTMX request that begins after the page has started
  // unloading.  Without this guard, the changelog-popup hx-trigger
  // (load once delay:800ms in base.html) and any other deferred
  // request can fire mid-navigation when HX-Refresh calls
  // location.reload() during a password change or factory reset.
  // Webkit logs the resulting aborted fetch as a "due to access
  // control checks" pageerror plus htmx:afterRequest / htmx:sendError
  // console errors; chromium and firefox swallow the abort silently.
  // Aborting before the request leaves the browser keeps every engine
  // quiet without weakening the autouse console_guard fixture in the
  // browser-e2e suite.
  const { signal } = window.__houndarrAppController;
  let isUnloading = false;
  let isRedirected = false;
  document.body.addEventListener('htmx:beforeOnLoad', function (evt) {
    if (evt.detail.xhr.getResponseHeader('HX-Redirect')) isRedirected = true;
  }, { signal });
  window.addEventListener('pagehide', function () {
    isUnloading = true;
  }, { signal });
  // The back button can bring this page back as it was left.
  window.addEventListener('pageshow', function () {
    isUnloading = false;
    // htmx never finishes the request that led away: the page is still dimmed, its button off.
    if (isRedirected) window.location.reload();
  }, { signal });
  document.body.addEventListener('htmx:beforeRequest', function (evt) {
    if (isUnloading) {
      evt.preventDefault();
    }
  }, { signal });
})();

(function () {
  const { signal } = window.__houndarrAppController;
  const TOAST_VISIBLE_MS = 2400;
  const TOAST_MAX_VISIBLE_MS = 8000;
  // Keeps a long message, such as a refusal's reason, up long enough to read.
  const TOAST_MS_PER_CHAR = 50;
  const TOAST_LEAVE_MS = 240;
  let toastTimer = null;
  let shownToast = null;
  let toastCount = 0;
  const watchedDialogs = new WeakSet();

  // An open modal <dialog> sits in the top layer and makes the rest of the page inert, so the
  // toast is cloned into it as a manual popover; the top layer also escapes the dialog's transform.
  function toastFor(base) {
    const dialogs = document.querySelectorAll('dialog[open]');
    const dialog = dialogs[dialogs.length - 1];
    if (!dialog || typeof base.showPopover !== 'function') return base;
    let toast = dialog.querySelector(':scope > .toast');
    if (!toast) {
      toast = base.cloneNode(true);
      toast.removeAttribute('id');
      toast.setAttribute('popover', 'manual');
      dialog.appendChild(toast);
    }
    // Keyed on the dialog: an htmx history restore brings back a clone inside a new dialog.
    // Bound to the dialog itself so it still fires when the dialog is removed right after close().
    if (!watchedDialogs.has(dialog)) {
      watchedDialogs.add(dialog);
      dialog.addEventListener('close', function () {
        handOverToast(dialog, base);
      }, { signal });
    }
    return toast;
  }

  // Move a still-showing message out of a closing dialog for the time it has left.
  function handOverToast(dialog, base) {
    const clone = dialog.querySelector(':scope > .toast');
    if (!clone) return;
    const live = shownToast === clone && !clone.hidden;
    if (live && !clone.classList.contains('is-leaving')) {
      present(toastFor(base), clone.querySelector('.toast__label').textContent);
    } else {
      setToastShown(clone, false);
    }
  }

  // A caller notes this before a request, so its drop below spares any message shown since.
  window.houndarrToastCount = () => toastCount;

  // Hides the dialog's toast so its close hands nothing over, unless a toast came after *seen*.
  window.houndarrDropDialogToast = function (dialog, seen) {
    if (seen !== toastCount) return;
    const clone = dialog.querySelector(':scope > .toast');
    if (clone) setToastShown(clone, false);
  };

  function setToastShown(toast, shown) {
    toast.hidden = !shown;
    if (!toast.hasAttribute('popover') || shown === toast.matches(':popover-open')) return;
    if (shown) toast.showPopover();
    else toast.hidePopover();
  }

  function present(toast, message) {
    const label = toast.querySelector('.toast__label');
    if (label) label.textContent = message;
    if (shownToast && shownToast !== toast) setToastShown(shownToast, false);
    shownToast = toast;
    toast.classList.remove('is-leaving');
    setToastShown(toast, true);
  }

  function showToast(message) {
    const base = document.getElementById('toast');
    if (!base || !message) return;
    toastCount += 1;
    present(toastFor(base), message);
    if (toastTimer !== null) clearTimeout(toastTimer);
    const visibleMs = Math.min(
      TOAST_MAX_VISIBLE_MS,
      Math.max(TOAST_VISIBLE_MS, message.length * TOAST_MS_PER_CHAR),
    );
    toastTimer = window.setTimeout(function () {
      shownToast.classList.add('is-leaving');
      toastTimer = window.setTimeout(function () {
        setToastShown(shownToast, false);
        shownToast.classList.remove('is-leaving');
        toastTimer = null;
      }, TOAST_LEAVE_MS);
    }, visibleMs);
  }

  window.houndarrShowToast = showToast;

  // A 409 names the state that refused the request, such as Run now's "Instance is disabled".
  function requestFailedMessage(xhr) {
    const contentType = xhr.getResponseHeader('Content-Type') || '';
    if (xhr.status === 409 && contentType.startsWith('application/json')) {
      try {
        const detail = JSON.parse(xhr.responseText).detail;
        if (typeof detail === 'string' && detail) return detail;
      } catch {
        // Not the JSON body our routes send: fall back to the generic message.
      }
    }
    return 'Request failed (HTTP ' + xhr.status + '). Reload the page and try again.';
  }

  window.houndarrRequestFailedMessage = requestFailedMessage;

  document.body.addEventListener('houndarr-toast', function (evt) {
    const payload = evt.detail;
    let msg = '';
    if (typeof payload === 'string') msg = payload;
    else if (payload && typeof payload.value === 'string') msg = payload.value;
    else if (payload && typeof payload.message === 'string') msg = payload.message;
    if (msg) showToast(msg);
  }, { signal });

  function isMutation(detail) {
    return detail.requestConfig.verb.toLowerCase() !== 'get';
  }

  // The only GETs whose failure is shown: the dashboard polls every 30 s and would toast on
  // each miss while offline.
  function isPageChange(detail) {
    return !isMutation(detail) && detail.target?.id === 'app-content';
  }

  // Error bodies htmx-config does not swap would otherwise end a failed action silently.
  document.body.addEventListener('htmx:beforeSwap', function (evt) {
    const detail = evt.detail;
    if (!detail.isError || detail.shouldSwap || !isMutation(detail)) return;
    // Password change and factory reset mark their target-ready 429 bodies; a proxy's own 429
    // page carries no marker, so it gets the toast instead of replacing the target.
    if (detail.xhr.status === 429 && detail.xhr.getResponseHeader('X-Houndarr-Swap-Error')) {
      detail.shouldSwap = true;
      return;
    }
    showToast(requestFailedMessage(detail.xhr));
  }, { signal });

  const UNREACHABLE_MESSAGE = 'Could not reach Houndarr. Check that it is running, then try again.';
  const SIGNED_OUT_MESSAGE = 'Your sign-in has ended. Reload the page to sign in again.';
  const REDIRECT_CHECK_MS = 3000;

  let timesLeft = 0;
  window.addEventListener('pagehide', function () {
    timesLeft += 1;
    window.__houndarrLoadingPage = false;
  }, { signal });

  // A sign-in proxy answers a request without a session with a redirect to its own host. The
  // browser refuses to follow that for a script, which then looks the same as no answer at all.
  // Null when the page was left meanwhile: that cuts this check off too, and a message about it
  // would greet whoever comes back.
  async function isSentElsewhere(path) {
    const leftBefore = timesLeft;
    let isElsewhere = false;
    try {
      const answer = await fetch(path, {
        redirect: 'manual',
        signal: AbortSignal.timeout(REDIRECT_CHECK_MS),
      });
      isElsewhere = answer.type === 'opaqueredirect';
    } catch {
      // No answer at all.
    }
    return timesLeft === leftBefore ? isElsewhere : null;
  }

  // Firefox and Safari go on loading a page after the back button went elsewhere, and htmx knows
  // nothing of a full load. Only a load from here is stopped: a stop cuts off a save as well.
  function loadPage(path) {
    window.__houndarrLoadingPage = true;
    window.location.assign(path);
  }

  function stopLoadingPage() {
    if (!window.__houndarrLoadingPage) return;
    window.__houndarrLoadingPage = false;
    window.stop();
  }

  window.__houndarrStopLoadingPage = stopLoadingPage;

  let lastPageChange = null;
  const lastChangeFrom = new WeakMap();
  const senderOf = (elt) => elt.closest('form') || elt;
  document.body.addEventListener('htmx:beforeRequest', function (evt) {
    if (isPageChange(evt.detail)) {
      stopLoadingPage();
      lastPageChange = evt.detail.xhr;
    } else if (isMutation(evt.detail)) {
      lastChangeFrom.set(senderOf(evt.detail.elt), evt.detail);
    }
  }, { signal });

  // The Admin prompts share one form, so a retry is known by its address too.
  function isRetried({ elt, xhr, requestConfig }) {
    const last = lastChangeFrom.get(senderOf(elt));
    return Boolean(last) && last.xhr !== xhr && last.requestConfig.path === requestConfig.path;
  }

  async function toastNoAnswer(isOutdated = () => false) {
    const signedOut = await isSentElsewhere(window.location.href);
    if (signedOut === null || isOutdated()) return;
    showToast(signedOut ? SIGNED_OUT_MESSAGE : UNREACHABLE_MESSAGE);
  }

  window.houndarrToastNoAnswer = toastNoAnswer;

  document.body.addEventListener('htmx:sendError', async function (evt) {
    if (isMutation(evt.detail)) {
      // A retry sent during the check tells how it went itself.
      toastNoAnswer(() => isRetried(evt.detail));
      return;
    }
    if (!isPageChange(evt.detail)) return;
    const from = window.location.href;
    const path = evt.detail.pathInfo.finalRequestPath;
    const signedOut = await isSentElsewhere(path);
    // Another click or the back button since then has the last word.
    if (evt.detail.xhr !== lastPageChange || window.location.href !== from) return;
    if (window.__houndarrPendingRestore || signedOut === null) return;
    if (signedOut) loadPage(path);
    else showToast(UNREACHABLE_MESSAGE);
  }, { signal });

  // A redirect to another page of this address, such as a proxy's own sign-in, is no answer to
  // the click either; as an error it gets the whole window instead of a place under the menu.
  document.body.addEventListener('htmx:beforeSwap', function (evt) {
    const { pathInfo, xhr } = evt.detail;
    if (!isPageChange(evt.detail)) return;
    const asked = new URL(pathInfo.finalRequestPath, window.location.href);
    if (new URL(xhr.responseURL).pathname === asked.pathname) return;
    evt.detail.isError = true;
    evt.detail.shouldSwap = false;
  }, { signal });

  // An error answer to a menu click, such as a proxy's 401 or 502, shows as the page it is.
  document.body.addEventListener('htmx:responseError', function (evt) {
    if (evt.detail.xhr !== lastPageChange || window.__houndarrPendingRestore) return;
    loadPage(evt.detail.pathInfo.finalRequestPath);
  }, { signal });

  // htmx fires sendError only on the sending element, so it never reaches <body> once a swap
  // removed that element while the request ran, such as a row's Disable after the table redrew.
  document.body.addEventListener('htmx:beforeRequest', function (evt) {
    const { elt, xhr } = evt.detail;
    // settings.js toasts an instance dialog's failed save itself, with the instance's name.
    if (!isMutation(evt.detail) || elt.matches('form[data-form-mode]')) return;
    xhr.addEventListener('error', function () {
      if (!elt.isConnected) toastNoAnswer();
    });
  }, { signal });

  function consumeFlashCookie() {
    const match = document.cookie.match(/(?:^|;\s*)houndarr_flash=([^;]*)/);
    if (!match) return;
    let raw = match[1];
    document.cookie = 'houndarr_flash=; Max-Age=0; path=/';
    if (!raw) return;
    if (raw.length >= 2 && raw.startsWith('"') && raw.endsWith('"')) {
      raw = raw.slice(1, -1);
    }
    let msg = '';
    try { msg = decodeURIComponent(raw); } catch { msg = raw; }
    if (msg) showToast(msg);
  }
  function hideToasts() {
    document.querySelectorAll('#toast, dialog > .toast').forEach((toast) => {
      setToastShown(toast, false);
    });
  }

  // A history restore can bring back a toast that was showing, the page's or a
  // dialog's copy; no timer of this run would ever hide it.
  hideToasts();
  // Safari ends a request when the page is left and reports it as failed, and the
  // back button would bring that message back although Houndarr took the request.
  window.addEventListener('pagehide', hideToasts, { signal });
  consumeFlashCookie();
})();

(function () {
  const { signal } = window.__houndarrAppController;
  const reducedMotionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  const navLinks = () =>
    Array.from(document.querySelectorAll('[data-shell-nav="true"][data-shell-route]'));
  let shellEnterTimer = null;

  function routeIsActive(route, currentPath) {
    if (route === '/') {
      return currentPath === '/';
    }
    return currentPath === route || currentPath.startsWith(`${route}/`);
  }

  function syncShellNavState() {
    // Two variants share the same data-shell-nav selector but use
    // different active-state class sets: the pill tabs in the desktop
    // header flip a single BEM modifier, while the mobile drawer rows
    // keep the original Tailwind utility swap. Branch on the nearest
    // .pill-nav ancestor so a single pass handles both.
    const basePath = window.houndarrClientHelpers?.basePath || '';
    const { pathname } = window.location;
    // Direct access on the app port skips the prefix, so strip it only when present.
    const underBase =
      basePath && (pathname === basePath || pathname.startsWith(`${basePath}/`));
    const path = (underBase ? pathname.slice(basePath.length) : pathname) || '/';
    navLinks().forEach((link) => {
      const route = link.getAttribute('data-shell-route') || '';
      const isActive = routeIsActive(route, path);
      const isPill = link.closest('.pill-nav') !== null;

      if (isPill) {
        link.classList.toggle('pill-nav__tab--active', isActive);
      } else {
        link.classList.toggle('bg-surface-3', isActive);
        link.classList.toggle('text-white', isActive);
        link.classList.toggle('text-slate-400', !isActive);
        link.classList.toggle('hover:text-white', !isActive);
        link.classList.toggle('hover:bg-surface-2', !isActive);
      }

      if (isActive) {
        link.setAttribute('aria-current', 'page');
      } else {
        link.removeAttribute('aria-current');
      }
    });
  }

  function syncDocumentTitleFromContent() {
    const marker = document.querySelector('#app-content [data-page-title]');
    if (!(marker instanceof HTMLElement)) {
      return;
    }
    const pageTitle = marker.dataset.pageTitle;
    if (pageTitle) {
      document.title = pageTitle;
    }
  }

  function setShellLoading(isLoading) {
    const content = document.getElementById('app-content');
    if (!content) {
      return;
    }
    content.classList.toggle('is-shell-loading', isLoading);
  }

  function triggerShellEnter() {
    if (reducedMotionQuery.matches) {
      return;
    }
    const content = document.getElementById('app-content');
    if (!content) {
      return;
    }
    content.classList.remove('is-shell-entering');
    void content.offsetWidth;
    content.classList.add('is-shell-entering');
    if (shellEnterTimer !== null) {
      window.clearTimeout(shellEnterTimer);
    }
    shellEnterTimer = window.setTimeout(() => {
      content.classList.remove('is-shell-entering');
      shellEnterTimer = null;
    }, 190);
  }

  function syncShellUi() {
    syncShellNavState();
    syncDocumentTitleFromContent();
  }

  // Swapping out a page under an open modal skips the modal's close, so
  // nothing releases the scroll lock it put on <body>; a restore can also
  // bring a dialog back open without making it modal.
  function releaseOrphanedModalState() {
    document.querySelectorAll('dialog[open]').forEach((dialog) => {
      if (!dialog.matches(':modal')) dialog.close();
    });
    if (!document.querySelector('dialog:modal')) {
      document.body.style.overflow = '';
    }
  }

  // htmx swaps a cache-miss restore, or an #app-content navigation, whenever
  // its reply lands, even after the other has replaced the page. A restore
  // that starts drops the navigations still in flight, and whichever lands
  // first drops the other. All are kept on window so a later run of this
  // script can still drop them.
  window.__houndarrPendingNavigations ||= new Set();

  function abandonPendingRestore() {
    window.__houndarrPendingRestore?.abort();
    window.__houndarrPendingRestore = null;
  }

  function abandonPendingNavigations() {
    window.__houndarrStopLoadingPage();
    const pending = window.__houndarrPendingNavigations;
    if (!pending.size) return;
    // An abort can release a request htmx queued behind it; drop that too.
    while (pending.size) {
      const xhrs = Array.from(pending);
      pending.clear();
      xhrs.forEach((xhr) => xhr.abort());
    }
    setShellLoading(false);
  }

  function settleShellAfterPageChange() {
    // A restored snapshot was taken mid-navigation, with the loading dim on.
    setShellLoading(false);
    releaseOrphanedModalState();
    syncShellUi();
    triggerShellEnter();
  }

  const toggle = document.getElementById('mobile-nav-toggle');
  const menu = document.getElementById('mobile-nav-menu');
  const backdrop = document.getElementById('mobile-nav-backdrop');

  if (!toggle || !menu) {
    return;
  }

  const setExpanded = (expanded) => {
    toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    menu.classList.toggle('is-open', expanded);
    if (backdrop) {
      backdrop.classList.toggle('is-visible', expanded);
    }
  };
  // A history restore can bring the menu back open.
  setExpanded(false);

  if (backdrop) {
    backdrop.addEventListener('click', () => setExpanded(false), { signal });
  }

  toggle.addEventListener('click', function () {
    const isOpen = toggle.getAttribute('aria-expanded') === 'true';
    setExpanded(!isOpen);
  }, { signal });

  window.addEventListener('resize', function () {
    if (window.innerWidth >= 640) {
      setExpanded(false);
    }
  }, { signal });

  syncShellUi();

  document.body.addEventListener('htmx:beforeRequest', function (evt) {
    if (evt.detail.target?.id === 'app-content') {
      window.__houndarrPendingNavigations.add(evt.detail.xhr);
    }
    const triggerEl = evt.detail.elt;
    if (!(triggerEl instanceof Element)) {
      return;
    }
    if (!triggerEl.closest('[data-shell-nav="true"]')) {
      return;
    }
    setExpanded(false);
    setShellLoading(true);
  }, { signal });

  document.body.addEventListener('htmx:afterRequest', function (evt) {
    window.__houndarrPendingNavigations.delete(evt.detail.xhr);
  }, { signal });

  document.body.addEventListener('htmx:historyCacheMiss', function (evt) {
    abandonPendingNavigations();
    abandonPendingRestore();
    const restore = evt.detail.xhr;
    window.__houndarrPendingRestore = restore;
    // One that fails leaves nothing to wait for, and menu clicks give way to a pending one.
    restore.addEventListener('loadend', function () {
      if (window.__houndarrPendingRestore === restore) window.__houndarrPendingRestore = null;
    });
  }, { signal });

  document.body.addEventListener('htmx:afterSwap', function (evt) {
    if (!evt.detail.target || evt.detail.target.id !== 'app-content') {
      return;
    }
    abandonPendingRestore();
    settleShellAfterPageChange();
    // Treat every #app-content swap as a page navigation and jump to the
    // top of the viewport, matching the browser's native behaviour for
    // full-page loads. htmx:historyRestore (browser back/forward) has its
    // own handler below and intentionally does NOT reset scroll so the
    // user's prior scroll position is preserved on back navigation.
    window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
  }, { signal });

  document.body.addEventListener('htmx:responseError', function () {
    setShellLoading(false);
  }, { signal });

  document.body.addEventListener('htmx:sendError', function () {
    setShellLoading(false);
  }, { signal });

  document.body.addEventListener('htmx:historyRestore', function (evt) {
    if (evt.detail.cacheMiss) {
      window.__houndarrPendingRestore = null;
    } else {
      abandonPendingRestore();
    }
    // The restore detached the target of any navigation still in flight.
    abandonPendingNavigations();
    settleShellAfterPageChange();
  }, { signal });

  // htmx copies the page it leaves into localStorage right after this event;
  // drop what holds a secret from that outgoing page first: the one-time API
  // key dialog, and the Edit instance form, whose URL input shows the *arr
  // password. Matched by id, so markup restored from a snapshot an older
  // Houndarr saved (which re-runs that version's scripts) is caught too.
  // Their dialog closes and its scroll lock goes with it, so a restore that
  // then fails leaves a usable page rather than an empty dialog.
  document.body.addEventListener('htmx:beforeHistorySave', function () {
    document
      .querySelectorAll('#api-key-reveal-modal, [id^="edit-instance-form-shell-"]')
      .forEach((el) => {
        el.closest('dialog')?.close();
        el.remove();
      });
    releaseOrphanedModalState();
    // A refused password change is over; its message would be announced again on Back.
    document.querySelector('#admin-security .alert')?.remove();
    // The Updates switches save on change and are never re-rendered, while htmx's
    // copy keeps only the checked attribute they loaded with.
    document.querySelectorAll('#admin-updates input[type="checkbox"]').forEach((input) => {
      input.toggleAttribute('checked', input.checked);
    });
  }, { signal });

  // htmx restores Settings from the copy it saved when the page was left, so a
  // settings change that finishes later, such as a save whose answer lands on
  // another page, would be missing on Back or Forward; drop the copy instead.
  function forgetSettingsSnapshot() {
    try {
      const cache = JSON.parse(localStorage.getItem('htmx-history-cache')) || [];
      const kept = cache.filter((item) => !item.content?.includes('data-page-key="settings"'));
      if (kept.length < cache.length) {
        localStorage.setItem('htmx-history-cache', JSON.stringify(kept));
      }
    } catch {
      // Storage is off or the cache unreadable, so htmx has no copy to restore either.
    }
  }

  // A copy saved before this document loaded can predate an upgrade or a save the
  // reload cut off, and Back from here still restores it.
  if (!window.__houndarrSettingsSnapshotChecked) {
    window.__houndarrSettingsSnapshotChecked = true;
    forgetSettingsSnapshot();
  }

  document.body.addEventListener('htmx:beforeRequest', function (evt) {
    const { verb, path } = evt.detail.requestConfig;
    if (verb.toLowerCase() === 'get') return;
    if (!routeIsActive(`${window.houndarrClientHelpers?.basePath || ''}/settings`, path)) return;
    // On the request itself: its answer can land with no live target, after this script re-ran.
    evt.detail.xhr.addEventListener('loadend', forgetSettingsSnapshot);
  }, { signal });

  window.addEventListener('popstate', function () {
    window.setTimeout(function () {
      syncShellUi();
      triggerShellEnter();
    }, 0);
  }, { signal });
})();

