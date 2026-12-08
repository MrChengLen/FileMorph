// SPDX-License-Identifier: AGPL-3.0-or-later
// Admin cockpit — requires JWT + role=admin. Uses window.FM.authFetch from auth.js.
(function () {
  'use strict';

  const TIER_COLOR = {
    free: 'text-ink-muted',
    pro: 'text-brand-light',
    business: 'text-emerald-400',
    enterprise: 'text-yellow-400',
  };
  const ROLE_COLOR = {
    user: 'text-ink-muted',
    admin: 'text-yellow-400',
  };
  // A table cell's insets: the card's own (16 px on a phone, 24 px from 640 px).
  const CELL = 'px-4 py-3 sm:px-card-pad-md';
  // Chart.js paints on a canvas and cannot use Tailwind classes: these are the
  // values of the tokens in tailwind.config.js.
  const CHART_COLORS = {
    line: '#6366f1', // brand
    fill: 'rgba(99, 102, 241, 0.2)', // brand at 20 %
    ticks: '#8b929e', // ink-faint
    legend: '#9ca3af', // ink-muted
    grid: '#1f2937', // hairline
  };
  // Where a lapsed sign-in goes.
  const LOGIN_URL = '/login';
  // The search runs once the typing pauses: a request per key would run into
  // the user list's rate limit (30 a minute) and show up as a load error.
  const SEARCH_DELAY_MS = 300;
  // The answer of a load to drop (getJson).
  const DROP = Symbol('drop');
  const DAY_MS = 24 * 60 * 60 * 1000;
  // Up to this many days the signups chart counts per day, beyond it per week.
  const DAILY_CHART_MAX_DAYS = 60;

  const state = {
    me: null,
    page: 1,
    limit: 25,
    total: 0,
    range: 30,
    chart: null,
    // The number of each part's latest load (getJson).
    calls: { stats: 0, chart: 0, users: 0, metrics: 0 },
    searchTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function _t(key, fallback) {
    return (window.FM_I18N && window.FM_I18N[key]) || fallback;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function showForbidden() {
    // The dialog lies on the top layer, above the card that takes the
    // dashboard's place.
    if ($('edit-modal').open) closeEditModal();
    $('ck-loading').classList.add('hidden');
    $('ck-dashboard').classList.add('hidden');
    $('ck-forbidden').classList.remove('hidden');
  }

  function showDashboard() {
    $('ck-loading').classList.add('hidden');
    $('ck-forbidden').classList.add('hidden');
    $('ck-dashboard').classList.remove('hidden');
  }

  // A call to the cockpit API. A lapsed sign-in goes to the login page and a
  // lost admin role to the "Admin access required" card, as on the first
  // load: null comes back, with nothing left to show. Without a network the
  // call throws.
  async function cockpitFetch(url, opts) {
    const res = await window.FM.authFetch(url, opts);
    if (res.status === 401) {
      window.location.href = LOGIN_URL;
      return null;
    }
    if (res.status === 403) {
      showForbidden();
      return null;
    }
    return res;
  }

  // A part's data, or null when it could not be loaded (no network, a server
  // error): the part then shows its error box. Only a part's latest load
  // counts: the answer to an earlier one, still on its way when the admin
  // switched the range or a filter, comes back as DROP, like a load that
  // ended on the login page or the forbidden card.
  async function getJson(part, url) {
    const call = ++state.calls[part];
    let data = null;
    try {
      const res = await cockpitFetch(url);
      if (!res) return DROP;
      if (res.ok) data = await res.json();
    } catch {
      // No network, or an answer that is not JSON: a load error.
    }
    return call === state.calls[part] ? data : DROP;
  }

  // The analytics card (cockpit-metrics.js) loads and retries through these.
  window.FMCockpit = { getJson, DROP, wireRetry };

  // "Try again" in a part's error box loads the part again. The button stays
  // off while the load runs, so a second click starts no second load. Then
  // the focus stays close: on the part's heading once the box is gone, on
  // the button while the box is still up.
  function wireRetry(part, load) {
    const box = $(`${part}-error`);
    const button = $(`${part}-retry`);
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await load();
      } finally {
        button.disabled = false;
      }
      // Switched off, the button handed the focus to the page. A focus that
      // moved on meanwhile (to a filter, say) stays where it went.
      const focus = document.activeElement;
      if (focus !== document.body && !box.contains(focus)) return;
      if (box.classList.contains('hidden')) box.closest('section').querySelector('h2').focus();
      else button.focus();
    });
  }

  async function loadStats() {
    const s = await getJson('stats', '/api/v1/cockpit/stats');
    if (s === DROP) return;
    // Numbers of an earlier load would pass for current ones: the tiles go
    // while the error box is up.
    $('stats-error').classList.toggle('hidden', s !== null);
    $('stats-grid').classList.toggle('hidden', s === null);
    if (s === null) return;
    // A no-break space keeps a number and its unit together ("24 h"), so a
    // narrow tile wraps before them and never leaves the unit alone.
    const cards = [
      { label: 'Total users', value: s.users.total, color: 'text-ink-strong' },
      { label: 'Active 24\u00a0h', value: s.active_24h, color: 'text-emerald-400' },
      { label: 'Signups 7\u00a0d', value: s.signups_7d, color: 'text-brand' },
      { label: 'Operations', value: s.operations_total, color: 'text-ink-strong' },
      { label: 'Failures 24\u00a0h', value: s.failed_24h, color: s.failed_24h > 0 ? 'text-tone-err' : 'text-ink-muted' },
    ];
    $('stats-grid').innerHTML = cards
      .map(
        (c) => `
        <div class="min-w-0 rounded-control border border-hairline bg-surface-sunken p-4">
          <p class="text-eyebrow uppercase text-ink-faint">${escapeHtml(c.label)}</p>
          <p class="mt-1 text-2xl font-bold tabular-nums sm:text-3xl ${c.color}">${c.value.toLocaleString()}</p>
        </div>`,
      )
      .join('');
  }

  async function loadChart(days) {
    const to = new Date();
    const from = new Date(to.getTime() - days * DAY_MS);
    const bucket = days <= DAILY_CHART_MAX_DAYS ? 'day' : 'week';
    const url = `/api/v1/cockpit/timeseries?metric=signups&bucket=${bucket}&from=${from.toISOString()}&to=${to.toISOString()}`;
    const data = await getJson('chart', url);
    if (data === DROP) return;
    // The chart of another range would pass for the one selected now: it goes
    // while the error box is up. The box shows before a new chart is drawn,
    // so the chart takes its size.
    $('chart-error').classList.toggle('hidden', data !== null);
    $('signups-box').classList.toggle('hidden', data === null);
    if (state.chart) {
      state.chart.destroy();
      state.chart = null;
    }
    if (data === null) return;
    const labels = data.points.map((p) => p.t);
    const values = data.points.map((p) => p.v);

    const ctx = $('signups-chart').getContext('2d');
    // eslint-disable-next-line no-undef
    state.chart = new Chart(ctx, {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: `Signups per ${bucket}`,
            data: values,
            borderColor: CHART_COLORS.line,
            backgroundColor: CHART_COLORS.fill,
            fill: true,
            tension: 0.3,
            pointRadius: 3,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color: CHART_COLORS.ticks }, grid: { color: CHART_COLORS.grid } },
          y: { ticks: { color: CHART_COLORS.ticks, precision: 0 }, grid: { color: CHART_COLORS.grid }, beginAtZero: true },
        },
        plugins: { legend: { labels: { color: CHART_COLORS.legend } } },
      },
    });
  }

  function buildUsersQuery() {
    const q = $('users-q').value.trim();
    const tier = $('users-tier').value;
    const role = $('users-role').value;
    const active = $('users-active').value;
    const params = new URLSearchParams();
    params.set('page', String(state.page));
    params.set('limit', String(state.limit));
    if (q) params.set('q', q);
    if (tier) params.set('tier', tier);
    if (role) params.set('role', role);
    if (active) params.set('is_active', active);
    return '/api/v1/cockpit/users?' + params.toString();
  }

  async function loadUsers() {
    const data = await getJson('users', buildUsersQuery());
    if (data === DROP) return;
    $('users-error').classList.toggle('hidden', data !== null);
    if (data === null) {
      // Rows of another filter or page would pass for these.
      state.total = 0;
      $('user-count').textContent = '';
      $('users-tbody').replaceChildren();
      renderPagination();
      return;
    }
    state.total = data.total;
    renderUsers(data.items);
    renderPagination();
  }

  // A reload replaced the row's buttons, and the focus fell back to the page
  // or stayed in the closed dialog: it goes to the user's new Edit button, or
  // to the list's heading once the user is no longer listed (an account
  // deleted meanwhile, say). A focus that moved on (a filter, another row)
  // stays where it went.
  function refocusUser(uid) {
    const focus = document.activeElement;
    if (focus !== document.body && !$('edit-modal').contains(focus)) return;
    const edit = $('users-tbody').querySelector(`tr[data-uid="${CSS.escape(uid)}"] .ck-edit`);
    (edit || $('ck-users-title')).focus();
  }

  // Deactivate a user, after a confirm. Done or refused (an account deleted
  // meanwhile, say), the list and the overview load again and show how it
  // stands, and the focus goes back to the user's row.
  async function deactivateUser(uid) {
    if (!confirm(_t('softDeleteConfirm', 'Soft-delete this user (sets is_active=false)?'))) return;
    const failed = _t('deactivateFailed', 'Could not deactivate — please try again.');
    let res;
    try {
      res = await cockpitFetch(`/api/v1/cockpit/users/${uid}`, { method: 'DELETE' });
    } catch {
      alert(failed); // no network: nothing changed
      return;
    }
    if (!res) return;
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      alert(body.detail || failed);
    }
    await Promise.all([loadUsers(), loadStats()]);
    refocusUser(uid);
  }

  function renderUsers(items) {
    $('user-count').textContent = `(${state.total.toLocaleString()})`;
    const tbody = $('users-tbody');
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="px-4 py-8 text-center text-ink-faint sm:px-card-pad-md">No users match these filters.</td></tr>';
      return;
    }
    // Edit and Deactivate wear the classes of the template's small buttons
    // (_components/button.html, size sm: variant secondary and danger), so the
    // row matches the pager and the dialog.
    tbody.innerHTML = items
      .map((u) => {
        const isSelf = state.me && u.id === state.me.id;
        return `
          <tr class="transition-colors hover:bg-surface-sunken" data-uid="${escapeHtml(u.id)}">
            <td class="${CELL} font-mono text-xs text-ink-soft">${escapeHtml(u.email)}${isSelf ? ' <span class="text-xs text-yellow-400">(you)</span>' : ''}</td>
            <td class="${CELL} capitalize font-semibold ${TIER_COLOR[u.tier] || 'text-ink-soft'}">${escapeHtml(u.tier)}</td>
            <td class="${CELL} capitalize ${ROLE_COLOR[u.role] || 'text-ink-soft'}">${escapeHtml(u.role)}</td>
            <td class="${CELL}">${u.is_active ? '<span class="text-tone-ok">✓</span>' : '<span class="text-tone-err">✗</span>'}</td>
            <td class="${CELL} text-ink-faint text-xs">${u.created_at ? new Date(u.created_at).toLocaleDateString('de-DE') : '—'}</td>
            <td class="${CELL}">
              <div class="flex justify-end gap-2">
                <button type="button" class="ck-edit inline-flex items-center justify-center gap-2 rounded-control font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand disabled:cursor-not-allowed disabled:border-hairline disabled:bg-surface-sunken disabled:text-ink-muted px-4 py-2 text-sm border border-hairline text-ink hover:border-brand hover:text-ink">Edit</button>
                <button type="button" class="ck-deact inline-flex items-center justify-center gap-2 rounded-control font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand disabled:cursor-not-allowed disabled:border-hairline disabled:bg-surface-sunken disabled:text-ink-muted px-4 py-2 text-sm border border-red-900 text-red-400" ${isSelf || !u.is_active ? 'disabled' : ''}>Deactivate</button>
              </div>
            </td>
          </tr>`;
      })
      .join('');
    // Bind row buttons.
    tbody.querySelectorAll('.ck-edit').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        const row = e.currentTarget.closest('tr');
        const uid = row.dataset.uid;
        openEditModal(uid, items.find((x) => x.id === uid));
      });
    });
    tbody.querySelectorAll('.ck-deact').forEach((btn) => {
      btn.addEventListener('click', (e) => deactivateUser(e.currentTarget.closest('tr').dataset.uid));
    });
  }

  function renderPagination() {
    const from = (state.page - 1) * state.limit + 1;
    const to = Math.min(state.page * state.limit, state.total);
    $('users-range').textContent = state.total
      ? `Showing ${from}–${to} of ${state.total.toLocaleString()}`
      : '';
    $('users-prev').disabled = state.page <= 1;
    $('users-next').disabled = state.page * state.limit >= state.total;
  }

  function openEditModal(uid, user) {
    const dialog = $('edit-modal');
    $('edit-email').textContent = user.email;
    $('edit-tier').value = user.tier;
    $('edit-role').value = user.role;
    $('edit-active').checked = !!user.is_active;
    $('edit-error').classList.add('hidden');
    dialog.dataset.uid = uid;
    dialog.showModal();
  }

  function closeEditModal() {
    $('edit-modal').close();
  }

  async function saveEdit() {
    const dialog = $('edit-modal');
    const uid = dialog.dataset.uid;
    if (!uid) return;
    const body = {
      tier: $('edit-tier').value,
      role: $('edit-role').value,
      is_active: $('edit-active').checked,
    };
    const err = $('edit-error');
    const save = $('edit-save');
    const failed = _t('saveFailed', 'Could not save — please try again.');
    // Only a dialog still open for this user takes the answer. Closed (Esc,
    // Cancel) or opened for another user while the request ran, the table
    // alone shows how it went.
    const stillOpen = () => dialog.open && dialog.dataset.uid === uid;
    const showEditError = (text) => {
      err.textContent = text;
      err.classList.remove('hidden');
    };
    err.classList.add('hidden');
    save.disabled = true;
    try {
      let res;
      try {
        res = await cockpitFetch(`/api/v1/cockpit/users/${uid}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
      } catch {
        // No network: nothing was saved, and the dialog stays for another try.
        if (stillOpen()) showEditError(failed);
        return;
      }
      if (!res) return;
      if (stillOpen()) {
        if (res.ok) {
          closeEditModal();
        } else {
          const data = await res.json().catch(() => ({}));
          showEditError(data.detail || failed);
        }
      }
      // Saved, or refused (an account deleted meanwhile, say): the table and
      // the overview show how it stands.
      await Promise.all([loadUsers(), loadStats()]);
      // Closing gave the focus back to the row's Edit button, which the
      // reloaded table replaced. A dialog still up (with its error, or opened
      // for another user) keeps it.
      if (!dialog.open) refocusUser(uid);
    } finally {
      save.disabled = false;
    }
  }

  // The range switch is the segmented component: its look follows aria-pressed.
  function highlightRange() {
    document.querySelectorAll('#ck-signups-range button').forEach((btn) => {
      btn.setAttribute('aria-pressed', Number(btn.dataset.days) === state.range ? 'true' : 'false');
    });
  }

  async function init() {
    const me = await window.FM.getUser();
    if (!me) {
      window.location.href = LOGIN_URL;
      return;
    }
    if (me.role !== 'admin') {
      showForbidden();
      return;
    }
    state.me = me;
    $('ck-admin-email').textContent = `Signed in as ${me.email} · admin`;
    showDashboard();

    highlightRange();

    // Wire the controls before the first load: a slow chart must not leave a
    // dialog opened from an already listed row without Cancel or Save.
    // A changed filter or search starts again at page 1.
    const firstPage = () => { state.page = 1; loadUsers(); };
    ['users-tier', 'users-role', 'users-active'].forEach((id) => {
      $(id).addEventListener('change', firstPage);
    });
    $('users-q').addEventListener('input', () => {
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(firstPage, SEARCH_DELAY_MS);
    });

    wireRetry('stats', loadStats);
    wireRetry('chart', () => loadChart(state.range));
    wireRetry('users', loadUsers);

    $('users-prev').addEventListener('click', () => { if (state.page > 1) { state.page--; loadUsers(); } });
    $('users-next').addEventListener('click', () => {
      if (state.page * state.limit < state.total) { state.page++; loadUsers(); }
    });

    document.querySelectorAll('#ck-signups-range button').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.range = Number(btn.dataset.days);
        highlightRange();
        loadChart(state.range);
      });
    });

    const dialog = $('edit-modal');
    $('edit-cancel').addEventListener('click', closeEditModal);
    $('edit-save').addEventListener('click', saveEdit);
    // A click on the dialog itself, beside its panel or on the backdrop, closes it.
    dialog.addEventListener('click', (e) => {
      if (e.target === dialog) closeEditModal();
    });
    // Closed by Cancel, Save, a click beside it or Esc: forget the user. The
    // close event comes a task later, when the dialog may already be open for
    // the next user (Esc, then Edit on another row); that user stays. The
    // Edit button the dialog came from may be gone, replaced by the reload
    // after a refused save: the focus goes to the user's row instead.
    dialog.addEventListener('close', () => {
      if (dialog.open) return;
      refocusUser(dialog.dataset.uid);
      delete dialog.dataset.uid;
    });

    await Promise.all([loadStats(), loadChart(state.range), loadUsers()]);
  }

  document.addEventListener('DOMContentLoaded', init);
})();
