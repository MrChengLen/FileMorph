/* FileMorph — UI logic */

// Heavy upload POSTs (convert/compress, single + batch) may route through a
// separate base URL when the main site sits behind a proxy that caps request
// bodies. Wired from `<body data-api-base>`, which the server fills from the
// `API_BASE_URL` env var. Empty string keeps uploads same-origin — which is
// the only path the test harness ever exercises. All other fetches (formats,
// auth, billing) stay same-origin regardless.
const UPLOAD_BASE = (document.body && document.body.dataset.apiBase) || '';

let supportedConversions = {};
let currentMode = 'convert';
let compressMode = 'quality'; // 'quality' | 'target' — only meaningful in compress mode
let selectedFiles = [];
// Pages pre-set to one target (/convert/<src>-to-<tgt>, /convert/video-to-gif)
// put it on #drop-zone's data-preset-target; we pre-select it once the target
// list is populated, for every file of a batch too. Empty on the homepage
// unless a "#convert=" link pre-sets it (applyHashPreset).
// See app/templates/partials/convert_tool.html.
let presetTarget = '';
// The source format a preset expects: a pair page's data-preset-source, or
// the one a "#convert=<src>-to-<tgt>" link names (applyHashPreset). Empty
// when the page has no preset or only a target (/convert/video-to-gif).
let presetSource = '';
// True while a "#convert=" link pre-sets the homepage converter.
let hashPresetActive = false;

// Mirrors TARGET_SIZE_FORMATS in app/compressors/image.py — a parity test pins this.
const TARGET_SIZE_FORMATS = ['jpg', 'jpeg', 'webp', 'avif'];

// Upsell link (Upsell-Regeln, docs-internal/ia-navigation-konzept.md): only
// next to the quota-error codes below, only when pricing_enabled —
// #convert-error-upsell then doesn't exist in the DOM at all on a self-host
// build without a pricing surface, hence the null-guard.
const UPSELL_ERROR_CODES = ['input_too_large', 'output_cap_exceeded', 'target_size_exceeds_cap', 'batch_too_large'];

function setConvertErrorUpsell(visible) {
  const link = document.getElementById('convert-error-upsell');
  if (!link) return;
  link.classList.toggle('hidden', !visible);
}

// ── Initialisation ────────────────────────────────────────────────────────────

async function init() {
  try {
    const res = await fetch('/api/v1/formats');
    if (res.ok) {
      const data = await res.json();
      supportedConversions = data.conversions || {};
    }
  } catch (_) {
    // Fall through — format list will be empty, user sees generic message
  }
}

const formatsLoaded = init();

document.addEventListener('DOMContentLoaded', () => {
  const btnConvert = document.getElementById('btn-mode-convert');
  const btnCompress = document.getElementById('btn-mode-compress');
  if (btnConvert) btnConvert.addEventListener('click', () => setMode('convert'));
  if (btnCompress) btnCompress.addEventListener('click', () => setMode('compress'));

  const dz = document.getElementById('drop-zone');
  if (dz) {
    presetTarget = (dz.dataset.presetTarget || '').trim().toLowerCase();
    presetSource = (dz.dataset.presetSource || '').trim().toLowerCase();
    dz.addEventListener('click', () => document.getElementById('file-input').click());
    dz.addEventListener('keydown', e => {
      // Only the field itself opens the picker: Enter or Space on a control
      // inside it ("Clear all", a row's ✕ or target select) is that control's.
      if (e.target !== dz) return;
      if (e.key === 'Enter' || e.key === ' ') document.getElementById('file-input').click();
    });
    dz.addEventListener('dragover', handleDragOver);
    dz.addEventListener('dragleave', handleDragLeave);
    dz.addEventListener('drop', handleDrop);

    // /compress (IA rework PR 4) preselects Compress mode via data-preset-mode
    // — same data-attribute pattern as data-preset-source/-target above.
    // Every other page renders an empty attribute, so this is a no-op there.
    const presetMode = (dz.dataset.presetMode || '').trim().toLowerCase();
    // Guarded: pair pages omit the mode buttons entirely — an unguarded
    // setMode would TypeError and abort the whole init handler.
    if (presetMode === 'compress' && document.getElementById('btn-mode-compress')) setMode('compress');

    // A "#convert=<src>-to-<tgt>" link from /formats pre-sets the converter
    // once the format list is in; a page with a preset of its own keeps it.
    // A later fragment change applies only while no file is chosen, so it
    // can't switch the target of a file already picked. /compress, which
    // pre-sets a mode, takes no conversion preset.
    if (!presetTarget && !presetMode) {
      formatsLoaded.then(applyHashPreset);
      window.addEventListener('hashchange', () => { if (!selectedFiles.length) applyHashPreset(); });
    }
  }

  const fileInput = document.getElementById('file-input');
  if (fileInput) fileInput.addEventListener('change', handleFileSelect);

  const clearBtn = document.getElementById('clear-file-btn');
  if (clearBtn) clearBtn.addEventListener('click', clearAllFiles);

  const qualitySlider = document.getElementById('quality-slider');
  if (qualitySlider) qualitySlider.addEventListener('input', e => {
    document.getElementById('quality-label').textContent = e.target.value + '%';
    scheduleSizeEstimate();
  });

  const cmodeQuality = document.getElementById('cmode-quality');
  const cmodeTarget = document.getElementById('cmode-target');
  if (cmodeQuality) cmodeQuality.addEventListener('click', () => setCompressMode('quality'));
  if (cmodeTarget) cmodeTarget.addEventListener('click', () => setCompressMode('target'));

  const targetSizeInput = document.getElementById('target-size-input');
  if (targetSizeInput) targetSizeInput.addEventListener('input', () => {
    hideError();
    updateTargetSizeLabel();
  });

  const targetSelect = document.getElementById('target-format');
  if (targetSelect) targetSelect.addEventListener('change', () => {
    hideError();
    updateFormatWarning();
  });

  // PNG/TIFF note in compress mode (showLosslessNote): convert the one file to
  // WebP instead, which keeps transparency.
  const toWebp = document.getElementById('lossless-to-webp');
  if (toWebp) toWebp.addEventListener('click', () => {
    setMode('convert');
    const sel = document.getElementById('target-format');
    if (sel && Array.from(sel.options).some(o => o.value === 'webp')) {
      sel.value = 'webp';
      updateFormatWarning();
      sel.focus(); // the button is gone now; keep the keyboard on the choice
    }
  });

  const suggestBtn = document.getElementById('format-warning-suggest');
  if (suggestBtn) suggestBtn.addEventListener('click', () => {
    const alt = suggestBtn.dataset.target;
    const sel = document.getElementById('target-format');
    if (alt && sel) {
      sel.value = alt;
      updateFormatWarning();
    }
  });

  const convertBtn = document.getElementById('convert-btn');
  if (convertBtn) convertBtn.addEventListener('click', submitForm);
});

// ── Mode toggle ───────────────────────────────────────────────────────────────

function setMode(mode) {
  currentMode = mode;
  const btnConvert = document.getElementById('btn-mode-convert');
  const btnCompress = document.getElementById('btn-mode-compress');
  const convertBtn = document.getElementById('convert-btn');

  // The segmented control (_components/segmented.html) styles itself from
  // aria-pressed: setting the attribute is the whole switch.
  btnConvert.setAttribute('aria-pressed', mode === 'convert' ? 'true' : 'false');
  btnCompress.setAttribute('aria-pressed', mode === 'compress' ? 'true' : 'false');

  convertBtn.textContent = mode === 'convert'
    ? ((window.FM_I18N && window.FM_I18N.convert) || 'Convert')
    : ((window.FM_I18N && window.FM_I18N.compress) || 'Compress');

  if (mode !== 'compress') {
    compressMode = 'quality';
  }

  // Drop-zone help text differs per mode: convert covers all source formats,
  // compress only covers the image/video formats listed under `compression`
  // in /api/v1/formats. The server rejects mismatches anyway, but showing
  // the right list up-front keeps users from uploading e.g. an MP3 only to
  // see a 422.
  const supConv = document.getElementById('supported-convert');
  const supComp = document.getElementById('supported-compress');
  if (supConv && supComp) {
    supConv.classList.toggle('hidden', mode !== 'convert');
    supComp.classList.toggle('hidden', mode !== 'compress');
  }

  updateConvertOptionsVisibility();
  renderFileList();
  // A preset's notice belongs to convert mode: re-check it for the file.
  resetPresetUi();
  if (mode === 'convert' && selectedFiles.length === 1) updateTargetFormats(selectedFiles[0].name);
  updateQualityVisibility();
  updateFormatWarning();
  resetResultState();
}

function setCompressMode(mode) {
  compressMode = mode;
  syncCompressModeButtons();
  updateQualityVisibility();
}

function syncCompressModeButtons() {
  const qBtn = document.getElementById('cmode-quality');
  const tBtn = document.getElementById('cmode-target');
  if (!qBtn || !tBtn) return;
  const isQuality = compressMode === 'quality';
  // Segmented control: the look follows aria-pressed.
  qBtn.setAttribute('aria-pressed', isQuality ? 'true' : 'false');
  tBtn.setAttribute('aria-pressed', isQuality ? 'false' : 'true');
}

function updateTargetSizeLabel() {
  const input = document.getElementById('target-size-input');
  const label = document.getElementById('target-size-label');
  if (!input || !label) return;
  const mb = parseFloat(input.value || '0');
  label.textContent = isFinite(mb) && mb > 0 ? `${formatDecimal(mb, 2)} MB` : '—';
}

// The standalone target-format dropdown drives the single-file flow. In
// batch convert mode we render a per-row dropdown inside each file entry
// instead, so this whole block goes away — each row carries its own target.
function updateConvertOptionsVisibility() {
  const opts = document.getElementById('convert-options');
  if (!opts) return;
  const isBatch = selectedFiles.length > 1;
  const showStandalone = currentMode === 'convert' && !isBatch;
  opts.classList.toggle('hidden', !showStandalone);
}

