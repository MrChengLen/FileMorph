// SPDX-License-Identifier: AGPL-3.0-or-later
function _t(key, fallback) {
  return (window.FM_I18N && window.FM_I18N[key]) || fallback;
}

// The signed-in session, for either way in: password or passkey.
function storeTokens(data) {
  localStorage.setItem('fm_access_token', data.access_token);
  localStorage.setItem('fm_refresh_token', data.refresh_token);
}

async function doLogin() {
  const btn = document.getElementById('login-btn');
  // Enter again while signing in: one request, not two.
  if (btn.disabled) return;
  const err = document.getElementById('error-msg');
  const email = document.getElementById('email').value.trim();
  const password = document.getElementById('password').value;
  err.classList.add('hidden');
  btn.disabled = true;
  btn.textContent = _t('signingIn', 'Signing in\u2026');
  let res = null;
  try {
    res = await fetch('/api/v1/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (res.ok) {
      const data = await res.json();
      storeTokens(data);
      // Back restores this page from the back/forward cache: a button left
      // disabled there would make the guard above ignore every click and
      // Enter (openBillingPortal resets its button the same way).
      btn.disabled = false;
      btn.textContent = _t('signIn', 'Sign In');
      window.location.href = '/dashboard';
      return;
    }
  } catch (_) { /* network error: reported below */ }
  // The refusal in the page's language, from the error box: data-err-401 /
  // -422 / -429 via getAttribute (dataset.err401 is undefined), else data-err.
  err.textContent = (res && err.getAttribute('data-err-' + res.status)) || err.dataset.err;
  err.classList.remove('hidden');
  btn.disabled = false;
  btn.textContent = _t('signIn', 'Sign In');
}

document.addEventListener('DOMContentLoaded', function () {
  document.getElementById('login-btn').addEventListener('click', doLogin);
  // Enter in a field signs in — not Enter on a link or button (the skip link is
  // the first Tab stop and would send an empty form).
  document.addEventListener('keydown', function (e) { if (e.key === 'Enter' && e.target.matches('input')) doLogin(); });
});
