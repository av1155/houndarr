// Settings page controller. initSettingsPage() re-runs every time
// the Settings page lands in #app-content (navigation, history
// restore); the outer AbortController aborts the previous binding, and
// syncSettingsPage() aborts it when another page replaces Settings, so
// every listener (add-instance modal, test-connection, confirm dialog,
// admin dropdown, flash toast, preferences switch) tears down before a
// new one is wired.

function initSettingsPage() {
  window.__houndarrSettingsPageController?.abort();
  const controller = new AbortController();
  window.__houndarrSettingsPageController = controller;
  const { signal } = controller;
  const BASE_PATH = window.houndarrClientHelpers?.basePath || '';

  (() => {
    async function writeClipboard(text, host = document.body) {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return;
      }
      // Non-secure-context fallback: a textarea + execCommand('copy') shim.
      // The textarea must live inside any open modal <dialog> because
      // content outside an open modal dialog is inert per the HTML spec:
      // focus() and select() become no-ops, the selection stays empty,
      // and execCommand('copy') silently runs over nothing while still
      // returning true.
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      host.appendChild(ta);
      ta.focus();
      ta.select();
      try {
        if (!document.execCommand('copy') || ta.selectionEnd !== ta.value.length) {
          throw new Error('Copy command failed');
        }
      } finally {
        host.removeChild(ta);
      }
    }

    function showToast(message) {
      if (typeof window.houndarrShowToast === 'function') {
        window.houndarrShowToast(message);
      }
    }

    document.body.addEventListener('click', (event) => {
      const copyBtn = event.target.closest('[data-copy-api-key]');
      if (!copyBtn) return;
      const targetSelector = copyBtn.getAttribute('data-copy-target');
      const target = targetSelector ? document.querySelector(targetSelector) : null;
      const text = target?.textContent?.trim();
      if (!text) {
        showToast('Nothing to copy');
        return;
      }
      const host = copyBtn.closest('dialog[open]') || document.body;
      writeClipboard(text, host)
        .then(() => showToast('Houndarr API key copied'))
        .catch(() => showToast('Copy failed. Select the key and copy it by hand.'));
    }, { signal });
  })();

  // API key reveal modal. The modal element is only present in the DOM
  // after a /settings/api-key/generate POST swaps the section, so every
  // handler looks the element up on dispatch instead of caching it at
  // IIFE init. The HX-Trigger-After-Swap=houndarr-show-api-key header on
  // the generate response triggers the open after the section is in
  // place; close goes via the explicit "I copied it" button.
  (() => {
    const closeAnimationMs = 160;

    function getModal() {
      return document.getElementById('api-key-reveal-modal');
    }

    function showModal(modal) {
      if (!modal || modal.open) return;
      if (typeof modal.showModal === 'function') {
        modal.showModal();
        document.body.style.overflow = 'hidden';
        return;
      }
      modal.setAttribute('open', '');
    }

    function removeModal(modal) {
      document.body.style.overflow = '';
      modal.remove();
    }

    function closeModal(modal) {
      if (typeof hxCloseDialogAnimated === 'function') {
        hxCloseDialogAnimated(modal, closeAnimationMs, () => removeModal(modal));
        return;
      }
      if (typeof modal.close === 'function' && modal.open) {
        modal.close();
      }
      removeModal(modal);
    }

    document.body.addEventListener('houndarr-show-api-key', () => {
      const modal = getModal();
      if (modal) showModal(modal);
    }, { signal });

    // `cancel` does not bubble, so the body-level listener uses the
    // capture phase to intercept Esc from a freshly-inserted modal.
    document.body.addEventListener('cancel', (event) => {
      if (event.target && event.target.id === 'api-key-reveal-modal') {
        event.preventDefault();
      }
    }, { signal, capture: true });

    document.body.addEventListener('click', (event) => {
      if (event.target.closest('[data-close-api-key-reveal]')) {
        const modal = getModal();
        if (modal) closeModal(modal);
      }
    }, { signal });
  })();

  (() => {
    const addInstanceBtn = document.getElementById('add-instance-btn');
    const addInstanceModal = document.getElementById('add-instance-modal');
    const addInstanceModalContent = document.getElementById('add-instance-modal-content');
    const addInstanceModalTitle = document.getElementById('add-instance-modal-title');
    const addInstanceModalSubtitle = document.getElementById('add-instance-modal-subtitle');
    const closeAnimationMs = 160;
    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let pendingModalShow = false;
    let connectionStatusTimer = null;
    let connectionFieldsVersion = 0;

    if (!addInstanceBtn || !addInstanceModal || !addInstanceModalContent) {
      return;
    }

    function setAddInstanceModalChrome(mode, instanceName) {
      if (mode === 'edit') {
        addInstanceModalTitle.textContent = 'Edit Instance';
        addInstanceModalSubtitle.textContent = instanceName
          ? `Update settings for ${instanceName}.`
          : 'Update instance settings.';
        return;
      }

      addInstanceModalTitle.textContent = 'Add Instance';
      addInstanceModalSubtitle.textContent = 'Connect Sonarr, Radarr or another supported app.';
    }

    function getModalForm() {
      return addInstanceModalContent.querySelector('form[data-form-mode]');
    }

    function getModalFormMode() {
      const modalForm = getModalForm();
      return modalForm ? modalForm.dataset.formMode : null;
    }

    function getConnectionTestButton() {
      return addInstanceModalContent.querySelector('#instance-test-connection-btn');
    }

    function getSubmitButton() {
      return addInstanceModalContent.querySelector('#instance-submit-btn');
    }

    function isConnectionGuardedFormLoaded() {
      return Boolean(addInstanceModalContent.querySelector('#instance-connection-verified'));
    }

    function syncAddInstancePlaceholders() {
      const typeSelect = addInstanceModalContent.querySelector('[data-instance-field="type"]');
      const nameInput = addInstanceModalContent.querySelector('[data-instance-field="name"]');
      const urlInput = addInstanceModalContent.querySelector('[data-instance-field="url"]');

      if (!typeSelect || !nameInput || !urlInput) {
        return;
      }

      const t = typeSelect.value;
      nameInput.placeholder = nameInput.dataset[t + 'Placeholder'] || nameInput.dataset.sonarrPlaceholder;
      urlInput.placeholder = urlInput.dataset[t + 'Placeholder'] || urlInput.dataset.sonarrPlaceholder;
    }

    // tests/test_gates/test_app_only_controls_gate.py checks this against instance_form.html.
    const APP_ONLY_TYPES = {
      'data-sonarr-only': ['sonarr'],
      'data-lidarr-only': ['lidarr'],
      'data-readarr-only': ['readarr'],
      'data-whisparr_v2-only': ['whisparr_v2'],
      'data-whisparr_v3-only': ['whisparr_v3'],
      'data-sonarr-or-whisparr-v2-only': ['sonarr', 'whisparr_v2'],
    };

    function syncAppOnlyControls() {
      const typeSelect = addInstanceModalContent.querySelector('[data-instance-field="type"]');
      if (!typeSelect) {
        return;
      }

      const t = typeSelect.value;
      Object.entries(APP_ONLY_TYPES).forEach(([attr, types]) => {
        const shown = types.includes(t);
        addInstanceModalContent.querySelectorAll('[' + attr + '="true"]').forEach((el) => {
          if (!(el instanceof HTMLElement)) {
            return;
          }
          el.style.display = shown ? '' : 'none';
          if (!shown) {
            // The browser cannot point at a hidden invalid field, so it would block Save silently.
            el.querySelectorAll('input').forEach((input) => {
              if (!input.validity.valid) {
                input.value = input.defaultValue;
              }
            });
          }
        });
      });
    }

    function addConnectionStatusClass(statusTone) {
      if (statusTone === 'success') {
        return 'text-xs text-green-400';
      }
      if (statusTone === 'error') {
        return 'text-xs text-red-400';
      }
      return 'text-xs text-slate-400';
    }

    function isConnectionVerified() {
      const verifiedInput = addInstanceModalContent.querySelector('#instance-connection-verified');
      return verifiedInput && verifiedInput.value === 'true';
    }

    // Set when a save starts; a refused or failed save clears it, so a saved form stays locked.
    function isSaveLocked() {
      const modalForm = getModalForm();
      return Boolean(modalForm && modalForm.dataset.saveLocked === 'true');
    }

    function setConnectionState(isVerified, statusText, statusTone) {
      const verifiedInput = addInstanceModalContent.querySelector('#instance-connection-verified');
      const submitBtn = getSubmitButton();
      const statusEl = addInstanceModalContent.querySelector('#instance-connection-status');

      if (verifiedInput) {
        verifiedInput.value = isVerified ? 'true' : 'false';
      }
      if (submitBtn) {
        submitBtn.disabled = !isVerified || isSaveLocked();
      }
      if (statusEl && statusText) {
        if (connectionStatusTimer) {
          window.clearTimeout(connectionStatusTimer);
          connectionStatusTimer = null;
        }

        if (prefersReducedMotion) {
          statusEl.textContent = statusText;
          statusEl.className = addConnectionStatusClass(statusTone);
          return;
        }

        statusEl.classList.add('is-updating');
        connectionStatusTimer = window.setTimeout(() => {
          statusEl.textContent = statusText;
          statusEl.className = addConnectionStatusClass(statusTone);
          requestAnimationFrame(() => {
            statusEl.classList.remove('is-updating');
          });
          connectionStatusTimer = null;
        }, 80);
      }
    }

    function setConnectionTestButtonState(state) {
      const testBtn = getConnectionTestButton();
      if (!testBtn) {
        return;
      }

      testBtn.classList.remove('is-testing', 'is-success', 'is-error');

      if (state === 'testing') {
        testBtn.classList.add('is-testing');
      }
      if (state === 'success') {
        testBtn.classList.add('is-success');
      }
      if (state === 'error') {
        void testBtn.offsetWidth;
        testBtn.classList.add('is-error');
      }
    }

    function neutralConnectionPromptForMode(mode) {
      if (mode === 'edit') {
        return 'Test connection before saving changes.';
      }
      return 'Test connection before adding this instance.';
    }

    // The type, URL or API key changed after this element's request was sent.
    function isStaleConnectionResult(elt) {
      return (
        elt instanceof HTMLElement &&
        elt.dataset.connectionFieldsVersion !== undefined &&
        Number(elt.dataset.connectionFieldsVersion) !== connectionFieldsVersion
      );
    }

    function resetConnectionStateOnFieldChange(target) {
      const mode = getModalFormMode();
      if (!isConnectionGuardedFormLoaded() || mode === null) {
        return;
      }

      if (
        !target.matches(
          '[data-instance-field="type"], [data-instance-field="url"], form[data-form-mode] [name="api_key"]',
        )
      ) {
        return;
      }

      connectionFieldsVersion += 1;
      const actionLabel = mode === 'edit' ? 'Save Changes' : 'Add Instance';
      if (isConnectionVerified()) {
        setConnectionState(
          false,
          `Connection details changed. Test again to enable ${actionLabel}.`,
          'error',
        );
        setConnectionTestButtonState('neutral');
        return;
      }

      setConnectionState(false, neutralConnectionPromptForMode(mode), 'neutral');
      setConnectionTestButtonState('neutral');
    }

    function resetInstanceFormToDefaults() {
      if (!addInstanceModalContent) {
        return;
      }

      addInstanceModalContent.querySelectorAll('[data-default-value]').forEach((el) => {
        if (!(el instanceof HTMLInputElement) && !(el instanceof HTMLSelectElement)) {
          return;
        }
        el.value = el.dataset.defaultValue || '';
        el.dispatchEvent(new Event('change', { bubbles: true }));
      });

      addInstanceModalContent.querySelectorAll('[data-default-checked]').forEach((el) => {
        if (!(el instanceof HTMLInputElement)) {
          return;
        }
        el.checked = el.dataset.defaultChecked === '1';
        el.dispatchEvent(new Event('change', { bubbles: true }));
      });

      syncAppOnlyControls();
    }

    window.houndarrOpenAddInstanceModal = () => {
      addInstanceModal.classList.remove('is-closing');
      addInstanceModal.__hxClosing = false;
      pendingModalShow = !addInstanceModal.open;
      setAddInstanceModalChrome('add');
    };

    window.houndarrCloseAddInstanceModal = () => {
      const form = getModalForm();
      if (isSaveLocked()) {
        // Drops the toast showing when this save was sent: the save went through, or is still
        // running and reports its own outcome.
        window.houndarrDropDialogToast?.(addInstanceModal, form.toastCountAtSend);
      }
      hxCloseDialogAnimated(addInstanceModal, closeAnimationMs, () => {
        addInstanceModalContent.replaceChildren();
        pendingModalShow = false;
        setAddInstanceModalChrome('add');
        addInstanceBtn.focus();
      });
    };

    document.body.addEventListener(
      'click',
      (event) => {
        const target = event.target;
        if (!(target instanceof Element)) {
          return;
        }

        const openBtn = target.closest('[data-open-add-instance-modal="true"]');
        if (openBtn) {
          window.houndarrOpenAddInstanceModal();
          return;
        }

        const closeBtn = target.closest('[data-close-add-instance-modal="true"]');
        if (closeBtn) {
          window.houndarrCloseAddInstanceModal();
        }
      },
      { signal },
    );

    addInstanceModal.addEventListener(
      'cancel',
      (event) => {
        event.preventDefault();
        window.houndarrCloseAddInstanceModal();
      },
      { signal },
    );

    addInstanceModal.addEventListener(
      'click',
      (event) => {
        if (event.target === addInstanceModal) {
          window.houndarrCloseAddInstanceModal();
        }
      },
      { signal },
    );

    addInstanceModalContent.addEventListener(
      'change',
      (event) => {
        if (event.target.matches('[data-instance-field="type"]')) {
          syncAddInstancePlaceholders();
          syncAppOnlyControls();
        }
        resetConnectionStateOnFieldChange(event.target);
      },
      { signal },
    );

    addInstanceModalContent.addEventListener(
      'input',
      (event) => {
        resetConnectionStateOnFieldChange(event.target);
      },
      { signal },
    );

    addInstanceModalContent.addEventListener(
      'click',
      (event) => {
        const target = event.target;
        if (!(target instanceof Element)) {
          return;
        }
        const resetBtn = target.closest('[data-reset-instance-form="true"]');
        if (!resetBtn) {
          return;
        }
        event.preventDefault();
        resetInstanceFormToDefaults();
      },
      { signal },
    );

    document.body.addEventListener(
      'htmx:beforeRequest',
      (evt) => {
        const { target, elt, xhr } = evt.detail;
        if (target.id === 'instance-tbody' || target.id.startsWith('instance-row-')) {
          // No signal: an answer that lands after Settings re-renders follows into the new page.
          target.addEventListener('htmx:beforeSwap', followReplacedInstanceTarget);
        } else if (target === addInstanceModalContent) {
          watchOpenFromDetachedButton(elt, xhr);
        }
      },
      { signal },
    );

    // Number inputs submit typed text such as "1e2", which the server rejects; send the parsed value.
    document.body.addEventListener(
      'htmx:configRequest',
      (evt) => {
        const form = evt.detail.elt;
        if (!form || !form.matches('form[data-form-mode]')) {
          return;
        }
        form.querySelectorAll('input[type="number"][name]').forEach((input) => {
          if (!input.disabled && Number.isInteger(input.valueAsNumber)) {
            // BigInt prints every digit; String() switches to "1e+21" from there up.
            evt.detail.parameters[input.name] = BigInt(input.valueAsNumber).toString();
          }
        });
      },
      { signal },
    );

    document.body.addEventListener(
      'htmx:beforeRequest',
      (evt) => {
        const triggerEl = evt.detail.elt;
        if (!triggerEl) {
          return;
        }
        const isTestButton = triggerEl.matches('[data-test-connection-btn="true"]');
        if (!isTestButton && !triggerEl.matches('form[data-form-mode]')) {
          return;
        }
        triggerEl.dataset.connectionFieldsVersion = String(connectionFieldsVersion);
        if (isTestButton) {
          setConnectionTestButtonState('testing');
          return;
        }
        // A second click while this save runs, or while the dialog closes after it, saves a copy.
        const submitBtn = getSubmitButton();
        triggerEl.dataset.saveLocked = 'true';
        triggerEl.dataset.saveHadFocus = String(document.activeElement === submitBtn);
        triggerEl.toastCountAtSend = window.houndarrToastCount?.();
        if (submitBtn) {
          submitBtn.disabled = true;
        }
        watchSaveForClosedDialog(triggerEl, evt.detail.xhr);
      },
      { signal },
    );

    // app.js's failed-request toast listener runs before this one, so a dropped 422 never toasts.
    document.body.addEventListener(
      'htmx:beforeSwap',
      (evt) => {
        const statusEl = addInstanceModalContent.querySelector('#instance-connection-status');
        if (!statusEl || evt.detail.target !== statusEl) {
          return;
        }
        if (isStaleConnectionResult(evt.detail.requestConfig.elt)) {
          evt.detail.shouldSwap = false;
          return;
        }
        if (evt.detail.shouldSwap) {
          // The server's text replaces any prompt still queued by an earlier field edit.
          window.clearTimeout(connectionStatusTimer);
          connectionStatusTimer = null;
          statusEl.classList.remove('is-updating');
        }
      },
      { signal },
    );

    document.body.addEventListener(
      'houndarr-connection-test-success',
      (evt) => {
        if (
          !isConnectionGuardedFormLoaded() ||
          getModalFormMode() === null ||
          isStaleConnectionResult(evt.target)
        ) {
          return;
        }
        // Server response already contains the full message via HTMX swap;
        // only update form state (verified flag + submit button).
        setConnectionState(true, null, 'success');
        setConnectionTestButtonState('success');
      },
      { signal },
    );

    document.body.addEventListener(
      'houndarr-connection-test-failure',
      (evt) => {
        if (!isConnectionGuardedFormLoaded() || isStaleConnectionResult(evt.target)) {
          return;
        }
        // Server response already contains the specific error via HTMX swap;
        // only update form state.
        setConnectionState(false, null, 'error');
        setConnectionTestButtonState('error');
      },
      { signal },
    );

    document.body.addEventListener(
      'htmx:afterRequest',
      (evt) => {
        const triggerEl = evt.detail.elt;
        if (!triggerEl) {
          return;
        }
        if (triggerEl.matches('form[data-form-mode]')) {
          // A saved instance keeps Save off while the dialog closes; a refused save hands it back.
          if (evt.detail.successful) {
            return;
          }
          delete triggerEl.dataset.saveLocked;
          const submitBtn = getSubmitButton();
          if (!submitBtn) {
            return;
          }
          submitBtn.disabled = !isConnectionVerified();
          // A disabled Save loses focus to the page at the next rendering update, so a fast
          // response can still find it on Save.
          const focusLeftWithSave =
            document.activeElement === document.body || document.activeElement === submitBtn;
          if (triggerEl.dataset.saveHadFocus === 'true' && focusLeftWithSave) {
            const focusTarget = submitBtn.disabled ? getConnectionTestButton() : submitBtn;
            focusTarget?.focus();
          }
          return;
        }
        if (!triggerEl.matches('[data-test-connection-btn="true"]')) {
          return;
        }

        const testBtn = getConnectionTestButton();
        if (!testBtn) {
          return;
        }
        testBtn.classList.remove('is-testing');
      },
      { signal },
    );

    document.body.addEventListener(
      'htmx:afterSwap',
      (evt) => {
        const targetId = evt.detail.target.id;

        // A save from a dialog cancelled earlier still refreshes the table but must not close
        // the dialog opened since; that save's form is no longer in it. A failed save, such
        // as an empty 422 the server could not read, leaves its dialog open.
        if (
          evt.detail.successful &&
          (targetId === 'instance-tbody' || targetId.startsWith('instance-row-')) &&
          addInstanceModalContent.contains(evt.detail.requestConfig?.elt)
        ) {
          window.houndarrCloseAddInstanceModal();
        }

        if (targetId === 'admin-security') {
          // Keyboard users keep their place after a refused password
          // change.  On a touch screen a focused field keeps the keyboard
          // up, and iOS scrolls back to it, so there the message takes
          // the focus.  It is also all that scrolls there: iOS 18 loses
          // the second of two scrolls while the keyboard closes.
          // preventScroll because WebKit scrolls to a focused element
          // only after this ran, and could hide the message.
          const message = document.querySelector('#admin-security .alert');
          if (message && window.matchMedia('(pointer: coarse)').matches) {
            message.tabIndex = -1;
            message.focus({ preventScroll: true });
          } else {
            const firstField = document.querySelector('#current-password');
            firstField?.focus({ preventScroll: true });
            firstField?.scrollIntoView({ block: 'nearest' });
          }
          // The message last, because a low window has no room for both.
          message?.scrollIntoView({ block: 'nearest' });
        }

        if (targetId === 'add-instance-modal-content') {
          if (pendingModalShow) {
            pendingModalShow = false;
            addInstanceModal.showModal();
            // Browsers bring a closed dialog back at its old scroll position.
            addInstanceModalContent.scrollTop = 0;
            document.body.style.overflow = 'hidden';
          }

          const modalForm = addInstanceModalContent.querySelector('form[data-form-mode]');
          if (modalForm) {
            setAddInstanceModalChrome(modalForm.dataset.formMode, modalForm.dataset.instanceName);
          }

          // Intentionally no auto-focus on the Name input. The dialog's
          // close button carries `autofocus` so the browser still has a
          // safe keyboard landing spot without stealing focus into a
          // text field the user may not want to type in.
          syncAddInstancePlaceholders();
          syncAppOnlyControls();

          if (isConnectionGuardedFormLoaded()) {
            setConnectionState(false, neutralConnectionPromptForMode(getModalFormMode()), 'neutral');
            setConnectionTestButtonState('neutral');
          }
        }
      },
      { signal },
    );

    // app.js toasts failed mutations only, since the dashboard polls; opening this dialog is a click.
    function endModalOpen(evt) {
      if (pendingModalShow && evt.detail.target === addInstanceModalContent) {
        // A second click can open the dialog before the check for an answer ends.
        const isOpening = () => pendingModalShow || addInstanceModal.open;
        if (evt.type === 'htmx:sendError') window.houndarrToastNoAnswer(isOpening);
        else window.houndarrShowToast(window.houndarrRequestFailedMessage(evt.detail.xhr));
      }
      pendingModalShow = false;
    }

    document.body.addEventListener('htmx:responseError', endModalOpen, { signal });
    document.body.addEventListener('htmx:sendError', endModalOpen, { signal });

    // htmx reports a failed load only on the Edit button, which a row redrawn meanwhile removed.
    function watchOpenFromDetachedButton(opener, xhr) {
      const watch = new AbortController();
      // After Settings was left, the dialog this click would have opened no longer matters.
      const onFail = (evt) => {
        if (evt.detail.xhr === xhr && !opener.isConnected && !signal.aborted) endModalOpen(evt);
      };
      opener.addEventListener('htmx:responseError', onFail, { signal: watch.signal });
      opener.addEventListener('htmx:sendError', onFail, { signal: watch.signal });
      xhr.addEventListener('loadend', () => watch.abort());
    }
  })();

  /* Admin dropdown: collapse + expand animation, plus confirm-dialog
     wiring for destructive actions inside the dropdown. Animation falls
     back to an instant toggle when prefers-reduced-motion is set. */
  (() => {
    const panel = document.getElementById('admin-grouped');
    const body = document.getElementById('admin-body');
    const toggle = document.getElementById('admin-toggle');
    if (!panel || !body || !toggle) return;

    const DUR = 260;
    const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let animating = false;

    // Start collapsed. No persistence: refresh, re-login, and HTMX
    // navigation away-and-back all reset to closed so the page leads
    // with Instances. Only a refused password change posted without
    // htmx comes back open, once, to show its message. A stale
    // localStorage flag from an earlier build could still be around on
    // returning users; clear it so the key does not linger.
    try { localStorage.removeItem('houndarr.adminOpen'); } catch { /* ignore */ }
    const startOpen = panel.hasAttribute('data-start-open');
    panel.removeAttribute('data-start-open');
    setOpenAtOnce(startOpen);
    if (startOpen) {
      panel.querySelector('#admin-security .alert')?.scrollIntoView({ block: 'center' });
      // htmx reloads the page after a successful change, and the form's
      // address, where this page came from, only takes posts.
      history.replaceState(history.state, '', `${BASE_PATH}/settings`);
    }

    toggle.addEventListener('click', () => {
      if (animating) return;
      const isOpen = panel.getAttribute('data-open') === 'true';
      setOpen(!isOpen);
    }, { signal });

    function setOpenAtOnce(shouldOpen) {
      panel.setAttribute('data-open', String(shouldOpen));
      toggle.setAttribute('aria-expanded', String(shouldOpen));
      body.style.transition = '';
      body.style.height = shouldOpen ? 'auto' : '0px';
      body.style.opacity = shouldOpen ? '1' : '0';
    }

    function setOpen(shouldOpen) {
      if (prefersReduced) {
        setOpenAtOnce(shouldOpen);
        return;
      }

      animating = true;
      const startHeight = body.getBoundingClientRect().height;
      panel.setAttribute('data-open', String(shouldOpen));
      toggle.setAttribute('aria-expanded', String(shouldOpen));

      if (shouldOpen) {
        body.style.transition = '';
        body.style.height = `${startHeight}px`;
        body.style.opacity = '0';
        body.style.height = 'auto';
        const endHeight = body.scrollHeight;
        body.style.height = `${startHeight}px`;
        requestAnimationFrame(() => {
          body.style.transition = `height ${DUR}ms var(--ease-station), opacity ${DUR}ms ease`;
          body.style.height = `${endHeight}px`;
          body.style.opacity = '1';
        });
        window.setTimeout(() => {
          body.style.transition = '';
          body.style.height = 'auto';
          animating = false;
        }, DUR);
      } else {
        body.style.transition = '';
        body.style.height = `${startHeight}px`;
        body.style.opacity = '1';
        requestAnimationFrame(() => {
          body.style.transition = `height ${DUR}ms var(--ease-station), opacity ${DUR}ms ease`;
          body.style.height = '0px';
          body.style.opacity = '0';
        });
        window.setTimeout(() => {
          body.style.transition = '';
          body.style.height = '0px';
          animating = false;
        }, DUR);
      }
    }
  })();

  /* ── Confirm dialog (Admin > Maintenance + Danger zone) ───── */
  (() => {
    const dialog = document.getElementById('confirm-dialog');
    const form = document.getElementById('confirm-form');
    if (!dialog || !form) return;
    // A history restore can bring the prompt back open from the snapshot,
    // with no pending action behind it: a generic hx-confirm prompt's button
    // would then submit the form natively.
    dialog.close();

    const panel = dialog.querySelector('.confirm-dialog__panel');
    const titleEl = document.getElementById('confirm-title');
    const bodyEl = document.getElementById('confirm-body');
    const bulletsEl = document.getElementById('confirm-bullets');
    const typedWrap = document.getElementById('confirm-typed');
    const phraseInput = document.getElementById('confirm-phrase-input');
    const secondFactorWrap = document.getElementById('confirm-second-factor');
    const confirmGo = document.getElementById('confirm-go');
    const iconEl = document.getElementById('confirm-icon');
    const FACTORY_PHRASE = 'RESET';
    let pendingCustomConfirm = null;

    // Kind-specific copy + endpoints.  The factory variant is the only
    // one that surfaces the typed-phrase + second-factor fields; neutral
    // actions just show the title / body / confirm button.
    const COPY = {
      instances: {
        tone: 'neutral',
        title: 'Reset all instance settings?',
        body: 'Sets the limits, cooldowns, Allowed Search Window and other search settings of every instance back to their defaults. Missing search turns on; cutoff and upgrade search turn off.',
        keep: 'Names, URLs, API keys and tag filters stay, and disabled instances stay disabled.',
        cta: 'Reset settings',
        endpoint: `${BASE_PATH}/settings/admin/reset-instances`,
        requiresTyped: false,
      },
      logs: {
        tone: 'neutral',
        title: 'Clear all logs?',
        body: 'Deletes every row on the Logs page. The search counts on the dashboard and for the hourly limits start again at zero.',
        keep: 'Instances, settings and API keys stay.',
        cta: 'Clear logs',
        endpoint: `${BASE_PATH}/settings/admin/clear-logs`,
        requiresTyped: false,
      },
      factory: {
        tone: 'danger',
        title: 'Factory reset Houndarr?',
        body: 'This deletes everything Houndarr has saved.',
        bullets: [
          'All instances, settings, logs and saved sign-in details are deleted.',
          'The file houndarr.masterkey is deleted too. Without a copy of it, backups lose their API keys.',
        ],
        cta: 'Factory reset',
        endpoint: `${BASE_PATH}/settings/admin/factory-reset`,
        requiresTyped: true,
      },
    };

    function setIconTone(tone) {
      if (tone === 'danger') {
        iconEl.className =
          'w-9 h-9 rounded-inset grid place-items-center bg-danger-bg border border-danger-border text-danger shrink-0';
        confirmGo.className =
          'btn btn-soft btn-error px-3 py-2 text-sm font-medium';
      } else {
        iconEl.className =
          'w-9 h-9 rounded-inset grid place-items-center bg-surface-2 border border-border-default text-slate-300 shrink-0';
        confirmGo.className =
          'btn btn-primary px-3 py-2 text-sm font-medium';
      }
    }

    function makeBullet(text) {
      const li = document.createElement('li');
      li.className = 'flex gap-2';
      const marker = document.createElement('span');
      marker.className = 'text-slate-600 mt-0.5';
      marker.textContent = '\u2014';
      const bodyText = document.createElement('span');
      bodyText.textContent = text;
      li.append(marker, bodyText);
      return li;
    }

    // An iPhone's keyboard lowers the prompt after the field got the focus,
    // and its new bottom edge can cut the field off.
    const FOCUS_RING = 8;
    new ResizeObserver(() => {
      const field = document.activeElement;
      if (!panel.contains(field)) return;
      const cut = field.getBoundingClientRect().bottom - panel.getBoundingClientRect().bottom;
      if (cut > 0) panel.scrollTop += cut + FOCUS_RING;
    }).observe(panel);

    function show() {
      dialog.showModal();
      // Browsers bring a closed dialog back at its old scroll position.
      panel.scrollTop = 0;
    }

    function openFor(kind) {
      const copy = COPY[kind];
      if (!copy) return;
      // A prompt closed with Cancel, Esc or a click beside it leaves its action behind.
      pendingCustomConfirm = null;
      form.setAttribute('hx-post', copy.endpoint);
      if (window.htmx && typeof window.htmx.process === 'function') {
        window.htmx.process(form);
      }
      setIconTone(copy.tone);
      titleEl.textContent = copy.title;
      bodyEl.textContent = copy.body;

      bulletsEl.replaceChildren();
      if (copy.bullets && copy.bullets.length) {
        bulletsEl.classList.remove('hidden');
        copy.bullets.forEach((b) => bulletsEl.appendChild(makeBullet(b)));
      } else if (copy.keep) {
        bulletsEl.classList.remove('hidden');
        const li = document.createElement('li');
        li.className = 'flex gap-2 text-slate-500';
        const marker = document.createElement('span');
        marker.className = 'text-slate-600 mt-0.5';
        marker.textContent = '\u2713';
        const t = document.createElement('span');
        t.textContent = copy.keep;
        li.append(marker, t);
        bulletsEl.appendChild(li);
      } else {
        bulletsEl.classList.add('hidden');
      }

      // Disable the typed-phrase + second-factor inputs when the action
      // does not require them. Disabled inputs are omitted from the form
      // payload, so if a future neutral-action handler started reading
      // the factory-only fields it would receive nothing instead of a
      // stale user-typed value.
      const secondInput = secondFactorWrap.querySelector('input');
      if (copy.requiresTyped) {
        typedWrap.classList.remove('hidden');
        secondFactorWrap.classList.remove('hidden');
        phraseInput.disabled = false;
        phraseInput.value = '';
        phraseInput.placeholder = FACTORY_PHRASE;
        if (secondInput) {
          secondInput.disabled = false;
          secondInput.value = '';
        }
        confirmGo.textContent = copy.cta;
        confirmGo.disabled = true;
      } else {
        typedWrap.classList.add('hidden');
        secondFactorWrap.classList.add('hidden');
        phraseInput.disabled = true;
        if (secondInput) secondInput.disabled = true;
        confirmGo.textContent = copy.cta;
        confirmGo.disabled = false;
      }

      show();
      setTimeout(() => {
        if (copy.requiresTyped) {
          // Taking focus back from the second field would send the rest of
          // the typing into the phrase field and disable Confirm again.
          if (document.activeElement !== secondInput) phraseInput.focus();
        } else {
          confirmGo.focus();
        }
      }, 40);
    }

    /* Generic confirm path: any HTMX button with `hx-confirm="..."` is
       routed through this shared dialog instead of the native
       window.confirm(). Optional data-confirm-title / -body / -cta /
       -tone attributes customize copy; falling back to the hx-confirm
       string for the body keeps existing markup working unchanged. */
    function openForCustom({ title, body, cta, tone, onConfirm }) {
      form.removeAttribute('hx-post');
      if (window.htmx && typeof window.htmx.process === 'function') {
        window.htmx.process(form);
      }
      setIconTone(tone === 'danger' ? 'danger' : 'neutral');
      titleEl.textContent = title;
      bodyEl.textContent = body;
      bulletsEl.replaceChildren();
      bulletsEl.classList.add('hidden');
      typedWrap.classList.add('hidden');
      secondFactorWrap.classList.add('hidden');
      phraseInput.disabled = true;
      const secondInput = secondFactorWrap.querySelector('input');
      if (secondInput) secondInput.disabled = true;
      confirmGo.textContent = cta;
      confirmGo.disabled = false;
      pendingCustomConfirm = onConfirm;
      show();
      setTimeout(() => confirmGo.focus(), 40);
    }

    /* Intercept the confirm-go submit when a custom callback is queued
       (generic hx-confirm flow). The admin reset flow leaves
       pendingCustomConfirm null, so the form submits via hx-post as
       before and this handler is a no-op. The dialog's DOM node is
       replaced on every HTMX swap into Settings (GC handles teardown),
       but we still bind with { signal } for consistency with the rest
       of this module and to be safe if the dialog ever becomes
       persistent. */
    confirmGo.addEventListener('click', (event) => {
      if (!pendingCustomConfirm) return;
      event.preventDefault();
      const cb = pendingCustomConfirm;
      pendingCustomConfirm = null;
      dialog.close();
      cb();
    }, { signal });

    document.body.addEventListener('click', (event) => {
      const openBtn = event.target.closest('[data-confirm-reset]');
      if (openBtn) {
        openFor(openBtn.getAttribute('data-confirm-reset'));
        return;
      }
      const dismissBtn = event.target.closest('[data-dismiss-confirm]');
      if (dismissBtn) {
        dialog.close();
      }
    }, { signal });

    // A closing prompt hands the focus back to its opener, so an Enter key
    // held down would open it again and confirm, also after Cancel.
    document.body.addEventListener('keydown', (event) => {
      if (!event.repeat || event.key !== 'Enter') return;
      if (event.target.closest('#confirm-dialog, [data-confirm-reset], [hx-confirm]')) {
        event.preventDefault();
      }
    }, { signal });

    /* Route `hx-confirm` through the shared dialog so every destructive
       HTMX action (Delete instance, etc.) gets the Station confirm UI
       instead of the native browser prompt. The { signal } options
       argument on addEventListener is what aborts the previous binding
       on the next initSettingsPage() re-run; without it every HTMX swap
       into Settings would leak a fresh handler onto document.body. */
    document.body.addEventListener('htmx:confirm', (evt) => {
      if (!evt.detail || !evt.detail.question) return;
      evt.preventDefault();
      const elt = evt.detail.elt;
      const isDestructive =
        elt.hasAttribute('hx-delete') ||
        (elt.getAttribute('data-confirm-tone') || '').toLowerCase() === 'danger';
      openForCustom({
        title:
          elt.getAttribute('data-confirm-title') ||
          (isDestructive ? 'Delete this item?' : 'Confirm action'),
        body: elt.getAttribute('data-confirm-body') || evt.detail.question,
        cta:
          elt.getAttribute('data-confirm-cta') ||
          (isDestructive ? 'Delete' : 'Confirm'),
        tone:
          elt.getAttribute('data-confirm-tone') ||
          (isDestructive ? 'danger' : 'neutral'),
        onConfirm: () => {
          const row = evt.detail.target;
          if (elt.isConnected || !row.id.startsWith('instance-row-')) {
            evt.detail.issueRequest(true);
            return;
          }
          // htmx sends nothing for a button that a row answer replaced while this dialog was open.
          const liveRow = document.getElementById(row.id);
          if (liveRow) {
            // app.js toasts a failed send; an unhandled rejection would add a page error.
            window.htmx
              .ajax(evt.detail.verb, evt.detail.path, {
                source: liveRow,
                target: liveRow,
                swap: 'outerHTML',
              })
              .catch(() => {});
          }
        },
      });
    }, { signal });

    // Typed phrase gating: enable Confirm only when the phrase matches.
    // Same rationale as the confirmGo click listener above for { signal }.
    if (phraseInput) {
      phraseInput.addEventListener('input', () => {
        confirmGo.disabled = phraseInput.value.trim() !== FACTORY_PHRASE;
      }, { signal });
    }

    // Close the dialog on any server response (success or flash-rendering
    // error) so the #admin-flash slot is visible to the user.
    document.body.addEventListener('htmx:afterRequest', (evt) => {
      if (!evt.detail || !evt.detail.elt) return;
      if (evt.detail.elt.closest('#confirm-dialog')) {
        dialog.close();
      }
    }, { signal });
  })();

  /* ── Admin flash toast auto-fade ─────────────────────────────
     The route returns a single .border-l-4 .tone-class div which HTMX
     innerHTML-swaps into the stable #admin-flash wrapper.  After 3.2s
     we fade the inner child to 0 opacity and clear it so the wrapper
     is ready for the next flash. */
  (() => {
    const FADE_MS = 3200;
    let fadeTimer = null;
    document.body.addEventListener('htmx:afterSwap', (evt) => {
      const wrapper = evt.detail && evt.detail.target;
      if (!wrapper || wrapper.id !== 'admin-flash') return;
      if (fadeTimer) window.clearTimeout(fadeTimer);
      const toast = wrapper.querySelector('[data-admin-flash]');
      if (!toast) return;
      fadeTimer = window.setTimeout(() => {
        toast.classList.add('is-fading');
        window.setTimeout(() => {
          if (toast.parentElement === wrapper) {
            wrapper.replaceChildren();
          }
        }, 320);
      }, FADE_MS);
    }, { signal });
  })();

  /* ── Switch rollback on /preferences error ───────────────────
     The #admin-updates changelog-popup switch flips visually the moment
     the user clicks the checkbox, before the form POST reaches the
     server. /settings/changelog/preferences normally returns 204, but if
     the write fails (DB locked, etc.) HTMX's config skips the swap for
     4xx/5xx, leaving the thumb in the user's desired position while the
     server state stayed the opposite. Listen for htmx:responseError
     scoped to that form and flip the checkbox back so the DOM stays in
     sync with what actually persisted. */
  (() => {
    document.body.addEventListener('htmx:responseError', (evt) => {
      const form = evt.detail && evt.detail.elt;
      if (!(form instanceof HTMLFormElement)) return;
      if (!form.closest('#admin-updates')) return;
      const checkbox = form.querySelector('input[type="checkbox"][name="enabled"]');
      if (!checkbox) return;
      checkbox.checked = !checkbox.checked;
    }, { signal });
  })();

}