// ── File selection ────────────────────────────────────────────────────────────

function handleFileSelect(event) {
  const files = Array.from(event.target.files || []);
  if (files.length) setFiles(files);
}

// The drop field (_components/dropzone.html) highlights itself while
// data-dragging is set; no class juggling.
function handleDragOver(event) {
  event.preventDefault();
  document.getElementById('drop-zone').dataset.dragging = '';
}

function handleDragLeave(event) {
  delete document.getElementById('drop-zone').dataset.dragging;
}

function handleDrop(event) {
  event.preventDefault();
  delete document.getElementById('drop-zone').dataset.dragging;
  const files = Array.from(event.dataTransfer.files || []);
  if (files.length) setFiles(files);
}

function setFiles(files) {
  selectedFiles = files;
  resetPresetUi();

  document.getElementById('drop-idle').classList.add('hidden');
  document.getElementById('drop-selected').classList.remove('hidden');
  setQuickActionsVisible(false);
  renderFileList();

  // Single-file flow: populate the standalone dropdown from the first file's
  // extension. Batch flow draws a per-row dropdown inside each row instead
  // (see renderFileList) and hides the standalone block.
  updateConvertOptionsVisibility();
  if (selectedFiles.length === 1) {
    updateTargetFormats(selectedFiles[0].name);
  }
  updateQualityVisibility();
  updateFormatWarning();
  resetResultState();
}

function renderFileList() {
  const list = document.getElementById('selected-files-list');
  const count = document.getElementById('selected-count');
  const isBatch = selectedFiles.length > 1;
  if (list) {
    list.innerHTML = '';
    selectedFiles.forEach((file, idx) => {
      // On a phone the name gets its own line (in one row with a target
      // select and the remove button it kept 5–95 px at 320–390 px); from
      // 640 px everything shares one line again.
      const row = document.createElement('div');
      row.className = 'flex flex-wrap items-center gap-x-2 gap-y-1 text-sm';

      const name = document.createElement('span');
      name.className = 'min-w-0 basis-full truncate text-ink-strong sm:basis-0 sm:flex-1';
      name.textContent = file.name;

      const size = document.createElement('span');
      size.className = 'text-xs text-ink-faint shrink-0';
      size.textContent = formatBytes(file.size);

      // Batch convert: each file picks its own target — mixed-format
      // uploads (e.g. JPG + PNG) can't share one dropdown.
      let perRowSelect = null;
      if (isBatch && currentMode === 'convert') {
        perRowSelect = document.createElement('select');
        // The control recipe of the page's other inputs (text_input macro);
        // fills the second line on a phone.
        perRowSelect.className =
          'per-row-target min-w-0 flex-1 sm:flex-none bg-surface-sunken border border-hairline rounded-control px-2 py-1.5 text-base sm:text-sm text-ink focus:outline-none focus:ring-2 focus:ring-brand focus:border-brand transition-colors';
        perRowSelect.setAttribute('aria-label', i18nText('ariaTargetFormatFor', 'Target format for {name}', { name: file.name }));
        const ext = getExtension(file.name);
        const targets = supportedConversions[ext] || [];
        if (targets.length === 0) {
          const opt = document.createElement('option');
          opt.value = '';
          opt.textContent = i18nText('noTargetsOption', '— no targets —');
          perRowSelect.appendChild(opt);
          perRowSelect.disabled = true;
          row.classList.add('opacity-60');
        } else {
          targets.forEach(fmt => {
            const opt = document.createElement('option');
            opt.value = fmt;
            opt.textContent = fmt.toUpperCase();
            perRowSelect.appendChild(opt);
          });
          // A page pre-set to a target (pair pages, /convert/video-to-gif)
          // keeps that target for every file of a batch, as for a single file.
          // A file that can't reach it asks for a target instead of getting
          // another one silently.
          if (presetTarget && targets.includes(presetTarget)) {
            perRowSelect.value = presetTarget;
          } else if (presetTarget) {
            perRowSelect.insertBefore(choosePlaceholder(), perRowSelect.firstChild);
            perRowSelect.value = '';
          }
        }
        perRowSelect.addEventListener('change', hideError);
        // Row lives inside #drop-zone — without stopPropagation, a click on
        // the select bubbles up and fires the drop-zone handler, which opens
        // the file picker instead of the dropdown. Keydown covers the
        // keyboard path (Enter/Space open the picker via the same handler).
        perRowSelect.addEventListener('click', e => e.stopPropagation());
        perRowSelect.addEventListener('keydown', e => e.stopPropagation());
      }

      const rm = document.createElement('button');
      rm.type = 'button';
      // A real target: 44 px on a phone, 28 px from 640 px (was a 10 × 16 px ✕).
      rm.className = 'ml-auto inline-flex size-11 shrink-0 items-center justify-center rounded-control text-ink-faint transition-colors hover:bg-surface-sunken hover:text-tone-err sm:ml-0 sm:size-7';
      rm.setAttribute('aria-label', i18nText('ariaRemoveFile', 'Remove {name}', { name: file.name }));
      rm.textContent = '✕';
      rm.addEventListener('click', e => {
        e.stopPropagation();
        removeFile(idx);
      });

      row.appendChild(name);
      row.appendChild(size);
      if (perRowSelect) row.appendChild(perRowSelect);
      row.appendChild(rm);
      list.appendChild(row);
    });
  }
  if (count) {
    const totalBytes = selectedFiles.reduce((s, f) => s + f.size, 0);
    const size = formatBytes(totalBytes);
    count.textContent = selectedFiles.length === 1
      ? i18nText('fileCountOne', '1 file · {size}', { size })
      : i18nText('fileCountMany', '{count} files · {size} total', { count: selectedFiles.length, size });
  }
  updatePdfToolsHint();
}

// PDF is a valid *source* here (→ TXT / PDF/A) but no longer a convert
// *target* (see get_public_conversions() in app/converters/registry.py) —
// point at the dedicated split/extract/insert/compress tools instead. #pdf-tools-hint
// is absent on pair pages (partials/convert_tool.html gates it on
// `preset_source`), hence the null-guard.
// Homepage quick-action chips (partials/quick_actions.html) are an idle-state
// shortcut: once files are chosen they would sit between the file list and
// the Convert button, so hide them until the selection is cleared again.
// Server-rendered, so the links stay in the initial HTML. Null-guarded —
// only the homepage renders #quick-actions.
function setQuickActionsVisible(visible) {
  const nav = document.getElementById('quick-actions');
  if (nav) nav.classList.toggle('hidden', !visible);
}

function updatePdfToolsHint() {
  const hint = document.getElementById('pdf-tools-hint');
  if (!hint) return;
  const isPdf = currentMode === 'convert' && selectedFiles.length === 1 &&
    getExtension(selectedFiles[0].name) === 'pdf';
  hint.classList.toggle('hidden', !isPdf);
}

// ── Preset links ──────────────────────────────────────────────────────────────
// /formats links a conversion without a page of its own to
// "/#convert=<src>-to-<tgt>". The fragment never reaches the server, so these
// links add no pages for search engines and nothing is echoed into the HTML.
// A pair applies only when the live format list has it; anything else leaves
// the homepage as it is.
// The file picker's accept value per source format. Mirrors _ACCEPT in
// app/core/convert_pairs.py — a parity test pins this. Other formats get
// their extension.
const PRESET_ACCEPT = {
  jpg: '.jpg,.jpeg,image/jpeg',
  jpeg: '.jpg,.jpeg,image/jpeg',
  png: '.png,image/png',
  webp: '.webp,image/webp',
  heic: '.heic,.heif,image/heic,image/heif',
  heif: '.heic,.heif,image/heic,image/heif',
  gif: '.gif,image/gif',
  bmp: '.bmp,image/bmp',
  tiff: '.tiff,.tif,image/tiff',
  tif: '.tiff,.tif,image/tiff',
  pdf: '.pdf,application/pdf',
  docx: '.docx',
  html: '.html,.htm,text/html',
  eml: '.eml,message/rfc822',
};

function applyHashPreset() {
  const raw = (new URLSearchParams(location.hash.slice(1)).get('convert') || '').toLowerCase();
  const match = /^([a-z0-9]+)-to-([a-z0-9]+)$/.exec(raw);
  if (!match) return;
  const [, src, tgt] = match;
  // An own array of targets only: prototype keys ("constructor") have none.
  const targets = supportedConversions[src];
  if (!Array.isArray(targets) || !targets.includes(tgt)) return;
  presetSource = src;
  presetTarget = tgt;
  hashPresetActive = true;
  // A conversion preset, like a pair page: convert mode, no mode toggle.
  if (currentMode !== 'convert' && document.getElementById('btn-mode-convert')) setMode('convert');
  const toggle = document.getElementById('mode-toggle');
  if (toggle) toggle.classList.add('hidden');
  const input = document.getElementById('file-input');
  if (input) input.setAttribute('accept', PRESET_ACCEPT[src] || '.' + src);
  setQuickActionsVisible(false);
  showPresetNotice('presetReady', { src, tgt });
  // Files chosen before the format list arrived get the preset too.
  if (selectedFiles.length) setFiles(selectedFiles);
}

// The notice above the drop field: what a preset expects, or why the chosen
// file doesn't fit it. The text comes from window.FM_I18N with its {tokens}
// filled in as plain text (textContent), never as markup.
function showPresetNotice(key, vars) {
  const box = document.getElementById('preset-notice');
  const text = document.getElementById('preset-notice-text');
  const template = (window.FM_I18N || {})[key];
  if (!box || !text || !template) return;
  let message = template;
  for (const [name, value] of Object.entries(vars)) {
    message = message.split('{' + name + '}').join(String(value).toUpperCase());
  }
  const clear = document.getElementById('preset-clear');
  if (clear) clear.classList.toggle('hidden', !hashPresetActive);
  // The hidden attribute, not the class: space-y-* skips [hidden] children,
  // so the hidden notice adds no gap above the drop field. Text is written
  // a frame after the box shows, so screen readers announce it.
  box.hidden = false;
  requestAnimationFrame(() => { text.textContent = message; });
}

