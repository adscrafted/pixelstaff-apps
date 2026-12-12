// AI CRM UI: no build step. Every button calls /api/<action> (the same catalog agents use).
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const main = $('#main');
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const money = (cents) => cents == null ? '-' : '$' + (Number(cents) / 100).toFixed(2);
const dollars = (d) => d == null ? '-' : '$' + Number(d).toLocaleString();
const when = (t) => t ? new Date(t).toLocaleString() : '';
const csrf = () => (document.cookie.match(/(?:^|; )crm_csrf=([^;]+)/) || [])[1] || '';

async function api(name, args = {}) {
  const r = await fetch('/api/' + name, {method: 'POST', headers: {'content-type': 'application/json', 'x-csrf-token': csrf()},
    body: JSON.stringify(args)});
  if (r.status === 401) { location.href = '/login'; throw new Error('signed out'); }
  const j = await r.json();
  if (!r.ok) { toast(j.error || 'Error'); throw new Error(j.error); }
  return j;
}
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => t.hidden = true, 5000); }
function table(rows, cols, link) {
  if (!rows || !rows.length) return '<p class="muted">Nothing yet.</p>';
  cols = cols || Object.keys(rows[0]);
  return '<table><tr>' + cols.map((c) => `<th>${esc(c)}</th>`).join('') + '</tr>' + rows.map((r) =>
    '<tr>' + cols.map((c, i) => `<td>${i === 0 && link ? `<a href="${link(r)}" data-nav>${esc(r[c])}</a>` : esc(r[c])}</td>`).join('') + '</tr>').join('') + '</table>';
}
function on(sel, ev, fn) { main.querySelectorAll(sel).forEach((el) => el.addEventListener(ev, fn)); }

