// SPDX-License-Identifier: AGPL-3.0-or-later
(function () {
  'use strict';

  const ACCESS_KEY = 'fm_access_token';
  const REFRESH_KEY = 'fm_refresh_token';

  // A value for the nav markup: the e-mail address and the texts are not markup.
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  async function _refresh() {
    const rt = localStorage.getItem(REFRESH_KEY);
    if (!rt) return false;
    try {
      const res = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: rt }),
      });
      if (!res.ok) return false;
      const data = await res.json();
      localStorage.setItem(ACCESS_KEY, data.access_token);
      localStorage.setItem(REFRESH_KEY, data.refresh_token);
      return true;
    } catch { return false; }
  }

  async function authFetch(url, opts = {}) {
    const token = localStorage.getItem(ACCESS_KEY);
    if (!token) return new Response('{"detail":"Not authenticated."}', { status: 401 });
    const headers = { ...(opts.headers || {}), Authorization: `Bearer ${token}` };
    let res = await fetch(url, { ...opts, headers });
    if (res.status === 401) {
      const ok = await _refresh();
      if (ok) {
        headers.Authorization = `Bearer ${localStorage.getItem(ACCESS_KEY)}`;
        res = await fetch(url, { ...opts, headers });
      } else {
        localStorage.removeItem(ACCESS_KEY);
        localStorage.removeItem(REFRESH_KEY);
      }
    }
    return res;
  }

  async function getUser() {
    if (!localStorage.getItem(ACCESS_KEY)) return null;
    try {
      const res = await authFetch('/api/v1/auth/me');
      if (!res.ok) return null;
      return await res.json();
    } catch { return null; }
  }

  function logout() {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    // Legacy key older versions stored: every key the app writes goes on logout.
    localStorage.removeItem('filemorph_api_key');
    window.location.href = '/login';
  }

  function _renderNavAuth(user) {
    const desktop = document.getElementById('nav-auth-desktop');
    const mobile = document.getElementById('nav-auth-mobile');
    if (!desktop) return;

    const I18N = window.FM_I18N || {};
    const lDashboard = I18N.dashboard || 'Dashboard';
    const lSignOut = I18N.signOut || 'Sign Out';
    const lSignIn = I18N.signIn || 'Sign In';
    // Comes with the container: absent where the site offers no passkeys.
    const lPasskeys = desktop.dataset.passkeys;
    // Keep dynamic nav links in the user's currently-active locale namespace
    // (matches the server-side ``localized_url(..., current_prefix)`` rule
    // in base.html — clicking from /de/x stays in /de/, from /en/x stays
    // in /en/, from no-prefix stays no-prefix).
    const htmlLang = document.documentElement.lang || '';
    const localePrefix = htmlLang.startsWith('en')
      ? '/en'
      : htmlLang.startsWith('de')
        ? '/de'
        : '';

    if (user) {
      const initial = user.email[0].toUpperCase();
      // The way to the dashboard's passkey card, styled as the Dashboard link of
      // the menu it stands in.
      const passkeysLink = (look) => (lPasskeys
        ? `<a href="${localePrefix}/dashboard#passkeys" data-action="passkeys" class="${look}">${escapeHtml(lPasskeys)}</a>`
        : '');
      // The avatar button is a 44-px target around the 32-px circle; its negative
      // margin keeps the header as tall as with the Sign In link. The panel hangs
      // from the bottom of the group with an 8-px padding as a bridge, so the
      // pointer never crosses a gap on its way from the avatar to the menu.
      desktop.innerHTML = `
        <div class="relative group">
          <button type="button" aria-expanded="false" aria-label="${escapeHtml(user.email)}" class="-m-1.5 flex size-11 items-center justify-center rounded-pill focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"><span aria-hidden="true" class="flex size-8 items-center justify-center rounded-pill bg-brand-dark text-xs font-bold text-ink-strong">${escapeHtml(initial)}</span></button>
          <div class="absolute right-0 top-full z-50 w-52 pt-2 invisible group-hover:visible group-focus-within:visible opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-all">
            <div class="rounded-card border border-hairline-strong bg-surface-raised py-2 shadow-card">
              <div class="border-b border-hairline-strong px-4 py-2">
                <p class="break-all text-xs text-ink-muted">${escapeHtml(user.email)}</p>
                <p class="text-xs capitalize text-brand-light">${escapeHtml(user.tier)}</p>
              </div>
              <a href="${localePrefix}/dashboard" class="block px-4 py-2 text-sm text-ink-soft transition-colors hover:bg-surface-sunken hover:text-ink-strong">${escapeHtml(lDashboard)}</a>
              ${passkeysLink('block px-4 py-2 text-sm text-ink-soft transition-colors hover:bg-surface-sunken hover:text-ink-strong')}
              <button type="button" data-action="signout" class="block w-full px-4 py-2 text-left text-sm text-tone-err transition-colors hover:bg-surface-sunken">${escapeHtml(lSignOut)}</button>
            </div>
          </div>
        </div>`;
      desktop.querySelector('[data-action="signout"]').addEventListener('click', () => window.FM.logout());
      // The panel opens on hover and on keyboard focus (CSS). Escape hides it with
      // focus back on the button (WCAG 1.4.13); leaving the menu resets it.
      const group = desktop.querySelector('.group');
      const avatar = group.querySelector('button');
      const panel = avatar.nextElementSibling;
      const setOpen = (open) => {
        panel.classList.toggle('!invisible', !open);
        panel.classList.toggle('!opacity-0', !open);
        avatar.setAttribute('aria-expanded', open ? 'true' : 'false');
      };
      group.addEventListener('focusin', () => avatar.setAttribute('aria-expanded', panel.classList.contains('!invisible') ? 'false' : 'true'));
      avatar.addEventListener('click', () => setOpen(true));  // reopens after Escape
      group.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { setOpen(false); avatar.focus(); }
      });
      group.addEventListener('focusout', (e) => {
        if (!group.contains(e.relatedTarget)) { panel.classList.remove('!invisible', '!opacity-0'); avatar.setAttribute('aria-expanded', 'false'); }
      });
      group.addEventListener('mouseleave', () => panel.classList.remove('!invisible', '!opacity-0'));
      // On the dashboard the passkey link only scrolls, so it closes the panel
      // itself (the phone menu closes on every link, nav.js). Blur first:
      // focus leaving the group resets what setOpen() sets.
      desktop.querySelector('[data-action="passkeys"]')?.addEventListener('click', (e) => {
        e.currentTarget.blur();
        setOpen(false);
      });
      if (mobile) {
        mobile.innerHTML = `
          <a href="${localePrefix}/dashboard" class="block py-3 text-ink-muted hover:text-ink-strong transition-colors">${escapeHtml(lDashboard)}</a>
          ${passkeysLink('block py-3 text-ink-muted hover:text-ink-strong transition-colors')}
          <button type="button" data-action="signout-mobile" class="block w-full py-3 text-left text-tone-err transition-colors hover:text-ink-strong">${escapeHtml(lSignOut)}</button>`;
        mobile.querySelector('[data-action="signout-mobile"]').addEventListener('click', () => window.FM.logout());
      }
    } else {
      // Same markup as the server-rendered links in base.html (Sign In only;
      // registering is not in the main navigation).
      desktop.innerHTML = `
        <a href="${localePrefix}/login" class="text-sm text-ink-soft hover:text-ink-strong transition-colors">${escapeHtml(lSignIn)}</a>`;
      if (mobile) {
        mobile.innerHTML = `
          <a href="${localePrefix}/login" class="block py-3 text-ink-muted hover:text-ink-strong transition-colors">${escapeHtml(lSignIn)}</a>`;
      }
    }
  }

  async function init() {
    const user = await getUser();
    _renderNavAuth(user);
  }

  window.FM = { authFetch, getUser, logout };
  document.addEventListener('DOMContentLoaded', init);
})();