// Back to what the page says before any file: the preset of a "#convert="
// link, or no notice at all.
function resetPresetNotice() {
  if (hashPresetActive) {
    showPresetNotice('presetReady', { src: presetSource, tgt: presetTarget });
    return;
  }
  const box = document.getElementById('preset-notice');
  if (box) box.hidden = true;
}

// Before the next file: a pair page hides its target list again, and the
// notice shows a link's preset or nothing.
function resetPresetUi() {
  if (presetSource && !hashPresetActive) document.getElementById('target-format').classList.add('hidden');
  resetPresetNotice();
}

function choosePlaceholder() {
  const opt = document.createElement('option');
  opt.value = '';
  opt.textContent = (window.FM_I18N || {}).chooseTargetFormat || '— choose a target format —';
  return opt;
}

function removeFile(idx) {
  selectedFiles.splice(idx, 1);
  if (selectedFiles.length === 0) {
    clearAllFiles();
    return;
  }
  resetPresetUi();
  renderFileList();
  updateConvertOptionsVisibility();
  if (selectedFiles.length === 1) {
    updateTargetFormats(selectedFiles[0].name);
  }
  updateQualityVisibility();
  updateFormatWarning();
}

function clearAllFiles(event) {
  if (event) event.stopPropagation();
  selectedFiles = [];
  document.getElementById('file-input').value = '';
  document.getElementById('drop-idle').classList.remove('hidden');
  document.getElementById('drop-selected').classList.add('hidden');
  setQuickActionsVisible(!hashPresetActive);
  const select = document.getElementById('target-format');
  select.innerHTML = '';
  const idle = document.createElement('option');
  idle.value = '';
  idle.textContent = (window.FM_I18N || {}).selectFileFirst || '— select a file first —';
  select.appendChild(idle);
  resetPresetUi();
  // With no files this hides the quality slider, the compress-mode toggle and
  // the target-size section (incl. the AVIF hint) — not just the slider.
  updateQualityVisibility();
  updateConvertOptionsVisibility();
  updateFormatWarning();
  updatePdfToolsHint();
  resetResultState();
}

// ── Format helpers ────────────────────────────────────────────────────────────

// PDF/A is a PDF profile, not a file extension — OSes only open `.pdf`.
// Mirrors `_DOWNLOAD_SUFFIX` in app/api/routes/convert.py.
const DOWNLOAD_SUFFIX = { pdfa: '_pdfa.pdf' };

// Compress mode: formats the server stores losslessly whatever the quality
// (app/compressors/image.py) — the slider hides for them.
const LOSSLESS_COMPRESS_TYPES = ['png', 'tiff', 'tif'];

// The videos Compress takes. Mirrors _SUPPORTED_FORMATS in
// app/compressors/video.py — a parity test pins this.
const COMPRESS_VIDEO_TYPES = ['mp4', 'avi', 'mov', 'mkv', 'webm'];

// Mirrors _VIDEO_FORMATS in app/converters/video.py — a parity test pins this.
const VIDEO_TYPES = ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'];

function isVideoToGif(ext, target) {
  return target === 'gif' && VIDEO_TYPES.includes(ext);
}

// Convert mode has no quality slider: a conversion is saved at the server's
// default quality (85, app/api/routes/convert.py), as it was with the slider
// left alone. A smaller file is a step on, under Compress — pointed to under
// the result for the targets Compress makes smaller by quality: JPEG, WebP
// and AVIF (its target-size formats) and its videos.
function compressMakesSmaller(target) {
  return TARGET_SIZE_FORMATS.includes(target) || COMPRESS_VIDEO_TYPES.includes(target);
}

// S1-B: src→tgt pairs that inflate output size. Keys are source extensions,
// values map bad target → {factor: display string, suggest: better target}.
// Driven by measured amplification: JPG→PNG ≈ 5-10×, MP3→WAV ≈ 11×. The
// suggestion is only offered if the API actually supports it for this source.
const AMPLIFIERS = {
  jpg:  { png: { factor: '5–10×', suggest: 'webp' }, bmp: { factor: '5–10×', suggest: 'webp' }, tiff: { factor: '5–10×', suggest: 'webp' } },
  jpeg: { png: { factor: '5–10×', suggest: 'webp' }, bmp: { factor: '5–10×', suggest: 'webp' }, tiff: { factor: '5–10×', suggest: 'webp' } },
  heic: { png: { factor: '5–10×', suggest: 'webp' }, bmp: { factor: '5–10×', suggest: 'webp' } },
  webp: { png: { factor: '5–10×', suggest: 'jpg' }, bmp: { factor: '5–10×', suggest: 'jpg' } },
  mp3:  { wav: { factor: '~11×', suggest: 'flac' } },
  ogg:  { wav: { factor: '~11×', suggest: 'flac' } },
  m4a:  { wav: { factor: '~11×', suggest: 'flac' } },
  aac:  { wav: { factor: '~11×', suggest: 'flac' } },
};

function getExtension(filename) {
  return filename.split('.').pop().toLowerCase();
}

function updateTargetFormats(filename) {
  const ext = getExtension(filename);
  const select = document.getElementById('target-format');
  select.innerHTML = '';

  const targets = supportedConversions[ext] || [];
  if (targets.length === 0) {
    const noConvLabel = (window.FM_I18N && window.FM_I18N.noConversionsAvailable) || 'No conversions available for this format';
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = noConvLabel;
    select.appendChild(opt);
    // A pre-set page shows the list saying so, and what it expects, instead
    // of a hidden, empty list.
    if (presetTarget) {
      select.classList.remove('hidden');
      if (presetSource && currentMode === 'convert') showPresetNotice('presetReady', { src: presetSource, tgt: presetTarget });
    }
    updateFormatWarning();
    return;
  }

  targets.forEach(fmt => {
    const opt = document.createElement('option');
    opt.value = fmt;
    opt.textContent = fmt.toUpperCase();
    select.appendChild(opt);
  });
  // Pre-set page or link: pre-select its target if this file supports it
  // (/convert/jpg-to-pdf → "pdf", /convert/video-to-gif → "gif"). Not
  // disabled — the user may change it. A file that can't reach the target
  // never gets another one silently (product-ux.md #1): the list starts at
  // "choose a target", shown on a pair page too, and the notice says why.
  if (presetTarget && targets.includes(presetTarget)) {
    select.value = presetTarget;
    resetPresetNotice();
  } else if (presetTarget) {
    select.insertBefore(choosePlaceholder(), select.firstChild);
    select.value = '';
    select.classList.remove('hidden');
    if (currentMode === 'convert') {
      showPresetNotice(presetSource ? 'presetMismatch' : 'presetMismatchTarget', { ext, src: presetSource, tgt: presetTarget });
    }
  }
  updateFormatWarning();
}

function updateFormatWarning() {
  const warnEl = document.getElementById('format-warning');
  if (!warnEl) return;
  const textEl = document.getElementById('format-warning-text');
  const suggestBtn = document.getElementById('format-warning-suggest');

  // Warnings are tied to the standalone dropdown. In batch mode the dropdown
  // is hidden (each row carries its own target), so neither banner applies.
  const isBatch = selectedFiles.length > 1;
  const hideAll = selectedFiles.length === 0 || currentMode !== 'convert' || isBatch;
  if (hideAll) {
    warnEl.classList.add('hidden');
    hideEngineNotice();
    updateGifNotice('', '');
    return;
  }

  const ext = getExtension(selectedFiles[0].name);
  const target = document.getElementById('target-format').value;

  // Engine-fidelity notice for docx→pdf — independent of the bandwidth
  // amplification banner; both can show together (different colour bands).
  updateEngineNotice(ext, target);
  updateGifNotice(ext, target);

  const match = (AMPLIFIERS[ext] || {})[target];
  if (!match) {
    warnEl.classList.add('hidden');
    return;
  }

  const available = supportedConversions[ext] || [];
  if (!available.includes(match.suggest)) {
    // Suggested alternative isn't supported for this source — hide the banner
    // rather than proposing something the API would reject.
    warnEl.classList.add('hidden');
    return;
  }

  textEl.textContent = i18nText(
    'amplifyWarning',
    'Heads up: {target} output is typically {factor} larger than the source.',
    { target: target.toUpperCase(), factor: match.factor },
  );
  suggestBtn.textContent = i18nText('amplifySuggest', 'Use {format} instead →', { format: match.suggest.toUpperCase() });
  suggestBtn.dataset.target = match.suggest;
  warnEl.classList.remove('hidden');
}

function updateEngineNotice(ext, target) {
  const el = document.getElementById('engine-notice');
  if (!el) return;
  // Currently only docx→pdf triggers the engine notice — the routing
  // (mammoth fallback vs LibreOffice high-fidelity) only applies to
  // that one format pair. Extending to other office-format pairs
  // (xlsx→pdf, pptx→pdf if/when added) goes here.
  if (ext !== 'docx' || target !== 'pdf') {
    el.classList.add('hidden');
    return;
  }
  const textEl = document.getElementById('engine-notice-text');
  const linkEl = document.getElementById('engine-notice-link');
  const i18n = window.FM_I18N || {};
  if (textEl) textEl.textContent = i18n.docxPdfEngineNotice
    || 'Complex Word features may be simplified by the slim image fallback engine.';
  if (linkEl) linkEl.textContent = i18n.docxPdfEngineLearnMore || 'Engine details ↗';
  el.classList.remove('hidden');
}

function hideEngineNotice() {
  const el = document.getElementById('engine-notice');
  if (el) el.classList.add('hidden');
}

// Video → GIF: the clip-length and size limits, shown before the upload.
function updateGifNotice(ext, target) {
  const el = document.getElementById('gif-notice');
  if (el) el.classList.toggle('hidden', !isVideoToGif(ext, target));
}

