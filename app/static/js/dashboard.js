// SPDX-License-Identifier: AGPL-3.0-or-later
async function loadUser() {
  const res = await window.FM.authFetch('/api/v1/auth/me');
  if (!res.ok) { window.location.href = '/login'; return; }
  const u = await res.json();
  document.getElementById('user-avatar').textContent = u.email[0].toUpperCase();
  document.getElementById('user-email').textContent = u.email;
  document.getElementById('user-tier').textContent = u.tier;
  document.getElementById('user-since').textContent =
    new Date(u.created_at).toLocaleDateString('de-DE', { year: 'numeric', month: 'long', day: 'numeric' });
  // Email-language preference. NULL on the server means "no explicit
  // preference, use the operator default" — the upstream default is `de`,
  // so reflect that in the picker.
  const langSel = document.getElementById('email-lang');
  if (langSel) langSel.value = u.preferred_lang || 'de';
  renderBilling(u);
}

// ── Subscription card (rendered only on Stripe deployments) ───────────────────

// Stripe statuses in which a contract still exists — the only ones where
// "Cancel contracts here" makes sense. Everything else is shown as "Ended".
const CANCELLABLE_STATUSES = ['active', 'trialing', 'past_due', 'incomplete'];

function renderBilling(u) {
  const card = document.getElementById('billing-card');
  if (!card || !u.subscription_status) return; // no Stripe, or never subscribed
  const line = document.getElementById('billing-status');
  const s = u.subscription_status;
  const plan = u.tier.charAt(0).toUpperCase() + u.tier.slice(1);
  let warn = false;
  if (s === 'active') {
    line.textContent = plan + ' \u00b7 ' + line.dataset.statusActive;
  } else if (s === 'trialing') {
    line.textContent = plan + ' \u00b7 ' + line.dataset.statusTrialing;
  } else if (s === 'past_due' || s === 'incomplete') {
    line.textContent = plan + ' \u00b7 ' + line.dataset.statusPastDue;
    warn = true;
  } else {
    line.textContent = line.dataset.statusEnded;
  }
  line.classList.toggle('text-tone-warn', warn);
  line.classList.toggle('text-ink-muted', !warn);
  document.getElementById('cancel-contract-link').classList.toggle('hidden', !CANCELLABLE_STATUSES.includes(s));
  card.classList.remove('hidden');
}

async function openBillingPortal() {
  const btn = document.getElementById('manage-billing-btn');
  const status = document.getElementById('billing-action-status');
  status.textContent = '';
  btn.disabled = true;
  try {
    const res = await window.FM.authFetch('/api/v1/billing/portal', { method: 'POST' });
    if (res.status === 401) { window.location.href = '/login'; return; }
    if (res.ok) {
      const data = await res.json();
      if (data && data.url) { window.location.assign(data.url); return; }
    }
    // data-err-400 / -429 / -503, else the generic data-err. getAttribute on
    // purpose: dataset only camel-cases a dash before a LETTER, so data-err-400
    // is dataset['err-400'] and dataset.err400 would be undefined.
    status.textContent = status.getAttribute('data-err-' + res.status) || status.dataset.err;
  } catch (err) {
    status.textContent = status.dataset.err;
  } finally {
    // Also on success/redirect: a page restored from the back/forward cache
    // must not keep a dead button.
    btn.disabled = false;
  }
}

async function saveEmailLang(value) {
  const status = document.getElementById('email-lang-status');
  if (status) status.textContent = '';
  const res = await window.FM.authFetch('/api/v1/auth/account/language', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ preferred_lang: value }),
  });
  if (!status) return;
  if (res.ok) {
    status.textContent = status.dataset.saved;
    setTimeout(function () { status.textContent = ''; }, 2000);
  } else {
    status.textContent = status.dataset.error;
  }
}

function _t(key, fallback) {
  return (window.FM_I18N && window.FM_I18N[key]) || fallback;
}

// A value for markup: a key's name is whatever its owner typed.
function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

async function loadKeys() {
  const res = await window.FM.authFetch('/api/v1/keys');
  if (!res.ok) return;
  const keys = await res.json();
  const list = document.getElementById('keys-list');
  if (keys.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'text-sm text-ink-faint';
    empty.textContent = _t('noApiKeys', 'No API keys yet. Create one above.');
    list.replaceChildren(empty);
    return;
  }
  const labelCreated = _t('created', 'Created');
  const labelLastUsed = _t('lastUsed', 'Last used');
  const labelNeverUsed = _t('neverUsed', 'Never used');
  const labelRevoke = _t('revoke', 'Revoke');
  const dateLocale = (document.documentElement.lang || 'de').startsWith('en') ? 'en-GB' : 'de-DE';
  // Revoke wears the classes of the template's small danger button
  // (_components/button.html, variant danger, size sm), so it matches "Delete account".
  list.innerHTML = keys.map(function (k) {
    return '<div class="flex items-center justify-between gap-3 rounded-control border border-hairline bg-surface-sunken px-4 py-3">' +
      '<div class="min-w-0">' +
      '<p class="text-sm font-medium truncate">' + escapeHtml(k.label) + '</p>' +
      '<p class="text-xs text-ink-faint">' + escapeHtml(labelCreated) + ' ' + new Date(k.created_at).toLocaleDateString(dateLocale) +
      (k.last_used_at ? ' \u00b7 ' + escapeHtml(labelLastUsed) + ' ' + new Date(k.last_used_at).toLocaleDateString(dateLocale) : ' \u00b7 ' + escapeHtml(labelNeverUsed)) + '</p>' +
      '</div>' +
      '<button type="button" data-revoke-id="' + escapeHtml(k.id) + '" class="inline-flex shrink-0 items-center justify-center gap-2 rounded-control border border-red-900 px-4 py-2 text-sm font-semibold text-red-400 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand">' + escapeHtml(labelRevoke) + '</button>' +
      '</div>';
  }).join('');
  list.querySelectorAll('[data-revoke-id]').forEach(function (btn) {
    btn.addEventListener('click', function () { revokeKey(btn.dataset.revokeId); });
  });
}

