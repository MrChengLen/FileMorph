// SPDX-License-Identifier: AGPL-3.0-or-later
// Anonymous Analytics widget on the admin cockpit.
//
// Renders four counter cards (page views, conversions, registrations with
// those started by email, refused sign-ins) with SVG sparklines, plus the
// top-format-pairs list and the today failure-rate indicator. Data source:
// `/api/v1/cockpit/usage-summary?days=N`, loaded and retried through
// cockpit.js's getJson and wireRetry (window.FMCockpit) like the cockpit's
// other parts. Uses vanilla SVG instead of Chart.js for the sparklines —
// they're tiny enough (40px tall) that the 70 KB bundle would dwarf the
// value. The Chart.js instance for the signups line-chart on this page is
// unaffected.
//
// Boot order (matters for non-admin users):
//   1. cockpit.js verifies the JWT and either reveals #ck-dashboard (admin)
//      or shows #ck-forbidden (non-admin) — we attach a MutationObserver to
//      catch the moment the dashboard becomes visible.
//   2. Range buttons, "Try again" + first fetch are bound only AFTER the
//      dashboard appears. A non-admin therefore never wires up the listeners
//      and the forbidden /cockpit/usage-summary call (which would 403) is
//      skipped.
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = { days: 7, bound: false };

  function _t(key, fallback) {
    return (window.FM_I18N && window.FM_I18N[key]) || fallback;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // Build a sparkline path from an array of {date, count}. Width 200, height
  // 40, 2px stroke in the colour of the text around it (currentColor), kept
  // at 2px when the chart stretches to its card (non-scaling-stroke). An
  // empty array renders a flat midline so the card never looks broken. Each
  // data point also renders an invisible larger hit-circle with a native
  // <title> tooltip — hovering the line reveals the date+count without
  // needing a JS popup library.
  function sparkline(series) {
    const w = 200, h = 40, pad = 2;
    if (!series || series.length === 0) {
      return `<svg viewBox="0 0 ${w} ${h}" class="h-10 w-full text-hairline-strong" preserveAspectRatio="none" aria-hidden="true"><line x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" stroke="currentColor" stroke-width="1" vector-effect="non-scaling-stroke"/></svg>`;
    }
    const values = series.map((p) => p.count);
    const maxV = Math.max(...values, 1);
    const stepX = (w - pad * 2) / Math.max(series.length - 1, 1);
    const coords = series.map((p, i) => {
      const x = pad + i * stepX;
      const y = h - pad - ((p.count / maxV) * (h - pad * 2));
      return { x, y, p };
    });
    const points = coords.map(({ x, y }) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
    // Hit-circles 4px radius (transparent fill) with native tooltip. We don't
    // render visible dots — too noisy on a 40px-tall chart — but the larger
    // hit area keeps mouse-precision forgiving.
    const dots = coords
      .map(
        ({ x, y, p }) =>
          `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="transparent" stroke="none"><title>${escapeHtml(p.date)}: ${p.count.toLocaleString()}</title></circle>`,
      )
      .join('');
    return `<svg viewBox="0 0 ${w} ${h}" class="h-10 w-full" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(_t('sparklineChart', 'Sparkline chart'))}"><polyline points="${points}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>${dots}</svg>`;
  }

  // One tile, the same as the overview's in cockpit.js. The line takes the
  // number's colour unless it gets its own; a note goes under the range.
  function card(label, value, series, color, lineColor, note) {
    const noteLine = note ? `<p class="mt-1 text-xs text-ink-faint">${escapeHtml(note)}</p>` : '';
    return `
      <div class="min-w-0 rounded-control border border-hairline bg-surface-sunken p-4">
        <p class="text-eyebrow uppercase text-ink-faint">${escapeHtml(label)}</p>
        <p class="mt-1 text-2xl font-bold tabular-nums sm:text-3xl ${color}">${value.toLocaleString()}</p>
        <div class="mt-3 ${lineColor || color}">${sparkline(series)}</div>
        <p class="mt-1 text-xs text-ink-faint">${escapeHtml(_t('lastDays', 'last {days} d').replace('{days}', String(state.days)))}</p>
        ${noteLine}
      </div>`;
  }

  // The refused sign-ins card's line: the sign-in route's budgets, in this
  // order. Non-breaking spaces: the line breaks only between the budgets.
  function refusalNote(byBudget) {
    const budgets = [['address', _t('refusalBudgetEmail', 'email')], ['ip', 'IP'], ['ipv6-48', 'IPv6\u00a0/48']];
    return budgets
      .map(([key, name]) => `${name}\u00a0${((byBudget || {})[key] || 0).toLocaleString()}`)
      .join(' · ');
  }

  function renderPairs(pairs) {
    if (!pairs || pairs.length === 0) {
      const label = _t('noConversionsYet', 'No conversions yet.');
      const empty = document.createElement('li');
      empty.className = 'text-xs text-ink-faint';
      empty.textContent = label;
      $('metrics-pairs').replaceChildren(empty);
      return;
    }
    $('metrics-pairs').innerHTML = pairs
      .map(
        (p, i) => `
        <li class="flex items-center justify-between gap-2">
          <span class="tabular-nums text-ink-muted">${i + 1}.</span>
          <span class="min-w-0 flex-1 break-all font-mono text-xs">${escapeHtml(p.pair)}</span>
          <span class="font-semibold tabular-nums text-ink-soft">${p.count.toLocaleString()}</span>
        </li>`,
      )
      .join('');
  }

  // The rate's colour says how it stands; the other classes stay as the
  // template set them.
  const RATE_COLORS = ['text-ink-faint', 'text-tone-ok', 'text-tone-warn', 'text-tone-err'];

  function setRateColor(el, color) {
    el.classList.remove(...RATE_COLORS);
    el.classList.add(color);
  }

  function renderFailureRate(rate, sampleSize) {
    const el = $('metrics-failure-rate');
    const hint = $('metrics-failure-hint');
    if (rate === null || rate === undefined) {
      el.textContent = '—';
      setRateColor(el, 'text-ink-faint');
      // Distinguish "no traffic" from "too little traffic to be meaningful".
      // The endpoint returns null + a sample_size for both, so we read the
      // count to pick the right user-facing copy.
      if (sampleSize && sampleSize > 0) {
        hint.textContent = sampleSize === 1
          ? _t('fewOutcomesOne', 'Only 1 outcome today — too few to compute a rate.')
          : _t('fewOutcomesMany', 'Only {count} outcomes today — too few to compute a rate.')
            .replace('{count}', String(sampleSize));
      } else {
        hint.textContent = _t('noJobsToday', 'No conversion or compression jobs today yet.');
      }
      return;
    }
    const pct = (rate * 100).toFixed(1);
    el.textContent = pct + ' %';
    if (rate < 0.01) setRateColor(el, 'text-tone-ok');
    else if (rate < 0.05) setRateColor(el, 'text-tone-warn');
    else setRateColor(el, 'text-tone-err');
    hint.textContent = sampleSize ? _t('outcomesToday', 'n={count} today').replace('{count}', String(sampleSize)) : '';
  }

  // The grid is hidden rather than emptied: an empty grid would keep its gaps
  // in the section's column and leave a blank strip under the message. The
  // pairs and the failure rate go too: those of an earlier range would pass
  // for the one selected now.
  function showError() {
    $('metrics-error').classList.remove('hidden');
    $('metrics-grid').setAttribute('aria-busy', 'false');
    $('metrics-grid').classList.add('hidden');
    $('metrics-extras').classList.add('hidden');
  }

  function hideError() {
    $('metrics-error').classList.add('hidden');
  }

  // getJson sends a lapsed sign-in to the login page and a lost admin role to
  // the forbidden card, and drops the answer of a range switched away from.
  async function loadMetrics() {
    const { getJson, DROP } = window.FMCockpit;
    const data = await getJson('metrics', `/api/v1/cockpit/usage-summary?days=${state.days}`);
    if (data === DROP) return;
    if (data === null) {
      // No network or a server error: the admin needs to know the metrics
      // pipeline is broken instead of seeing silently empty cards.
      showError();
      return;
    }
    hideError();

    if (data.metrics_enabled === false) {
      $('metrics-disabled').classList.remove('hidden');
      $('metrics-grid').classList.add('hidden');
      $('metrics-grid').setAttribute('aria-busy', 'false');
      $('metrics-extras').classList.add('hidden');
      return;
    }
    $('metrics-disabled').classList.add('hidden');
    $('metrics-grid').classList.remove('hidden');
    $('metrics-extras').classList.remove('hidden');

    const t = data.totals || {
      page_views: 0,
      conversions: 0,
      registrations: 0,
      registrations_started: 0,
      refused_sign_ins: 0,
    };
    const refused = t.refused_sign_ins || 0;
    const started = (t.registrations_started || 0).toLocaleString();
    $('metrics-grid').innerHTML = [
      card(_t('pageViews', 'Page views'), t.page_views, data.page_views_series, 'text-ink-strong', 'text-ink-muted'),
      card(_t('conversions', 'Conversions'), t.conversions, data.conversions_series, 'text-brand'),
      card(
        _t('registrations', 'Registrations'),
        t.registrations,
        data.registrations_series,
        'text-emerald-400',
        null,
        _t('registrationsStarted', '{count} started by email').replace('{count}', started),
      ),
      card(
        _t('refusedSignIns', 'Refused sign-ins'),
        refused,
        data.refused_sign_ins_series,
        refused > 0 ? 'text-tone-warn' : 'text-ink-strong',
        refused > 0 ? null : 'text-ink-muted',
        refusalNote(data.refused_sign_ins_by_budget),
      ),
    ].join('');
    $('metrics-grid').setAttribute('aria-busy', 'false');
    renderPairs(data.top_format_pairs);
    renderFailureRate(data.failure_rate_today, data.failure_sample_size);
  }

  // The range switch is the segmented component: aria-pressed tells screen
  // readers which range is on, and the look follows it.
  function highlightActiveRange() {
    document.querySelectorAll('#ck-metrics-range button').forEach((b) => {
      const active = parseInt(b.dataset.days, 10) === state.days;
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function attachRangeButtons() {
    if (state.bound) return;
    state.bound = true;
    document.querySelectorAll('#ck-metrics-range button').forEach((b) => {
      b.addEventListener('click', () => {
        state.days = parseInt(b.dataset.days, 10) || 7;
        highlightActiveRange();
        loadMetrics();
      });
    });
    highlightActiveRange();
  }

  // Wait for the dashboard to actually become visible (cockpit.js gates it
  // behind the role=admin check). Watching its class beats refactoring
  // cockpit.js for an event hook this small. The observer is one-shot — once
  // the dashboard appears we wire up the buttons + first fetch, then
  // disconnect. A non-admin user never reaches the cb so range buttons stay
  // inert and we never make a /usage-summary call we know would 403.
  function whenDashboardReady(cb) {
    const dash = document.getElementById('ck-dashboard');
    if (!dash) return;
    if (!dash.classList.contains('hidden')) {
      cb();
      return;
    }
    const obs = new MutationObserver(() => {
      if (!dash.classList.contains('hidden')) {
        obs.disconnect();
        cb();
      }
    });
    obs.observe(dash, { attributes: true, attributeFilter: ['class'] });
  }

  document.addEventListener('DOMContentLoaded', () => {
    whenDashboardReady(() => {
      attachRangeButtons();
      window.FMCockpit.wireRetry('metrics', loadMetrics);
      loadMetrics();
    });
  });
})();