// ── X-FileMorph-Warnings parsing ─────────────────────────────────────────────
// Token map: ``simplified=<feature>`` → human-readable i18n key.
// Tokens not in this map are surfaced raw under "fidelityReduced" so a
// future backend addition doesn't disappear silently if the JS catalogue
// lags behind a server release.
const WARNING_FEATURE_LABELS = {
  footnotes: 'warningSimplifiedFootnotes',
  endnotes: 'warningSimplifiedEndnotes',
  headers: 'warningSimplifiedHeaders',
  footers: 'warningSimplifiedFooters',
  ole_objects: 'warningSimplifiedOle',
  multi_section_layout: 'warningSimplifiedSections',
  equations: 'warningSimplifiedEquations',
  multilevel_lists: 'warningSimplifiedMultilevel',
};

function parseWarningsHeader(raw) {
  // Header is comma-joined ``key=value`` tokens; whitespace tolerated.
  // Returns an ordered array of {key, value, label} for the UI to render.
  if (!raw) return [];
  const i18n = window.FM_I18N || {};
  const items = [];
  let engineFallback = false;
  let fidelityReduced = false;
  for (const rawToken of raw.split(',')) {
    const token = rawToken.trim();
    if (!token) continue;
    const eq = token.indexOf('=');
    if (eq === -1) continue;
    const key = token.slice(0, eq).trim();
    const value = token.slice(eq + 1).trim();
    if (key === 'engine' && value === 'mammoth_fallback') {
      engineFallback = true;
    } else if (key === 'simplified') {
      const i18nKey = WARNING_FEATURE_LABELS[value];
      items.push({ label: (i18nKey && i18n[i18nKey]) || i18nText('warningSimplifiedOther', 'Simplified: {feature}', { feature: value }) });
    } else if (key === 'fidelity' && value === 'reduced') {
      fidelityReduced = true;
    } else {
      const label = targetNoteLabel(key, value);
      if (label) items.push({ label });
    }
    // ``reason=…`` tokens (soffice_unavailable, soffice_runtime_error)
    // are diagnostic context for the engine-fallback message — surfaced
    // via the engineFallback branch above rather than as standalone items.
  }
  if (engineFallback) {
    items.unshift({ label: i18n.warningEngineFallback || 'High-fidelity engine unavailable; fallback used.' });
  }
  if (fidelityReduced && items.length === 0) {
    items.push({ label: i18n.warningFidelityReduced || 'Some elements were simplified during conversion.' });
  }
  return items;
}

// Compress tokens (compress.py::target_notes, ORIGINAL_KEPT) and pages=first
// (a multi-page TIFF as a picture format, app/converters/image.py) → a
// localized note, or null. Single file and batch.
function targetNoteLabel(key, value) {
  const i18n = window.FM_I18N || {};
  if (key === 'pages' && value === 'first') {
    return i18n.warningPagesFirst || 'Only the first page of this TIFF was converted. Convert it to PDF to keep every page.';
  }
  if (key === 'original' && value === 'kept') {
    return i18n.warningOriginalKept || 'At this setting the file would not have got smaller. You get your original back, without location and camera data.';
  }
  if (key === 'resized') {
    const [width, height] = value.split('x').map(n => Number(n).toLocaleString(document.documentElement.lang || undefined));
    return (i18n.warningTargetResized || "Scaled down to {width} × {height} pixels — the lowest quality alone wasn't enough for the target size.")
      .replace('{width}', width)
      .replace('{height}', height);
  }
  if (key === 'target' && value === 'missed') {
    return i18n.warningTargetMissed || "The target size can't be reached, not even by scaling the image down: you get it at the lowest quality, still larger than the target.";
  }
  return null;
}

function showConversionWarnings(rawHeader) {
  const box = document.getElementById('conversion-warnings');
  const list = document.getElementById('conversion-warnings-list');
  const titleEl = document.getElementById('conversion-warnings-title');
  if (!box || !list || !titleEl) return;
  const items = parseWarningsHeader(rawHeader);
  if (items.length === 0) {
    box.classList.add('hidden');
    list.innerHTML = '';
    return;
  }
  const i18n = window.FM_I18N || {};
  let title = i18n.conversionWarningTitle || 'Conversion completed with notes';
  if (currentMode === 'compress') {
    // Not "compressed" when the original came back (compress.py::keep_original).
    title = rawHeader.split(',').includes('original=kept')
      ? (i18n.compressionOriginalTitle || 'Your original, without metadata')
      : (i18n.compressionWarningTitle || 'Compressed — with a note');
  }
  titleEl.textContent = title;
  list.innerHTML = '';
  for (const item of items) {
    const li = document.createElement('li');
    li.textContent = item.label;
    list.appendChild(li);
  }
  box.classList.remove('hidden');
}

function hideConversionWarnings() {
  const box = document.getElementById('conversion-warnings');
  if (box) box.classList.add('hidden');
}

// ── Batch summary (P2-1) ─────────────────────────────────────────────────────
// Server emits these headers per /batch response:
//   X-FileMorph-Batch-Total          — total files in the request
//   X-FileMorph-Batch-Succeeded      — files that converted/compressed OK
//   X-FileMorph-Batch-Failed         — files that errored
//   X-FileMorph-Batch-Failure-Codes  — semicolon-joined "<name>|<code>"
//                                      entries, every field URL-encoded,
//                                      with "|<values>" where its code
//                                      carries numbers ("max_size_mb=20");
//                                      absent on all-success runs
//   X-FileMorph-Batch-Notes          — the same for files with notes
//                                      ("<name>|resized=2400x1600",
//                                      "<name>|original=kept")
// A trailing "..." stands for the entries the header had no room for. The
// English reasons of X-FileMorph-Batch-Failures stay for API clients.
// (See app/core/batch.py::batch_summary_headers for the producer.)

// The entries of a batch list header as {name, fields}; fields is null for
// the "..." entry.
function parseBatchList(rawHeader) {
  if (!rawHeader) return [];
  const items = [];
  for (const entry of rawHeader.split(';')) {
    const e = entry.trim();
    if (!e) continue;
    if (e === '...') {
      items.push({ name: '…', fields: null });
      continue;
    }
    try {
      const [name, ...fields] = e.split('|').map(decodeURIComponent);
      items.push({ name, fields });
    } catch (_) {
      items.push({ name: i18nText('batchUnparseable', '(unparseable)'), fields: [] });
    }
  }
  return items;
}

function batchMoreText() {
  return i18nText('batchMoreInManifest', '(more — see manifest.json inside the ZIP)');
}

// Each failed file with its reason worded in the page's language: its code,
// and the numbers that reason names.
function batchFailures(rawHeader) {
  return parseBatchList(rawHeader).map(({ name, fields }) => ({
    name,
    reason: fields
      ? errorText(fields[0], Object.fromEntries(new URLSearchParams(fields[1] || '')), { batch: true })
      : batchMoreText(),
  }));
}

// Each file with notes, the value being comma-joined note tokens
// (``resized=2400x1600``, ``original=kept``).
function batchNotes(rawHeader) {
  return parseBatchList(rawHeader).map(({ name, fields }) => {
    if (!fields) return { name, reason: batchMoreText() };
    const tokens = fields[0] || '';
    const labels = tokens.split(',').map(token => {
      const eq = token.indexOf('=');
      return eq === -1 ? null : targetNoteLabel(token.slice(0, eq).trim(), token.slice(eq + 1).trim());
    }).filter(Boolean);
    return { name, reason: labels.length ? labels.join(' ') : tokens };
  });
}

function fillBatchList(listEl, items) {
  listEl.innerHTML = '';
  listEl.classList.toggle('hidden', items.length === 0);
  for (const item of items) {
    const li = document.createElement('li');
    const code = document.createElement('code');
    code.textContent = item.name;
    code.className = 'font-mono text-ink-strong';
    li.appendChild(code);
    li.appendChild(document.createTextNode(' — ' + item.reason));
    listEl.appendChild(li);
  }
}

function showBatchSummary({ total, succeeded, failed, failures, notes }) {
  const box = document.getElementById('batch-summary');
  if (!box) return;
  const t = parseInt(total || '0', 10);
  const s = parseInt(succeeded || '0', 10);
  const f = parseInt(failed || '0', 10);
  const countsEl = document.getElementById('batch-summary-counts');
  const failuresList = document.getElementById('batch-summary-failures');
  const notesList = document.getElementById('batch-summary-notes');
  const i18n = window.FM_I18N || {};

  if (countsEl) {
    const tmpl = i18n.batchSummaryCounts || '{succeeded} of {total} succeeded';
    countsEl.textContent = tmpl
      .replace('{succeeded}', String(s))
      .replace('{failed}', String(f))
      .replace('{total}', String(t));
  }

  if (failuresList) fillBatchList(failuresList, batchFailures(failures));
  if (notesList) fillBatchList(notesList, batchNotes(notes));
  // Tone of the notice box (_components/notice.html): ok if all succeeded,
  // warn if any failed or missed its target size.
  const missed = parseBatchList(notes).some(n => n.fields && (n.fields[0] || '').split(',').includes('target=missed'));
  box.dataset.tone = f > 0 || missed ? 'warn' : 'ok';
  box.classList.remove('hidden');
}

function hideBatchSummary() {
  const box = document.getElementById('batch-summary');
  if (box) box.classList.add('hidden');
}

function updateQualityVisibility() {
  updateQualityControls();
  // After the controls: the estimate goes by which of them show.
  scheduleSizeEstimate();
}