async function createKey() {
  const btn = document.getElementById('create-key-btn');
  const status = document.getElementById('create-key-status');
  if (status) status.textContent = '';
  btn.disabled = true;
  btn.textContent = _t('creating', 'Creating\u2026');
  const res = await window.FM.authFetch('/api/v1/keys', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ label: 'My API Key' }),
  });
  btn.disabled = false;
  btn.textContent = _t('newKey', '+ New Key');
  if (res.status === 401) { window.location.href = '/login'; return; }
  if (!res.ok) {
    if (status) status.textContent = res.status === 409 ? status.dataset.errLimit : status.dataset.err;
    return;
  }
  const data = await res.json();
  document.getElementById('new-key-value').textContent = data.key;
  document.getElementById('new-key-box').classList.remove('hidden');
  loadKeys();
}

async function revokeKey(id) {
  if (!confirm(_t('revokeConfirm', 'Revoke this API key? This cannot be undone.'))) return;
  await window.FM.authFetch('/api/v1/keys/' + id, { method: 'DELETE' });
  loadKeys();
}

function copyKey() {
  var val = document.getElementById('new-key-value').textContent;
  navigator.clipboard.writeText(val).then(function () {
    var btn = document.getElementById('copy-key-btn');
    btn.textContent = _t('copied', 'Copied!');
    setTimeout(function () { btn.textContent = _t('copy', 'Copy'); }, 2000);
  });
}

// ── Danger zone: account deletion (PR-D) ──────────────────────────────────────

function showDeleteForm() {
  if (!confirm('This will permanently delete your account, API keys, and cancel any active subscription. Conversion-job records are anonymized. Continue?')) return;
  document.getElementById('delete-confirm-form').classList.remove('hidden');
  document.getElementById('delete-account-btn').classList.add('hidden');
}

function hideDeleteForm() {
  document.getElementById('delete-confirm-form').classList.add('hidden');
  document.getElementById('delete-account-btn').classList.remove('hidden');
  document.getElementById('delete-status').textContent = '';
}

async function confirmDeleteAccount() {
  const status = document.getElementById('delete-status');
  status.textContent = '';
  const res = await window.FM.authFetch('/api/v1/auth/account', {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      password: document.getElementById('delete-confirm-password').value,
      confirm_email: document.getElementById('delete-confirm-email').value,
      confirm_word: document.getElementById('delete-confirm-word').value,
    }),
  });
  if (res.status === 204) {
    // Drop exactly the three keys the app writes (see privacy.html §6).
    localStorage.removeItem('fm_access_token');
    localStorage.removeItem('fm_refresh_token');
    localStorage.removeItem('filemorph_api_key');
    window.location.href = '/account-deleted';
    return;
  }
  if (res.status === 401) { window.location.href = '/login'; return; }
  // data-err-400 / -409 / -500 via getAttribute, as for the billing errors
  // above: dataset.err400 is undefined (a dash before a digit stays in the
  // dataset key), so a failed deletion used to show no message at all.
  const code = res.status === 422 ? 400 : res.status;
  status.textContent = status.getAttribute('data-err-' + code) || status.getAttribute('data-err-500');
}

document.addEventListener('DOMContentLoaded', function () {
  loadUser();
  loadKeys();
  document.getElementById('create-key-btn').addEventListener('click', createKey);
  document.getElementById('copy-key-btn').addEventListener('click', copyKey);
  const langSel = document.getElementById('email-lang');
  if (langSel) langSel.addEventListener('change', function (e) { saveEmailLang(e.target.value); });
  const billingBtn = document.getElementById('manage-billing-btn'); // absent unless Stripe is configured
  if (billingBtn) billingBtn.addEventListener('click', openBillingPortal);
  document.getElementById('delete-account-btn').addEventListener('click', showDeleteForm);
  document.getElementById('delete-cancel-btn').addEventListener('click', hideDeleteForm);
  document.getElementById('delete-confirm-submit').addEventListener('click', confirmDeleteAccount);
});