// ---- pages ------------------------------------------------------------------------------------------------------
const pages = {
  async '/'() {
    const [b, f] = await Promise.all([api('brief'), api('brief_facts')]);
    const head = b.text || 'No brief yet today.';
    main.innerHTML = `<h1>${esc(head)}</h1>
      <div class="card"><h2>Today's three</h2><ol>${f.todays_three.map((t) => `<li>${esc(t.text)}</li>`).join('') || '<li class="muted">Nothing urgent.</li>'}</ol></div>
      <div class="grid">
        <div class="card"><h3>What I saw</h3><p>${f.new_items} new emails, meetings and forms in the last day.</p></div>
        <div class="card"><h3>What I did</h3><p>${Object.entries(f.runs).map(([k, n]) => `${n} ${esc(k)}`).join(', ') || 'No runs'}; ${f.records_changed} records changed; ${money(f.spent_24h_cents)} spent.</p></div>
        <div class="card"><h3>What it learned</h3><p>${esc(f.learned || 'Nothing new.')}</p></div>
      </div>
      <h2>Questions for you</h2>
      ${f.questions.map((x) => `<div class="card"><p>${esc(x.text)}</p><div class="row"><input data-q="${x.id}" placeholder="Your answer">
        <button data-ans="${x.id}">Answer</button><button class="ghost" data-dis="${x.id}">Dismiss</button></div></div>`).join('') || '<p class="muted">None.</p>'}
      <h2>Drafts ready</h2><div id="drafts"></div>
      <div class="row"><button class="ghost" id="regen">Regenerate brief</button></div>`;
    const d = await api('list', {entity: 'drafts', status: 'local'});
    const m = await api('list', {entity: 'drafts', status: 'mailbox'});
    $('#drafts').innerHTML = [...m.rows, ...d.rows].map((x) => `<div class="card"><b>${esc(x.subject)}</b> <span class="muted">to ${esc(x.to_addr)} (${esc(x.status === 'mailbox' ? 'in your mailbox drafts' : 'here only')})</span>
      <pre>${esc(x.body)}</pre><div class="row"><button class="ghost" data-sent="${x.id}">I sent it</button><button class="ghost" data-discard="${x.id}">Discard</button></div></div>`).join('') || '<p class="muted">None.</p>';
    on('[data-ans]', 'click', async (e) => { await api('answer_question', {id: +e.target.dataset.ans, answer: $(`[data-q="${e.target.dataset.ans}"]`).value}); route(); });
    on('[data-dis]', 'click', async (e) => { await api('answer_question', {id: +e.target.dataset.dis, dismiss: true}); route(); });
    on('[data-sent]', 'click', async (e) => { await api('set_draft_status', {id: +e.target.dataset.sent, status: 'sent'}); route(); });
    on('[data-discard]', 'click', async (e) => { await api('set_draft_status', {id: +e.target.dataset.discard, status: 'discarded'}); route(); });
    $('#regen').onclick = async () => { await api('run_job', {kind: 'brief'}); toast('Brief queued.'); setTimeout(route, 2500); };
  },

  async '/pipeline'() {
    const p = await api('pipeline');
    main.innerHTML = `<h1>Pipeline <span class="muted">weighted ${dollars(p.weighted_total)}</span></h1><div class="cols">${p.columns.map((c) => `
      <div class="col" data-stage="${esc(c.stage)}"><b>${esc(c.stage)}</b><div class="muted">${dollars(c.amount)} · ${Math.round(c.win_rate * 100)}%</div>
      ${c.deals.map((d) => `<div class="deal" draggable="true" data-id="${d.id}"><a href="/records/deal/${d.id}" data-nav>${esc(d.name)}</a>
        <div class="muted">${esc(d.company || '')} · ${dollars(d.amount)}</div>${d.health ? `<div class="h-${esc(d.health)}">${esc(d.health)}</div>` : ''}${d.waiting_on_us ? '<div class="h-watch">waiting on us</div>' : ''}</div>`).join('')}
      </div>`).join('')}</div><p class="muted">Drag a card to change its stage. Your change locks the stage so the app leaves it alone.</p>`;
    on('.deal', 'dragstart', (e) => e.dataTransfer.setData('text/plain', e.currentTarget.dataset.id));
    on('.col', 'dragover', (e) => { e.preventDefault(); e.currentTarget.classList.add('drop'); });
    on('.col', 'dragleave', (e) => e.currentTarget.classList.remove('drop'));
    on('.col', 'drop', async (e) => {
      e.preventDefault();
      await api('update_record', {entity: 'deal', id: +e.dataTransfer.getData('text/plain'), field: 'stage', value: e.currentTarget.dataset.stage});
      route();
    });
  },

  async '/records'() {
    const kind = new URLSearchParams(location.search).get('t') || 'companies';
    const text = new URLSearchParams(location.search).get('q') || '';
    main.innerHTML = `<h1>Records</h1><div class="row">${['companies', 'people', 'deals'].map((k) => `<a href="/records?t=${k}" data-nav>${k}</a>`).join(' · ')}
      <form id="sf" class="row"><input name="q" value="${esc(text)}" placeholder="Search name, email, domain"><button>Search</button></form>
      <button class="ghost" id="newc">New company</button></div><div id="list"></div>`;
    const ent = {companies: 'company', people: 'person', deals: 'deal'}[kind];
    if (text) {
      const r = await api('search', {text});
      $('#list').innerHTML = table(r[kind], null, (x) => `/records/${ent}/${x.id}`);
    } else {
      const r = await api('list', {entity: kind});
      $('#list').innerHTML = table(r.rows, null, (x) => `/records/${ent}/${x.id}`);
    }
    $('#sf').onsubmit = (e) => { e.preventDefault(); go(`/records?t=${kind}&q=${encodeURIComponent(e.target.q.value)}`); };
    $('#newc').onclick = async () => {
      const domain = prompt('Company website or domain'); if (!domain) return;
      const r = await api('create_record', {entity: 'company', fields: {domain}}); go(`/records/company/${r.id}`);
    };
  },

  async record(entity, id) {
    const r = await api('record', {entity, id: +id});
    const rec = r.record, fields = Object.keys(rec).filter((k) => !['id', 'private', 'sample', 'merged_into', 'created_run', 'ext_id', 'alt_emails'].includes(k));
    const proof = (f) => { const p = r.proof[f]; return p ? `<span class="dot" title="${esc(`${p.quote ? '"' + p.quote + '"' : p.source || ''} - ${p.actor}, ${when(p.at)}${p.item_id ? ', item ' + p.item_id : ''}`)}"></span>` : '<span class="dot none" title="No proof recorded"></span>'; };
    main.innerHTML = `<h1>${esc(rec.name || rec.email)} <span class="muted">${esc(entity)} ${rec.id}</span></h1>
      <div class="card"><table>${fields.map((f) => `<tr><th>${esc(f)}</th><td>${esc(rec[f])}${proof(f)}${r.locks[f] ? '<span class="lock">locked</span>' : ''}</td>
        <td><button class="link" data-edit="${f}">edit</button> ${r.locks[f] ? `<button class="link" data-unlock="${f}">unlock</button>` : `<button class="link" data-lock="${f}">lock</button>`}</td></tr>`).join('')}</table></div>
      ${entity === 'company' ? `
        <h2>People</h2>${table(r.people, ['name', 'email', 'title', 'role'], (x) => `/records/person/${x.id}`)}
        <h2>Deals</h2>${table(r.deals, ['name', 'stage', 'status', 'amount'], (x) => `/records/deal/${x.id}`)}
        <h2>Promises and to-dos</h2>${table(r.tasks, ['title', 'kind', 'due', 'status', 'quote'])}
        <h2>Signals</h2>${table(r.signals, ['type', 'text', 'quote'])}
        <h2>Timeline</h2>${table(r.timeline, ['id', 'kind', 'at', 'direction', 'subject', 'body'])}
        <div class="card"><h3>Add a note</h3><textarea id="note" placeholder="Paste meeting notes or write a note"></textarea>
          <div class="row"><button id="addnote">Add note</button><input id="task" placeholder="New task"><button class="ghost" id="addtask">Create task</button></div></div>` : ''}
      ${entity !== 'deal' ? `<div class="card"><h3>Merge a duplicate into this ${esc(entity)}</h3><div class="row"><input id="other" placeholder="Other ${esc(entity)} id"><button class="ghost" id="merge">Merge</button></div></div>` : ''}`;
    on('[data-edit]', 'click', async (e) => {
      const f = e.target.dataset.edit, v = prompt(`New value for ${f}`, rec[f] ?? ''); if (v === null) return;
      await api('update_record', {entity, id: rec.id, field: f, value: v}); route();
    });
    on('[data-lock]', 'click', async (e) => { await api('lock_field', {entity, id: rec.id, field: e.target.dataset.lock}); route(); });
    on('[data-unlock]', 'click', async (e) => { await api('unlock_field', {entity, id: rec.id, field: e.target.dataset.unlock}); route(); });
    if ($('#addnote')) $('#addnote').onclick = async () => { await api('add_note', {ref: String(rec.id), text: $('#note').value}); route(); };
    if ($('#addtask')) $('#addtask').onclick = async () => { await api('create_task', {title: $('#task').value, company_id: rec.id}); route(); };
    if ($('#merge')) $('#merge').onclick = async () => { const r2 = await api('merge', {entity, keep: rec.id, other: +$('#other').value}); toast(`Merged (run ${r2.run}). Undo it in the work log.`); route(); };
  },

  async '/ask'() {
    main.innerHTML = `<h1>Ask</h1><form id="af" class="card"><textarea name="q" placeholder="Which open deals over $10k have been quiet for two weeks?"></textarea>
      <div class="row"><input name="acct" placeholder="Optional: one account (domain or email)"><button>Ask</button><span class="muted">Paid: charged to the budget, not blocked by it.</span></div></form><div id="ans"></div>`;
    $('#af').onsubmit = async (e) => {
      e.preventDefault(); $('#ans').innerHTML = '<p class="muted">Thinking...</p>';
      const r = await api('ask', {question: e.target.q.value, ...(e.target.acct.value ? {account: e.target.acct.value} : {})});
      if (r.queued_for_team) { $('#ans').innerHTML = `<div class="card">${esc(r.note)}</div>`; return; }
      const chart = r.chart && r.chart.type === 'bar' && r.rows.length ? barChart(r.rows, r.chart.x, r.chart.y) : '';
      $('#ans').innerHTML = `<div class="card"><p>${esc(r.answer)}</p>${chart}<pre>${esc(r.sql)}</pre>${r.error ? `<p class="h-stalled">${esc(r.error)}</p>` : ''}${table(r.rows)}</div>`;
    };
  },

  async '/budget'() {
    const [s, p, st] = await Promise.all([api('spend'), api('plan'), api('status')]);
    const b = s.budget, pct = b.monthly_cap ? Math.min(100, 100 * b.spent_month / b.monthly_cap) : 0;
    main.innerHTML = `<h1>Budget &amp; outcomes</h1>
      <div class="card"><h3>Outcomes</h3><textarea id="oc">${esc(st.outcomes_text || '')}</textarea><button id="saveoc">Save outcomes</button></div>
      <div class="card"><h3>Monthly cap</h3><div class="row"><input id="cap" type="number" min="0" step="1" value="${b.monthly_cap == null ? '' : b.monthly_cap / 100}"> dollars
        <button id="savecap">Set cap</button></div>
        <p>${money(b.spent_month)} spent this month of ${money(b.monthly_cap)}.</p><div class="bar"><i style="width:${pct}%"></i></div>
        <p class="muted">Base spend about ${money(b.base_daily)}/day (${money(b.base_month)}/month) · ranked work today ${money(b.ranked_today)} of ${money(b.daily_share)} · left today ${money(b.left_today)}</p></div>
      <h2>Today's ranked list</h2>
      <table><tr><th></th><th>Work</th><th>Why</th><th>Score</th><th>Est.</th><th>Actual</th><th>Status</th></tr>
      ${p.items.map((it, i) => `<tr class="${i === p.cut_after ? 'cut' : ''} ${it.line === 'below' ? 'below' : ''}"><td><input type="checkbox" data-id="${it.id}"></td><td>${esc(it.title)}</td><td>${esc(it.reason)}</td>
        <td>${Number(it.score).toFixed(2)}</td><td>${money(it.estimate)}</td><td>${money(it.actual_cost)}</td><td>${esc(it.line === 'below' ? 'below the line' : it.status)}</td></tr>`).join('')}</table>
      <p>More budget would buy ${p.more_budget_would_buy.items} items for ${money(p.more_budget_would_buy.cost_cents)} (expected value ${money(p.more_budget_would_buy.value_cents)}).</p>
      <button id="runnow" class="ghost">Run selected now</button>
      <h2>Spend by kind (30 days)</h2>${table(s.by_kind_30d.map((r) => ({kind: r.what, base: r.base ? 'base' : 'ranked', cost: money(r.cost), runs: r.n})))}
      <h2>Scorecards</h2>${table(s.scorecards)}`;
    $('#saveoc').onclick = async () => { const r = await api('set_outcomes', {text: $('#oc').value}); toast(`Saved ${r.outcomes.length} outcomes.`); route(); };
    $('#savecap').onclick = async () => { await api('set_monthly_cap', {dollars: Number($('#cap').value)}); route(); };
    $('#runnow').onclick = async () => {
      const ids = [...main.querySelectorAll('input[data-id]:checked')].map((x) => +x.dataset.id);
      if (!ids.length) return toast('Pick items first.');
      const est = p.items.filter((x) => ids.includes(x.id)).reduce((a, x) => a + Number(x.estimate), 0);
      if (!confirm(`Run ${ids.length} items now for about ${money(est)}? This is charged even past today's share.`)) return;
      const r = await api('run_items_now', {ids}); toast(r.note || 'Running.');
    };
  },

  async '/log'() {
    const r = await api('runs');
    main.innerHTML = `<h1>Work log</h1><table><tr><th>Run</th><th>Label</th><th>Trigger</th><th>Status</th><th>Cost</th><th>Changes</th><th>Summary</th><th></th></tr>
      ${r.runs.map((x) => `<tr><td><a href="#" data-open="${x.id}">${x.id}</a></td><td>${esc(x.label || x.job)}</td><td>${esc(x.trigger || x.actor || '')}</td><td>${esc(x.status)}${x.undone_at ? ' (undone)' : ''}</td>
        <td>${money(x.cost)}</td><td>${x.changes}</td><td>${esc(x.summary)}</td><td>${x.undone_at ? '' : `<button class="link" data-undo="${x.id}">Undo</button>`}</td></tr>`).join('')}</table><div id="detail"></div>`;
    on('[data-open]', 'click', async (e) => {
      e.preventDefault(); const d = await api('run', {id: +e.target.dataset.open});
      $('#detail').innerHTML = `<h2>Run ${d.run.id}</h2><h3>Steps</h3>${table(d.steps)}<h3>Field changes</h3>${table(d.changes)}<h3>Spend</h3>${table(d.spend)}`;
    });
    on('[data-undo]', 'click', async (e) => {
      if (!confirm('Undo this run? It can be undone once.')) return;
      const u = await api('undo', {run_id: +e.target.dataset.undo}); toast(u.note || 'Undone.'); route();
    });
  },

  async '/settings'() {
    const [s, st, pl, ins, tk] = await Promise.all([api('settings'), api('status'), api('privacy_list'), api('instructions'), api('token_list')]);
    main.innerHTML = `<h1>Settings</h1>
      <div class="card"><h3>Your company</h3>
        <label>Name</label><input id="cn" value="${esc(s.company_name || '')}"><label>Website / domain</label><input id="cd" value="${esc(s.domain || '')}">
        <label>What we sell</label><textarea id="cw">${esc(s.what_we_sell || '')}</textarea><label>Slack webhook for the brief</label><input id="sl" value="${esc(s.slack_url || '')}" size="50">
        <div class="row"><button id="savec">Save</button></div></div>
      <div class="card"><h3>Connections</h3>${table(st.connections, ['kind', 'address', 'status', 'last_sync', 'last_error'])}
        <div class="row"><button class="ghost" data-connect="mail">Connect mail</button><button class="ghost" data-connect="calendar">Connect calendar</button><button class="ghost" id="refresh">Check connections</button></div>
        <p class="muted">Mail and calendar go through PixelStaff. The app can read and make drafts; it can never send.</p></div>
      <div class="card"><h3>Schedule</h3><p>Hourly reading is <b>${s.schedule_on ? 'on' : 'off'}</b>.</p><button class="ghost" id="sched">${s.schedule_on ? 'Turn off' : 'Turn on'}</button>
        <h3>Backfill</h3><div class="row"><input id="bm" type="number" min="1" max="24" value="3"> months <button class="ghost" id="bf">Estimate</button></div></div>
      <div class="card"><h3>Privacy list</h3>${table(pl.rules, ['id', 'kind', 'value'])}
        <div class="row"><select id="pk"><option>email</option><option>domain</option></select><input id="pv" placeholder="person@x.com or x.com"><button class="ghost" id="padd">Add</button><input id="prm" placeholder="rule id" size="6"><button class="ghost" id="prmb">Remove</button></div></div>
      <div class="card"><h3>Standing instructions</h3>${table(ins.instructions, ['id', 'text'])}
        <div class="row"><input id="it" size="50" placeholder="Never email anyone at competitor.com"><button class="ghost" id="iadd">Add</button><input id="irm" placeholder="id" size="5"><button class="ghost" id="irmb">Remove</button></div></div>
      <div class="card"><h3>Agent tokens</h3>${table(tk.tokens, ['name', 'prefix', 'scope', 'last_used', 'revoked_at'])}
        <div class="row"><input id="tn" placeholder="crm-clerk"><select id="ts"><option value="write">read+write</option><option value="read">read</option></select><button class="ghost" id="tadd">Create</button><button class="ghost" id="trev">Revoke by name</button></div><div id="tout"></div></div>
      <div class="card"><h3>Lead webhook</h3><p>${s.webhook_secret ? 'A secret is set.' : 'Not set.'}</p><button class="ghost" id="wh">Make a new webhook URL</button><div id="whout"></div></div>
      <div class="card"><h3>Sample data</h3><button class="ghost" id="sload">Load sample data</button> <button class="ghost" id="sclear">Clear sample data</button></div>
      <div class="card"><h3>Import from an old CRM</h3><div class="row">${['companies', 'people', 'deals'].map((k) => `<label>${k}.csv <input type="file" accept=".csv" data-imp="${k}"></label>`).join('')}</div>
        <div class="row"><button class="ghost" id="dry">Dry run</button><button id="imp">Import</button></div><div id="impout"></div></div>
      <div class="card"><h3>Export</h3><a href="/export.csv">Download CSV</a></div>`;
    $('#savec').onclick = async () => { await api('settings_set', {values: {company_name: $('#cn').value, domain: $('#cd').value, what_we_sell: $('#cw').value, slack_url: $('#sl').value || null}}); toast('Saved.'); route(); };
    on('[data-connect]', 'click', async (e) => { const r = await api('connect', {kind: e.target.dataset.connect}); window.open(r.url, '_blank', 'noopener'); toast('Finish sign-in in the new tab, then press Check connections.'); });
    $('#refresh').onclick = async () => { await api('refresh_connections'); route(); };
    $('#sched').onclick = async () => {
      if (s.schedule_on) { await api('schedule', {on: false}); return route(); }
      const r = await api('schedule', {on: true}); if (r.needs_yes && confirm(r.note)) { await api('schedule', {on: true, confirm: true}); route(); }
    };
    $('#bf').onclick = async () => {
      const r = await api('backfill', {months: +$('#bm').value});
      if (confirm(`Backfill ${r.months} months: about ${r.connector_calls_estimate} connector calls, about ${money(r.cost_cents_estimate)}. Start?`)) { await api('backfill', {months: r.months, confirm: true}); toast('Backfill queued.'); }
    };
    $('#padd').onclick = async () => { await api('privacy_add', {kind: $('#pk').value, value: $('#pv').value}); route(); };
    $('#prmb').onclick = async () => { await api('privacy_remove', {id: +$('#prm').value}); route(); };
    $('#iadd').onclick = async () => { await api('add_instruction', {text: $('#it').value}); route(); };
    $('#irmb').onclick = async () => { await api('remove_instruction', {id: +$('#irm').value}); route(); };
    $('#tadd').onclick = async () => { const r = await api('token_create', {name: $('#tn').value, scope: $('#ts').value}); $('#tout').innerHTML = `<pre>${esc(r.token)}</pre><p class="muted">${esc(r.note)}</p>`; };
    $('#trev').onclick = async () => { await api('token_revoke', {name: $('#tn').value}); route(); };
    $('#wh').onclick = async () => { const r = await api('webhook_rotate'); $('#whout').innerHTML = `<pre>${esc(location.origin + r.path)}</pre><p class="muted">${esc(r.note)}</p>`; };
    $('#sload').onclick = async () => { await api('sample', {do: 'load'}); toast('Sample data loaded.'); };
    $('#sclear').onclick = async () => { await api('sample', {do: 'clear'}); toast('Sample data cleared.'); };
    const files = async () => { const o = {}; for (const el of main.querySelectorAll('[data-imp]')) if (el.files[0]) o[el.dataset.imp] = await el.files[0].text(); return o; };
    const show = (r) => { $('#impout').innerHTML = `<p>Would import: ${esc(JSON.stringify(r.would_import))}${r.run ? ` (run ${r.run}, undo in the work log)` : ''}</p>${table(r.left_out)}`; };
    $('#dry').onclick = async () => show(await api('import_csv', {files: await files()}));
    $('#imp').onclick = async () => { if (confirm('Import these records? It can be undone from the work log.')) show(await api('import_csv', {files: await files(), confirm: true})); };
  },
};

