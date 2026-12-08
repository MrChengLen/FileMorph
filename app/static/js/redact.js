// SPDX-License-Identifier: AGPL-3.0-or-later
// PII redaction tool (/redact). Two-phase: detect (free, anonymous-OK) → apply
// (paid). CSP-safe: no inline handlers — everything wired via addEventListener.
// Auth mirrors app.js: plain fetch with optional X-API-Key + Bearer headers, so
// it works anonymously and resolves a logged-in user's tier server-side.
(function () {
  'use strict';

  const root = document.getElementById('redact-tool');
  if (!root) return;

  const body = document.body;
  const UPLOAD_BASE = (body && body.dataset.apiBase) || '';
  const CREDIT_COST = root.dataset.creditCost || '1';
  const ELIGIBLE = (body && body.dataset.aiEligible || '')
    .split(',').map((s) => s.trim()).filter(Boolean);
  const I18N = window.FM_I18N || {};

  let selectedFile = null;
  let selectedMode = 'replace';

  const $ = (id) => document.getElementById(id);
  const show = (el) => el && el.classList.remove('hidden');
  const hide = (el) => el && el.classList.add('hidden');

  // Translate with {count}/{n} token substitution.
  function t(key, fallback, vars) {
    let s = I18N[key] || fallback;
    if (vars) for (const k in vars) s = s.replace('{' + k + '}', vars[k]);
    return s;
  }

  function entityLabel(type) {
    return I18N['redactEntity' + type] || type;
  }

  // Mask the value for on-screen display (the redaction itself is server-side).
  function maskValue(v) {
    if (!v) return '';
    return v.length > 6 ? v.slice(0, 3) + '***' + v.slice(-3) : '***';
  }

  function authHeaders() {
    const h = {};
    const key = localStorage.getItem('filemorph_api_key');
    if (key) h['X-API-Key'] = key;
    const token = localStorage.getItem('fm_access_token');
    if (token) h['Authorization'] = 'Bearer ' + token;
    return h;
  }

  function showError(msg) {
    window.FM_announce && window.FM_announce('');
    hide($('redact-progress'));
    $('redact-error-text').textContent = msg;
    show($('redact-error'));
  }

  // The server's code first (app/api/routes/ai.py, app/core/concurrency.py),
  // the limit in the body as max_size_mb, then the HTTP status. Anything else
  // gets the general text: the server's English detail never reaches the page.
  function errorFromResponse(res, data) {
    const code = res.headers.get('X-FileMorph-Error-Code');
    if (code === 'ai_unavailable') return t('redactUnavailable', 'Redaction is not available on this deployment.');
    if (code === 'ai_plan_required') return t('redactPaidBody', "You've seen the findings above. Redacting and downloading the file requires a Pro or Business plan.");
    if (code === 'ai_credits_exhausted') return t('redactInsufficientCredits', 'Out of redaction credits — upgrade your plan or wait for the monthly reset.');
    if (code === 'redaction_verification_failed') return t('redactVerifyFailed', 'Redaction could not be verified — no file was produced. Please try again.');
    if (code === 'unsupported_format') return t('redactUnsupported', 'Unsupported file. Supported: TXT, DOCX, XLSX.');
    if (code === 'document_unreadable') {
      return t('redactDocumentUnreadable', 'Could not read the document — it may be damaged or not a real Office file. Open it in Word or Excel, save it again and try again.');
    }
    if (code === 'file_type_not_permitted') {
      return t('errorFileTypeNotPermitted', 'File type not permitted. This file starts like a program or script, whatever its name says. Choose a file in one of the supported formats.');
    }
    if (code === 'input_too_large') {
      return t('errorInputTooLarge', 'File too large: at most {max_size_mb} MB per file. Use a smaller file or self-host FileMorph — there you set the limits.', data);
    }
    if (code === 'request_too_large' && data && data.max_size_mb) {
      return t('errorRequestTooLarge', 'File too large: this server takes at most {max} MB per upload. Use a smaller file or self-host FileMorph — there you set the limits.', { max: data.max_size_mb });
    }
    if (code === 'output_cap_exceeded') {
      return t('redactOutputTooLarge', 'The redacted file would be larger than your plan allows. Split the document into smaller files and redact each one.');
    }
    if (code === 'server_busy') {
      return t('errorServerBusy', 'FileMorph is at capacity. The request was not processed; retry in a few seconds.');
    }
    if (res.status === 401) return t('errorInvalidApiKey', 'Invalid API key. Check your key and try again.');
    if (res.status === 429) return t('errorTooManyRequests', 'Too many requests. Please wait a moment and try again.');
    return t('redactError', 'Redaction failed. Please try again.');
  }

  // ── file selection ────────────────────────────────────────────────────────
  function setFile(file) {
    selectedFile = file;
    $('redact-filename').textContent = file.name;
    hide($('redact-idle'));
    show($('redact-selected'));
    // back to a clean step-1 state if a previous run is on screen
    hide($('redact-findings'));
    hide($('redact-result'));
    hide($('redact-error'));
  }

  function clearFile() {
    selectedFile = null;
    $('redact-file').value = '';
    show($('redact-idle'));
    hide($('redact-selected'));
  }

  function wireDropzone() {
    const dz = $('redact-drop');
    const input = $('redact-file');
    dz.addEventListener('click', () => input.click());
    dz.addEventListener('keydown', (e) => {
      // Only the field itself opens the picker; Enter or Space on "Clear"
      // inside it belongs to that button.
      if (e.target !== dz) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); }
    });
    // The drop field (_components/dropzone.html) highlights itself while
    // data-dragging is set.
    dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.dataset.dragging = ''; });
    dz.addEventListener('dragleave', () => { delete dz.dataset.dragging; });
    dz.addEventListener('drop', (e) => {
      e.preventDefault();
      delete dz.dataset.dragging;
      if (e.dataTransfer.files && e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]);
    });
    input.addEventListener('change', () => { if (input.files[0]) setFile(input.files[0]); });
    $('redact-clear').addEventListener('click', (e) => { e.stopPropagation(); clearFile(); });
  }

  function wireMode() {
    const group = $('redact-mode');
    group.querySelectorAll('button[data-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectedMode = btn.dataset.mode;
        // Segmented control: the look follows aria-pressed.
        group.querySelectorAll('button[data-mode]').forEach((b) => {
          b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
        });
      });
    });
  }

  // ── phase 1: detect ─────────────────────────────────────────────────────────
  async function scan() {
    if (!selectedFile) { showError(t('redactNoFindings', 'Select a file first.')); return; }
    hide($('redact-error'));
    hide($('redact-findings'));
    $('redact-progress-text').textContent = t('redactScanning', 'Scanning…');
    show($('redact-progress'));
    window.FM_announce && window.FM_announce($('redact-progress-text').textContent);

    const fd = new FormData();
    fd.append('file', selectedFile);
    try {
      const res = await fetch(UPLOAD_BASE + '/api/v1/ai/redact/detect', {
        method: 'POST', headers: authHeaders(), body: fd,
      });
      let data = {};
      try { data = await res.json(); } catch (_) { /* non-JSON */ }
      hide($('redact-progress'));
      if (!res.ok) { showError(errorFromResponse(res, data)); return; }
      renderFindings(data);
    } catch (_) {
      showError(t('redactError', 'Redaction failed. Please try again.'));
    }
  }

  function renderFindings(data) {
    const list = $('redact-findings-list');
    list.innerHTML = '';
    const findings = data.findings || [];
    $('redact-findings-count').textContent = findings.length
      ? t('redactFindings', '{count} item(s) found', { count: findings.length })
      : t('redactNoFindings', 'No PII detected in this file.');
    window.FM_announce && window.FM_announce($('redact-findings-count').textContent);

    let hasPhone = false;
    findings.forEach((f) => {
      if (f.entity_type === 'PHONE') hasPhone = true;
      const row = document.createElement('div');
      row.className = 'flex justify-between gap-2 border-b border-hairline py-1.5';
      const conf = Math.round((f.confidence || 0) * 100);
      // textContent (not innerHTML) for every value: f.value comes from the
      // user's uploaded file, so it must never be interpolated as HTML.
      const left = document.createElement('span');
      left.className = 'flex min-w-0 flex-wrap gap-x-1';
      const typeSpan = document.createElement('span');
      typeSpan.className = 'text-ink';
      typeSpan.textContent = entityLabel(f.entity_type);
      const valSpan = document.createElement('span');
      valSpan.className = 'text-ink-faint';
      valSpan.textContent = maskValue(f.value);
      left.appendChild(typeSpan);
      left.appendChild(valSpan);
      const right = document.createElement('span');
      right.className = conf < 90 ? 'shrink-0 text-tone-warn' : 'shrink-0 text-ink-faint';
      right.textContent = `${f.location} · ${conf}%`;
      row.appendChild(left);
      row.appendChild(right);
      list.appendChild(row);
    });

    const phoneNote = $('redact-phone-note');
    if (hasPhone) { phoneNote.textContent = t('redactPhoneReview', 'Phone numbers are lower-confidence — review before redacting.'); show(phoneNote); }
    else hide(phoneNote);

    let cost = t('redactCreditCost', 'Costs {n} credit per file', { n: CREDIT_COST });
    if (data.credits_remaining !== null && data.credits_remaining !== undefined) {
      cost += ' · ' + t('redactCreditsRemaining', '{n} credits remaining', { n: data.credits_remaining });
    }
    $('redact-cost').textContent = findings.length ? cost : '';

    show($('redact-findings'));
    gateApply();
  }

  // Decide apply button vs. paid-gate panel based on the logged-in user's tier.
  // The server still enforces 403/402 — this is just to avoid a cold wall.
  async function gateApply() {
    const applyBtn = $('redact-apply-btn');
    const gate = $('redact-paid-gate');
    let user = null;
    if (window.FM && window.FM.getUser) { try { user = await window.FM.getUser(); } catch (_) { /* anon */ } }
    const allowed = user && ELIGIBLE.includes(user.tier);
    if (allowed) { show(applyBtn); hide(gate); }
    else {
      hide(applyBtn);
      $('redact-paid-title').textContent = t('redactPaidTitle', 'Downloading the redacted file needs a paid plan');
      $('redact-paid-body').textContent = t('redactPaidBody', "You've seen the findings above. Redacting and downloading the file requires a Pro or Business plan.");
      show(gate);
    }
  }

  // ── phase 2: apply ──────────────────────────────────────────────────────────
  // The server's name for the result (app/api/routes/ai.py), for a response
  // that names no file: <name>.redacted.<ext>, .txt for every text input.
  function resultSuffix(sourceName) {
    const ext = sourceName.split('.').pop().toLowerCase();
    return '.redacted.' + (ext === 'docx' || ext === 'xlsx' ? ext : 'txt');
  }

  async function apply() {
    if (!selectedFile) return;
    const sourceName = selectedFile.name;
    hide($('redact-error'));
    $('redact-progress-text').textContent = t('redactApplying', 'Redacting…');
    show($('redact-progress'));
    window.FM_announce && window.FM_announce($('redact-progress-text').textContent);

    const fd = new FormData();
    fd.append('file', selectedFile);
    fd.append('mode', selectedMode);
    try {
      const res = await fetch(UPLOAD_BASE + '/api/v1/ai/redact/apply', {
        method: 'POST', headers: authHeaders(), body: fd,
      });
      hide($('redact-progress'));
      if (!res.ok) {
        let data = {};
        try { data = await res.json(); } catch (_) { /* binary/no body */ }
        showError(errorFromResponse(res, data));
        return;
      }
      const blob = await res.blob();
      const name = FM_downloadName(res, FM_resultName(sourceName, resultSuffix(sourceName)));
      const link = $('redact-download');
      if (link.href && link.href.startsWith('blob:')) URL.revokeObjectURL(link.href);
      link.href = URL.createObjectURL(blob);
      link.download = name;
      const n = res.headers.get('X-FileMorph-AI-Entities-Redacted') || '0';
      const left = res.headers.get('X-FileMorph-AI-Credits-Remaining');
      let summary = t('redactRedacted', '{count} item(s) redacted', { count: n });
      if (left !== null && left !== '') summary += ' · ' + t('redactCreditsRemaining', '{n} credits remaining', { n: left });
      $('redact-result-summary').textContent = summary;
      hide($('redact-findings'));
      show($('redact-result'));
      window.FM_announce && window.FM_announce($('redact-result').innerText);
    } catch (_) {
      showError(t('redactError', 'Redaction failed. Please try again.'));
    }
  }

  function restart() {
    clearFile();
    hide($('redact-result'));
    hide($('redact-findings'));
    hide($('redact-error'));
    show($('redact-step-upload'));
  }

  wireDropzone();
  wireMode();
  $('redact-scan-btn').addEventListener('click', scan);
  $('redact-apply-btn').addEventListener('click', apply);
  $('redact-restart').addEventListener('click', restart);
})();