function updateQualityControls() {
  const section = document.getElementById('quality-section');
  const cmodeToggle = document.getElementById('compress-mode-toggle');
  const targetSection = document.getElementById('target-size-section');

  // Only compress mode has a quality to choose: a conversion is saved at the
  // server's default quality (compressMakesSmaller).
  if (selectedFiles.length === 0 || currentMode !== 'compress') {
    section.classList.add('hidden');
    if (cmodeToggle) cmodeToggle.classList.add('hidden');
    if (targetSection) targetSection.classList.add('hidden');
    showLosslessNote(false);
    return;
  }

  // Target-size mode is only valid when every selected file is JPEG/WebP/AVIF.
  const targetEligible = selectedFiles.every(f =>
    TARGET_SIZE_FORMATS.includes(getExtension(f.name))
  );
  if (cmodeToggle) {
    cmodeToggle.classList.toggle('hidden', !targetEligible);
    if (targetEligible) syncCompressModeButtons();
  }
  if (!targetEligible && compressMode === 'target') {
    compressMode = 'quality';
  }
  const showTarget = compressMode === 'target' && targetEligible;
  // PNG and TIFF are stored losslessly (app/compressors/image.py): the
  // slider would change nothing, so it hides and a note says what does.
  const lossless = selectedFiles.every(f =>
    LOSSLESS_COMPRESS_TYPES.includes(getExtension(f.name))
  );
  section.classList.toggle('hidden', showTarget || lossless);
  showLosslessNote(lossless);
  if (targetSection) targetSection.classList.toggle('hidden', !showTarget);
  if (showTarget) updateTargetSizeLabel();
  // AVIF target-size compression is much slower — only warn when it applies.
  const avifHint = document.getElementById('target-size-avif-hint');
  if (avifHint) {
    const hasAvif = selectedFiles.some(f => getExtension(f.name) === 'avif');
    avifHint.classList.toggle('hidden', !(showTarget && hasAvif));
  }
}

// ── Result preview ────────────────────────────────────────────────────────────
// For a single file, the result card says how the result's size compares to
// the original's — numbers the browser holds (the selected file, the
// response), never an estimate — and shows a small picture of an image
// result. A batch gets neither: its ZIP is compressed, so its size is not the
// files'. The response is application/octet-stream, so the picture gets its
// own blob: URL with the image type; the converter pages allow blob: images
// (CSP profile "hybrid", app/core/csp.py).
const PREVIEW_IMAGE_TYPES = {
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  png: 'image/png',
  webp: 'image/webp',
  gif: 'image/gif',
  avif: 'image/avif',
  bmp: 'image/bmp',
  ico: 'image/x-icon',
};
// Decoding takes about 4 bytes per pixel, whatever the file size (a flat
// 89-megapixel PNG is under 1 MB): a picture that large, or one slow to
// decode, could take a phone's tab down, and the result with it. It is left
// out; so is a large file, before it is even read.
const PREVIEW_MAX_BYTES = 10 * 1024 * 1024;
const PREVIEW_MAX_PIXELS = 16e6;
const PREVIEW_DECODE_MS = 1500;
let resultPreviewUrl = null;

// "55% smaller than the original" — or larger, "5.3 times the size" from
// double on, or about the same (less than 1 % apart). Rounded, a strong
// shrink never reads "100% smaller" unless the result is empty (a PDF → TXT
// of a scan with no text layer).
function resultChangeText(before, after) {
  const ratio = after / before;
  if (Math.abs(ratio - 1) < 0.01) {
    return i18nText('resultSizeSame', 'About the same size as the original');
  }
  if (ratio < 1) {
    const percent = formatPercent(Math.min(after > 0 ? 99 : 100, Math.round((1 - ratio) * 100)));
    return i18nText('resultSizeSmaller', '{percent} smaller than the original', { percent });
  }
  if (ratio < 2) {
    const percent = formatPercent(Math.round((ratio - 1) * 100));
    return i18nText('resultSizeLarger', '{percent} larger than the original', { percent });
  }
  const factor = ratio.toLocaleString(document.documentElement.lang || undefined, {
    maximumFractionDigits: 1,
    useGrouping: false,
  });
  return i18nText('resultSizeTimes', '{factor} times the size of the original', { factor });
}

// sizes: the line "Before …, now …" — left out in target-size mode, whose
// download label names the size in decimal MB. picture: false for a GIF from
// a video, which would play endlessly on the card (WCAG 2.2.2). Resolves once
// the picture is decoded, so the card shows complete, without a jump.
async function showResultPreview(blob, filename, beforeBytes, { sizes, picture }) {
  const box = document.getElementById('result-preview');
  if (!box || !(beforeBytes > 0)) return;
  document.getElementById('result-change').textContent = resultChangeText(beforeBytes, blob.size);
  document.getElementById('result-sizes').textContent = sizes
    ? i18nText('resultSizes', 'Before {before}, now {after}', {
      before: formatBytes(beforeBytes),
      after: formatBytes(blob.size),
    })
    : '';
  box.classList.remove('hidden');

  const ext = getExtension(filename);
  const type = Object.prototype.hasOwnProperty.call(PREVIEW_IMAGE_TYPES, ext) && PREVIEW_IMAGE_TYPES[ext];
  if (!picture || !type || blob.size > PREVIEW_MAX_BYTES) return;
  const image = document.getElementById('result-preview-image');
  const url = URL.createObjectURL(blob.slice(0, blob.size, type));
  resultPreviewUrl = url;
  image.alt = i18nText('resultPreviewAlt', 'Preview of {name}', { name: filename });
  try {
    // Loaded first for its size in pixels, decoded only if small enough —
    // and never waited on longer than PREVIEW_DECODE_MS, so the card always
    // shows (a reset during the load would otherwise leave the run hanging).
    await Promise.race([
      (async () => {
        await new Promise((resolve, reject) => {
          image.onload = resolve;
          image.onerror = reject;
          image.src = url;
        });
        if (image.naturalWidth * image.naturalHeight > PREVIEW_MAX_PIXELS) throw new Error('too many pixels');
        await image.decode();
      })(),
      new Promise((_, reject) => setTimeout(reject, PREVIEW_DECODE_MS)),
    ]);
    if (resultPreviewUrl === url) image.classList.remove('hidden');
  } catch (_) {
    // A format this browser can't show, too many pixels, too slow, or a
    // reset meanwhile: the card goes without a picture, and a picture still
    // loading or decoding for this run stops.
    if (resultPreviewUrl === url) image.removeAttribute('src');
  }
}

// Every new run, error and reset: the earlier result's preview and the
// pointer to Compress go, and both its blob: URLs (picture, download) are
// released.
function releaseResult() {
  const hint = document.getElementById('compress-hint');
  if (hint) hint.classList.add('hidden');
  const box = document.getElementById('result-preview');
  if (box) {
    box.classList.add('hidden');
    document.getElementById('result-change').textContent = '';
    document.getElementById('result-sizes').textContent = '';
    const image = document.getElementById('result-preview-image');
    image.classList.add('hidden');
    image.removeAttribute('src');
    image.alt = '';
  }
  if (resultPreviewUrl) {
    URL.revokeObjectURL(resultPreviewUrl);
    resultPreviewUrl = null;
  }
  const link = document.getElementById('download-link');
  if (link && link.href.startsWith('blob:')) {
    URL.revokeObjectURL(link.href);
    link.href = '#';
  }
}

// Compress mode with only PNG/TIFF chosen: the note in place of the slider,
// and for one file the switch to WebP when this file can become one.
function showLosslessNote(visible) {
  const note = document.getElementById('lossless-note');
  if (!note) return;
  note.classList.toggle('hidden', !visible);
  const button = document.getElementById('lossless-to-webp');
  if (!button) return;
  const single = visible && selectedFiles.length === 1 && document.getElementById('btn-mode-convert');
  const targets = single ? supportedConversions[getExtension(selectedFiles[0].name)] || [] : [];
  button.classList.toggle('hidden', !targets.includes('webp'));
}

// ── Size estimate ─────────────────────────────────────────────────────────────
// Compress mode, one JPEG, quality slider: the line under the slider says how
// large the result will be — worked out by this browser, nothing is uploaded
// for it. The server (compress_image in app/compressors/image.py) re-encodes
// the decoded pixels with libjpeg-turbo: the chosen quality, optimised
// Huffman tables, 4:2:0, the EXIF orientation applied, the colour values as
// stored, and of the APPn segments its 18-byte JFIF header and the colour
// profile (pillowIccBytes). Chromium's canvas encoder is the same
// libjpeg-turbo, its file differs only in its own APPn segments:
// result = browser file − its APPn bytes + 18 + the profile's bytes.
// Other engines encode differently, so a probe picture proves the match at
// the chosen quality first; without that proof, or for a picture over
// ESTIMATE_MAX_PIXELS (decoding takes 4 bytes a pixel, iOS canvases end at
// 16.7 MP), over ESTIMATE_MAX_BYTES, or one that doesn't decode in time and
// at its own size, the line names "By target size" instead of a number.
const ESTIMATE_TYPES = ['jpg', 'jpeg'];
const ESTIMATE_PILLOW_APP_BYTES = 18;
const ESTIMATE_MAX_PIXELS = (navigator.deviceMemory || 0) >= 8 ? 25e6 : PREVIEW_MAX_PIXELS;
// The browser reads the whole file before it decodes; a JPEG of 25 MP stays
// far below this.
const ESTIMATE_MAX_BYTES = 64 * 1024 * 1024;
const ESTIMATE_DECODE_MS = 5000;
// The frame header (SOF) follows EXIF, the colour profile and the like,
// mostly within a few KB; one further in counts as unreadable.
const ESTIMATE_HEAD_BYTES = 512 * 1024;
const ESTIMATE_DELAY_MS = 250;
const ESTIMATE_PROBE_SIZE = 64;
// The server's JPEG of the probe picture at quality 1…100, without its
// 18-byte JFIF header — tests/test_size_estimate.py checks these with Pillow.
const ESTIMATE_PROBE_BYTES = [
  299, 299, 299, 300, 302, 302, 303, 305, 305, 314, 317, 319, 323, 326, 334, 346, 356, 369, 376, 381,
  392, 403, 418, 426, 435, 438, 454, 461, 468, 479, 486, 494, 501, 511, 520, 531, 536, 545, 555, 560,
  573, 580, 582, 600, 606, 611, 614, 621, 635, 638, 641, 660, 672, 680, 688, 694, 702, 710, 719, 730,
  735, 741, 759, 770, 790, 807, 822, 845, 864, 889, 914, 936, 967, 993, 1006, 1046, 1074, 1113, 1140, 1176,
  1220, 1255, 1313, 1361, 1416, 1477, 1536, 1616, 1678, 1774, 1843, 1916, 2043, 2180, 2339, 2512, 2715, 2906, 3226, 3548,
];
let estimateRun = 0;
let estimateTimer = null;
let estimateSource = null; // { file, canvas, iccBytes }: the chosen JPEG, decoded once
let estimateFailed = null; // the file whose decode failed: not tried again on every slider move
let estimateQueue = Promise.resolve();
const estimateProbes = new Map(); // quality → Promise<boolean>

