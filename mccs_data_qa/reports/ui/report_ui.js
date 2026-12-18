// report_ui.js: Cell renderers, formatters and filters of the calibration set grids, referenced from the
// Python column definitions by name, e.g. ':cellRenderer': 'reportUI.qa'. Run in the page head by ui_kit.theme().
// window.reportUIData, set just before this runs, holds {qaIcon: {mark: icon}, reports: {name: [icon, title]}}.
// Colours are the CSS variables of ui_kit.css and report_ui.css: no colour values here.
(() => {
  const data = () => window.reportUIData || {qaIcon: {}, reports: {}};
  const none = '<span class="ui-none">—</span>';
  const icon = (name) => `<span class="material-icons">${name}</span>`;
  const chip = (cls, text, ic = '', style = '') =>
    `<span class="ui-chip ${cls}"${style ? ` style="${style}"` : ''}>${ic ? icon(ic) : ''}${text}</span>`;
  const dayIcon = (v) => icon(v === 'Day' ? 'wb_sunny' : 'bedtime');
  const tagsText = (p) => (p.data.tags || []).map((t) => '#' + t).join(' ');

  window.reportUI = {
    // Convert button, or the state of the set's conversion
    action: (p) => {
      const v = p.value || '';
      if (v === 'running') return '<span class="ui-act busy"><span class="ui-spin"></span>Converting</span>';
      if (v.startsWith('queued')) return `<span class="ui-act busy">Queued #${v.split(' ')[1]}</span>`;
      if (v === 'missing') return '<span class="ui-act busy" title="No observations of this set are left on the server">Not on disk</span>';
      const [label, cls] = {convert: ['Convert', 'primary'], reconvert: ['Re-convert', 'ghost'],
                            failed: ['Retry', 'warn']}[v] || [v, 'ghost'];
      return `<button class="ui-act ${cls}">${label}</button>`;
    },
    // Set QA mark, in its --color-qa-* colour
    qa: (p) => {
      if (!p.value) return none;
      const bg = `background: var(--color-qa-${p.value.replace(/_/g, '-')}, var(--skao-grey-mark))`;
      const ic = data().qaIcon[p.value] || 'help_outline';
      return `<span class="ui-link">${chip('', p.value.replace('_', ' '), ic, bg)}</span>`;
    },
    status: (p) => chip(p.value === 'FAILED' ? 'bad' : 'good', p.value),
    // A finished job's status: done, cancelled, interrupted or failed (code)
    jobStatus: (p) => chip(p.value === 'done' ? 'good' : p.value === 'cancelled' ? 'partial' : 'bad', p.value),
    // Observations still on the server out of the set's total; unknown for workbooks built before the check
    onDisk: (p) => {
      if (p.value == null) return none;
      const n = p.data.n_obs;
      return chip(p.value === 0 ? 'bad' : p.value < n ? 'partial' : 'good', `${p.value}/${n}`);
    },
    day: (p) => p.value ? `<span class="ui-icons">${dayIcon(p.value)}${p.value}</span>` : '',
    dayIcon: (p) => p.value ? `<span class="ui-icons" title="${p.value}">${dayIcon(p.value)}</span>` : '',
    // Icons of the reports run on the set
    reports: (p) => {
      const info = data().reports, v = p.value || [];
      return v.length ? '<span class="ui-icons ui-link">' + v.map((n) =>
        `<span class="material-icons" title="${info[n][1]}">${info[n][0]}</span>`).join('') + '</span>' : '';
    },
    date: (p) => p.value ? p.value.slice(0, 10) : '',
    time: (p) => p.value ? p.value.slice(11, 16) : '',
    lst: (p) => p.value?.toFixed(1),
    tags: (p) => (p.value || []).map((t) => chip('tag', '#' + t)).join(' '),
    // Jira keys (events.tickets(): [A-Z]+-digits only, so safe as HTML) as links to the SKAO Jira
    // Free text with links: each http(s) URL a link (a GitLab commit shown as project@sha), the rest escaped
    reference: (p) => {
      const esc = (t) => t.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
      const short = (u) => u.replace(/^https?:\/\/(www\.)?/, '')
        .replace(/^.*\/([^/]+)\/-\/commit\/([0-9a-f]{9})[0-9a-f]*(#.*)?$/, '$1@$2');
      return (p.value || '').split(/(https?:\/\/\S+)/).map((t, i) => i % 2
        ? `<a class="ui-ticket" href="${esc(t)}" target="_blank" rel="noopener">${esc(short(t))}</a>` : esc(t)).join('') || none;
    },
    tickets: (p) => (p.value || []).map((k) =>
      `<a class="ui-ticket" href="https://jira.skatelescope.org/browse/${k}" target="_blank" rel="noopener">${k}</a>`).join(', ') || none,
    // '#a #b', so the search box and the column filter find '#dcp-night-comparison' as well as 'dcp-night'
    tagsText,
    // Edited tags text back to a list: '#a, #b c' is ['a', 'b', 'c']; the server cleans and stores them
    tagsParse: (p) => (p.newValue || '').split(/[\s,]+/).map((t) => t.replace(/^#+/, '')).filter(Boolean),
    // Date filter on ISO strings: compare their date part with the picked local midnight
    dateFilter: () => ({
      comparator: (f, v) => {
        if (!v) return -1;
        const d = new Date(v.slice(0, 10) + 'T00:00:00');
        return d < f ? -1 : d > f ? 1 : 0;
      },
      buttons: ['clear'],
      inRangeInclusive: true,
    }),
    // Observation log: the grid (infinite row model) asks the server for one block of rows at a time, which the
    // server sorts and filters (observation_log.py). The search text rides in the grid's context.
    obsDatasource: () => ({
      getRows: async (p) => {
        try {
          const r = await fetch('page', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
              start: p.startRow, end: p.endRow, sort: p.sortModel, filter: p.filterModel, quick: p.context.quick || '',
            }),
          });
          if (!r.ok) throw new Error(r.status);
          const d = await r.json();
          p.successCallback(d.rows, d.last);
        } catch (e) {
          p.failCallback();
        }
      },
    }),
    setId: (p) => String(p.data.set_id),
    folder: (p) => p.data.folder,
    // Only converted sets can be ticked for Analyse
    converted: (n) => !!n.data?.converted,
    failedRow: {'sets-failed': (p) => p.data.status === 'FAILED'},
    // Browse sets lists sets of several observations; single sweeps convert as runs on the Observation log
    setsOnly: (n) => n.data.n_obs !== 1,
  };
})();