function barChart(rows, x, y) {
  const vals = rows.slice(0, 20).map((r) => Number(r[y]) || 0), max = Math.max(...vals, 1);
  return '<div>' + rows.slice(0, 20).map((r, i) => `<div class="row"><span style="width:160px">${esc(r[x])}</span><div class="bar" style="flex:1"><i style="width:${100 * vals[i] / max}%"></i></div><span>${esc(r[y])}</span></div>`).join('') + '</div>';
}

// ---- router -----------------------------------------------------------------------------------------------------
async function route() {
  const path = location.pathname, m = path.match(/^\/records\/(company|person|deal)\/(\d+)$/);
  document.querySelectorAll('nav a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === path || (path.startsWith('/records') && a.getAttribute('href') === '/records')));
  try {
    if (m) await pages.record(m[1], m[2]); else await (pages[path] || pages['/'])();
  } catch (e) { if (!main.innerHTML || main.innerHTML.includes('Loading')) main.innerHTML = `<p class="h-stalled">${esc(e.message)}</p>`; }
  api('status').then((s) => { const b = $('#qcount'); b.hidden = !s.open_questions; b.textContent = s.open_questions; }).catch(() => {});
}
function go(href) { history.pushState(null, '', href); route(); }
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[data-nav]');
  if (a && !e.metaKey && !e.ctrlKey) { e.preventDefault(); go(a.getAttribute('href')); }
});
window.addEventListener('popstate', route);
$('#logout').onclick = async () => { await fetch('/logout', {method: 'POST', headers: {'x-csrf-token': csrf()}}); location.href = '/login'; };
route();