// The probe picture: a gradient with grain, as RGBA. The Python copy in
// tests/test_size_estimate.py makes the same pixels.
function estimateProbePixels(size) {
  const data = new Uint8ClampedArray(size * size * 4);
  let seed = 12345;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      seed = (Math.imul(seed, 1103515245) + 12345) >>> 0;
      const grain = (seed >>> 16) % 32;
      const i = (y * size + x) * 4;
      data[i] = ((x * 3 + y) >> 1) + grain;
      data[i + 1] = ((x * y) >> 8) + grain;
      data[i + 2] = (((x - 128) * (x - 128) + (y - 96) * (y - 96)) >> 7) + grain;
      data[i + 3] = 255;
    }
  }
  return data;
}

// A JPEG's segments up to its scan: the bytes its APPn segments take, the
// frame header's bit depth, size and component count, and the colour profile
// as Pillow reads it — its bytes (iccBytes) and colour space (iccSpace, e.g.
// "RGB "). null for data that is no JPEG, ends before the scan, or has a
// second or misshapen frame header (which the pixel check would otherwise
// read wrongly).
const ICC_MARK = [0x49, 0x43, 0x43, 0x5f, 0x50, 0x52, 0x4f, 0x46, 0x49, 0x4c, 0x45, 0x00]; // ICC_PROFILE\0

function jpegInfo(bytes) {
  if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
  const info = { appBytes: 0, precision: 0, width: 0, height: 0, components: 0, iccBytes: 0, iccSpace: '' };
  const icc = [];
  let frame = false;
  let pos = 2;
  while (pos + 4 <= bytes.length) {
    if (bytes[pos] !== 0xff) return null;
    const marker = bytes[pos + 1];
    if (marker === 0xff) { pos++; continue; } // a fill byte
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd9)) return null; // no segment
    const length = (bytes[pos + 2] << 8) | bytes[pos + 3];
    if (length < 2) return null;
    if (marker >= 0xe0 && marker <= 0xef) info.appBytes += length + 2;
    // Pillow puts the profile together at the frame header: pieces after it don't count.
    if (marker === 0xe2 && !frame && length >= 16 && pos + 18 <= bytes.length
        && ICC_MARK.every((b, i) => bytes[pos + 4 + i] === b)) {
      icc.push({ seq: bytes[pos + 16], count: bytes[pos + 17], start: pos + 18, size: length - 16 });
    }
    if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
      if (pos + 10 > bytes.length) return null;
      if (frame || length !== 8 + 3 * bytes[pos + 9]) return null;
      frame = true;
      info.precision = bytes[pos + 4];
      info.height = (bytes[pos + 5] << 8) | bytes[pos + 6];
      info.width = (bytes[pos + 7] << 8) | bytes[pos + 8];
      info.components = bytes[pos + 9];
    }
    if (marker === 0xda) {
      if (!frame) return null;
      // Pillow keeps the profile only when the first piece (by number) names
      // as many pieces as there are; its colour space sits in its header.
      icc.sort((a, b) => (a.seq - b.seq) || (a.count - b.count));
      if (icc.length && icc[0].count === icc.length) {
        info.iccBytes = icc.reduce((sum, part) => sum + part.size, 0);
        const head = icc[0].start + 16;
        if (icc[0].size >= 20 && head + 4 <= bytes.length) {
          info.iccSpace = String.fromCharCode(...bytes.subarray(head, head + 4));
        }
      }
      return info;
    }
    pos += length + 2;
  }
  return null;
}

// The bytes the server's APP2 segments take for the colour profile it keeps —
// strip_metadata keeps only one for RGB pixels and of at most ICC_MAX_BYTES:
// 18 bytes of header for each piece of at most 65 519 profile bytes.
const ICC_MAX_BYTES = 1 << 22; // ICC_MAX_BYTES in app/converters/_metadata.py

function pillowIccBytes(info) {
  if (!info.iccBytes || info.iccBytes > ICC_MAX_BYTES || info.iccSpace !== 'RGB ') return 0;
  return info.iccBytes + 18 * Math.ceil(info.iccBytes / 65519);
}

async function jpegHead(blob) {
  return new Uint8Array(await blob.slice(0, ESTIMATE_HEAD_BYTES).arrayBuffer());
}

function jpegBlob(canvas, quality) {
  return new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
}

// The picture on a canvas, decoded as the server decodes it (turned upright,
// colour values as stored) — or null when decoding takes longer than
// ESTIMATE_DECODE_MS or the picture comes out at another size than its
// frame header says (Chromium decodes smaller when memory is short). A
// decode that finishes late is released then.
async function decodeForEstimate(file, info) {
  const decoding = createImageBitmap(file, { imageOrientation: 'from-image', colorSpaceConversion: 'none' });
  const bitmap = await Promise.race([
    decoding,
    new Promise(resolve => setTimeout(resolve, ESTIMATE_DECODE_MS, null)),
  ]);
  if (!bitmap) {
    decoding.then(late => late.close(), () => {});
    return null;
  }
  const upright = bitmap.width === info.width && bitmap.height === info.height;
  const turned = bitmap.width === info.height && bitmap.height === info.width;
  if (!upright && !turned) {
    bitmap.close();
    return null;
  }
  const canvas = document.createElement('canvas');
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.getContext('2d').drawImage(bitmap, 0, 0);
  bitmap.close();
  return canvas;
}

// Whether this browser writes the server's JPEG at this quality: checked
// once per quality, on the probe picture.
function estimateProbeMatches(quality) {
  if (!estimateProbes.has(quality)) {
    estimateProbes.set(quality, (async () => {
      const size = ESTIMATE_PROBE_SIZE;
      const canvas = document.createElement('canvas');
      canvas.width = size;
      canvas.height = size;
      canvas.getContext('2d').putImageData(new ImageData(estimateProbePixels(size), size, size), 0, 0);
      const blob = await jpegBlob(canvas, quality / 100);
      if (!blob || blob.type !== 'image/jpeg') return false;
      const info = jpegInfo(await jpegHead(blob));
      return Boolean(info) && blob.size - info.appBytes === ESTIMATE_PROBE_BYTES[quality - 1];
    })().catch(() => false));
  }
  return estimateProbes.get(quality);
}

// What the line under the slider is for: 'jpeg' (an estimate, where this
// browser can make one), 'video' (the size is known only afterwards),
// 'none' (WebP/AVIF: no estimate, "By target size" sets the size) or nothing.
function sizeEstimateKind() {
  if (currentMode !== 'compress' || compressMode !== 'quality' || selectedFiles.length !== 1) return null;
  const section = document.getElementById('quality-section');
  if (!section || section.classList.contains('hidden')) return null;
  const ext = getExtension(selectedFiles[0].name);
  if (ESTIMATE_TYPES.includes(ext)) return 'jpeg';
  if (COMPRESS_VIDEO_TYPES.includes(ext)) return 'video';
  if (TARGET_SIZE_FORMATS.includes(ext)) return 'none';
  return null;
}

// On every change the estimate depends on — the slider, the files, the mode
// (updateQualityVisibility). The line blanks at once: a number for an
// earlier setting never stands beside the current one.
function scheduleSizeEstimate() {
  const run = ++estimateRun;
  clearTimeout(estimateTimer);
  const kind = sizeEstimateKind();
  if (kind !== 'jpeg' || (estimateSource && estimateSource.file !== selectedFiles[0])) releaseEstimateSource();
  if (kind !== 'jpeg') { showSizeEstimate(kind); return; }
  showSizeEstimate('pending');
  estimateTimer = setTimeout(() => {
    // One estimate at a time: the next waits, an outdated one stops early.
    estimateQueue = estimateQueue.then(() => runSizeEstimate(run)).catch(() => {
      if (run === estimateRun) showSizeEstimate('none');
    });
  }, ESTIMATE_DELAY_MS);
}

async function runSizeEstimate(run) {
  if (run !== estimateRun) return;
  const file = selectedFiles[0];
  const quality = Number(document.getElementById('quality-slider').value);
  const matches = await estimateProbeMatches(quality);
  if (run !== estimateRun) return;
  if (!matches) { showSizeEstimate('browser'); return; }
  if (estimateFailed === file) { showSizeEstimate('none'); return; }
  if (!estimateSource || estimateSource.file !== file) {
    releaseEstimateSource();
    // Read before decoding: 8-bit colour (the server writes greyscale with
    // one component, CMYK with four), not too many pixels or bytes.
    const info = jpegInfo(await jpegHead(file));
    if (run !== estimateRun) return;
    const pixels = info ? info.width * info.height : 0;
    if (!info || info.precision !== 8 || info.components !== 3 || !(pixels > 0)
        || pixels > ESTIMATE_MAX_PIXELS || file.size > ESTIMATE_MAX_BYTES) {
      showSizeEstimate('none');
      return;
    }
    const canvas = await decodeForEstimate(file, info);
    if (run !== estimateRun && !(canvas && selectedFiles[0] === file && sizeEstimateKind() === 'jpeg')) {
      // Another file or mode meanwhile; after a mere slider move the next
      // run uses this picture instead of decoding it again.
      if (canvas) { canvas.width = 0; canvas.height = 0; } else estimateFailed = file;
      return;
    }
    if (!canvas) { estimateFailed = file; showSizeEstimate('none'); return; }
    estimateSource = { file, canvas, iccBytes: pillowIccBytes(info) };
    if (run !== estimateRun) return;
  }
  const blob = await jpegBlob(estimateSource.canvas, quality / 100);
  if (run !== estimateRun) return;
  const out = blob && blob.type === 'image/jpeg' ? jpegInfo(await jpegHead(blob)) : null;
  if (run !== estimateRun) return;
  if (!out) { showSizeEstimate('none'); return; }
  const after = blob.size - out.appBytes + ESTIMATE_PILLOW_APP_BYTES + estimateSource.iccBytes;
  showSizeEstimate('value', { before: file.size, after });
}

