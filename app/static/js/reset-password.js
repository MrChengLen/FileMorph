// SPDX-License-Identifier: AGPL-3.0-or-later
(function () {
  // The emailed link carries the token in the fragment (#token=…), which the
  // browser never sends to the server. Links mailed before that change use
  // ?token=: accept them and move the token into the fragment. They expire
  // within 7 days of this change going live (October 2026); drop it then.
  function getToken() {
    const fromHash = new URLSearchParams(window.location.hash.slice(1)).get('token');
    if (fromHash) {
      return fromHash;
    }
    const fromQuery = new URLSearchParams(window.location.search).get('token');
    if (fromQuery) {
      window.history.replaceState(null, '', window.location.pathname + '#token=' + encodeURIComponent(fromQuery));
      return fromQuery;
    }
    return '';
  }

  // Texts in the page's language: the checks and the button from FM_I18N.
  function _t(key, fallback) {
    return (window.FM_I18N && window.FM_I18N[key]) || fallback;
  }

  function showError(message) {
    const err = document.getElementById('error-msg');
    err.textContent = message;
    err.classList.remove('hidden');
  }

  function clearError() {
    document.getElementById('error-msg').classList.add('hidden');
  }

  async function doReset(token) {
    const btn = document.getElementById('reset-btn');
    // Enter again while saving: one request, not two (the second would also
    // keep "Updating…" as the label to put back).
    if (btn.disabled) return;
    const err = document.getElementById('error-msg');
    const pw1 = document.getElementById('new-password').value;
    const pw2 = document.getElementById('confirm-password').value;
    clearError();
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
    btn.textContent = _t('updating', 'Updating\u2026');
    let res = null;
    try {
      res = await fetch('/api/v1/auth/reset-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: token, new_password: pw1 }),
      });
    } catch (_) { /* network error: reported below */ }
    if (!res || !res.ok) {
      // The refusal in the page's language, from the error box: data-err-400 /
      // -422 / -429 via getAttribute (dataset.err400 is undefined), else data-err.
      showError((res && err.getAttribute('data-err-' + res.status)) || err.dataset.err);
      btn.disabled = false;
      btn.textContent = label;
      return;
    }
    document.getElementById('form-section').classList.add('hidden');
    const done = document.getElementById('success-msg');
    done.classList.remove('hidden');
    // The form and the button that had focus are gone: focus moves to the
    // message, so screen readers read it out (as on the cancellation page).
    done.tabIndex = -1;
    done.classList.add('focus:outline-none');
    done.focus();
  }

  document.addEventListener('DOMContentLoaded', function () {
    const token = getToken();
    if (!token) {
      document.getElementById('form-section').classList.add('hidden');
      document.getElementById('no-token-msg').classList.remove('hidden');
      return;
    }
    document.getElementById('reset-btn').addEventListener('click', function () { doReset(token); });
    document.addEventListener('keydown', function (e) {
      // Only from a field — Enter on a link or button (skip link) is not a submit.
      if (e.key === 'Enter' && e.target.matches('input')) { doReset(token); }
    });
  });
})();