// htmx swaps into the element it found when the request left, which a later swap may have replaced.
function followReplacedInstanceTarget(evt) {
  const { target } = evt.detail;
  if (target !== evt.currentTarget || target.isConnected) return;
  const { elt, verb } = evt.detail.requestConfig;
  const isMutation = verb.toLowerCase() !== 'get';
  const isFormSave = elt.matches('form[data-form-mode]');
  // app.js's <body> toast never sees this detached target; form saves toast on their own.
  if (evt.detail.isError && !evt.detail.shouldSwap && isMutation && !isFormSave) {
    window.houndarrShowToast(window.houndarrRequestFailedMessage(evt.detail.xhr));
  }
  const live = document.getElementById(target.id);
  if (live) evt.detail.target = live;
}

// A save from a dialog closed while it ran fires its events only on the detached form, and a
// refusal lands in that form's own status line, so nothing on the page would say it failed.
function watchSaveForClosedDialog(form, xhr) {
  const isEdit = form.dataset.formMode === 'edit';
  const name = isEdit
    ? form.dataset.instanceName
    : form.querySelector('[data-instance-field="name"]')?.value.trim();
  const save = {
    label: name || 'the instance',
    verb: isEdit ? 'save' : 'add',
    done: isEdit ? 'saved' : 'added',
  };
  // No page signal: the answer can land after Settings was left or rendered again.
  const watch = new AbortController();
  const onEnd = (evt) => {
    if (evt.detail.xhr !== xhr) return;
    watch.abort();
    const message = closedDialogSaveFailure(evt, form, save);
    if (message) window.houndarrShowToast(message);
  };
  form.addEventListener('htmx:afterOnLoad', onEnd, { signal: watch.signal });
  form.addEventListener('htmx:sendError', onEnd, { signal: watch.signal });
}

