// SPDX-License-Identifier: AGPL-3.0-or-later
document.addEventListener('DOMContentLoaded', function () {
  document.getElementById('reg-btn').addEventListener('click', doRegister);
  // Enter in a field registers — not Enter on a link or button (skip link).
  document.addEventListener('keydown', function (e) { if (e.key === 'Enter' && e.target.matches('input')) doRegister(); });
});

function _t(key, fallback) {
  return (window.FM_I18N && window.FM_I18N[key]) || fallback;
}

async function doRegister() {
  const btn = document.getElementById('reg-btn');
  // Enter again while the account is created: one request, not two.
  if (btn.disabled) return;
  const err = document.getElementById('error-msg');
  const email = document.getElementById('email').value.trim();
  const password = document.getElementById('password').value;
  const password2 = document.getElementById('password2').value;
  err.classList.add('hidden');
  if (password.length < 8) { err.textContent = _t('passwordTooShort', 'Password must be at least 8 characters.'); err.classList.remove('hidden'); return; }
  if (password !== password2) { err.textContent = _t('passwordsDontMatch', 'Passwords do not match.'); err.classList.remove('hidden'); return; }
  btn.disabled = true;
  btn.textContent = _t('creatingAccount', 'Creating account\u2026');
  let res = null;
  try {
    res = await fetch('/api/v1/auth/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (res.ok) {
      const data = await res.json();
      localStorage.setItem('fm_access_token', data.access_token);
      localStorage.setItem('fm_refresh_token', data.refresh_token);
      // Back restores this page from the back/forward cache: a button left
      // disabled there would make the guard above ignore every click and
      // Enter (openBillingPortal resets its button the same way).
      btn.disabled = false;
      btn.textContent = _t('createAccount', 'Create Account');
      window.location.href = '/dashboard';
      return;
    }
  } catch (_) { /* network error: reported below */ }
  // The refusal in the page's language, from the error box: data-err-409 /
  // -422 / -429 via getAttribute (dataset.err409 is undefined), else data-err.
  err.textContent = (res && err.getAttribute('data-err-' + res.status)) || err.dataset.err;
  err.classList.remove('hidden');
  btn.disabled = false;
  btn.textContent = _t('createAccount', 'Create Account');
}
