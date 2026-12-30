// SPDX-License-Identifier: AGPL-3.0-or-later
// Signing in with a passkey: the button, and the passkey the browser offers in
// the e-mail field's autofill. Loaded after login.js (_t, storeTokens) and
// webauthn.js.
(function () {
  'use strict';

  // The server takes an answer for five minutes after it gave out the options.
  const SET_MAX_AGE_MS = 3 * 60 * 1000;
  const AGE_CHECK_MS = 60 * 1000;
  // A request turned down sooner than this was turned down by the browser, not
  // by a person. After a tap on the button that is reported. The suggestion
  // stays away without a word: asking again would loop.
  const SOONEST_ANSWER_MS = 1000;

  let current = null; // {options, state, askedAt}, not answered yet
  let suggestion = null; // AbortController of the waiting autofill request
  let canSuggest = false;
  let busy = false; // the button's device prompt or a sign-in request is running

  // The text comes from the error box: data-passkey-err, or -429.
  function showPasskeyError(attribute = 'data-passkey-err') {
    const box = document.getElementById('error-msg');
    box.textContent = box.getAttribute(attribute);
    box.classList.remove('hidden');
  }

  function hideError() {
    document.getElementById('error-msg').classList.add('hidden');
  }

  // Cancelled, timed out or stopped by this page: nothing to report.
  function isDismissal(err) {
    return err.name === 'AbortError' || err.name === 'NotAllowedError';
  }

  async function fetchSet() {
    const askedAt = Date.now();
    try {
      const res = await fetch('/api/v1/auth/passkey-login/options', { method: 'POST' });
      if (!res.ok) return null;
      const data = await res.json();
      return { options: data.options, state: data.state, askedAt: askedAt };
    } catch (_) {
      return null; // silent here: the password sign-in does not depend on it
    }
  }

  function isFresh() {
    return current !== null && Date.now() - current.askedAt < SET_MAX_AGE_MS;
  }

  async function renew() {
    const set = await fetchSet();
    if (!set) return;
    current = set;
    suggest();
  }

  // Not while a device dialog holds the focus: a new set stops the request behind it.
  function renewIfOld() {
    if (!busy && !isFresh() && document.hasFocus()) renew();
  }

  function stopSuggestion() {
    if (suggestion) suggestion.abort();
    suggestion = null;
  }

  async function suggest() {
    stopSuggestion();
    if (!canSuggest || !current || busy) return;
    const set = current;
    const controller = new AbortController();
    suggestion = controller;
    const askedAt = Date.now();
    let credential = null;
    try {
      credential = await window.FM_passkey.get(set.options, { mediation: 'conditional', signal: controller.signal });
    } catch (err) {
      if (controller.signal.aborted) return;
      suggestion = null;
      if (Date.now() - askedAt < SOONEST_ANSWER_MS) return;
      if (isDismissal(err)) suggest();
      else showPasskeyError();
      return;
    }
    suggestion = null;
    send(set.state, credential);
  }

  async function useButton() {
    // One sign-in at a time, the password one included.
    if (busy || document.getElementById('login-btn').disabled) return;
    busy = true;
    hideError();
    stopSuggestion();
    // A fresh set goes to the device within this tap: no await before it.
    const set = isFresh() ? current : await fetchSet();
    let credential = null;
    if (set) {
      current = set;
      const askedAt = Date.now();
      try {
        credential = await window.FM_passkey.get(set.options);
      } catch (err) {
        if (!isDismissal(err) || Date.now() - askedAt < SOONEST_ANSWER_MS) showPasskeyError();
      }
    } else {
      showPasskeyError();
    }
    busy = false;
    if (credential) send(set.state, credential);
    else suggest();
  }

  // state: the one this attempt's options came with.
  async function send(state, credential) {
    const loginButton = document.getElementById('login-btn');
    // A password sign-in is running: it wins, and the passkey is offered again.
    if (loginButton.disabled) {
      suggest();
      return;
    }
    const button = document.getElementById('passkey-btn');
    const label = document.getElementById('passkey-btn-label');
    const text = label.textContent;
    busy = true;
    current = null; // answered now: the next attempt needs a new set
    hideError();
    // The password button too: doLogin ignores Enter while it is disabled.
    button.disabled = loginButton.disabled = true;
    label.textContent = _t('signingIn', 'Signing in\u2026');
    let res = null;
    let data = null;
    try {
      res = await fetch('/api/v1/auth/passkey-login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ state: state, credential: credential }),
      });
      if (res.ok) data = await res.json();
    } catch (_) { /* network error: reported below */ }
    // Also before leaving: Back restores this page from the back/forward cache.
    button.disabled = loginButton.disabled = false;
    label.textContent = text;
    busy = false;
    if (data) {
      storeTokens(data);
      window.location.href = '/dashboard';
      return;
    }
    showPasskeyError(res && res.status === 429 ? 'data-passkey-err-429' : undefined);
    renew();
  }

  // Picking the offered passkey with Enter must not send the password form: with
  // no password typed, Enter goes on to that field.
  function onEmailKeydown(e) {
    const password = document.getElementById('password');
    if (e.key === 'Enter' && suggestion && !password.value) {
      e.stopPropagation(); // login.js listens on the document
      password.focus();
    }
  }

  document.addEventListener('DOMContentLoaded', async function () {
    const button = document.getElementById('passkey-btn');
    if (window.FM_passkey.obstacle(new URL(button.dataset.site))) return;
    document.getElementById('passkey-login').classList.remove('hidden');
    button.addEventListener('click', useButton);
    document.getElementById('email').addEventListener('keydown', onEmailKeydown);
    window.addEventListener('focus', renewIfOld);
    setInterval(renewIfOld, AGE_CHECK_MS);
    const credentials = window.PublicKeyCredential;
    canSuggest = Boolean(credentials.isConditionalMediationAvailable) &&
      await credentials.isConditionalMediationAvailable().catch(function () { return false; });
    renew();
  });
})();