function isInstanceDialogGone(form) {
  const dialog = form.isConnected ? form.closest('dialog') : null;
  return !dialog?.open || Boolean(dialog.__hxClosing);
}

// Empty when the open dialog shows the outcome or app.js has toasted it already. A 422 leaves the
// instance unchanged or finds it gone; any other failure can follow a save that went through.
function closedDialogSaveFailure(evt, form, { label, verb, done }) {
  const { xhr } = evt.detail;
  if (evt.type === 'htmx:sendError') {
    if (form.isConnected) return '';
    return (
      `Could not reach Houndarr to confirm ${label} was ${done}. ` +
      'Check that it is running, then reload the page.'
    );
  }
  if (!evt.detail.failed) return '';
  if (xhr.status !== 422) {
    // app.js toasts it from htmx:beforeSwap, which reaches <body> through the send-time target.
    if (evt.detail.requestConfig.target?.isConnected) return '';
    return `Could not confirm ${label} was ${done} (HTTP ${xhr.status}). Reload the page to check.`;
  }
  // Only a refusal is swapped into the form's own status line; no other 422 body has a reason.
  const reason = form.contains(evt.detail.target)
    ? new DOMParser().parseFromString(xhr.responseText, 'text/html').body.textContent.trim()
    : '';
  if (reason && !isInstanceDialogGone(form)) return '';
  return `Could not ${verb} ${label}: ${reason || window.houndarrRequestFailedMessage(xhr)}`;
}

function syncSettingsPage() {
  if (document.querySelector('#app-content [data-page-key="settings"]')) {
    initSettingsPage();
  } else {
    window.__houndarrSettingsPageController?.abort();
  }
}

// HTMX re-runs this script on every history restore, so this tail also
// covers restores; drop the previous run's listener so they don't stack.
window.__houndarrSettingsWiring?.abort();
window.__houndarrSettingsWiring = new AbortController();
document.body.addEventListener(
  'htmx:afterSwap',
  (evt) => {
    if (evt.detail?.target?.id === 'app-content') syncSettingsPage();
  },
  { signal: window.__houndarrSettingsWiring.signal },
);
syncSettingsPage();
