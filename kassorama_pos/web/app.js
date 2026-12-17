/* Kassorama Standalone POS Frontend Controller */
(() => {
  const state = {
    view: 'splash',
    status: null,
    posState: null,
    activeSectionId: null,
    searchQuery: '',
    pinUserId: null,
    itemDiscItemId: null,
    itemDiscGross: 0,
    freePriceArticleId: null,
    // Payment screen state
    voucherTotal: 0,
    voucherCodes: [],
    paymentCurrentTotal: 0,
    cardTxActive: false,
    cashTxActive: false,
    abortRequested: false,
    abortInFlight: false,
    // Receipt modal
    pendingReceiptData: null,
    printTimeoutId: null,
    printIntervalId: null,
    printInFlight: false,
    // Undo confirmation modal
    pendingUndoTarget: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmt(num) {
    return (Number(num) || 0).toFixed(2);
  }

  function round05(num) {
    return Math.round((Number(num) || 0) * 20) / 20;
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function initials(name) {
    return String(name || '')
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map((p) => p[0])
      .join('')
      .toUpperCase();
  }

  async function api(url, options = {}) {
    const opts = {
      method: options.method || 'GET',
      headers: { Accept: 'application/json', ...(options.headers || {}) },
    };
    if (options.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(options.body);
    }
    const resp = await fetch(url, opts);
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {}
    return { ok: resp.ok, status: resp.status, data };
  }

  // ------------------------------------------------------------------
  // Flash Toasts
  // ------------------------------------------------------------------
  function showFlash(message, type = 'notice') {
    const container = $('flash-container');
    if (!container || !message) return;
    const toast = document.createElement('div');
    toast.className = `flash-toast ${type}`;
    toast.textContent = message;
    const dismiss = () => {
      if (toast.dataset.dismissing) return;
      toast.dataset.dismissing = '1';
      toast.classList.add('dismissing');
      setTimeout(() => toast.remove(), 350);
    };
    toast.addEventListener('click', dismiss);
    container.appendChild(toast);
    setTimeout(dismiss, 4500);
  }

  // ------------------------------------------------------------------
  // Status, Offline Banner & Navigation
  // ------------------------------------------------------------------
  function renderStatus(st) {
    if (!st) return;
    state.status = st;

    const pending = Number(st.pending_sync_count || 0);
    let cls = 'online';
    let label = 'Online';
    if (st.syncing) {
      cls = 'syncing';
      label = 'Synchronisiere…';
    } else if (!st.online) {
      cls = 'offline';
      label = pending > 0 ? `Offline (${pending} ausstehend)` : 'Offline';
    } else if (pending > 0) {
      cls = 'syncing';
      label = `Online (${pending} ausstehend)`;
    }

    for (const [pillId, txtId] of [
      ['nav-status-pill', 'nav-status-text'],
      ['login-status-pill', 'login-status-text'],
    ]) {
      const pill = $(pillId);
      const txt = $(txtId);
      if (pill) pill.className = `status-pill ${cls}`;
      if (txt) txt.textContent = label;
    }

    const regName = st.cash_register ? st.cash_register.name : '';
    if ($('nav-register-badge')) {
      $('nav-register-badge').textContent = regName;
      $('nav-register-badge').classList.toggle('hidden', !regName);
    }
    if ($('login-register-label')) {
      $('login-register-label').textContent = regName ? `Kasse: ${regName}` : '';
    }
    if ($('nav-user-name')) {
      $('nav-user-name').textContent = st.current_user ? st.current_user.name : '';
    }

    const showOfflineBanner = !st.online && !st.syncing && st.configured && state.view !== 'splash' && state.view !== 'setup';
    $('offline-banner').classList.toggle('hidden', !showOfflineBanner);
    if (showOfflineBanner) {
      const extra = pending > 0 ? ` (${pending} lokale Transaktion(en) warten auf Synchronisation)` : '';
      $('offline-banner-text').textContent =
        `OFFLINE-MODUS — Keine Verbindung zum Server. Es werden die zuletzt heruntergeladenen Artikel verwendet.${extra}`;
    }

    if ($('login-last-sync')) {
      if (st.last_synced_at) {
        const d = new Date(st.last_synced_at);
        const nice = isNaN(d.getTime()) ? st.last_synced_at : d.toLocaleString('de-CH');
        $('login-last-sync').textContent = `Letzte Synchronisation: ${nice}`;
      } else {
        $('login-last-sync').textContent = '';
      }
    }
  }

  function showView(viewName) {
    state.view = viewName;
    const views = ['splash', 'setup', 'login', 'pos', 'payment', 'cash-count', 'withdraw', 'transactions'];
    for (const v of views) {
      $(`view-${v}`).classList.toggle('hidden', v !== viewName);
    }

    const loggedInViews = new Set(['pos', 'payment', 'cash-count', 'withdraw', 'transactions']);
    $('navbar').classList.toggle('hidden', !loggedInViews.has(viewName));

    $('nav-transactions').classList.toggle('active', viewName === 'transactions');
    $('nav-cash-count').classList.toggle('active', viewName === 'cash-count');
    $('nav-withdraw').classList.toggle('active', viewName === 'withdraw');

    if (state.status) renderStatus(state.status);
  }

  // ------------------------------------------------------------------
  // Startup & Sync
  // ------------------------------------------------------------------
  async function bootstrapApp() {
    showView('splash');
    $('splash-message').textContent = 'Verbinde mit Server und lade aktuelle Artikel...';

    const stRes = await api('/api/status');
    renderStatus(stRes.data);

    if (!stRes.data.configured) {
      renderConfigForm($('setup-form-host'), stRes.data.config, false);
      showView('setup');
      return;
    }

    // Attempt startup sync; if offline, falls back cleanly to cached SQLite data
    const syncRes = await api('/api/sync', { method: 'POST' });
    if (syncRes.data && syncRes.data.status) {
      renderStatus(syncRes.data.status);
    }

    const latest = state.status;
    if (!latest.has_cached_data) {
      showFlash('Keine zwischengespeicherten Daten gefunden. Bitte Server-Einstellungen prüfen.', 'alert');
      renderConfigForm($('setup-form-host'), latest.config, false);
      showView('setup');
      return;
    }

    if (!latest.online) {
      showFlash('Offline-Modus aktiv — zuletzt heruntergeladene Daten werden verwendet.', 'alert');
    }

    await openLoginView();
  }

  async function triggerManualSync() {
    if (state.status) {
      renderStatus({ ...state.status, syncing: true });
    }
    const res = await api('/api/sync', { method: 'POST' });
    if (res.data && res.data.status) {
      renderStatus(res.data.status);
    }
    if (res.data?.sync?.ok) {
      showFlash('Synchronisation mit Server erfolgreich.', 'notice');
      if (state.view === 'login') {
        await loadUsersGrid();
      } else if (state.view === 'pos') {
        await refreshPosState();
      } else if (state.view === 'transactions') {
        await openTransactionsView();
      }
    } else {
      showFlash('Server nicht erreichbar — Offline-Modus bleibt aktiv.', 'alert');
    }
  }

  // ------------------------------------------------------------------
  // Config / Setup Form (used in both Setup View & Settings Modal)
  // ------------------------------------------------------------------
  function renderConfigForm(container, cfg, isModal) {
    const c = cfg || {};
    container.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:12px;">
        <div>
          <label class="label">Kassorama Server URL</label>
          <input id="cfg-server-url" class="input" type="text" value="${escapeHtml(c.server_url || 'http://127.0.0.1:3000')}" placeholder="http://192.168.1.10:3000">
        </div>
        <div>
          <label class="label">API Token (optional, falls auf Server konfiguriert)</label>
          <input id="cfg-api-token" class="input" type="password" value="${escapeHtml(c.api_token || '')}" placeholder="Leer lassen falls kein Token gesetzt">
        </div>
        <div>
          <label class="label">Kasse auswählen</label>
          <div style="display:flex; gap:8px;">
            <select id="cfg-register-select" class="input" style="flex:1;">
              ${c.cash_register_id ? `<option value="${c.cash_register_id}" selected>Kasse #${c.cash_register_id} (gespeichert)</option>` : '<option value="">-- Bitte Kassen laden --</option>'}
            </select>
            <button id="cfg-load-regs-btn" type="button" class="btn btn-secondary" style="flex-shrink:0;">Kassen laden</button>
          </div>
        </div>
        <div>
          <label class="label">Lokale Terminalorama URL</label>
          <input id="cfg-terminalorama-url" class="input" type="text" value="${escapeHtml(c.terminalorama_url || 'http://127.0.0.1:8080')}" placeholder="http://127.0.0.1:8080">
        </div>
        <div style="display:grid; grid-template-columns:2fr 1fr; gap:8px;">
          <div>
            <label class="label">Drucker IP Override (optional, z.B. 127.0.0.1)</label>
            <input id="cfg-printer-ip" class="input" type="text" value="${escapeHtml(c.printer_ip_override || '')}" placeholder="Standard von Kasse">
          </div>
          <div>
            <label class="label">Drucker Port</label>
            <input id="cfg-printer-port" class="input" type="number" value="${escapeHtml(c.printer_port_override ?? '')}" placeholder="8081">
          </div>
        </div>
        <div style="display:grid; grid-template-columns:2fr 1fr; gap:8px;">
          <div>
            <label class="label">Kartenterminal IP Override (optional)</label>
            <input id="cfg-terminal-ip" class="input" type="text" value="${escapeHtml(c.terminal_ip_override || '')}" placeholder="Standard von Kasse">
          </div>
          <div>
            <label class="label">Terminal Port</label>
            <input id="cfg-terminal-port" class="input" type="number" value="${escapeHtml(c.terminal_port_override ?? '')}" placeholder="4100">
          </div>
        </div>
        <label style="display:flex; align-items:center; gap:8px; font-size:14px; cursor:pointer;">
          <input id="cfg-fullscreen" type="checkbox" ${c.fullscreen !== false ? 'checked' : ''}>
          Im Vollbildmodus starten (F11 zum Umschalten)
        </label>
        <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:8px;">
          ${isModal ? '<button id="cfg-cancel-btn" type="button" class="btn btn-secondary">Abbrechen</button>' : ''}
          <button id="cfg-save-btn" type="button" class="btn btn-primary">Speichern &amp; Synchronisieren</button>
        </div>
      </div>
    `;

    const loadRegsBtn = container.querySelector('#cfg-load-regs-btn');
    const regSelect = container.querySelector('#cfg-register-select');

    const loadRegisters = async (silent = false) => {
      const srv = container.querySelector('#cfg-server-url').value.trim();
      const tok = container.querySelector('#cfg-api-token').value.trim();
      loadRegsBtn.disabled = true;
      loadRegsBtn.textContent = 'Lade...';
      try {
        const res = await api('/api/remote-registers', {
          method: 'POST',
          body: { server_url: srv, api_token: tok },
        });
        if (!res.ok || !res.data.ok) {
          if (!silent) showFlash(res.data.error || 'Server nicht erreichbar.', 'alert');
          return;
        }
        const regs = res.data.registers || [];
        if (!regs.length) {
          if (!silent) showFlash('Keine Kassen auf dem Server gefunden.', 'alert');
          return;
        }
        const prev = String(regSelect.value || c.cash_register_id || '');
        regSelect.innerHTML = regs
          .map((r) => `<option value="${r.id}" ${String(r.id) === prev ? 'selected' : ''}>${escapeHtml(r.name)} (#${r.id})</option>`)
          .join('');
        if (!silent) showFlash(`${regs.length} Kasse(n) geladen.`, 'notice');
      } finally {
        loadRegsBtn.disabled = false;
        loadRegsBtn.textContent = 'Kassen laden';
      }
    };

    loadRegsBtn.addEventListener('click', () => loadRegisters(false));
    if (!c.cash_register_id) {
      loadRegisters(true);
    }

    const cancelBtn = container.querySelector('#cfg-cancel-btn');
    if (cancelBtn) {
      cancelBtn.addEventListener('click', () => $('modal-settings').classList.add('hidden'));
    }

    const saveBtn = container.querySelector('#cfg-save-btn');
    saveBtn.addEventListener('click', async () => {
      const regVal = regSelect.value;
      if (!regVal) {
        showFlash('Bitte zuerst eine Kasse laden und auswählen.', 'alert');
        return;
      }
      saveBtn.disabled = true;
      saveBtn.textContent = 'Synchronisiere...';
      try {
        const res = await api('/api/config', {
          method: 'POST',
          body: {
            server_url: container.querySelector('#cfg-server-url').value.trim(),
            api_token: container.querySelector('#cfg-api-token').value.trim(),
            cash_register_id: Number(regVal),
            terminalorama_url: container.querySelector('#cfg-terminalorama-url').value.trim(),
            printer_ip_override: container.querySelector('#cfg-printer-ip').value.trim(),
            printer_port_override: container.querySelector('#cfg-printer-port').value.trim() || null,
            terminal_ip_override: container.querySelector('#cfg-terminal-ip').value.trim(),
            terminal_port_override: container.querySelector('#cfg-terminal-port').value.trim() || null,
            fullscreen: container.querySelector('#cfg-fullscreen').checked,
          },
        });
        if (res.data?.status) renderStatus(res.data.status);
        if (isModal) {
          $('modal-settings').classList.add('hidden');
        }
        if (res.data?.sync?.ok) {
          showFlash('Einstellungen gespeichert & Daten synchronisiert.', 'notice');
          if (state.view === 'setup') {
            await openLoginView();
          } else if (state.view === 'pos') {
            await refreshPosState();
          } else if (state.view === 'login') {
            await loadUsersGrid();
          }
        } else if (state.status?.has_cached_data) {
          showFlash('Gespeichert, aber Server derzeit offline. Nutze zwischengespeicherte Daten.', 'alert');
          if (state.view === 'setup') await openLoginView();
        } else {
          showFlash('Verbindung zum Server fehlgeschlagen: ' + (res.data?.sync?.error || 'Unbekannter Fehler'), 'alert');
        }
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Speichern & Synchronisieren';
      }
    });
  }

  async function openSettingsModal() {
    const stRes = await api('/api/status');
    renderStatus(stRes.data);
    renderConfigForm($('settings-modal-host'), stRes.data.config, true);
    $('modal-settings').classList.remove('hidden');
  }

  // ------------------------------------------------------------------
  // User Login & PIN Modal
  // ------------------------------------------------------------------
  async function loadUsersGrid() {
    const res = await api('/api/users');
    const users = res.data.users || [];
    const grid = $('users-grid');
    if (!users.length) {
      grid.innerHTML = '<div class="text-muted">Keine Benutzer gefunden. Bitte mit dem Server synchronisieren.</div>';
      return;
    }
    grid.innerHTML = users
      .map(
        (u) => {
          const imgUrl = u.display_image_url || '';
          const avatarHtml = imgUrl
            ? `<div class="user-avatar-wrap"><img class="user-avatar" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(u.name)}"></div>`
            : `<div class="user-initials">${escapeHtml(initials(u.name))}</div>`;
          return `
      <button type="button" class="user-card" data-user-id="${u.id}" data-user-name="${escapeHtml(u.name)}" data-user-image="${escapeHtml(imgUrl)}">
        ${avatarHtml}
        <div class="user-fullname">${escapeHtml(u.name)}</div>
      </button>
    `;
        }
      )
      .join('');

    grid.querySelectorAll('.user-card').forEach((card) => {
      const img = card.querySelector('.user-avatar');
      if (img) {
        img.addEventListener('error', () => {
          const wrap = img.closest('.user-avatar-wrap');
          if (wrap) {
            const fallback = document.createElement('div');
            fallback.className = 'user-initials';
            fallback.textContent = initials(card.dataset.userName);
            wrap.replaceWith(fallback);
          }
          card.dataset.userImage = '';
        });
      }
      card.addEventListener('click', () => {
        openPinModal(Number(card.dataset.userId), card.dataset.userName, card.dataset.userImage || '');
      });
    });
  }

  async function openLoginView() {
    showView('login');
    await loadUsersGrid();
  }

  function openPinModal(userId, userName, imageUrl = '') {
    state.pinUserId = userId;
    $('pin-modal-title').textContent = `PIN für ${userName}`;
    const avatarEl = $('pin-modal-avatar');
    if (avatarEl) {
      if (imageUrl) {
        avatarEl.src = imageUrl;
        avatarEl.alt = userName;
        avatarEl.classList.remove('hidden');
      } else {
        avatarEl.src = '';
        avatarEl.classList.add('hidden');
      }
    }
    $('pin-input').value = '';
    $('modal-pin').classList.remove('hidden');
    setTimeout(() => $('pin-input').focus(), 60);
  }

  function closePinModal() {
    $('modal-pin').classList.add('hidden');
    state.pinUserId = null;
  }

  async function submitPin() {
    const pin = $('pin-input').value;
    if (!pin || !state.pinUserId) return;
    const res = await api('/api/login', {
      method: 'POST',
      body: { user_id: state.pinUserId, pin },
    });
    if (!res.ok || !res.data.ok) {
      showFlash(res.data.error || 'Falscher PIN oder Benutzer.', 'alert');
      $('pin-input').value = '';
      $('pin-input').focus();
      return;
    }
    closePinModal();
    showFlash(res.data.message || 'Angemeldet', 'notice');
    state.searchQuery = '';
    await openPosView();
  }

  async function logoutUser() {
    await api('/api/logout', { method: 'POST' });
    const stRes = await api('/api/status');
    renderStatus(stRes.data);
    showFlash('Abgemeldet.', 'notice');
    await openLoginView();
  }

  // ------------------------------------------------------------------
  // POS Main View
  // ------------------------------------------------------------------
  async function openPosView() {
    showView('pos');
    await refreshPosState();
    setTimeout(() => $('pos-search-input')?.focus(), 50);
  }

  async function refreshPosState() {
    const params = new URLSearchParams();
    if (state.activeSectionId) params.set('section_id', String(state.activeSectionId));
    if (state.searchQuery) params.set('search_query', state.searchQuery);

    const res = await api(`/api/pos/state?${params.toString()}`);
    if (res.status === 401) {
      await openLoginView();
      return;
    }
    if (!res.ok || !res.data.ok) {
      showFlash(res.data.error || 'Fehler beim Laden der Kasse.', 'alert');
      return;
    }
    state.posState = res.data;
    state.activeSectionId = res.data.active_section_id;
    renderStatus(res.data.status);
    renderPosScreen();
  }

  function renderPosScreen() {
    const ps = state.posState;
    if (!ps) return;

    // Cart order name
    const order = ps.order;
    const nameBanner = $('cart-order-name');
    if (order && order.name) {
      nameBanner.textContent = `Rechnung: ${order.name}`;
      nameBanner.classList.remove('hidden');
    } else {
      nameBanner.classList.add('hidden');
    }

    // Cart rows
    const tbody = $('cart-items-body');
    const items = order?.items || [];
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="4" style="text-align:center; padding:32px; color:#9CA3AF;">Warenkorb ist leer</td></tr>';
    } else {
      tbody.innerHTML = items
        .map((item) => {
          const gross = Number(item.gross_price ?? item.quantity * item.unit_price);
          const disc = Number(item.discount || 0);
          const net = Number(item.net_price ?? gross - disc);
          const label = item.variant_name ? `${item.article_name} - ${item.variant_name}` : item.article_name;

          const qtyHtml =
            item.price_type === 'free'
              ? '<span class="qty-val text-muted">1</span>'
              : `<div class="qty-controls">
                   <button type="button" class="qty-btn" data-qty-id="${item.id}" data-change="-1">-</button>
                   <span class="qty-val qty-editable" data-qty-edit-id="${item.id}" data-qty-current="${item.quantity}" title="Klicken zum Bearbeiten der Menge">${item.quantity}</span>
                   <button type="button" class="qty-btn" data-qty-id="${item.id}" data-change="1">+</button>
                 </div>`;

          const totalHtml =
            disc > 0
              ? `<div class="price-strike">${fmt(gross)}</div>
                 <div class="price-disc">- ${fmt(disc)}</div>
                 <div class="price-net">${fmt(net)}</div>`
              : `<div class="price-net">${fmt(gross)}</div>`;

          return `
            <tr>
              <td class="cart-item-info" data-disc-id="${item.id}" data-disc-gross="${gross}" data-disc-name="${escapeHtml(label)}">
                <div class="cart-item-name">${escapeHtml(item.article_name)}</div>
                ${item.variant_name ? `<div class="cart-item-variant">${escapeHtml(item.variant_name)}</div>` : ''}
                <div class="cart-item-unit">${fmt(item.unit_price)}</div>
              </td>
              <td class="right" style="white-space:nowrap;">${qtyHtml}</td>
              <td class="right" style="white-space:nowrap;">${totalHtml}</td>
              <td class="right" style="padding:8px 10px 8px 4px;">
                <button type="button" class="trash-btn cart-trash-btn" data-remove-id="${item.id}" title="Entfernen">
                  <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path stroke-linecap="round" stroke-linejoin="round" d="m14.74 9-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 0 1-2.244 2.077H8.084a2.25 2.25 0 0 1-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 0 0-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 0 1 3.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 0 0-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 0 0-7.5 0" />
                  </svg>
                </button>
              </td>
            </tr>
          `;
        })
        .join('');

      tbody.querySelectorAll('[data-disc-id]').forEach((el) => {
        el.addEventListener('click', () => {
          openItemDiscountModal(Number(el.dataset.discId), Number(el.dataset.discGross), el.dataset.discName);
        });
      });
      tbody.querySelectorAll('[data-qty-id]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          await api('/api/pos/update-item-qty', {
            method: 'POST',
            body: { item_id: Number(btn.dataset.qtyId), change: Number(btn.dataset.change) },
          });
          await refreshPosState();
        });
      });
      tbody.querySelectorAll('[data-qty-edit-id]').forEach((span) => {
        span.addEventListener('click', () => startInlineQtyEdit(span));
      });
      tbody.querySelectorAll('[data-remove-id]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          await api('/api/pos/remove-item', {
            method: 'POST',
            body: { item_id: Number(btn.dataset.removeId) },
          });
          await refreshPosState();
        });
      });
    }

    $('cart-total').textContent = fmt(order?.total || 0);

    // Precreated tabs & parked orders bar
    const parked = ps.parked_orders || [];
    const precreated = String(ps.cash_register?.precreated_tabs || '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    const shownIds = new Set();
    const tabsHost = $('parked-tabs-list');
    const tabHtml = [];

    for (const tabName of precreated) {
      const match = parked.find((o) => o.name === tabName && !shownIds.has(o.id));
      if (match) {
        shownIds.add(match.id);
        tabHtml.push(`<button type="button" class="tab-pill occupied" data-restore-id="${match.id}">${escapeHtml(tabName)}</button>`);
      } else {
        tabHtml.push(`<button type="button" class="tab-pill empty" data-quick-park="${escapeHtml(tabName)}">${escapeHtml(tabName)}</button>`);
      }
    }
    for (const p of parked) {
      if (!shownIds.has(p.id)) {
        tabHtml.push(`<button type="button" class="tab-pill occupied" data-restore-id="${p.id}">${escapeHtml(p.name)}</button>`);
      }
    }
    tabsHost.innerHTML = tabHtml.join('');

    tabsHost.querySelectorAll('[data-restore-id]').forEach((btn) => {
      btn.addEventListener('click', () => restoreParkedOrder(Number(btn.dataset.restoreId)));
    });
    tabsHost.querySelectorAll('[data-quick-park]').forEach((btn) => {
      btn.addEventListener('click', () => parkOrderRequest({ name: btn.dataset.quickPark }));
    });

    const restoreBtn = $('restore-orders-btn');
    if (parked.length > 0) {
      restoreBtn.textContent = `Hervorholen (${parked.length})`;
      restoreBtn.classList.remove('hidden');
    } else {
      restoreBtn.classList.add('hidden');
    }

    // Search banner vs Section tabs
    const searchBanner = $('search-results-banner');
    const sectionsRow = $('sections-row');
    if (state.searchQuery) {
      searchBanner.classList.remove('hidden');
      $('search-results-text').textContent = `Suchergebnisse für "${state.searchQuery}" (${(ps.articles || []).length} gefunden)`;
      sectionsRow.classList.add('hidden');
    } else {
      searchBanner.classList.add('hidden');
      const secs = ps.sections || [];
      if (secs.length > 0) {
        sectionsRow.classList.remove('hidden');
        sectionsRow.innerHTML = secs
          .map(
            (s) =>
              `<button type="button" class="section-pill ${s.id === state.activeSectionId ? 'active' : ''}" data-section-id="${s.id}">${escapeHtml(s.name)}</button>`
          )
          .join('');
        sectionsRow.querySelectorAll('[data-section-id]').forEach((btn) => {
          btn.addEventListener('click', async () => {
            state.activeSectionId = Number(btn.dataset.sectionId);
            await refreshPosState();
          });
        });
      } else {
        sectionsRow.classList.add('hidden');
      }
    }

    // Product Grid
    const grid = $('product-grid');
    const emptyEl = $('product-empty');
    const articles = ps.articles || [];
    if (!articles.length) {
      grid.innerHTML = '';
      emptyEl.classList.remove('hidden');
    } else {
      emptyEl.classList.add('hidden');
      grid.innerHTML = articles
        .map(
          (a) => `
          <button type="button" class="product-card" data-article-id="${a.id}">
            <div class="product-img-box">
              ${a.display_image_url ? `<img src="${escapeHtml(a.display_image_url)}" alt="${escapeHtml(a.name)}" loading="lazy">` : '<span>Kein Bild</span>'}
            </div>
            <div class="product-name">${escapeHtml(a.name)}</div>
            <div class="product-price">${fmt(a.price)}</div>
          </button>
        `
        )
        .join('');

      grid.querySelectorAll('[data-article-id]').forEach((card) => {
        card.addEventListener('click', () => handleArticleClick(Number(card.dataset.articleId)));
      });
    }
  }

  function startInlineQtyEdit(span) {
    if (!span || span.dataset.editing === 'true') return;
    const itemId = Number(span.dataset.qtyEditId);
    const currentQty = parseInt(span.dataset.qtyCurrent, 10);
    span.dataset.editing = 'true';

    const input = document.createElement('input');
    input.type = 'text';
    input.inputMode = 'numeric';
    input.pattern = '[0-9]*';
    input.value = String(currentQty);
    input.dataset.allowEnterSubmit = 'true';
    input.setAttribute('aria-label', 'Menge');
    input.className = 'qty-inline-input';

    span.classList.add('hidden');
    span.insertAdjacentElement('afterend', input);
    input.focus();
    input.select();

    let done = false;
    const restore = () => {
      delete span.dataset.editing;
      input.remove();
      span.classList.remove('hidden');
    };

    const cancel = () => {
      if (done) return;
      done = true;
      restore();
    };

    const commit = async () => {
      if (done) return;
      done = true;
      const raw = input.value.trim();
      if (!/^\d+$/.test(raw)) {
        restore();
        return;
      }
      const newQty = parseInt(raw, 10);
      if (newQty === currentQty) {
        restore();
        return;
      }

      input.disabled = true;
      const res = await api('/api/pos/update-item-qty', {
        method: 'POST',
        body: { item_id: itemId, quantity: newQty },
      });
      if (!res.ok) {
        showFlash(res.data?.error || 'Fehler beim Aktualisieren der Menge.', 'alert');
      }
      await refreshPosState();
    };

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        e.stopPropagation();
        commit();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        cancel();
      }
    });

    input.addEventListener('blur', commit);
  }

  async function handleSearchSubmit(ev) {
    ev.preventDefault();
    const input = $('pos-search-input');
    const q = input.value.trim();
    if (!q) return;

    const res = await api('/api/pos/search-add', { method: 'POST', body: { query: q } });
    input.value = '';
    if (!res.ok) {
      showFlash(res.data?.error || 'Artikel nicht gefunden', 'alert');
      input.focus();
      return;
    }

    const action = res.data.action;
    if (action === 'added') {
      state.searchQuery = '';
      await refreshPosState();
    } else if (action === 'choose_variant') {
      openVariantModal(res.data.article, res.data.variants);
    } else if (action === 'free_price') {
      openFreePriceModal(res.data.article);
    } else if (action === 'search_results') {
      state.searchQuery = q;
      showFlash(res.data.message, 'notice');
      await refreshPosState();
    }
    input.focus();
  }

  async function handleArticleClick(articleId) {
    const res = await api('/api/pos/add-article', { method: 'POST', body: { article_id: articleId } });
    if (!res.ok) {
      showFlash(res.data?.error || 'Fehler beim Hinzufügen', 'alert');
      return;
    }
    if (res.data.action === 'added') {
      await refreshPosState();
    } else if (res.data.action === 'choose_variant') {
      openVariantModal(res.data.article, res.data.variants);
    } else if (res.data.action === 'free_price') {
      openFreePriceModal(res.data.article);
    }
  }

  // Variant Modal
  function openVariantModal(article, variants) {
    $('variant-modal-title').textContent = `Variante auswählen: ${article.name}`;
    const grid = $('variant-modal-grid');
    grid.innerHTML = (variants || [])
      .map((v) => `
        <button type="button" class="variant-card" data-variant-id="${v.id}">
          ${
            v.display_image_url
              ? `<div class="variant-img-box">
                   <img src="${escapeHtml(v.display_image_url)}" alt="${escapeHtml(v.name)}">
                 </div>`
              : ''
          }
          <div class="product-name">${escapeHtml(v.name)}</div>
          ${v.barcode ? `<div style="font-size:11px; color:#9CA3AF; margin-bottom:4px;">${escapeHtml(v.barcode)}</div>` : ''}
          <div class="product-price" style="font-size:14px; font-weight:800;">CHF ${fmt(v.price)}</div>
        </button>
      `)
      .join('');

    grid.querySelectorAll('[data-variant-id]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        $('modal-variant').classList.add('hidden');
        await api('/api/pos/add-variant', {
          method: 'POST',
          body: { variant_id: Number(btn.dataset.variantId) },
        });
        await refreshPosState();
      });
    });

    $('modal-variant').classList.remove('hidden');
  }

  // Free Price Modal
  function openFreePriceModal(article) {
    state.freePriceArticleId = article.id;
    $('free-price-article-name').textContent = `Für ${article.name}`;
    const input = $('free-price-input');
    input.value = article.price ? fmt(article.price) : '';
    $('modal-free-price').classList.remove('hidden');
    setTimeout(() => {
      input.focus();
      input.select();
    }, 50);
  }

  async function submitFreePrice() {
    const val = parseFloat($('free-price-input').value);
    if (isNaN(val) || val < 0) {
      showFlash('Bitte gültigen Preis eingeben.', 'alert');
      return;
    }
    const r = await api('/api/pos/add-free-price', {
      method: 'POST',
      body: { article_id: state.freePriceArticleId, price: val },
    });
    $('modal-free-price').classList.add('hidden');
    if (r.ok) {
      await refreshPosState();
    } else {
      showFlash(r.data?.error || 'Fehler', 'alert');
    }
  }

  // Item Discount Modal
  function openItemDiscountModal(itemId, grossPrice, name) {
    state.itemDiscItemId = itemId;
    state.itemDiscGross = Number(grossPrice || 0);
    $('item-disc-title').textContent = `Rabatt für: ${name}`;
    $('item-disc-orig').textContent = fmt(state.itemDiscGross);
    $('item-disc-value').value = '';
    document.querySelector('input[name="item_disc_type"][value="fixed"]').checked = true;
    recalcItemDiscountPreview();
    $('modal-item-discount').classList.remove('hidden');
    setTimeout(() => $('item-disc-value').focus(), 60);
  }

  function recalcItemDiscountPreview() {
    const val = parseFloat($('item-disc-value').value) || 0;
    const type = document.querySelector('input[name="item_disc_type"]:checked')?.value || 'fixed';
    const disc = type === 'percent' ? state.itemDiscGross * (val / 100.0) : val;
    const newPrice = round05(Math.max(0, state.itemDiscGross - disc));
    $('item-disc-new-price').textContent = fmt(newPrice);
  }

  async function submitItemDiscount() {
    const val = parseFloat($('item-disc-value').value) || 0;
    const type = document.querySelector('input[name="item_disc_type"]:checked')?.value || 'fixed';
    const r = await api('/api/pos/update-item-discount', {
      method: 'POST',
      body: { item_id: state.itemDiscItemId, discount_value: val, discount_type: type },
    });
    $('modal-item-discount').classList.add('hidden');
    if (r.ok) {
      showFlash(r.data.message, 'notice');
      await refreshPosState();
    } else {
      showFlash(r.data?.error || 'Fehler beim Rabatt', 'alert');
    }
  }

  // Park / Restore Orders
  async function parkOrderRequest(payload) {
    const r = await api('/api/pos/park-order', { method: 'POST', body: payload });
    if (!r.ok) {
      showFlash(r.data?.error || 'Fehler beim Parken', 'alert');
      return;
    }
    showFlash(r.data.message, 'notice');
    await refreshPosState();
  }

  async function restoreParkedOrder(orderId) {
    const r = await api('/api/pos/restore-order', { method: 'POST', body: { order_id: orderId } });
    $('modal-restore').classList.add('hidden');
    if (!r.ok) {
      showFlash(r.data?.error || 'Fehler beim Wiederherstellen', 'alert');
      return;
    }
    showFlash(r.data.message, 'notice');
    await refreshPosState();
  }

  function handleParkButtonClick() {
    const ps = state.posState;
    if (!ps || !(ps.order?.items?.length)) {
      showFlash('Leere Bestellung kann nicht parkiert werden.', 'alert');
      return;
    }
    if (ps.order.name && ps.order.name.trim() !== '') {
      parkOrderRequest({ name: ps.order.name });
      return;
    }

    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const stamp = `${pad(now.getDate())}.${pad(now.getMonth() + 1)}.${now.getFullYear()} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
    const defName = `${ps.cash_register?.name || 'Kasse'} - ${stamp}`;
    const input = $('park-name-input');
    input.value = defName;

    const parked = ps.parked_orders || [];
    const existWrap = $('park-existing-wrap');
    const existList = $('park-existing-list');
    if (parked.length > 0) {
      existWrap.classList.remove('hidden');
      existList.innerHTML = parked
        .map(
          (p) => `
          <div class="list-item" data-merge-id="${p.id}">
            <div>
              <div class="fw-bold" style="font-size:14px;">${escapeHtml(p.name)}</div>
              <div class="text-muted" style="font-size:12px;">${escapeHtml(p.updated_at_display || '')}</div>
              <div class="text-muted" style="font-size:11px;">${p.total_quantity} Artikel, CHF ${fmt(p.total)}</div>
            </div>
            <button type="button" class="btn" style="background:#DBEAFE; color:#1D4ED8; padding:5px 10px; font-size:12px;">Auswählen</button>
          </div>
        `
        )
        .join('');
      existList.querySelectorAll('[data-merge-id]').forEach((row) => {
        row.addEventListener('click', () => {
          $('modal-park').classList.add('hidden');
          parkOrderRequest({ target_order_id: Number(row.dataset.mergeId) });
        });
      });
    } else {
      existWrap.classList.add('hidden');
    }

    $('modal-park').classList.remove('hidden');
    setTimeout(() => {
      input.focus();
      input.select();
    }, 60);
  }

  function renderRestoreModalList() {
    const parked = state.posState?.parked_orders || [];
    const list = $('restore-list');
    if (!parked.length) {
      $('modal-restore').classList.add('hidden');
      return;
    }
    list.innerHTML = parked
      .map(
        (p) => `
        <div class="list-item" style="gap:12px; cursor:default;">
          <button type="button" class="trash-btn cart-trash-btn restore-delete-btn" data-delete-parked-id="${p.id}" data-delete-parked-name="${escapeHtml(p.name)}" title="Bestellung löschen" style="flex-shrink:0;">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
              <path stroke-linecap="round" stroke-linejoin="round" d="m14.74 9-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 0 1-2.244 2.077H8.084a2.25 2.25 0 0 1-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 0 0-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 0 1 3.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 0 0-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 0 0-7.5 0" />
            </svg>
          </button>
          <div class="restore-order-info" data-restore-modal-id="${p.id}" style="flex:1; min-width:0; cursor:pointer;">
            <div class="fw-bold" style="font-size:15px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(p.name)}</div>
            <div class="text-muted" style="font-size:12px;">${escapeHtml(p.updated_at_display || '')}</div>
            <div class="text-muted" style="font-size:12px;">${p.total_quantity} Artikel, CHF ${fmt(p.total)}</div>
          </div>
          <div style="display:flex; align-items:center; gap:8px; flex-shrink:0;">
            <button type="button" class="btn btn-primary restore-print-btn" data-print-parked-id="${p.id}" style="min-height:42px; padding:8px 14px; font-size:13px;">Drucken</button>
            <button type="button" class="btn restore-load-btn" data-restore-modal-id="${p.id}" style="background:#DBEAFE; color:#1D4ED8; min-height:42px; padding:8px 14px; font-size:13px;">Laden</button>
          </div>
        </div>
      `
      )
      .join('');

    list.querySelectorAll('[data-restore-modal-id]').forEach((el) => {
      el.addEventListener('click', () => restoreParkedOrder(Number(el.dataset.restoreModalId)));
    });
    list.querySelectorAll('[data-delete-parked-id]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        openDeleteParkedConfirmModal(Number(btn.dataset.deleteParkedId), btn.dataset.deleteParkedName || '');
      });
    });
    list.querySelectorAll('[data-print-parked-id]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        await printParkedOrder(Number(btn.dataset.printParkedId), btn);
      });
    });
  }

  function openRestoreModal() {
    renderRestoreModalList();
    if ((state.posState?.parked_orders || []).length > 0) {
      $('modal-restore').classList.remove('hidden');
    }
  }

  async function printParkedOrder(orderId, btnEl) {
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Drucke...';
    }
    try {
      const r = await api('/api/pos/print-receipt', {
        method: 'POST',
        body: { order_id: orderId, payment_method: 'rechnung' },
      });
      if (r.ok && r.data.success) {
        showFlash(r.data.result_message || 'Rechnung gedruckt.', 'notice');
      } else {
        showFlash(r.data?.result_message || 'Druckfehler.', 'alert');
      }
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = 'Drucken';
      }
    }
  }

  function openDeleteParkedConfirmModal(orderId, orderName) {
    state.pendingDeleteParkedOrder = { orderId, orderName };
    $('delete-parked-confirm-summary').textContent = orderName
      ? `Möchten Sie die zurückgestellte Bestellung "${orderName}" wirklich löschen?`
      : 'Möchten Sie diese zurückgestellte Bestellung wirklich löschen?';
    $('delete-parked-confirm-btn').disabled = false;
    $('delete-parked-confirm-btn').textContent = 'Löschen';
    $('modal-confirm-delete-parked').classList.remove('hidden');
  }

  function closeDeleteParkedConfirmModal() {
    $('modal-confirm-delete-parked').classList.add('hidden');
    state.pendingDeleteParkedOrder = null;
  }

  async function confirmDeleteParkedOrder() {
    const target = state.pendingDeleteParkedOrder;
    if (!target) return;
    const btn = $('delete-parked-confirm-btn');
    btn.disabled = true;
    btn.textContent = 'Wird gelöscht...';
    try {
      const r = await api('/api/pos/delete-parked-order', {
        method: 'POST',
        body: { order_id: target.orderId },
      });
      closeDeleteParkedConfirmModal();
      if (!r.ok) {
        showFlash(r.data?.error || 'Fehler beim Löschen.', 'alert');
        return;
      }
      showFlash(r.data.message || 'Bestellung gelöscht.', 'notice');
      await refreshPosState();
      renderRestoreModalList();
    } catch (_) {
      closeDeleteParkedConfirmModal();
      showFlash('Fehler beim Löschen der Bestellung.', 'alert');
    }
  }

  // ------------------------------------------------------------------
  // Payment View
  // ------------------------------------------------------------------
  async function openPaymentView() {
    await refreshPosState();
    const order = state.posState?.order;
    if (!order || !order.items || !order.items.length) {
      showFlash('Warenkorb ist leer', 'alert');
      return;
    }

    state.voucherTotal = 0;
    state.voucherCodes = [];
    $('pay-discount-input').value = '0';
    document.querySelector('input[name="pay_discount_type"][value="fixed"]').checked = true;
    $('voucher-section').classList.add('hidden');
    $('vouchers-summary-row').classList.add('hidden');
    $('voucher-amount-input').value = '';
    $('voucher-code-input').value = '';
    $('cash-tendered-input').value = '';
    $('tip-amount-input').value = '';
    $('tip-target-input').value = '';

    renderPaymentView();
    showView('payment');
  }

  function renderPaymentView() {
    const ps = state.posState;
    const order = ps.order;
    const reg = ps.cash_register;

    const nameEl = $('payment-order-name');
    if (order.name) {
      nameEl.textContent = order.name;
      nameEl.classList.remove('hidden');
    } else {
      nameEl.classList.add('hidden');
    }

    $('payment-items-body').innerHTML = (order.items || [])
      .map((item) => {
        const gross = Number(item.gross_price ?? item.quantity * item.unit_price);
        const disc = Number(item.discount || 0);
        const net = Number(item.net_price ?? gross - disc);
        return `
          <tr>
            <td>
              <div class="cart-item-name">${escapeHtml(item.article_name)}</div>
              ${item.variant_name ? `<div class="cart-item-variant">${escapeHtml(item.variant_name)}</div>` : ''}
            </td>
            <td class="right text-muted fw-bold">${item.quantity}</td>
            <td class="right fw-bold">
              ${disc > 0 ? `<div class="price-strike">${fmt(gross)}</div>${fmt(net)}` : fmt(gross)}
            </td>
          </tr>
        `;
      })
      .join('');
    $('payment-total-qty').textContent = String(order.total_quantity || 0);
    $('pay-subtotal').textContent = fmt(order.total || 0);

    // Disable global discount if item discounts applied
    const hasItemDisc = Boolean(order.has_item_discounts);
    $('pay-global-discount-box').classList.toggle('hidden', hasItemDisc);
    $('pay-item-discount-notice').classList.toggle('hidden', !hasItemDisc);

    // Tip section
    $('tip-section').classList.toggle('hidden', !ps.tip_article);

    // Terminal info
    const termIp = reg?.effective_terminal_ip || '';
    const termPort = reg?.effective_terminal_port || 4100;
    $('terminal-info-label').textContent = termIp ? `Terminal: ${termIp}:${termPort}` : '';
    $('terminal-reprint-btn').classList.toggle('hidden', !termIp);

    recalcPayment();
  }

  function recalcPayment() {
    const subtotal = Number(state.posState?.order?.total || 0);
    const hasItemDisc = Boolean(state.posState?.order?.has_item_discounts);
    let discAmount = 0;

    if (!hasItemDisc) {
      const dVal = parseFloat($('pay-discount-input').value) || 0;
      const dType = document.querySelector('input[name="pay_discount_type"]:checked')?.value || 'fixed';
      discAmount = dType === 'percent' ? subtotal * (dVal / 100.0) : dVal;
    }

    const unrounded = Math.max(0, subtotal - discAmount - state.voucherTotal);
    state.paymentCurrentTotal = round05(unrounded);

    $('pay-discount-display').textContent = `- ${fmt(discAmount)}`;
    $('pay-final-total').textContent = fmt(state.paymentCurrentTotal);
    recalcCashChange();
  }

  function recalcCashChange() {
    const tendered = parseFloat($('cash-tendered-input').value) || 0;
    const change = Math.max(0, tendered - state.paymentCurrentTotal);
    $('cash-change-display').textContent = fmt(change);
  }

  async function addTipToOrder() {
    const tipArt = state.posState?.tip_article;
    if (!tipArt) return;
    const price = parseFloat($('tip-amount-input').value);
    if (isNaN(price) || price <= 0) {
      showFlash('Bitte gültiges Trinkgeld eingeben.', 'alert');
      return;
    }
    const r = await api('/api/pos/add-free-price', {
      method: 'POST',
      body: { article_id: tipArt.id, price },
    });
    if (r.ok) {
      showFlash(r.data.message, 'notice');
      $('tip-amount-input').value = '';
      $('tip-target-input').value = '';
      await refreshPosState();
      renderPaymentView();
    } else {
      showFlash(r.data?.error || 'Fehler beim Trinkgeld', 'alert');
    }
  }

  function redeemVoucher() {
    const val = parseFloat($('voucher-amount-input').value) || 0;
    const code = $('voucher-code-input').value.trim();
    if (val <= 0) return;
    state.voucherTotal += val;
    if (code) state.voucherCodes.push(code);
    $('vouchers-summary-row').classList.remove('hidden');
    $('vouchers-display').textContent = fmt(state.voucherTotal);
    $('voucher-amount-input').value = '';
    $('voucher-code-input').value = '';
    recalcPayment();
  }

  async function submitPayment(method) {
    const hasItemDisc = Boolean(state.posState?.order?.has_item_discounts);
    const discVal = hasItemDisc ? 0 : parseFloat($('pay-discount-input').value) || 0;
    const discType = document.querySelector('input[name="pay_discount_type"]:checked')?.value || 'fixed';
    let tendered = $('cash-tendered-input').value;

    if (method === 'cash') {
      if (!tendered) {
        tendered = fmt(state.paymentCurrentTotal);
        $('cash-tendered-input').value = tendered;
        $('cash-change-display').textContent = '0.00';
      }
      if ((parseFloat(tendered) || 0) + 0.001 < state.paymentCurrentTotal) {
        showFlash('Betrag ist weniger als das Total!', 'alert');
        return;
      }
      if (state.cashTxActive) return;
      state.cashTxActive = true;
      $('cash-pay-btn').disabled = true;
    } else {
      if (state.cardTxActive) return;
      state.cardTxActive = true;
      state.abortRequested = false;
      state.abortInFlight = false;
      $('card-pay-btn').disabled = true;
      $('card-pay-btn').textContent = 'Warte auf Kartenterminal...';
      $('card-modal-amount').textContent = fmt(state.paymentCurrentTotal);
      $('card-abort-btn').disabled = false;
      $('modal-card-processing').classList.remove('hidden');
    }

    try {
      const res = await api('/api/pos/process-payment', {
        method: 'POST',
        body: {
          payment_method: method,
          discount_value: discVal,
          discount_type: discType,
          voucher_amount: state.voucherTotal,
          voucher_code: state.voucherCodes.join(', '),
          amount_tendered: tendered,
        },
      });

      if (method === 'card') {
        state.cardTxActive = false;
        $('card-pay-btn').disabled = false;
        $('card-pay-btn').textContent = 'Karte bezahlen';
        if (state.abortRequested) {
          if (res.ok && res.data.success) {
            $('modal-card-processing').classList.add('hidden');
            await openPosView();
          }
          return;
        }
        $('modal-card-processing').classList.add('hidden');
      } else {
        state.cashTxActive = false;
        $('cash-pay-btn').disabled = false;
      }

      if (res.ok && res.data.success) {
        if (res.data.status) renderStatus(res.data.status);
        openPrintReceiptModal(res.data.receipt_data, res.data.result_message);
      } else {
        showFlash(res.data?.result_message || res.data?.error || 'Bezahlung fehlgeschlagen.', 'alert');
      }
    } catch (err) {
      state.cardTxActive = false;
      state.cashTxActive = false;
      $('cash-pay-btn').disabled = false;
      $('card-pay-btn').disabled = false;
      $('card-pay-btn').textContent = 'Karte bezahlen';
      $('modal-card-processing').classList.add('hidden');
      showFlash('Verbindungsfehler: ' + err.message, 'alert');
    }
  }

  async function abortCardPayment() {
    if (state.abortInFlight) return;
    state.abortRequested = true;
    state.abortInFlight = true;
    $('card-abort-btn').disabled = true;
    try {
      const res = await api('/api/pos/abort-payment', { method: 'POST', body: {} });
      $('modal-card-processing').classList.add('hidden');
      showFlash(res.data?.result_message || 'Transaktion abgebrochen.', 'alert');
    } finally {
      state.abortInFlight = false;
      state.cardTxActive = false;
      $('card-pay-btn').disabled = false;
      $('card-pay-btn').textContent = 'Karte bezahlen';
    }
  }

  async function reprintTerminalReceipt() {
    const btn = $('terminal-reprint-btn');
    btn.disabled = true;
    btn.textContent = 'Sende Beleg-Nachdruck...';
    try {
      const res = await api('/api/pos/reprint-terminal', { method: 'POST', body: {} });
      if (res.ok && res.data.success) {
        showFlash(res.data.result_message, 'notice');
      } else {
        showFlash(res.data?.result_message || 'Fehler beim Nachdruck.', 'alert');
      }
    } finally {
      btn.disabled = false;
      btn.textContent = 'Terminal entsperren (Bon nachdrucken)';
    }
  }

  // Print Receipt 10-second Countdown Modal
  function clearPrintTimers() {
    if (state.printTimeoutId) clearTimeout(state.printTimeoutId);
    if (state.printIntervalId) clearInterval(state.printIntervalId);
    state.printTimeoutId = null;
    state.printIntervalId = null;
  }

  function closePrintModal() {
    clearPrintTimers();
    $('modal-print-receipt').classList.add('hidden');
  }

  function openPrintReceiptModal(receiptData, summaryMsg) {
    state.pendingReceiptData = receiptData;
    state.pendingPrintSummaryMsg = summaryMsg || '';
    state.printInFlight = false;

    const slipType = receiptData?.type || '';
    const currency = receiptData?.currency || 'CHF';
    const titleEl = $('print-receipt-title');
    const summaryEl = $('print-receipt-summary');
    const changeBox = $('print-receipt-change-box');
    const changeLabel = $('print-receipt-change-label');
    const highlightVal = $('print-receipt-highlight-value');
    const detailsSub = $('print-receipt-details-sub');

    if (slipType === 'withdrawal') {
      const amt = Number(receiptData?.amount || 0);
      const isTransfer = String(receiptData?.title || '').toUpperCase().includes('TRANSFER');
      if (titleEl) titleEl.textContent = isTransfer ? 'Transferbeleg drucken' : 'Entnahmebeleg drucken';
      if (summaryEl) summaryEl.textContent = summaryMsg || 'Bargeldentnahme erfolgreich verbucht.';
      if (changeBox) {
        if (changeLabel) changeLabel.textContent = isTransfer ? 'Transferbetrag' : 'Entnahmebetrag';
        if (highlightVal) highlightVal.textContent = `${currency} ${fmt(amt)}`;
        if (detailsSub) {
          if (receiptData?.reason) {
            detailsSub.textContent = `Grund: ${receiptData.reason}`;
            detailsSub.classList.remove('hidden');
          } else {
            detailsSub.textContent = '';
            detailsSub.classList.add('hidden');
          }
        }
        changeBox.classList.remove('hidden');
      }
    } else if (slipType === 'cash_count') {
      const diff = Number(receiptData?.difference || 0);
      const expected = Number(receiptData?.expected_amount || 0);
      const counted = Number(receiptData?.counted_amount || 0);
      const sign = diff > 0 ? '+' : '';
      if (titleEl) titleEl.textContent = 'Differenzbeleg drucken';
      if (summaryEl) summaryEl.textContent = summaryMsg || 'Kassensturz mit Differenz verbucht.';
      if (changeBox) {
        if (changeLabel) changeLabel.textContent = 'Kassensturz Differenz';
        if (highlightVal) highlightVal.textContent = `${sign}${fmt(diff)} ${currency}`;
        if (detailsSub) {
          detailsSub.textContent = `Soll: ${fmt(expected)} ${currency} | Ist: ${fmt(counted)} ${currency}`;
          detailsSub.classList.remove('hidden');
        }
        changeBox.classList.remove('hidden');
      }
    } else {
      const isCash = receiptData && receiptData.payment_method === 'cash';
      const changeVal = Number(receiptData?.change || 0);
      if (titleEl) titleEl.textContent = 'Quittung Drucken';
      if (changeBox) {
        if (changeLabel) changeLabel.textContent = 'Rückgeld';
        if (detailsSub) {
          detailsSub.textContent = '';
          detailsSub.classList.add('hidden');
        }
        if (isCash && changeVal > 0) {
          if (highlightVal) highlightVal.innerHTML = `CHF <span id="print-receipt-change-amount">${fmt(changeVal)}</span>`;
          changeBox.classList.remove('hidden');
        } else {
          changeBox.classList.add('hidden');
        }
      }
      if (summaryEl) {
        summaryEl.textContent =
          isCash && changeVal > 0
            ? 'Transaktion erfolgreich abgeschlossen.'
            : summaryMsg || 'Transaktion erfolgreich abgeschlossen.';
      }
    }

    $('print-confirm-btn').disabled = false;
    $('print-confirm-btn').textContent = 'Drucken';
    $('print-cancel-btn').disabled = false;

    const durationSeconds = 60;
    let rem = durationSeconds;
    $('print-receipt-countdown').textContent = String(rem);
    const bar = $('print-receipt-progress');
    bar.style.transition = 'none';
    bar.style.width = '100%';
    $('modal-print-receipt').classList.remove('hidden');

    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        bar.style.transition = `width ${durationSeconds}s linear`;
        bar.style.width = '0%';
      });
    });

    clearPrintTimers();
    state.printIntervalId = setInterval(() => {
      rem = Math.max(0, rem - 1);
      $('print-receipt-countdown').textContent = String(rem);
    }, 1000);
    state.printTimeoutId = setTimeout(async () => {
      closePrintModal();
      if (summaryMsg) showFlash(summaryMsg, 'notice');
      await openPosView();
    }, durationSeconds * 1000);
  }

  async function confirmPrintReceipt() {
    if (state.printInFlight) return;
    state.printInFlight = true;
    clearPrintTimers();
    $('print-confirm-btn').disabled = true;
    $('print-confirm-btn').textContent = 'Drucke...';
    $('print-cancel-btn').disabled = true;

    const res = await api('/api/pos/print-receipt', {
      method: 'POST',
      body: { receipt_data: state.pendingReceiptData || {} },
    });
    closePrintModal();
    if (res.ok && res.data.success) {
      showFlash(res.data.result_message || 'Quittung gedruckt.', 'notice');
    } else {
      showFlash(res.data?.result_message || 'Druckfehler beim Quittungsdruck.', 'alert');
    }
    await openPosView();
  }

  // ------------------------------------------------------------------
  // Kassensturz View
  // ------------------------------------------------------------------
  const BILLS = [200, 100, 50, 20, 10];
  const COINS = [5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05];

  function buildDenomRows(container, denoms) {
    container.innerHTML = denoms
      .map(
        (d) => `
        <div class="denom-row">
          <div class="denom-label">${d >= 10 ? d : fmt(d)} CHF</div>
          <input type="number" min="0" step="1" placeholder="0" class="input denom-qty" data-denom="${d}">
          <span class="denom-times">&times;</span>
          <input type="number" min="0" step="0.05" placeholder="0.00" class="input denom-total mono" data-denom="${d}">
        </div>
      `
      )
      .join('');

    container.querySelectorAll('.denom-qty').forEach((qtyEl) => {
      qtyEl.addEventListener('input', () => {
        const qty = parseInt(qtyEl.value, 10) || 0;
        const denom = parseFloat(qtyEl.dataset.denom);
        const totalEl = qtyEl.parentElement.querySelector('.denom-total');
        totalEl.value = qty > 0 ? fmt(qty * denom) : '';
        recalcCashCount();
      });
    });

    container.querySelectorAll('.denom-total').forEach((totEl) => {
      totEl.addEventListener('input', () => {
        const tot = parseFloat(totEl.value) || 0;
        const denom = parseFloat(totEl.dataset.denom);
        const qtyEl = totEl.parentElement.querySelector('.denom-qty');
        qtyEl.value = denom > 0 && tot > 0 ? String(Math.round(tot / denom)) : '';
        recalcCashCount();
      });
    });
  }

  function recalcCashCount() {
    let total = 0;
    document.querySelectorAll('.denom-total').forEach((el) => {
      total += parseFloat(el.value) || 0;
    });
    const expected = Number(state.status?.cash_register?.amount || 0);
    const diff = total - expected;

    $('cash-count-total').textContent = `${fmt(total)} CHF`;
    const diffEl = $('cash-count-diff');
    diffEl.textContent = `${diff > 0 ? '+' : ''}${fmt(diff)} CHF`;
    diffEl.style.color = Math.abs(diff) < 0.05 ? '#16A34A' : '#DC2626';
  }

  async function openCashCountView() {
    const stRes = await api('/api/status');
    renderStatus(stRes.data);
    const reg = stRes.data.cash_register;
    $('cash-count-title').textContent = `Kassensturz: ${reg?.name || ''}`;
    $('cash-count-expected').textContent = `${fmt(reg?.amount || 0)} CHF`;

    buildDenomRows($('denom-bills'), BILLS);
    buildDenomRows($('denom-coins'), COINS);
    recalcCashCount();
    showView('cash-count');

    // Open cash drawer automatically on Kassensturz entry (matches web app)
    api('/api/pos/open-drawer', { method: 'POST', body: {} });
  }

  async function submitCashCount() {
    let total = 0;
    document.querySelectorAll('.denom-total').forEach((el) => {
      total += parseFloat(el.value) || 0;
    });
    const res = await api('/api/pos/cash-count', {
      method: 'POST',
      body: { total_counted: Number(total.toFixed(2)) },
    });
    if (!res.ok) {
      showFlash(res.data?.error || 'Kassensturz fehlgeschlagen.', 'alert');
      return;
    }
    if (res.data.status) renderStatus(res.data.status);
    if (res.data.has_difference && res.data.receipt_data) {
      openPrintReceiptModal(res.data.receipt_data, res.data.message);
      return;
    }
    showFlash(res.data.message, 'notice');
    await openPosView();
  }

  // ------------------------------------------------------------------
  // Bargeld Entnehmen View
  // ------------------------------------------------------------------
  async function openWithdrawView() {
    await refreshPosState();
    const reg = state.posState?.cash_register;
    const others = state.posState?.other_registers || [];

    $('withdraw-current-balance').textContent = `${fmt(reg?.amount || 0)} CHF`;
    $('withdraw-amount-input').value = '';
    $('withdraw-reason-input').value = '';

    const box = $('withdraw-transfers-box');
    const list = $('withdraw-transfers-list');
    if (others.length > 0) {
      box.classList.remove('hidden');
      list.innerHTML = others
        .map(
          (o) => `
          <button type="button" class="btn withdraw-transfer-btn" data-transfer-id="${o.id}" data-transfer-name="${escapeHtml(o.name)}">
            <span>Nach ${escapeHtml(o.name)} verschieben</span>
            <span>&#8594;</span>
          </button>
        `
        )
        .join('');
      list.querySelectorAll('[data-transfer-id]').forEach((btn) => {
        btn.addEventListener('click', () => submitWithdrawal(Number(btn.dataset.transferId), btn.dataset.transferName));
      });
    } else {
      box.classList.add('hidden');
    }

    showView('withdraw');
    setTimeout(() => $('withdraw-amount-input').focus(), 50);
  }

  async function submitWithdrawal(targetRegisterId = null, targetName = '') {
    const amount = parseFloat($('withdraw-amount-input').value);
    let reason = $('withdraw-reason-input').value.trim();
    if (!reason && targetRegisterId) {
      reason = `Nach ${targetName} verschieben`;
    }
    if (isNaN(amount) || amount <= 0) {
      showFlash('Bitte geben Sie einen gültigen Betrag grösser als 0 ein.', 'alert');
      return;
    }
    if (!targetRegisterId && !reason) {
      showFlash('Bitte geben Sie einen Grund ein.', 'alert');
      return;
    }

    const res = await api('/api/pos/withdraw-cash', {
      method: 'POST',
      body: { amount, reason, target_register_id: targetRegisterId },
    });
    if (!res.ok) {
      showFlash(res.data?.error || 'Entnahme fehlgeschlagen.', 'alert');
      return;
    }
    if (res.data.status) renderStatus(res.data.status);
    if (res.data.receipt_data) {
      openPrintReceiptModal(res.data.receipt_data, res.data.message);
      return;
    }
    showFlash(res.data.message, 'notice');
    await openPosView();
  }

  // ------------------------------------------------------------------
  // Transaktionen View
  // ------------------------------------------------------------------
  async function openTransactionsView() {
    showView('transactions');
    const host = $('transactions-content');
    host.innerHTML = '<div class="text-muted">Lade Transaktionen...</div>';

    const res = await api('/api/pos/transactions');
    if (!res.ok) {
      host.innerHTML = `<div class="text-red">${escapeHtml(res.data?.error || 'Fehler beim Laden')}</div>`;
      return;
    }
    if (res.data.status) renderStatus(res.data.status);
    $('transactions-title').textContent = `Transaktionen: ${res.data.cash_register?.name || ''}`;

    const groups = res.data.history_by_day || [];
    if (!groups.length) {
      host.innerHTML = '<p class="text-muted">Keine Transaktionen gefunden.</p>';
      return;
    }

    host.innerHTML = groups
      .map(
        (g) => `
        <div class="tx-day-group">
          <h2 class="tx-day-title">${escapeHtml(g.day_label)}</h2>
          <div class="tx-table-wrap">
            <table class="tx-table">
              <thead>
                <tr>
                  <th style="width:62px;"></th>
                  <th>Zahlart</th>
                  <th>Benutzer</th>
                  <th>Details</th>
                  <th class="right">Total</th>
                  <th class="right">Rabatt</th>
                  <th class="right">Gutschein</th>
                  <th class="right">Netto</th>
                  <th class="right">Kassenstand</th>
                  <th class="right">Aktion</th>
                </tr>
              </thead>
              <tbody>
                ${g.rows
                  .map(
                    (r) => `
                  <tr>
                    <td style="text-align:center; white-space:nowrap; padding:10px;">
                      ${
                        r.can_delete
                          ? `<button type="button" class="trash-btn tx-undo-btn" data-target-type="${escapeHtml(r.type)}" data-target-id="${r.id}" data-payment-method="${escapeHtml(r.payment_method || '')}" data-target-summary="${escapeHtml(r.display_type + ' (' + fmt(r.net_amount) + ' CHF)')}" title="Transaktion rückgängig machen">
                               <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
                                 <path stroke-linecap="round" stroke-linejoin="round" d="m14.74 9-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 0 1-2.244 2.077H8.084a2.25 2.25 0 0 1-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 0 0-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 0 1 3.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 0 0-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 0 0-7.5 0" />
                               </svg>
                             </button>`
                          : ''
                      }
                    </td>
                    <td>
                      <div class="fw-bold">${escapeHtml(r.display_type)}</div>
                      <div class="text-muted tx-time">${escapeHtml(r.time_label)}</div>
                      ${!r.synced ? '<span class="sync-tag pending">Sync ausstehend</span>' : ''}
                    </td>
                    <td>${escapeHtml(r.user_name)}</td>
                    <td style="min-width:220px;">
                      ${r.details_prefix ? `<strong>${escapeHtml(r.details_prefix)}</strong> ` : ''}${escapeHtml(r.details)}
                    </td>
                    <td class="right" style="white-space:nowrap;">${r.subtotal !== null ? `${fmt(r.subtotal)} CHF` : '-'}</td>
                    <td class="right text-red" style="white-space:nowrap;">${r.discount && r.discount > 0 ? `-${fmt(r.discount)} CHF` : '-'}</td>
                    <td class="right text-orange" style="white-space:nowrap;">${r.voucher_amount && r.voucher_amount > 0 ? `-${fmt(r.voucher_amount)} CHF` : '-'}</td>
                    <td class="right fw-bold" style="white-space:nowrap;">${fmt(r.net_amount)} CHF</td>
                    <td class="right mono" style="white-space:nowrap;">${fmt(r.balance)} CHF</td>
                    <td class="right" style="white-space:nowrap;">
                      ${
                        r.type === 'order'
                          ? `<button type="button" class="btn btn-primary tx-reprint-btn" data-order-id="${r.id}">Quittung drucken</button>`
                          : (r.transaction_type === 'removal' ||
                             r.transaction_type === 'transfer to' ||
                             (r.transaction_type === 'reconciliation' && Math.abs(Number(r.net_amount || 0)) >= 0.005))
                            ? `<button type="button" class="btn btn-primary tx-reprint-slip-btn" data-transaction-id="${r.id}" data-balance-after="${r.balance}">Beleg drucken</button>`
                            : '-'
                      }
                    </td>
                  </tr>
                `
                  )
                  .join('')}
              </tbody>
            </table>
          </div>
        </div>
      `
      )
      .join('');

    host.querySelectorAll('.tx-undo-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        openUndoConfirmModal(
          btn.dataset.targetType,
          Number(btn.dataset.targetId),
          btn.dataset.targetSummary || '',
          btn.dataset.paymentMethod || ''
        );
      });
    });

    host.querySelectorAll('.tx-reprint-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          const r = await api('/api/pos/print-receipt', {
            method: 'POST',
            body: { order_id: Number(btn.dataset.orderId) },
          });
          if (r.ok && r.data.success) {
            showFlash(r.data.result_message || 'Quittung gedruckt.', 'notice');
          } else {
            showFlash(r.data?.result_message || 'Druckfehler.', 'alert');
          }
        } finally {
          btn.disabled = false;
        }
      });
    });

    host.querySelectorAll('.tx-reprint-slip-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          const r = await api('/api/pos/print-receipt', {
            method: 'POST',
            body: {
              transaction_id: Number(btn.dataset.transactionId),
              balance_after: Number(btn.dataset.balanceAfter),
            },
          });
          if (r.ok && r.data.success) {
            showFlash(r.data.result_message || 'Beleg gedruckt.', 'notice');
          } else {
            showFlash(r.data?.result_message || 'Druckfehler.', 'alert');
          }
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  function openUndoConfirmModal(targetType, targetId, summary, paymentMethod = '') {
    state.pendingUndoTarget = { targetType, targetId };
    const isCardOrder = targetType === 'order' && String(paymentMethod || '').toLowerCase() === 'card';
    const titleEl = $('undo-confirm-title');
    const warningEl = $('undo-card-warning');
    const summaryEl = $('undo-confirm-summary');
    const confirmBtn = $('undo-confirm-btn');

    if (isCardOrder) {
      if (titleEl) titleEl.textContent = 'Transaktion löschen?';
      if (warningEl) {
        warningEl.textContent =
          'Die Kreditkarten Zahlung wird durch das Löschen der Buchung NICHT rückgängig gemacht. Wenn diese rückgängig gemacht werden soll, bitte die Geschäftsleitung informieren.';
        warningEl.classList.remove('hidden');
      }
      if (summaryEl) {
        summaryEl.textContent = '';
        summaryEl.classList.add('hidden');
      }
      confirmBtn.textContent = 'Transaktion löschen';
    } else {
      if (titleEl) titleEl.textContent = 'Transaktion rückgängig machen?';
      if (warningEl) warningEl.classList.add('hidden');
      if (summaryEl) {
        summaryEl.textContent = summary
          ? `Möchten Sie "${summary}" wirklich rückgängig machen?`
          : 'Möchten Sie diese Transaktion wirklich rückgängig machen?';
        summaryEl.classList.remove('hidden');
      }
      confirmBtn.textContent = 'Rückgängig machen';
    }
    confirmBtn.disabled = false;
    $('modal-confirm-undo').classList.remove('hidden');
  }

  function closeUndoConfirmModal() {
    $('modal-confirm-undo').classList.add('hidden');
    state.pendingUndoTarget = null;
  }

  async function confirmUndoTransaction() {
    const target = state.pendingUndoTarget;
    if (!target) return;
    const btn = $('undo-confirm-btn');
    btn.disabled = true;
    btn.textContent = 'Wird gelöscht...';
    try {
      const res = await api('/api/pos/undo-transaction', {
        method: 'POST',
        body: { target_type: target.targetType, id: target.targetId },
      });
      closeUndoConfirmModal();
      if (res.data && res.data.status) renderStatus(res.data.status);
      if (res.ok && res.data.ok) {
        showFlash(res.data.message || 'Transaktion rückgängig gemacht.', 'notice');
      } else {
        showFlash(res.data?.error || 'Transaktion konnte nicht rückgängig gemacht werden.', 'alert');
      }
      await openTransactionsView();
    } catch (_) {
      closeUndoConfirmModal();
      showFlash('Fehler beim Rückgängigmachen der Transaktion.', 'alert');
    }
  }

  // ------------------------------------------------------------------
  // Wire Static Event Listeners
  // ------------------------------------------------------------------
  function bindEvents() {
    // Navbar
    $('nav-brand-btn').addEventListener('click', openPosView);
    $('nav-sync-btn').addEventListener('click', triggerManualSync);
    $('offline-retry-btn').addEventListener('click', triggerManualSync);
    $('login-sync-btn').addEventListener('click', triggerManualSync);
    $('nav-transactions').addEventListener('click', openTransactionsView);
    $('nav-cash-count').addEventListener('click', openCashCountView);
    $('nav-withdraw').addEventListener('click', openWithdrawView);
    $('nav-logout-btn').addEventListener('click', logoutUser);
    $('nav-settings-btn').addEventListener('click', openSettingsModal);
    $('login-settings-btn').addEventListener('click', openSettingsModal);
    $('settings-close-btn').addEventListener('click', () => $('modal-settings').classList.add('hidden'));

    const toggleFs = () => api('/api/window/toggle-fullscreen', { method: 'POST', body: {} });
    $('nav-fullscreen-btn').addEventListener('click', toggleFs);
    $('login-fullscreen-btn').addEventListener('click', toggleFs);

    // PIN modal
    document.querySelectorAll('#modal-pin .numpad-btn[data-digit]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const inp = $('pin-input');
        if (inp.value.length < 6) inp.value += btn.dataset.digit;
      });
    });
    $('pin-clear-btn').addEventListener('click', () => ($('pin-input').value = ''));
    $('pin-ok-btn').addEventListener('click', submitPin);
    $('pin-cancel-btn').addEventListener('click', closePinModal);
    $('pin-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        submitPin();
      }
      if (e.key === 'Escape') closePinModal();
    });

    // POS screen
    $('pos-search-form').addEventListener('submit', handleSearchSubmit);
    $('pos-search-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        handleSearchSubmit(e);
      }
    });
    $('search-reset-btn').addEventListener('click', async () => {
      state.searchQuery = '';
      await refreshPosState();
    });
    $('pos-pay-btn').addEventListener('click', openPaymentView);
    $('park-order-btn').addEventListener('click', handleParkButtonClick);
    $('restore-orders-btn').addEventListener('click', openRestoreModal);

    // Item Discount modal
    $('item-disc-value').addEventListener('input', recalcItemDiscountPreview);
    document.querySelectorAll('input[name="item_disc_type"]').forEach((r) =>
      r.addEventListener('change', recalcItemDiscountPreview)
    );
    $('item-disc-cancel-btn').addEventListener('click', () => $('modal-item-discount').classList.add('hidden'));
    $('item-disc-ok-btn').addEventListener('click', submitItemDiscount);
    $('item-disc-value').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') e.preventDefault();
      if (e.key === 'Escape') $('modal-item-discount').classList.add('hidden');
    });

    // Variant & Free price modals
    $('variant-close-btn').addEventListener('click', () => $('modal-variant').classList.add('hidden'));
    $('modal-variant').addEventListener('click', (e) => {
      if (e.target === $('modal-variant')) $('modal-variant').classList.add('hidden');
    });
    $('free-price-cancel-btn').addEventListener('click', () => $('modal-free-price').classList.add('hidden'));
    $('free-price-ok-btn').addEventListener('click', submitFreePrice);
    $('free-price-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') e.preventDefault();
      if (e.key === 'Escape') $('modal-free-price').classList.add('hidden');
    });

    // Park / Restore modals
    $('park-cancel-btn').addEventListener('click', () => $('modal-park').classList.add('hidden'));
    $('park-confirm-btn').addEventListener('click', () => {
      const name = $('park-name-input').value.trim();
      if (!name) return;
      $('modal-park').classList.add('hidden');
      parkOrderRequest({ name });
    });
    $('park-name-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') e.preventDefault();
      if (e.key === 'Escape') $('modal-park').classList.add('hidden');
    });
    $('restore-close-btn').addEventListener('click', () => $('modal-restore').classList.add('hidden'));

    // Payment screen
    $('payment-back-btn').addEventListener('click', openPosView);
    $('pay-discount-input').addEventListener('input', recalcPayment);
    document.querySelectorAll('input[name="pay_discount_type"]').forEach((r) =>
      r.addEventListener('change', recalcPayment)
    );
    $('toggle-voucher-btn').addEventListener('click', () => {
      $('voucher-section').classList.toggle('hidden');
      if (!$('voucher-section').classList.contains('hidden')) {
        $('voucher-amount-input').focus();
      }
    });
    $('redeem-voucher-btn').addEventListener('click', redeemVoucher);
    $('add-tip-btn').addEventListener('click', addTipToOrder);
    $('tip-target-input').addEventListener('input', () => {
      const target = parseFloat($('tip-target-input').value) || 0;
      const diff = Math.max(0, target - state.paymentCurrentTotal);
      $('tip-amount-input').value = fmt(diff);
    });
    $('cash-tendered-input').addEventListener('input', recalcCashChange);
    $('cash-pay-btn').addEventListener('click', () => submitPayment('cash'));
    $('card-pay-btn').addEventListener('click', () => submitPayment('card'));
    $('card-abort-btn').addEventListener('click', abortCardPayment);
    $('terminal-reprint-btn').addEventListener('click', reprintTerminalReceipt);

    // Print receipt modal
    $('print-cancel-btn').addEventListener('click', async () => {
      if (state.printInFlight) return;
      const msg = state.pendingPrintSummaryMsg;
      closePrintModal();
      if (msg) showFlash(msg, 'notice');
      await openPosView();
    });
    $('print-confirm-btn').addEventListener('click', confirmPrintReceipt);

    // Kassensturz, Withdraw, Transactions
    $('cash-count-back-btn').addEventListener('click', openPosView);
    $('cash-count-submit-btn').addEventListener('click', submitCashCount);
    $('withdraw-cancel-btn').addEventListener('click', openPosView);
    $('withdraw-submit-btn').addEventListener('click', () => submitWithdrawal(null));
    document.querySelectorAll('.withdraw-preset').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('withdraw-reason-input').value = btn.dataset.reason;
      });
    });
    $('transactions-back-btn').addEventListener('click', openPosView);
    $('undo-cancel-btn').addEventListener('click', closeUndoConfirmModal);
    $('undo-confirm-btn').addEventListener('click', confirmUndoTransaction);
    $('modal-confirm-undo').addEventListener('click', (e) => {
      if (e.target === $('modal-confirm-undo')) closeUndoConfirmModal();
    });
    $('delete-parked-cancel-btn').addEventListener('click', closeDeleteParkedConfirmModal);
    $('delete-parked-confirm-btn').addEventListener('click', confirmDeleteParkedOrder);

    // Global Escape handler for modals & Enter guard (only allow Enter in search boxes)
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        const target = e.target;
        if (target instanceof HTMLElement && target.tagName !== 'TEXTAREA') {
          const isInput = target.tagName === 'INPUT';
          const isSelect = target.tagName === 'SELECT';
          if (isInput || isSelect) {
            const type = isInput ? (target.getAttribute('type') || 'text').toLowerCase() : '';
            if (!isInput || (type !== 'submit' && type !== 'button' && type !== 'reset' && type !== 'image')) {
              const form = target.closest('form');
              const allowEnter =
                target.dataset.allowEnterSubmit === 'true' ||
                (form && form.dataset.allowEnterSubmit === 'true');
              if (!allowEnter) {
                e.preventDefault();
              }
            }
          }
        }
      }
      if (e.key === 'Escape') {
        $('modal-variant').classList.add('hidden');
        $('modal-restore').classList.add('hidden');
        $('modal-settings').classList.add('hidden');
        closeUndoConfirmModal();
        closeDeleteParkedConfirmModal();
      }
    }, true);

    // Periodic status refresh so online/offline & pending badge stay live
    setInterval(async () => {
      if (state.view === 'splash' || state.view === 'setup') return;
      try {
        const res = await api('/api/status');
        if (res.ok) renderStatus(res.data);
      } catch (_) {}
    }, 10000);
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    bootstrapApp();
  });
})();

