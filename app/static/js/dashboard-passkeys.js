// SPDX-License-Identifier: AGPL-3.0-or-later
// The dashboard's passkey card: list, add, rename, remove. Loaded after
// dashboard.js (DATE_LOCALE) and webauthn.js. The texts are data-* attributes
// of the card (templates/dashboard.html).
(function () {
  'use strict';

  const API = '/api/v1/auth/passkeys';
  // The server takes an answer for five minutes after it gave out the options.
  const SET_MAX_AGE_MS = 4 * 60 * 1000;

  let pending = null; // {options, state, askedAt}: not answered yet
  let busy = false;
  let site = null; // the address passkeys work at
  let obstacle = ''; // why this page cannot add one (webauthn.js)

  function byId(id) {
    return document.getElementById(id);
  }

  // Function replacement: with a string, "$&" in a name would be expanded.
  function fill(text, placeholder, value) {
    return text.replace(placeholder, () => value);
  }

  function formatDate(iso) {
    return new Date(iso).toLocaleDateString(DATE_LOCALE, { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function shownName(passkey) {
    return passkey.label || fill(byId('passkeys-list').dataset.unnamed, '{date}', formatDate(passkey.created_at));
  }

  // ── Messages ────────────────────────────────────────────────────────────────

  function show(text, tone) {
    const box = byId('passkey-msg');
    box.textContent = text;
    box.dataset.tone = tone;
    box.classList.remove('hidden');
    return box;
  }

  // The outcome of an action: the box takes the focus, so it is read out.
  function report(text, tone) {
    const box = show(text, tone);
    box.tabIndex = -1; // not in the tab order itself
    box.classList.add('focus:outline-none');
    box.focus();
  }

  // The last outcome goes; why this page cannot add a passkey stays.
  function clearMessage() {
    const box = byId('passkey-msg');
    if (obstacle) show(fill(box.dataset[obstacle], '{address}', site.origin), 'warn');
    else box.classList.add('hidden');
  }

  // One action at a time: further taps are ignored while it runs. The task
  // starts at once, so a device prompt still opens within the tap.
  async function run(task) {
    if (busy) return;
    busy = true;
    clearMessage();
    try {
      await task();
    } finally {
      busy = false;
    }
  }

  // ── List ────────────────────────────────────────────────────────────────────

  function listLine(text) {
    const line = document.createElement('li');
    line.className = 'text-sm text-ink-faint';
    line.textContent = text;
    return line;
  }

  function buildRow(passkey) {
    const list = byId('passkeys-list');
    const row = byId('passkey-row').content.firstElementChild.cloneNode(true);
    const part = (name) => row.querySelector('[data-part="' + name + '"]');
    const name = shownName(passkey);
    const used = passkey.last_used_at
      ? list.dataset.lastUsed + ' ' + formatDate(passkey.last_used_at)
      : list.dataset.neverUsed;
    part('name').id = 'passkey-title-' + passkey.id;
    part('name').textContent = name;
    part('meta').textContent = list.dataset.created + ' ' + formatDate(passkey.created_at) + ' \u00b7 ' + used;
    part('rename').setAttribute('aria-describedby', part('name').id);
    part('remove').setAttribute('aria-describedby', part('name').id);
    part('rename').addEventListener('click', () => openRename(row, name));
    part('remove').addEventListener('click', () => run(() => removePasskey(passkey)));
    // The template's field, under an id of its own in every row.
    const input = row.querySelector('input');
    input.id = 'passkey-field-' + passkey.id;
    row.querySelector('label').htmlFor = input.id;
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') run(() => saveName(row, passkey));
    });
    part('save').addEventListener('click', () => run(() => saveName(row, passkey)));
    part('cancel').addEventListener('click', () => closeRename(row));
    part('edit').addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeRename(row);
    });
    return row;
  }

  async function loadList() {
    const list = byId('passkeys-list');
    let passkeys = null;
    try {
      const res = await window.FM.authFetch(API);
      if (res.status === 401) { window.location.href = '/login'; return; }
      if (res.ok) passkeys = await res.json();
    } catch (_) { /* network error: said in the list */ }
    if (!passkeys) list.replaceChildren(listLine(list.dataset.loadFailed));
    else if (!passkeys.length) list.replaceChildren(listLine(list.dataset.empty));
    else list.replaceChildren(...passkeys.map(buildRow));
    // Once shown it stays: who has just removed the passkey of a lost device
    // still needs it.
    if (passkeys?.length) byId('passkeys-lost').classList.remove('hidden');
  }

  // Tells the password manager that this site has no passkey with that id, so
  // it can drop its copy (not every browser can). Its failure changes nothing.
  function forget(credentialId) {
    if (window.PublicKeyCredential?.signalUnknownCredential) {
      window.PublicKeyCredential
        .signalUnknownCredential({ rpId: site.hostname, credentialId: credentialId })
        .catch(() => {});
    }
  }

  // ── Adding ──────────────────────────────────────────────────────────────────

  function onAdd() {
    if (busy) return;
    if (pending && Date.now() - pending.askedAt < SET_MAX_AGE_MS) {
      run(() => addPasskey(pending));
      return;
    }
    clearMessage();
    byId('passkey-form-status').textContent = '';
    byId('passkey-form').classList.remove('hidden');
    byId('passkey-password').focus();
  }

  // The password leaves its field with the step.
  function closeForm() {
    byId('passkey-password').value = '';
    byId('passkey-form').classList.add('hidden');
  }

  async function submitPassword() {
    const field = byId('passkey-password');
    const status = byId('passkey-form-status');
    status.textContent = '';
    const askedAt = Date.now();
    let res = null;
    let data = null;
    try {
      res = await window.FM.authFetch(API + '/options', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: field.value }),
      });
      data = await res.json();
    } catch (_) { /* network error: reported below */ }
    if (res?.status === 401) { window.location.href = '/login'; return; }
    if (res?.ok && data) {
      pending = { options: data.options, state: data.state, askedAt: askedAt };
      closeForm();
      await addPasskey(pending);
    } else if (res?.status === 409 && data) {
      closeForm();
      await loadList();
      report(fill(byId('passkey-msg').dataset.limit, '{max}', data.max), 'warn');
    } else {
      // data-err-400 / -422 / -429 via getAttribute, else data-err.
      status.textContent = (res && status.getAttribute('data-err-' + res.status)) || status.dataset.err;
      field.focus();
      field.select();
    }
  }

  async function addPasskey(set) {
    const box = show(byId('passkey-msg').dataset.waiting, 'info');
    let credential = null;
    try {
      // No await before this: older Safari versions need the tap.
      credential = await window.FM_passkey.create(set.options);
    } catch (err) {
      if (err.name === 'InvalidStateError') { // the device has one already
        pending = null;
        report(box.dataset.exists, 'info');
      } else {
        report(box.dataset.cancelled, 'info');
      }
      return;
    }
    await savePasskey(set.state, credential);
  }

  async function savePasskey(state, credential) {
    const box = byId('passkey-msg');
    pending = null; // answered now: the next one needs new options
    let res = null;
    let data = null;
    try {
      res = await window.FM.authFetch(API, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ state: state, credential: credential }),
      });
      data = await res.json();
    } catch (_) { /* no answer, or half of one: reported below */ }
    if (res?.status === 401) { // the session ended: nothing was stored
      forget(credential.rawId);
      window.location.href = '/login';
      return;
    }
    if (res?.status === 201 && data) {
      await loadList();
      report(fill(box.dataset.added, '{name}', shownName(data)), 'ok');
    } else if (res && res.status >= 400 && res.status < 500) {
      const code = res.headers.get('X-FileMorph-Error-Code');
      if (res.status === 409) await loadList();
      if (code === 'passkey_exists') {
        report(box.dataset.exists, 'info');
        return;
      }
      forget(credential.rawId); // refused: nothing was stored
      if (code === 'passkey_limit' && data) report(fill(box.dataset.limit, '{max}', data.max), 'warn');
      else report(box.dataset.refused, 'err');
    } else {
      // Unknown whether it was stored, so the password manager is not told.
      report(box.dataset.interrupted, 'err');
    }
  }

  // ── Renaming and removing ───────────────────────────────────────────────────

  function setRenaming(row, renaming) {
    row.querySelector('[data-part="view"]').classList.toggle('hidden', renaming);
    row.querySelector('[data-part="edit"]').classList.toggle('hidden', !renaming);
  }

  function openRename(row, name) {
    if (busy) return;
    clearMessage();
    setRenaming(row, true);
    row.querySelector('[data-part="status"]').textContent = '';
    const input = row.querySelector('input');
    input.value = name;
    input.focus();
    input.select();
  }

  function closeRename(row) {
    if (busy) return;
    setRenaming(row, false);
    row.querySelector('[data-part="rename"]').focus();
  }

  // The server has no such passkey for this session: removed elsewhere since the
  // list was loaded, or another account has signed in since, in another tab.
  async function reportOutdated() {
    await loadList();
    report(byId('passkey-msg').dataset.outdated, 'info');
  }

  async function saveName(row, passkey) {
    const box = byId('passkey-msg');
    const status = row.querySelector('[data-part="status"]');
    const input = row.querySelector('input');
    const label = input.value.trim();
    status.textContent = '';
    if (!label) {
      status.textContent = box.getAttribute('data-err-422');
      input.focus();
      return;
    }
    let res = null;
    let renamed = null;
    try {
      res = await window.FM.authFetch(API + '/' + passkey.id, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: label }),
      });
      renamed = await res.json();
    } catch (_) { /* no answer, or half of one: reported below */ }
    if (res?.status === 401) { window.location.href = '/login'; return; }
    if (res?.ok && renamed) {
      // This row alone: a name being typed in another one stays.
      const fresh = buildRow(renamed);
      row.replaceWith(fresh);
      fresh.querySelector('[data-part="rename"]').focus();
    } else if (res?.status === 404) {
      await reportOutdated();
    } else {
      // data-err-422 / -429 via getAttribute, else data-err.
      status.textContent = (res && box.getAttribute('data-err-' + res.status)) || box.dataset.err;
    }
  }

  async function removePasskey(passkey) {
    const name = shownName(passkey);
    if (!confirm(fill(byId('passkeys-list').dataset.removeConfirm, '{name}', name))) return;
    const box = byId('passkey-msg');
    let res = null;
    try {
      res = await window.FM.authFetch(API + '/' + passkey.id, { method: 'DELETE' });
    } catch (_) { /* network error: reported below */ }
    if (res?.status === 401) { window.location.href = '/login'; return; }
    if (res?.ok) {
      forget(passkey.credential_id);
      await loadList();
      report(fill(box.dataset.removed, '{name}', name), 'ok');
    } else if (res?.status === 404) {
      await reportOutdated();
    } else {
      report(res?.status === 429 ? box.getAttribute('data-err-429') : box.dataset.err, 'err');
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    const addButton = byId('add-passkey-btn');
    site = new URL(addButton.dataset.site);
    obstacle = window.FM_passkey.obstacle(site);
    if (obstacle) addButton.classList.add('hidden');
    clearMessage();
    addButton.setAttribute('aria-describedby', 'passkeys-title');
    addButton.addEventListener('click', onAdd);
    byId('passkey-continue-btn').addEventListener('click', () => run(submitPassword));
    byId('passkey-password').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') run(submitPassword);
    });
    byId('passkey-cancel-btn').addEventListener('click', () => {
      if (busy) return;
      closeForm();
      addButton.focus();
    });
    loadList();
  });
})();
