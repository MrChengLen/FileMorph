// SPDX-License-Identifier: AGPL-3.0-or-later
(function () {
  // The emailed link carries the token in the fragment (#token=…), which the
  // browser never sends to the server.
  function getToken() {
    return new URLSearchParams(window.location.hash.slice(1)).get('token') || '';
  }

  // An address as the server signs it into the link: one "@", no spaces,
  // at most 254 characters (the longest an address can be).
  const ADDRESS_SHAPE = /^[^\s@]+@[^\s@]+$/;
  const MAX_ADDRESS_LENGTH = 254;

  // The address the account is for. The token's payload is signed, not
  // secret: whoever holds the link can read it. '' when it cannot be read,
  // or when it is no address: the page reads it without checking the
  // signature, so a made-up link would put its own text on the page.
  function tokenAddress(token) {
    try {
      const part = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
      const bytes = Uint8Array.from(atob(part), function (c) { return c.charCodeAt(0); });
      const claims = JSON.parse(new TextDecoder().decode(bytes));
      const address = typeof claims.eml === 'string' ? claims.eml : '';
      return address.length <= MAX_ADDRESS_LENGTH && ADDRESS_SHAPE.test(address) ? address : '';
    } catch (_) {
      return '';
    }
  }

  // Texts in the page's language: the checks and the button from FM_I18N.
  function _t(key, fallback) {
    return (window.FM_I18N && window.FM_I18N[key]) || fallback;
  }

  // The link is missing, cut short or refused (400: invalid or past its 24
  // hours): no account to create, so the way to a new link instead of the form.
  function showNewLinkNotice() {
    document.getElementById('form-section').classList.add('hidden');
    const notice = document.getElementById('no-token-msg');
    notice.classList.remove('hidden');
    return notice;
  }

  function showError(message) {
    const err = document.getElementById('error-msg');
    err.textContent = message;
    err.classList.remove('hidden');
  }

  async function doComplete(token) {
    const btn = document.getElementById('complete-btn');
    // Enter again while the account is created: one request, not two.
    if (btn.disabled) return;
    const err = document.getElementById('error-msg');
    const pw1 = document.getElementById('new-password').value;
    const pw2 = document.getElementById('confirm-password').value;
    err.classList.add('hidden');
    if (pw1.length < 8) {
      showError(_t('passwordTooShort', 'Password must be at least 8 characters.'));
      return;
    }
    if (pw1 !== pw2) {
      showError(_t('passwordsDontMatch', 'Passwords do not match.'));
      return;
    }
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = _t('creatingAccount', 'Creating account\u2026');
    let res = null;
    try {
      res = await fetch('/api/v1/auth/complete-registration', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: token, password: pw1 }),
      });
      if (res.ok) {
        const data = await res.json();
        localStorage.setItem('fm_access_token', data.access_token);
        localStorage.setItem('fm_refresh_token', data.refresh_token);
        // Back restores this page from the back/forward cache: a button left
        // disabled there would make the guard above ignore every click.
        btn.disabled = false;
        btn.textContent = label;
        window.location.href = '/dashboard';
        return;
      }
    } catch (_) { /* network error: reported below */ }
    btn.disabled = false;
    btn.textContent = label;
    if (res && res.status === 400) {
      // The form and the button that had focus are gone: focus moves to the
      // notice, so screen readers read it out (as on the password reset page).
      const notice = showNewLinkNotice();
      notice.tabIndex = -1;
      notice.classList.add('focus:outline-none');
      notice.focus();
      return;
    }
    // Any other refusal in the page's language, from the error box:
    // data-err-409 / -422 / -429 via getAttribute (dataset.err409 is
    // undefined), else data-err.
    showError((res && err.getAttribute('data-err-' + res.status)) || err.dataset.err);
  }

  document.addEventListener('DOMContentLoaded', function () {
    const token = getToken();
    // No token, or one cut short (a mail client that broke the link).
    const address = token ? tokenAddress(token) : '';
    if (!address) {
      showNewLinkNotice();
      return;
    }
    document.getElementById('signup-email').textContent = address;
    document.getElementById('signup-username').value = address;
    document.getElementById('complete-btn').addEventListener('click', function () { doComplete(token); });
    document.addEventListener('keydown', function (e) {
      // Only from a field — Enter on a link or button (skip link) is not a submit.
      if (e.key === 'Enter' && e.target.matches('input')) { doComplete(token); }
    });
  });
})();