function releaseEstimateSource() {
  if (!estimateSource) return;
  estimateSource.canvas.width = 0;
  estimateSource.canvas.height = 0;
  estimateSource = null;
}

// state: null (hidden), 'pending', 'value' (with the sizes), 'none' (this
// file), 'browser' (this browser at this quality — Chromium at 100 encodes
// 4:4:4, the server 4:2:0), 'video'.
function showSizeEstimate(state, sizes) {
  const box = document.getElementById('size-estimate');
  if (!box) return;
  let text = '';
  let note = '';
  let larger = false;
  if (state === 'pending') {
    text = i18nText('sizeEstimatePending', 'Working out the size…');
  } else if (state === 'value' && sizes.after >= sizes.before) {
    // No smaller: the server then hands back the original without its
    // metadata (compress.py::keep_original), so no size of a re-encode shows.
    text = i18nText('sizeEstimateOriginal', 'At this quality the file would not get smaller');
    note = i18nText('sizeEstimateOriginalNote', 'You then get your original back, without location and camera data. Choose a lower quality for a smaller file.');
    larger = true;
  } else if (state === 'value') {
    text = i18nText('sizeEstimate', 'Estimated size: about {size}', { size: formatBytes(sizes.after) });
    const change = resultChangeText(sizes.before, sizes.after);
    larger = sizes.after >= sizes.before * 0.99;
    note = larger
      ? i18nText('sizeEstimateLarger', '{change} — choose a lower quality', { change })
      : i18nText('sizeEstimateNote', '{change} · worked out in your browser, nothing uploaded', { change });
  } else if (state === 'none') {
    text = i18nText('sizeEstimateNone', 'No size preview for this file. With “By target size” you set the size yourself.');
  } else if (state === 'browser') {
    text = i18nText('sizeEstimateBrowser', 'Your browser cannot work out the size precisely here. With “By target size” you set it yourself.');
  } else if (state === 'video') {
    text = i18nText('sizeEstimateVideo', 'For a video, the size is known only after compressing.');
  }
  document.getElementById('size-estimate-text').textContent = text;
  const noteEl = document.getElementById('size-estimate-note');
  noteEl.textContent = note;
  noteEl.classList.toggle('text-tone-warn', larger);
  noteEl.classList.toggle('text-ink-faint', !larger);
  // Busy while working it out: screen readers then wait for the number
  // instead of repeating "Working out the size…" on every slider step.
  box.setAttribute('aria-busy', state === 'pending' ? 'true' : 'false');
  box.classList.toggle('hidden', !state);
}

// ── Submit ────────────────────────────────────────────────────────────────────

// Each run, and each reset (another file, another mode), is a new generation:
// what arrives for an older one is dropped instead of shown — no stale result,
// no card with a download link its reset has already released.
let currentRun = 0;

// A missing input is said in the tool's own error box (role="alert"), as the
// PDF tools do — not in a browser dialog.
async function submitForm() {
  const I18N = window.FM_I18N || {};
  if (selectedFiles.length === 0) { showError(I18N.alertNoFiles || 'Please select at least one file.'); return; }

  const isBatch = selectedFiles.length > 1;
  const base = currentMode === 'convert' ? '/api/v1/convert' : '/api/v1/compress';
  const endpoint = UPLOAD_BASE + (isBatch ? `${base}/batch` : base);
  const quality = document.getElementById('quality-slider').value;

  const useTargetSize = currentMode === 'compress' && compressMode === 'target';
  // Read before the upload: the selection may change while the server works.
  const videoToGif = !isBatch && currentMode === 'convert' && isVideoToGif(
    getExtension(selectedFiles[0].name), document.getElementById('target-format').value);
  const compressHint = !isBatch && currentMode === 'convert'
    && compressMakesSmaller(document.getElementById('target-format').value);
  const beforeBytes = selectedFiles[0].size;

  const formData = new FormData();
  if (isBatch) {
    selectedFiles.forEach(f => formData.append('files', f));
  } else {
    formData.append('file', selectedFiles[0]);
  }
  if (useTargetSize) {
    const mb = parseFloat(document.getElementById('target-size-input').value || '0');
    if (!isFinite(mb) || mb <= 0) {
      showError(I18N.alertNoTargetSize || 'Please enter a target size in MB.');
      return;
    }
    // MB as upload portals and macOS count them (5 MB = 5,000,000 bytes),
    // rounded down: the result then fits a limit of that size however it is
    // counted. The API takes KiB.
    formData.append('target_size_kb', String(Math.max(5, Math.floor(mb * 1e6 / 1024))));
  } else if (!document.getElementById('quality-section').classList.contains('hidden')) {
    // A hidden slider sends nothing, so the server's default applies: always
    // in convert mode, which has no slider, and never a value left from an
    // earlier file the user can no longer see.
    formData.append('quality', quality);
  }

  if (currentMode === 'convert') {
    if (isBatch) {
      // Batch: one target per file, in the same order as the files were
      // appended. Server rejects length mismatch with 422, but we guard
      // here so the user doesn't waste an upload round-trip on a typo.
      const rows = document.querySelectorAll('.per-row-target');
      if (rows.length !== selectedFiles.length) {
        showError(I18N.alertInconsistentTarget || 'Target format selection is inconsistent — please reselect your files.');
        return;
      }
      for (const sel of rows) {
        if (!sel.value) {
          showError(sel.disabled
            ? (I18N.alertNoTargetAvailable || 'One of the files has no target format available. Remove it to proceed.')
            : (I18N.alertNoTargetFormat || 'Please select a target format.'));
          return;
        }
        formData.append('target_formats', sel.value);
      }
    } else {
      const target = document.getElementById('target-format').value;
      if (!target) { showError(I18N.alertNoTargetFormat || 'Please select a target format.'); return; }
      formData.append('target_format', target);
    }
  }

  // The result's name when the response names none (a proxy that drops
  // Content-Disposition): the server's own, built from the picked file — read
  // now, as the selection may change while the server works. PDF/A takes the
  // `_pdfa.pdf` suffix, not a `.pdfa` extension — see DOWNLOAD_SUFFIX.
  let fallbackName = 'filemorph-batch.zip';
  if (!isBatch) {
    const source = selectedFiles[0].name;
    let suffix = '_compressed.' + getExtension(source);
    if (currentMode === 'convert') {
      const target = document.getElementById('target-format').value;
      suffix = DOWNLOAD_SUFFIX[target] || '.' + target;
    }
    fallbackName = FM_resultName(source, suffix);
  }

  const run = ++currentRun;
  showProgress(isBatch
    ? i18nText('progressBatch', 'Processing {count} files…', { count: selectedFiles.length })
    : i18nText('progressSingle', 'Processing your file…'));

  const headers = {};
  const savedKey = localStorage.getItem('filemorph_api_key');
  if (savedKey) headers['X-API-Key'] = savedKey;
  // A logged-in user's JWT (from /login or /register) identifies them to
  // the upload endpoints so tier-based quotas (batch size, file size) match
  // their account. Without this, the server falls back to the anonymous
  // tier even when the cockpit shows a paid plan.
  const accessToken = localStorage.getItem('fm_access_token');
  if (accessToken) headers['Authorization'] = `Bearer ${accessToken}`;

  try {
    const res = await fetch(endpoint, { method: 'POST', headers, body: formData });
    if (run !== currentRun) return;

    if (!res.ok) {
      let data = {};
      try { data = await res.json(); } catch (_) { /* non-JSON body */ }
      if (run !== currentRun) return;

      const errCode = res.headers.get('X-FileMorph-Error-Code');
      if (res.status === 422 && data && data.summary) {
        // Batch all-failed: {summary, files[]}, each failed file with its code.
        const first = (data.files || []).find(f => f.status === 'error');
        const error = first
          ? errorText(first.error_code, first.error_values || {}, { batch: true })
          : i18nText('batchAllFailed', 'All files failed.');
        showError(i18nText(
          'batchFailed',
          'Batch failed: {failed}/{total} files. First error: {error}',
          { failed: data.summary.failed, total: data.summary.total, error },
        ));
      } else if (errCode) {
        // The server names the problem: the page words it, with its numbers.
        showError(errorText(errCode, data, { batch: isBatch, gif: videoToGif }), errCode);
      } else if (res.status === 401) {
        showError(i18nText('errorInvalidApiKey', 'Invalid API key. Check your key and try again.'));
      } else if (res.status === 413) {
        // Without a code: a proxy in front of the server refused the upload.
        showError(i18nText('errorFileTooLarge', 'File too large.'));
      } else if (res.status === 429) {
        showError(i18nText('errorTooManyRequests', 'Too many requests. Please wait a moment and try again.'));
      } else {
        showError(i18nText('errorConversionFailed', 'Conversion failed (status {status}).', { status: res.status }));
      }
      return;
    }

    const blob = await res.blob();
    if (run !== currentRun) return;
    const filename = FM_downloadName(res, fallbackName);

    const url = URL.createObjectURL(blob);
    const link = document.getElementById('download-link');
    link.href = url;
    link.download = filename;

    // PR-uxfix-warnings: surface server-reported fidelity-affecting
    // decisions (e.g. ``engine=mammoth_fallback`` when LibreOffice was
    // missing and we degraded gracefully). The toast lives *outside*
    // the downloaded PDF so the user's recipients don't see the
    // notice in the artefact they receive.
    showConversionWarnings(res.headers.get('X-FileMorph-Warnings'));

    // P2-1: per-file batch summary lives in response headers (the
    // manifest.json inside the ZIP is the structured source of truth;
    // headers carry the same data so the UI can render without unzipping).
    if (isBatch) {
      showBatchSummary({
        total: res.headers.get('X-FileMorph-Batch-Total'),
        succeeded: res.headers.get('X-FileMorph-Batch-Succeeded'),
        failed: res.headers.get('X-FileMorph-Batch-Failed'),
        failures: res.headers.get('X-FileMorph-Batch-Failure-Codes'),
        notes: res.headers.get('X-FileMorph-Batch-Notes'),
      });
    } else {
      hideBatchSummary();
    }

    const label = document.getElementById('download-link-label');
    if (label) {
      const achieved = res.headers.get('X-FileMorph-Achieved-Bytes');
      // Decimal MB, as the target was entered.
      const mb = achieved ? formatDecimal(parseInt(achieved, 10) / 1e6, 2) : '';
      // Compressing didn't make it smaller: the original comes back without
      // its metadata (compress.py::keep_original), and the button says so.
      const keptOriginal = !isBatch
        && (res.headers.get('X-FileMorph-Warnings') || '').split(',').includes('original=kept');
      if (keptOriginal) {
        label.textContent = useTargetSize && achieved
          ? i18nText('downloadOriginalSize', 'Download the original without metadata ({size} MB)', { size: mb })
          : i18nText('downloadOriginal', 'Download the original without metadata');
      } else if (!isBatch && useTargetSize && achieved) {
        label.textContent = i18nText('downloadResultSize', 'Download Result ({size} MB)', { size: mb });
      } else {
        label.textContent = isBatch
          ? i18nText('downloadZip', 'Download ZIP ({count} files)', { count: zipCount(res) })
          : i18nText('downloadResult', 'Download Result');
      }
    }

    if (!isBatch) {
      await showResultPreview(blob, filename, beforeBytes, { sizes: !useTargetSize, picture: !videoToGif });
      if (run !== currentRun) return;
    }

    // Before showResult, which reads the card out: the way to a smaller file.
    const hint = document.getElementById('compress-hint');
    if (hint) hint.classList.toggle('hidden', !compressHint);
    showResult();
  } catch (_) {
    if (run === currentRun) showError(i18nText('errorNetwork', 'Could not reach FileMorph. Check your internet connection and try again.'));
  }
}

