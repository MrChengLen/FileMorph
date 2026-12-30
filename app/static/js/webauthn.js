// SPDX-License-Identifier: AGPL-3.0-or-later
// Passkeys (WebAuthn) for the sign-in page and the dashboard: the server's
// options go to the browser, and its answer comes back as the API takes it.
// Binary values travel as base64url text without padding, converted here by
// hand: not every supported browser has parseCreationOptionsFromJSON() and
// toJSON().
(function () {
  'use strict';

  function toBytes(text) {
    const raw = atob(text.replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, function (char) { return char.charCodeAt(0); });
  }

  function toText(buffer) {
    const raw = Array.from(new Uint8Array(buffer), function (byte) { return String.fromCharCode(byte); });
    return btoa(raw.join('')).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function toAnswer(credential, parts) {
    const response = {};
    parts.forEach(function (part) { response[part] = toText(credential.response[part]); });
    return { rawId: toText(credential.rawId), response: response };
  }

  // Why this page cannot use passkeys, as the key of the account page's text
  // about it; '' if it can. site: the one address they work at. The server
  // refuses an answer from any other, even where the browser gives one. The
  // address comes first: a page without https has no PublicKeyCredential
  // either, and there another browser would not help.
  function obstacle(site) {
    if (window.location.origin !== site.origin) return 'wrongAddress';
    return window.PublicKeyCredential ? '' : 'unsupported';
  }

  // Both call navigator.credentials before their first await: older Safari
  // versions allow it only directly in the tap.
  async function create(options) {
    const publicKey = {
      ...options,
      challenge: toBytes(options.challenge),
      user: { ...options.user, id: toBytes(options.user.id) },
      excludeCredentials: options.excludeCredentials.map(function (known) {
        return { ...known, id: toBytes(known.id) };
      }),
    };
    const credential = await navigator.credentials.create({ publicKey: publicKey });
    return toAnswer(credential, ['clientDataJSON', 'attestationObject']);
  }

  // extra: mediation and signal, for the passkey offered in the e-mail field.
  async function get(options, extra) {
    const publicKey = { ...options, challenge: toBytes(options.challenge) };
    const credential = await navigator.credentials.get({ ...extra, publicKey: publicKey });
    return toAnswer(credential, ['clientDataJSON', 'authenticatorData', 'signature', 'userHandle']);
  }

  window.FM_passkey = { obstacle: obstacle, create: create, get: get };
})();
