// SPDX-License-Identifier: AGPL-3.0-or-later
// Its own scope: app.js loads after this file and declares a global
// showError of its own, which would replace this one.
(function () {
  document.addEventListener('DOMContentLoaded', function () {
    document.getElementById('reg-btn').addEventListener('click', doRegister);
    document.getElementById('restart-btn').addEventListener('click', startAgain);
    // Enter in a field registers — not Enter on a link or button (skip link).
    document.addEventListener('keydown', function (e) { if (e.key === 'Enter' && e.target.matches('input')) doRegister(); });
  });

  function _t(key, fallback) {
    return (window.FM_I18N && window.FM_I18N[key]) || fallback;
  }

  function showError(message) {
    const err = document.getElementById('error-msg');
    err.textContent = message;
    err.classList.remove('hidden');
  }

  async function doRegister() {
    const btn = document.getElementById('reg-btn');
    // Enter again while the request runs: one request, not two.
    if (btn.disabled) return;
    const err = document.getElementById('error-msg');
    const field = document.getElementById('email');
    // Where mail is set up the form has no password fields: the emailed link
    // opens the page that sets the password.
    const passwordField = document.getElementById('password');
    const body = { email: field.value.trim() };
    err.classList.add('hidden');
    if (passwordField) {
      const password = passwordField.value;
      if (password.length < 8) { showError(_t('passwordTooShort', 'Password must be at least 8 characters.')); return; }
      if (password !== document.getElementById('password2').value) { showError(_t('passwordsDontMatch', 'Passwords do not match.')); return; }
      body.password = password;
    } else if (!field.reportValidity()) {
      // Empty or malformed: the browser says so at the field (required, type=email).
      return;
    }
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = passwordField ? _t('creatingAccount', 'Creating account\u2026') : _t('sending', 'Sending\u2026');
    let res = null;
    try {
      res = await fetch('/api/v1/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (res.status === 202) {
        btn.disabled = false;
        btn.textContent = label;
        showSent(body.email);
        return;
      }
      if (res.ok) {
        const data = await res.json();
        localStorage.setItem('fm_access_token', data.access_token);
        localStorage.setItem('fm_refresh_token', data.refresh_token);
        // Back restores this page from the back/forward cache: a button left
        // disabled there would make the guard above ignore every click and
        // Enter (openBillingPortal resets its button the same way).
        btn.disabled = false;
        btn.textContent = label;
        window.location.href = '/dashboard';
        return;
      }
    } catch (_) { /* network error: reported below */ }
    // The refusal in the page's language, from the error box: data-err-409 /
    // -422 / -429 via getAttribute (dataset.err409 is undefined), else data-err.
    showError((res && err.getAttribute('data-err-' + res.status)) || err.dataset.err);
    btn.disabled = false;
    btn.textContent = label;
  }

  // The same answer for every address: the email says what comes next.
  function showSent(address) {
    document.getElementById('form-section').classList.add('hidden');
    document.getElementById('sent-to').textContent = address;
    document.getElementById('restart-btn').classList.remove('hidden');
    const done = document.getElementById('success-msg');
    done.classList.remove('hidden');
    // The form and the button that had focus are gone: focus moves to the
    // message, so screen readers read it out (as on the forgot-password page).
    done.tabIndex = -1;
    done.classList.add('focus:outline-none');
    done.focus();
  }

  // A typo in the address: back to the form, with the address to correct.
  function startAgain() {
    document.getElementById('success-msg').classList.add('hidden');
    document.getElementById('restart-btn').classList.add('hidden');
    document.getElementById('form-section').classList.remove('hidden');
    const field = document.getElementById('email');
    field.focus();
    field.select();
  }
})();