// The page's text for each code the server sends (X-FileMorph-Error-Code, a
// batch file's error_code): a key of window.FM_I18N, its {tokens} filled in
// with the numbers the response names (max_size_mb, seconds). The server's
// English detail never reaches the page.
const ERROR_TEXTS = {
  batch_too_large: 'errorBatchTooLarge',
  compress_failed: 'errorCompressFailed',
  convert_failed: 'errorConvertFailed',
  decompression_bomb: 'pdfImageTooLarge',
  file_too_complex: 'errorFileTooComplex',
  file_type_not_permitted: 'errorFileTypeNotPermitted',
  image_unreadable: 'errorImageUnreadable',
  input_too_large: 'errorInputTooLarge',
  invalid_pdf: 'pdfInvalidFile',
  json_not_table: 'errorJsonNotTable',
  media_out_of_time: 'errorMediaOutOfTime',
  media_too_complex: 'errorMediaTooComplex',
  media_too_long: 'errorMediaTooLong',
  media_unsupported: 'errorMediaUnsupported',
  no_audio_track: 'errorNoAudioTrack',
  no_video_picture: 'errorNoVideoPicture',
  pdf_encrypted: 'pdfEncrypted',
  pdf_encryption_unsupported: 'pdfEncryptionUnsupported',
  pdf_too_many_pages: 'errorPdfTooManyPages',
  server_busy: 'errorServerBusy',
  target_size_exceeds_cap: 'errorTargetSizeExceedsCap',
  target_size_unsupported: 'errorTargetSizeUnsupported',
  text_not_utf8: 'errorTextNotUtf8',
  tiff_damaged: 'errorTiffDamaged',
  tiff_too_large: 'errorTiffTooLarge',
  unsupported_format: 'errorUnsupportedFormat',
  video_too_complex: 'errorVideoTooComplex',
  video_too_large: 'errorVideoTooLarge',
  video_too_long: 'errorVideoTooLong',
  workbook_empty: 'errorWorkbookEmpty',
};

// The page's text for a refusal with ``code``; ``values`` holds its numbers.
// A code the page doesn't know (invalid_input, or one newer than the page)
// gets the general text of its mode.
function errorText(code, values, { batch = false, gif = false } = {}) {
  if (code === 'output_cap_exceeded') {
    // A GIF from a video shrinks only with a shorter clip, and a conversion
    // has no quality to lower (convert mode has no slider): only compress
    // mode gets the "lower quality" of the general text.
    if (gif) return i18nText('errorOutputCapGif', 'The GIF would be larger than allowed. Use a shorter clip, or self-host FileMorph — there you set the limits.');
    if (currentMode === 'convert') return i18nText('errorOutputCapConvert', 'The result would be larger than allowed. Try a more efficient target format, or self-host FileMorph — there you set the limits.');
    return i18nText('errorOutputCapExceeded', 'The result would be larger than allowed. Try a more efficient target format or a lower quality, or self-host FileMorph — there you set the limits.');
  }
  if (code === 'request_too_large' && values.max_size_mb) {
    // Over the server's upload cap, which no account lifts. A batch is one
    // upload: its files count together.
    return batch
      ? i18nText(
        'errorRequestTooLargeBatch',
        'Too large together: this server takes at most {max} MB per upload, all files together. Select fewer or smaller files, or self-host FileMorph — there you set the limits.',
        { max: values.max_size_mb },
      )
      : i18nText(
        'errorRequestTooLarge',
        'File too large: this server takes at most {max} MB per upload. Use a smaller file or self-host FileMorph — there you set the limits.',
        { max: values.max_size_mb },
      );
  }
  const text = ERROR_TEXTS[code] ? i18nText(ERROR_TEXTS[code], '', values) : '';
  if (text) return text;
  return currentMode === 'convert'
    ? i18nText('errorConvertFailed', 'Conversion failed. Verify your file is valid and the format is supported.')
    : i18nText('errorCompressFailed', 'Compression failed. Verify your file is valid and the format is supported.');
}

// ── State helpers ─────────────────────────────────────────────────────────────

// Files in the batch ZIP: the succeeded ones, not all that were selected.
function zipCount(res) {
  const ok = parseInt(res.headers.get('X-FileMorph-Batch-Succeeded'), 10);
  return Number.isNaN(ok) ? selectedFiles.length : ok;
}

function showProgress(text) {
  document.getElementById('progress-text').textContent = text;
  document.getElementById('progress-section').classList.remove('hidden');
  document.getElementById('result-section').classList.add('hidden');
  document.getElementById('error-section').classList.add('hidden');
  // Clear any toast left over from a previous conversion so a re-run
  // doesn't display stale warnings while the new request is in flight.
  hideConversionWarnings();
  hideBatchSummary();
  releaseResult();
  setConvertErrorUpsell(false);
  document.getElementById('convert-btn').disabled = true;
  window.FM_announce && window.FM_announce(text);
}

function showResult() {
  document.getElementById('progress-section').classList.add('hidden');
  document.getElementById('result-section').classList.remove('hidden');
  document.getElementById('error-section').classList.add('hidden');
  document.getElementById('convert-btn').disabled = false;
  setConvertErrorUpsell(false);
  // Read out what the result card shows: download label, hints, batch summary.
  window.FM_announce && window.FM_announce(document.getElementById('result-section').innerText);
}

function showError(msg, code) {
  window.FM_announce && window.FM_announce('');
  releaseResult();
  document.getElementById('error-text').textContent = msg;
  document.getElementById('progress-section').classList.add('hidden');
  document.getElementById('result-section').classList.add('hidden');
  document.getElementById('error-section').classList.remove('hidden');
  document.getElementById('convert-btn').disabled = false;
  setConvertErrorUpsell(UPSELL_ERROR_CODES.includes(code));
}

// A missing-input error ("choose a target format") goes once the user acts on
// the input it names; a browser dialog used to vanish by itself.
function hideError() {
  document.getElementById('error-section').classList.add('hidden');
  setConvertErrorUpsell(false);
}

function resetResultState() {
  currentRun++;
  window.FM_announce && window.FM_announce('');
  releaseResult();
  document.getElementById('progress-section').classList.add('hidden');
  document.getElementById('result-section').classList.add('hidden');
  document.getElementById('error-section').classList.add('hidden');
  setConvertErrorUpsell(false);
  document.getElementById('convert-btn').disabled = false;
}

// ── Utils ─────────────────────────────────────────────────────────────────────

// A text from window.FM_I18N (English fallback) with its {tokens} filled in
// once, as plain text: for textContent and aria-labels, never for markup.
function i18nText(key, fallback, vars = {}) {
  const template = (window.FM_I18N || {})[key] || fallback;
  return template.replace(/\{(\w+)\}/g, (token, name) =>
    (Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : token));
}

// A number with a fixed count of decimals in the page's language: "1.5" on
// English pages, "1,5" on German ones.
function formatDecimal(value, digits) {
  return value.toLocaleString(document.documentElement.lang || undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: false,
  });
}

// A whole percentage with its sign as the page's language writes it: "66%"
// on English pages, "66 %" on German ones.
function formatPercent(whole) {
  return (whole / 100).toLocaleString(document.documentElement.lang || undefined, {
    style: 'percent',
    maximumFractionDigits: 0,
  });
}

function formatBytes(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return formatDecimal(bytes / 1024, 1) + ' KB';
  return formatDecimal(bytes / (1024 * 1024), 2) + ' MB';
}
