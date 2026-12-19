'use strict';
const $ = id => document.getElementById(id);

/* ---------- tiny DOM helpers: all text goes through textContent / text nodes, never innerHTML ---------- */
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v; else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k === 'value') n.value = v; else if (v === true) n.setAttribute(k, ''); else n.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return n;
}
function icon(d) {
  const ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg');
  s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '2'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  for (const part of d) { const p = document.createElementNS(ns, 'path'); p.setAttribute('d', part); s.append(p); }
  return s;
}
const money = n => n == null ? '—' : Number(n).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const fmtDate = iso => { if (!iso) return ''; const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString(undefined, {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'}); };
let toastTimer;
function toast(msg, isErr) {
  const t = $('toast'); t.textContent = msg; t.style.background = isErr ? '#c0392b' : '#222'; t.style.display = 'block';
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.style.display = 'none', isErr ? 8000 : 3500);
}
async function api(path, opts) {
  let res;
  try { res = await fetch(path, opts); } catch (e) { throw new Error('Cannot reach the app. Is it still running?'); }
  let body = null; try { body = await res.json(); } catch (e) {}
  if (!res.ok) {
    const d = body && (body.detail || body.error);
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map(x => x.msg).join('; ') : ('HTTP ' + res.status));
  }
  return body;
}
const form = obj => { const f = new FormData(); for (const [k, v] of Object.entries(obj)) f.append(k, v); return f; };
function busy(btn, text, fn) {
  const old = btn.textContent; btn.disabled = true; btn.replaceChildren(el('span', {class: 'spin'}), text);
  return Promise.resolve().then(fn).finally(() => { btn.textContent = old; btn.disabled = false; });
}
function dialog(title, text, {input, okLabel = 'OK', danger = false, placeholder = ''} = {}) {
  return new Promise(resolve => {
    const field = input ? el('input', {type: 'text', placeholder, maxlength: 300}) : null;
    const dlg = el('dialog', {}, el('h3', {}, title), text ? el('p', {}, text) : null, field,
      el('div', {class: 'row'},
        el('button', {class: 'btn sec', type: 'button', onclick: () => dlg.close('cancel')}, 'Cancel'),
        el('button', {class: 'btn' + (danger ? ' danger' : ''), type: 'button', onclick: () => dlg.close('ok')}, okLabel)));
    dlg.addEventListener('close', () => { const ok = dlg.returnValue === 'ok'; const v = field ? field.value : ''; dlg.remove(); resolve(ok ? (input ? v : true) : null); });
    if (field) field.addEventListener('keydown', e => { if (e.key === 'Enter') dlg.close('ok'); });
    document.body.append(dlg); dlg.showModal(); if (field) field.focus();
  });
}

/* ---------- constants ---------- */
const TYPE_INFO = {
  exact: ['Exact', 'Same reference, amount and date (within tolerance).'],
  fuzzy: ['Fuzzy', 'Same amount and date, similar name — no reference needed.'],
  probabilistic: ['Probabilistic', 'Learned from your data: likely the same item although the rules rejected it. The evidence shows what drove it.'],
  partial: ['Partial', 'One item equals the sum of several (e.g. one payment for 3 invoices).'],
  combination: ['Combination', 'Several items on one side equal the sum of several on the other.'],
};
const EXC_LABEL = {unmatched: 'No counterpart', amount_mismatch: 'Amount differs', date_mismatch: 'Date too far apart', vendor_mismatch: 'Name differs'};
const SRC_LABEL = {gl: 'General Ledger', bank: 'Bank Statement', subledger: 'Subledger', processor: 'Payment Processor'};
const PRESETS = {strict: [0, 0, 0.9], normal: [0.01, 3, 0.8], loose: [1, 7, 0.7]};
const ICONS = {
  dashboard: ['M3 3h7v9H3z', 'M14 3h7v5h-7z', 'M14 12h7v9h-7z', 'M3 16h7v5H3z'],
  reconcile: ['M3 12h18', 'M8 7l-5 5 5 5', 'M16 7l5 5-5 5'],
  history: ['M3 12a9 9 0 1 0 3-6.7', 'M3 4v5h5', 'M12 8v4l3 2'],
  ai: ['M12 3l1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7z', 'M19 15l.7 2.3L22 18l-2.3.7L19 21l-.7-2.3L16 18l2.3-.7z'],
};

/* ---------- shared results view (used by the live page and by History) ---------- */
const txnMeta = t => [t.date, t.reference, t.vendor].filter(Boolean).join(' · ');
function memberLine(m) { return el('div', {class: 'm'}, el('span', {class: 's'}, m.source_name || '?'), el('span', {class: 'amt'}, money(m.amount)), el('span', {class: 'muted'}, txnMeta(m))); }
function evidenceLine(g) {
  const ev = (g.criteria && g.criteria.evidence) || {}, parts = Object.entries(ev).map(([k, v]) => `${k} ${v > 0 ? '+' : ''}${v}`);
  return parts.length ? el('div', {class: 'hint', title: 'Match weights (log2): positive supports the match, negative argues against it'}, parts.join(' · ')) : null;
}
function typeBadge(t) { const i = TYPE_INFO[t] || [t, '']; return el('span', {class: 'typebadge ' + t, title: i[1]}, i[0]); }
function matchesText(s, q) { return !q || s.toLowerCase().includes(q.toLowerCase()); }
const txnText = t => [t.source_name, t.date, t.reference, t.vendor, t.description, t.amount].join(' ');
const groupDiff = (g, ignoreSign) => {
  const sums = {};
  for (const m of g.members) sums[m.source_id] = (sums[m.source_id] || 0) + (ignoreSign ? Math.abs(m.amount || 0) : (m.amount || 0));
  const v = Object.values(sums); return v.length > 1 ? Math.round((Math.max(...v) - Math.min(...v)) * 100) / 100 : 0;
};

function resultsView(data, vs, opts) {
  const s = data.summary, readonly = !!opts.readonly, params = s.params || {};
  const root = el('div');
  const open = s.open_exceptions, closed = s.exceptions - open;

  // status banner: driven by everything that still needs a human (transactions nothing explains + totals that differ)
  // status banner: "to review" = items with NO counterpart anywhere; differences are matched groups whose totals differ
  const review = s.to_review != null ? s.to_review : open, diffs = s.differences || 0;
  if (review === 0 && diffs === 0) root.append(el('div', {class: 'banner ok'}, el('b', {}, 'Reconciled ✓ '),
    closed ? `${closed} item(s) were resolved or dismissed.` : 'Every transaction has a counterpart and every total agrees.'));
  else root.append(el('div', {class: 'banner warn'},
    review ? el('b', {}, `${review.toLocaleString()} item${review === 1 ? '' : 's'} with no counterpart anywhere`) : el('b', {}, 'Every item has a counterpart'),
    review ? ' — listed in “Needs review”. ' : '. ',
    diffs ? `${diffs.toLocaleString()} matched group(s) have a difference (outstanding, overpaid or short) — see “Totals”.` : ''));

  for (const n of (s.notes || [])) root.append(el('div', {class: 'banner info'}, 'ℹ ' + n));
  for (const c of (s.checks || [])) root.append(el('div', {class: 'banner ' + (c.status === 'ok' ? 'ok' : 'warn')}, (c.status === 'ok' ? '✓ ' : '⚠ ') + c.check + ': ' + c.detail));
  if (s.low_confidence_groups) root.append(el('div', {class: 'banner warn'}, `⚠ ${s.low_confidence_groups} match(es) are LOW confidence (50%): the amounts and dates fit, but no shared ID or name supports them. Check them in the Matched tab before trusting them.`));

  // stats: what has a counterpart (matched one-to-one, in a composite or explained by a total) vs what has none
  const tile = (v, l, extra) => el('div', {class: 'stat'}, el('b', {}, v), el('span', {}, l), extra);
  const rate = s.reconciled_rate != null ? s.reconciled_rate : s.match_rate;
  root.append(el('div', {class: 'stats'},
    tile(s.total_transactions.toLocaleString(), 'Transactions compared'),
    tile((s.with_counterpart != null ? s.with_counterpart : s.matched_transactions).toLocaleString(), 'Have a counterpart'),
    tile((s.fully_reconciled != null ? s.fully_reconciled : s.matched_transactions).toLocaleString(), 'Fully reconciled'),
    tile(diffs.toLocaleString(), 'Groups with a difference'),
    tile((s.no_counterpart != null ? s.no_counterpart : open).toLocaleString(), 'No counterpart'),
    tile(rate + '%', 'Reconciled', el('div', {class: 'bar'}, el('i', {style: `width:${Math.min(100, rate)}%`})))));

  // tabs
  const tabs = [['matches', 'Matched', null], ['review', 'Needs review', open || null]];
  if ((data.totals || []).length) tabs.push(['totals', 'Totals', null]);
  tabs.push(['sources', 'By source', null]);
  tabs.push(['checks', 'Checks', null], ['signoff', 'Sign-off', null], ['queries', 'Queries', open || null]);
  if (!readonly) tabs.push(['insights', 'Insights', null]);
  const tabBar = el('div', {class: 'tabs', role: 'tablist'}), body = el('div');
  const show = key => {
    vs.tab = key;
    for (const b of tabBar.children) b.classList.toggle('active', b.dataset.tab === key);
    body.replaceChildren({matches: matchesTab, review: reviewTab, totals: totalsTab, sources: sourcesTab, insights: insightsTab,
      checks: checksTab, signoff: signoffTab, queries: queriesTab}[key](data, vs, opts));
  };
  for (const [key, label, pill] of tabs) tabBar.append(el('button', {class: 'tab', 'data-tab': key, role: 'tab', onclick: () => show(key)}, label, pill ? el('span', {class: 'pill'}, pill) : null));
  root.append(tabBar, body);
  if (!tabs.some(t => t[0] === vs.tab)) vs.tab = 'matches';
  show(vs.tab);
  return root;
}

function searchBox(vs, key, redraw) {   // each tab keeps its own search text
  return el('input', {type: 'text', placeholder: 'Search…', value: vs[key] || '', 'aria-label': 'Search', style: 'min-width:200px',
    oninput: e => { vs[key] = e.target.value; redraw(); }});
}

function matchesTab(data, vs, opts) {
  const wrap = el('div'), list = el('div', {class: 'tablewrap'});
  const params = data.summary.params || {};
  const types = [...new Set(data.match_groups.map(g => g.type))];
  const redraw = () => {
    const rows = data.match_groups.map((g, i) => [g, i]).filter(([g]) => (vs.type || 'all') === 'all' || g.type === vs.type)
      .filter(([g]) => matchesText(g.members.map(txnText).join(' '), vs.q_matches));
    if (!rows.length) { list.replaceChildren(el('div', {class: 'empty'}, el('b', {}, data.match_groups.length ? 'No matches for this filter' : 'Nothing matched'),
      data.match_groups.length ? 'Clear the search or the type filter.' : 'Try the Loose preset, or check that the files cover the same period.')); return; }
    list.replaceChildren(el('table', {},
      el('thead', {}, el('tr', {}, ...['Group', 'Type', 'Confidence', 'Transactions in the group', 'Difference'].map((h, i) => el('th', {class: i === 2 || i === 4 ? 'num' : ''}, h)))),
      el('tbody', {}, rows.map(([g, i]) => { const d = groupDiff(g, params.ignore_sign), bad = Math.abs(d) > (params.amount_tolerance || 0) + 1e-6;
        return el('tr', {class: i % 2 ? 'g-odd' : 'g-even'}, el('td', {}, 'G' + String(i + 1).padStart(3, '0')), el('td', {}, typeBadge(g.type), evidenceLine(g)),
          el('td', {class: 'num'}, Math.round(g.confidence * 100) + '%'), el('td', {}, g.members.map(memberLine)),
          el('td', {class: 'num ' + (bad ? 'diff-bad' : 'diff-ok')}, money(d))); }))));
  };
  const typeSel = el('select', {'aria-label': 'Filter by type', onchange: e => { vs.type = e.target.value; redraw(); }},
    el('option', {value: 'all'}, 'All types'), types.map(t => el('option', {value: t, selected: vs.type === t}, (TYPE_INFO[t] || [t])[0])));
  wrap.append(el('div', {class: 'legend'}, Object.entries(TYPE_INFO).filter(([k]) => types.includes(k)).map(([k, [l, h]]) => el('div', {}, typeBadge(k), h))),
    el('div', {class: 'toolbar'}, typeSel, searchBox(vs, 'q_matches', redraw)), list);
  redraw(); return wrap;
}

function reviewTab(data, vs, opts) {
  const wrap = el('div'), list = el('div', {class: 'tablewrap'});
  const readonly = !!opts.readonly;
  if (!vs.status) vs.status = 'open';
  const redraw = () => {
    const rows = data.exceptions.filter(e => vs.status === 'all' || e.status === vs.status).filter(e => matchesText(txnText(e.transaction) + e.reason, vs.q_review));
    if (!rows.length) { list.replaceChildren(el('div', {class: 'empty'}, el('b', {}, vs.status === 'open' ? 'Nothing left to review 🎉' : 'No items in this view'),
      vs.status === 'open' && data.exceptions.length ? 'Switch the filter to “All” to see resolved and dismissed items.' : '')); return; }
    list.replaceChildren(el('table', {},
      el('thead', {}, el('tr', {}, ...['Source', 'Transaction', 'Amount', 'What happened', 'Closest candidate', 'Status', readonly ? null : 'Actions'].filter(Boolean).map((h, i) => el('th', {class: i === 2 ? 'num' : ''}, h)))),
      el('tbody', {}, rows.map(e => reviewRow(e, readonly, opts.onChange)))));
  };
  const statusSel = el('select', {'aria-label': 'Filter by status', onchange: e => { vs.status = e.target.value; redraw(); }},
    ['open', 'resolved', 'dismissed', 'all'].map(v => el('option', {value: v, selected: vs.status === v}, v === 'all' ? 'All statuses' : v[0].toUpperCase() + v.slice(1))));
  wrap.append(el('div', {class: 'toolbar'}, statusSel, searchBox(vs, 'q_review', redraw)), list);
  redraw();
  api('/api/comments/counts').then(r => { commentCounts = r.counts || {}; redraw(); }).catch(() => {});
  return wrap;
}

let commentCounts = {};
function commentThread(e, readonly) {
  const box = el('div', {class: 'thread', hidden: true}), listEl = el('div');
  const draw = async () => {
    try {
      const r = await api(`/api/exceptions/${encodeURIComponent(e.id)}/comments`);
      commentCounts[e.id] = r.comments.length;
      listEl.replaceChildren(...(r.comments.length ? r.comments.map(c => el('div', {class: 'c'}, el('b', {}, c.author), ' ', el('small', {}, fmtDate(c.at)), el('div', {}, c.comment)))
        : [el('div', {class: 'muted'}, 'No comments yet.')]));
    } catch (err) { listEl.replaceChildren(el('div', {class: 'muted'}, err.message)); }
  };
  const input = el('input', {type: 'text', placeholder: 'Add a comment…', maxlength: 300});
  const add = async () => {
    if (!input.value.trim()) return;
    const name = await reviewerName(); if (!name) return;
    try { await api(`/api/exceptions/${encodeURIComponent(e.id)}/comments`, {method: 'POST', body: form({comment: input.value, author: name})}); input.value = ''; await draw(); }
    catch (err) { toast(err.message, true); }
  };
  input.addEventListener('keydown', ev => { if (ev.key === 'Enter') add(); });
  box.append(listEl, readonly ? null : el('div', {class: 'add'}, input, el('button', {class: 'btn small', onclick: add}, 'Add')));
  return {box, toggle: () => { box.hidden = !box.hidden; if (!box.hidden) draw(); }};
}

function reviewRow(e, readonly, onChange) {
  const t = e.transaction;
  const thread = commentThread(e, readonly);
  const explainBox = el('div', {class: 'explain', hidden: !e.ai_explanation}, e.ai_explanation || '');
  const act = (label, cls, fn) => el('button', {class: 'btn small ' + cls, onclick: fn}, label);
  const buttons = [];
  const commentBtn = act(commentCounts[e.id] ? `💬 ${commentCounts[e.id]}` : '💬 Comments', 'sec', thread.toggle);
  if (!readonly) buttons.push(commentBtn);
  if (!readonly) {
    buttons.push(act('Explain', 'sec', async ev => { ev.target.disabled = true;
      try { const r = await api(`/api/exceptions/${encodeURIComponent(e.id)}/explain`, {method: 'POST'});
        explainBox.textContent = r.explanation + (r.ai_used ? '' : '\n(AI is off — open “AI settings” in the sidebar to add a model.)'); explainBox.hidden = false; }
      catch (err) { toast(err.message, true); } ev.target.disabled = false; }));
    if (e.status === 'open') buttons.push(act('Resolve', '', () => setStatus(e, 'resolved', onChange)), act('Dismiss', 'sec', () => setStatus(e, 'dismissed', onChange)));
    else buttons.push(act('Reopen', 'sec', () => setStatus(e, 'open', onChange)));
  }
  return el('tr', {class: e.status === 'open' ? 'open' : 'closed'},
    el('td', {}, t.source_name), el('td', {}, el('div', {}, t.date), el('div', {class: 'muted'}, [t.reference, t.vendor].filter(Boolean).join(' · '))),
    el('td', {class: 'num'}, money(t.amount)),
    el('td', {}, el('b', {}, EXC_LABEL[e.type] || e.type), el('div', {class: 'muted'}, e.reason),
      e.resolution ? el('div', {class: 'muted'}, `Note (${e.resolved_by || 'user'}): ${e.resolution}`) : null, explainBox,
      readonly && commentCounts[e.id] ? el('div', {style: 'margin-top:6px'}, commentBtn) : null, thread.box),
    el('td', {}, e.suggested.length ? [e.suggested.map(memberLine), el('div', {class: 'muted'}, 'confidence ' + Math.round((e.confidence || 0) * 100) + '%')] : '—'),
    el('td', {}, e.status[0].toUpperCase() + e.status.slice(1)),
    readonly ? null : el('td', {}, el('div', {class: 'actions'}, buttons)));
}

function sourcesTab(data) {
  const matched = {}, unmatched = {};
  for (const g of data.match_groups) for (const m of g.members) (matched[m.source_id] = matched[m.source_id] || []).push(m);
  for (const [sid, list] of Object.entries(data.unmatched)) unmatched[sid] = list;
  const sum = l => (l || []).reduce((a, t) => a + (t.amount || 0), 0);
  return el('div', {class: 'tablewrap'}, el('table', {},
    el('thead', {}, el('tr', {}, ...['Source', 'Type', 'Records', 'Total amount', 'Matched', 'Matched amount', 'Unmatched', 'Unmatched amount'].map((h, i) => el('th', {class: i > 1 ? 'num' : ''}, h)))),
    el('tbody', {}, data.sources.map(s => el('tr', {}, el('td', {}, el('b', {}, s.name)), el('td', {}, el('span', {class: 'tag ' + s.type}, SRC_LABEL[s.type] || s.type)),
      el('td', {class: 'num'}, s.record_count), el('td', {class: 'num'}, money(sum(matched[s.id]) + sum(unmatched[s.id]))),
      el('td', {class: 'num'}, (matched[s.id] || []).length), el('td', {class: 'num'}, money(sum(matched[s.id]))),
      el('td', {class: 'num'}, (unmatched[s.id] || []).length), el('td', {class: 'num'}, money(sum(unmatched[s.id]))))))));
}

const T_CLASS = {balanced: 'exact', close: 'exact', a_higher: 'fuzzy', b_higher: 'fuzzy', only_a: 'bad', only_b: 'muted'};
const tLabel = (L, k) => ({balanced: 'Balanced', close: 'Close (small difference)', a_higher: `${L.a_source} higher`, b_higher: `${L.b_source} higher`,
  only_a: `Only in ${L.a_source}`, only_b: `Only in ${L.b_source}`})[k];
const itemLine = i => el('div', {class: 'm'}, el('span', {class: 'amt'}, money(i.amount)), el('span', {class: 'muted'}, [i.date, i.reference, i.note].filter(Boolean).join(' · ')));

function totalsTab(data, vs) {
  const links = data.totals || [], wrap = el('div');
  if (vs.link >= links.length) vs.link = 0;
  const L = links[vs.link], sm = L.summary;
  if (vs.tstatus === 'attention' && sm.a_higher + sm.b_higher + sm.only_a === 0) vs.tstatus = 'all';   // nothing to chase: show everything
  const list = el('div', {class: 'tablewrap tlist'});
  const wanted = r => vs.tstatus === 'all' ? true : vs.tstatus === 'attention' ? ['a_higher', 'b_higher', 'only_a'].includes(r.status) : r.status === vs.tstatus;
  const redraw = () => {
    const all = L.rows.filter(wanted).filter(r => matchesText([r.key, r.label].join(' '), vs.q_totals));
    if (!all.length) { list.replaceChildren(el('div', {class: 'empty'}, el('b', {}, 'Nothing in this view'), 'Pick another status above.')); return; }
    const rows = all.slice(0, vs.tlimit), body = [];
    for (const r of rows) {
      const k = vs.link + '|' + r.key, open = !!vs.openRows[k];
      body.push(el('tr', {}, el('td', {}, el('button', {class: 'btn link small', onclick: () => { vs.openRows[k] = !open; redraw(); }}, open ? '▾' : '▸'), ' ', r.key,
          r.label ? el('div', {class: 'muted'}, r.label) : null,
          r.probability != null ? el('div', {class: 'hint'}, `Match probability ${Math.round(r.probability * 100)}% · evidence: ` + Object.entries(r.evidence || {}).map(([k, v]) => `${k} ${v}`).join(', ')) : null),
        el('td', {class: 'num'}, r.a_count), el('td', {class: 'num'}, money(r.a_total)), el('td', {class: 'num'}, r.b_count), el('td', {class: 'num'}, money(r.b_total)),
        el('td', {class: 'num ' + (r.status === 'balanced' ? 'diff-ok' : 'diff-bad')}, money(r.difference)),
        el('td', {}, el('span', {class: 'typebadge ' + T_CLASS[r.status]}, tLabel(L, r.status)))));
      if (open) body.push(el('tr', {}, el('td', {colspan: 7, class: 'items'},
        el('div', {}, el('h5', {}, `${L.a_source} (${r.a_count})`), r.a_items.map(itemLine), r.a_more ? el('div', {class: 'hint'}, `+ ${r.a_more} more`) : null),
        el('div', {}, el('h5', {}, `${L.b_source} (${r.b_count})`), r.b_items.map(itemLine), r.b_more ? el('div', {class: 'hint'}, `+ ${r.b_more} more`) : null))));
    }
    list.replaceChildren(el('table', {},
      el('thead', {}, el('tr', {}, ...[L.key_label, `${L.a_source} items`, `${L.a_source} total`, `${L.b_source} items`, `${L.b_source} total`, 'Difference', 'Status']
        .map((x, i) => el('th', {class: i >= 1 && i <= 5 ? 'num' : '', title: x}, x)))), el('tbody', {}, body)),
      all.length > rows.length ? el('div', {style: 'margin-top:8px'}, el('button', {class: 'btn sec small', onclick: () => { vs.tlimit += 200; redraw(); }}, `Show more (${all.length - rows.length} left)`)) : null);
  };
  const chip = (key, label, n) => el('button', {class: 'chip-btn' + (vs.tstatus === key ? ' on' : ''), onclick: () => { vs.tstatus = key; vs.tlimit = 100; wrap.replaceWith(totalsTab(data, vs)); }}, n == null ? label : `${label} (${n})`);
  wrap.append(
    links.length > 1 ? el('div', {class: 'chips-row'}, links.map((x, i) => el('button', {class: 'chip-btn' + (i === vs.link ? ' on' : ''),
      onclick: () => { vs.link = i; vs.tstatus = 'attention'; vs.tlimit = 100; wrap.replaceWith(totalsTab(data, vs)); }}, x.title))) : el('h3', {style: 'font-size:1rem'}, L.title),
    el('p', {class: 'muted', style: 'margin:4px 0 8px'}, L.note),
    el('p', {}, el('b', {}, `${L.a_source}: ${money(sm.a_total)}`), ` · `, el('b', {}, `${L.b_source}: ${money(sm.b_total)}`), ` · difference `, el('b', {}, money(sm.difference))),
    el('div', {class: 'chips-row'}, chip('attention', 'Needs attention', sm.a_higher + sm.b_higher + sm.only_a), chip('balanced', 'Balanced', sm.balanced), sm.close ? chip('close', 'Close', sm.close) : null,
      chip('a_higher', `${L.a_source} higher`, sm.a_higher), chip('b_higher', `${L.b_source} higher`, sm.b_higher), chip('only_a', `Only in ${L.a_source}`, sm.only_a),
      chip('only_b', `Only in ${L.b_source}`, sm.only_b), chip('all', 'All', sm.rows)),
    el('div', {class: 'toolbar'}, searchBox(vs, 'q_totals', redraw)), list);
  redraw();
  return wrap;
}

function insightsTab() {
  const dupOut = el('div', {style: 'margin-top:10px'}), aiOut = el('div', {style: 'margin-top:10px'});
  const dupBtn = el('button', {class: 'btn', onclick: ev => busy(ev.currentTarget, 'Checking…', async () => {
    try {
      const r = await api('/api/duplicates');
      if (!r.duplicates.length) { dupOut.replaceChildren(el('p', {class: 'muted'}, 'No possible duplicates found.')); return; }
      dupOut.replaceChildren(el('div', {class: 'tablewrap'}, el('table', {},
        el('thead', {}, el('tr', {}, ...['File', 'Likelihood', 'Item 1', 'Item 2'].map(x => el('th', {}, x)))),
        el('tbody', {}, r.duplicates.map(d => el('tr', {}, el('td', {}, d.source_name),
          el('td', {title: d.method === 'splink' ? 'Probabilistic model (Splink)' : 'Rule: same amount, same reference or vendor, dates close'}, Math.round(d.probability * 100) + '%'),
          el('td', {}, memberLine(d.a)), el('td', {}, memberLine(d.b))))))));
    } catch (err) { toast(err.message, true); }
  })}, 'Check for duplicates');
  const aiBtn = el('button', {class: 'btn', onclick: async ev => { ev.target.disabled = true; aiOut.textContent = 'Analysing…';
    try { const r = await api('/api/anomalies'); aiOut.replaceChildren(r.anomalies.length ? el('ul', {style: 'margin-left:18px'}, r.anomalies.map(a => el('li', {}, a)))
      : el('p', {class: 'muted'}, aiConfigured ? 'No anomalies reported.' : 'AI is not configured, so no analysis was run.')); }
    catch (err) { aiOut.textContent = ''; toast(err.message, true); } ev.target.disabled = false; }}, 'Run AI anomaly detection');
  return el('div', {},
    el('h3', {style: 'font-size:1rem'}, 'Possible duplicates'),
    el('p', {class: 'muted'}, 'Items that look like the same transaction entered twice within one file (same amount, close dates, same vendor or reference — typos tolerated). Works without AI.'),
    el('div', {style: 'margin-top:8px'}, dupBtn), dupOut,
    el('h3', {style: 'font-size:1rem;margin-top:22px'}, 'AI anomaly detection'),
    el('p', {class: 'muted'}, 'Outliers and round-number transactions. Needs an AI provider — set one up in AI settings.'),
    el('div', {style: 'margin-top:8px'}, aiBtn), aiOut);
}

async function setStatus(e, status, onChange) {
  let note = '';
  if (status !== 'open') {
    note = await dialog(status === 'resolved' ? 'Resolve this item' : 'Dismiss this item',
      status === 'resolved' ? 'Add a note about how it was resolved (optional).' : 'Add a note about why it can be ignored (optional).',
      {input: true, okLabel: status === 'resolved' ? 'Resolve' : 'Dismiss', placeholder: 'e.g. timing difference, paid by cheque'});
    if (note === null) return;
  }
  const actor = (await reviewerName()) || 'user';             // recorded in the audit trail
  try { await api(`/api/exceptions/${encodeURIComponent(e.id)}/resolve`, {method: 'POST', body: form({status, resolution: note, actor})}); await onChange(); }
  catch (err) { toast(err.message, true); }
}

/* ---------- governance: who is acting, checks, sign-off, queries ---------- */
const hq = opts => opts && opts.historyId ? '?history_id=' + encodeURIComponent(opts.historyId) : '';

function storedName() { try { return localStorage.getItem('yoraito.reviewer') || ''; } catch (e) { return ''; } }
async function reviewerName(change) {
  if (!change && storedName()) return storedName();
  const v = await dialog(change ? 'Change your name' : 'Who are you?',
    'Decisions and comments are recorded against this name in the audit trail. It is kept only on this computer.',
    {input: true, okLabel: 'Save', placeholder: storedName() || 'e.g. Priya Shah'});
  if (v === null || !v.trim()) return storedName() || null;
  try { localStorage.setItem('yoraito.reviewer', v.trim()); } catch (e) {}
  return v.trim();
}

function checkRow(c) {
  const ic = {pass: '✓', warn: '⚠', fail: '✕'}[c.status] || '•';
  const has = c.values && Object.keys(c.values).length;
  return el('div', {class: 'checkrow ' + c.status}, el('span', {class: 'ic'}, ic),
    el('div', {class: 'body'}, el('div', {}, el('b', {}, c.check), el('span', {class: 'sevtag ' + c.severity}, c.severity)), el('div', {class: 'detail'}, c.detail),
      has ? el('details', {}, el('summary', {}, 'Evidence'), el('pre', {}, JSON.stringify(c.values, null, 2))) : null));
}

function checksTab(data, vs, opts) {
  const wrap = el('div', {}, el('p', {class: 'muted'}, 'Running checks…'));
  api('/api/checks' + hq(opts)).then(b => {
    const stat = (v, l) => el('div', {class: 'stat'}, el('b', {}, v), el('span', {}, l));
    wrap.replaceChildren(
      el('div', {class: 'banner ' + (b.gate_open ? 'ok' : 'err')},
        b.gate_open ? el('b', {}, 'Sign-off gate open ✓ ') : el('b', {}, 'Sign-off gate closed '),
        b.gate_open ? 'No critical check is failing, so this reconciliation can be approved.' : `${b.critical} critical check(s) must be fixed before this can be approved.`),
      el('p', {class: 'muted', style: 'margin-bottom:12px'}, 'Deterministic checks on the finished reconciliation. They never use AI. The engine computes; these make sure the result is consistent and sane before a person signs it off.'),
      el('div', {class: 'stats'}, stat(b.total, 'Checks'), stat(b.pass, 'Pass'), stat(b.warn, 'Warn'), stat(b.fail, 'Fail'), stat(b.critical, 'Critical')),
      ...b.checks.map(checkRow));
  }).catch(err => wrap.replaceChildren(el('div', {class: 'banner err'}, err.message)));
  return wrap;
}

const AUDIT_LABEL = {run: 'Ran matching', 'signoff.submit': 'Submitted for review', 'signoff.approve': 'Approved', 'signoff.reject': 'Rejected',
  'signoff.reopen': 'Reopened', 'signoff.auto_reset': 'Sign-off reset automatically', 'exception.resolved': 'Resolved an item',
  'exception.dismissed': 'Dismissed an item', 'exception.reopened': 'Reopened an item', 'exception.comment': 'Commented on an item'};
function auditDetail(a) {
  const d = a.detail || {};
  if (a.action === 'run') return `${d.reconciled_rate != null ? d.reconciled_rate : d.match_rate}% reconciled · ${d.open_items} open item(s)`;
  if (a.action === 'signoff.auto_reset') return d.reason || '';
  if (a.action.startsWith('exception.') && a.action !== 'exception.comment') return [[d.date, d.amount != null ? money(d.amount) : '', d.reference].filter(Boolean).join(' · '), d.note ? `“${d.note}”` : ''].filter(Boolean).join(' — ');
  return d.comment ? `“${d.comment}”` : '';
}
const spill = s => el('span', {class: 'spill ' + s}, s);

function signoffTab(data, vs, opts) {
  const wrap = el('div', {}, el('p', {class: 'muted'}, 'Loading…'));
  const load = async () => {
    let so, audit;
    try {
      so = await api('/api/signoff' + hq(opts));
      audit = (await api('/api/audit?history_id=' + encodeURIComponent(so.history_id) + '&limit=100')).audit;
    } catch (err) { wrap.replaceChildren(el('div', {class: 'banner err'}, err.message)); return; }
    const button = (action, label, cls, needs, hint) => el('button', {class: 'btn ' + cls, disabled: !so.can[action],
      title: so.can[action] ? '' : (action === 'approve' && !so.gate.gate_open ? 'A critical check is failing: see the Checks tab' : 'Not available in the current state'),
      onclick: async () => {
        const name = await reviewerName(); if (!name) return;
        const must = needs || (action === 'approve' && so.open_items > 0);
        const c = await dialog(label, hint, {input: true, okLabel: label, danger: action === 'reject', placeholder: must ? 'Comment (required)' : 'Comment (optional)'});
        if (c === null) return;
        if (must && !c.trim()) { toast('A comment is required for this action.', true); return; }
        try { await api('/api/signoff', {method: 'POST', body: form({action, reviewer: name, comment: c, history_id: opts.historyId || ''})}); toast(label + ': recorded.'); await load(); }
        catch (err) { toast(err.message, true); }
      }}, label);
    const fe = so.four_eyes;
    wrap.replaceChildren(
      el('div', {class: 'card', style: 'box-shadow:none;border:1px solid var(--line)'},
        el('div', {class: 'signcard'}, el('div', {}, el('div', {class: 'hint'}, 'Review status'), el('div', {class: 'big'}, spill(so.status))),
          el('dl', {class: 'kv', style: 'margin:0'}, el('dt', {}, 'Prepared by'), el('dd', {}, so.prepared_by || '—'), el('dt', {}, 'Approved by'), el('dd', {}, so.reviewed_by || '—'),
            el('dt', {}, 'Open items'), el('dd', {}, so.open_items.toLocaleString()), el('dt', {}, 'Checks'), el('dd', {}, `${so.gate.pass} pass · ${so.gate.warn} warn · ${so.gate.fail} fail`)),
          el('div', {style: 'flex:1'}),
          el('div', {class: 'actions'}, button('submit', 'Submit for review', 'sec', false, 'Hand this reconciliation to a reviewer.'),
            button('approve', 'Approve', '', false, so.open_items ? `${so.open_items} item(s) are still open. Say why you are approving anyway.` : 'Approve this reconciliation.'),
            button('reject', 'Reject', 'danger', true, 'Say what is wrong so it can be fixed.'),
            button('reopen', 'Reopen', 'sec', true, 'Say why this is being reopened.'))),
        so.comment ? el('p', {class: 'muted', style: 'margin-top:10px'}, `Last comment: “${so.comment}”`) : null,
        fe === false ? el('div', {class: 'banner warn', style: 'margin:12px 0 0'}, '⚠ The same person prepared and approved this. Good practice is a second pair of eyes.') : null,
        fe === true ? el('div', {class: 'banner ok', style: 'margin:12px 0 0'}, '✓ Prepared and approved by different people.') : null,
        !so.gate.gate_open ? el('div', {class: 'banner err', style: 'margin:12px 0 0'}, el('b', {}, 'Approval is blocked: '), so.gate.blockers.join(' · ')) : null,
        el('p', {class: 'hint', style: 'margin-top:10px'}, `You are acting as “${storedName() || 'not set yet'}”. `,
          el('button', {class: 'btn link small', onclick: async () => { await reviewerName(true); load(); }}, 'Change name'),
          ' Approval resets automatically if the results change or an item is resolved afterwards.')),
      el('h3', {style: 'font-size:1rem;margin:18px 0 6px'}, 'Audit trail'),
      audit.length ? el('ul', {class: 'audit'}, audit.map(a => el('li', {}, el('span', {class: 't'}, fmtDate(a.at)), el('span', {class: 'who'}, a.actor),
        el('span', {class: 'what'}, el('b', {}, AUDIT_LABEL[a.action] || a.action), el('span', {}, auditDetail(a))))))
        : el('p', {class: 'muted'}, 'Nothing recorded yet for this reconciliation.'));
  };
  load();
  return wrap;
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); }
  catch (e) { const t = el('textarea', {style: 'position:fixed;opacity:0'}); t.value = text; document.body.append(t); t.select(); document.execCommand('copy'); t.remove(); }
  toast('Copied.');
}

function queriesTab(data, vs, opts) {
  const wrap = el('div', {}, el('p', {class: 'muted'}, 'Preparing queries…'));
  const load = async polish => {
    let q;
    try { q = await api('/api/queries' + hq(opts) + (polish ? (opts.historyId ? '&' : '?') + 'ai=true' : '')); }
    catch (err) { wrap.replaceChildren(el('div', {class: 'banner err'}, err.message)); return; }
    if (!q.groups.length) { wrap.replaceChildren(el('div', {class: 'empty'}, el('b', {}, 'Nothing to ask 🎉'), 'Every item has a counterpart or has been resolved.')); return; }
    wrap.replaceChildren(
      el('div', {class: 'toolbar'}, el('p', {class: 'muted grow'}, `${q.total_open} open item(s) turned into questions for the owner of each file, most urgent first. ` +
        'Priority comes from the amount (against the materiality threshold) and the age of the item.'),
        aiConfigured ? el('button', {class: 'btn sec small', onclick: ev => busy(ev.currentTarget, 'Polishing…', () => load(true))}, 'Polish wording with AI') : null),
      q.ai_used ? el('div', {class: 'banner info'}, 'ℹ The wording was polished by your AI provider. Every amount was checked to be unchanged.') : null,
      ...q.groups.map(g => el('div', {class: 'qgroup'},
        el('div', {class: 'toolbar', style: 'margin-bottom:6px'}, el('h3', {class: 'grow', style: 'font-size:1rem'}, g.owner), el('span', {class: 'muted'}, `${g.count} item(s) · ${money(g.total_amount)}`),
          ...['high', 'medium', 'low'].filter(p => g.priorities[p]).map(p => el('span', {class: 'spill ' + p}, `${g.priorities[p]} ${p}`))),
        el('div', {class: 'tablewrap'}, el('table', {class: 'mini'}, el('thead', {}, el('tr', {}, ...['Priority', 'Age', 'Amount', 'Question'].map((h, i) => el('th', {class: i === 2 ? 'num' : ''}, h)))),
          el('tbody', {}, g.items.map(i => el('tr', {}, el('td', {}, el('span', {class: 'spill ' + i.priority}, i.priority)), el('td', {}, i.age_days == null ? '—' : i.age_days + ' d'),
            el('td', {class: 'num'}, money(i.amount)), el('td', {style: 'max-width:520px'}, i.question)))))),
        el('details', {style: 'margin-top:8px'}, el('summary', {style: 'cursor:pointer;color:var(--brand);font-weight:600'}, 'Ready-to-send message'),
          el('p', {class: 'hint', style: 'margin-top:6px'}, 'Subject: ' + g.subject), el('pre', {class: 'msg'}, g.body),
          el('div', {class: 'actions'}, el('button', {class: 'btn small', onclick: () => copyText(g.subject + '\n\n' + g.body)}, 'Copy message'),
            el('a', {class: 'btn small sec', href: 'mailto:?subject=' + encodeURIComponent(g.subject) + '&body=' + encodeURIComponent(g.body.slice(0, 1800))}, 'Open in email app'))))));
  };
  load(false);
  return wrap;
}

/* ---------- DASHBOARD PAGE ---------- */
const SVGNS = 'http://www.w3.org/2000/svg';
function svg(tag, attrs, ...kids) { const n = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v); for (const k of kids) if (k != null) n.append(k.nodeType ? k : document.createTextNode(String(k))); return n; }

function trendChart(trend) {
  const W = 560, H = 190, L = 34, R = 12, T = 12, B = 30, w = W - L - R, h = H - T - B;
  const root = svg('svg', {class: 'trend', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'Reconciled rate across saved runs'});
  for (const g of [0, 50, 100]) { const y = T + h - (g / 100) * h; root.append(svg('line', {x1: L, x2: W - R, y1: y, y2: y, stroke: '#E8E3D6'}), svg('text', {x: 4, y: y + 3}, g + '%')); }
  const pts = trend.map((t, i) => [L + (trend.length === 1 ? w / 2 : (i / (trend.length - 1)) * w), T + h - (Math.min(100, Math.max(0, t.rate)) / 100) * h, t]);
  if (pts.length > 1) root.append(svg('polyline', {points: pts.map(p => p[0] + ',' + p[1]).join(' '), fill: 'none', stroke: '#10192E', 'stroke-width': 2.5, 'stroke-linejoin': 'round'}));
  for (const [x, y, t] of pts) root.append(svg('circle', {cx: x, cy: y, r: 4.5, fill: t.open ? '#d99a00' : '#1e8e4a', stroke: '#fff', 'stroke-width': 1.5},
    svg('title', {}, `${t.name}\n${fmtDate(t.at)}\n${t.rate}% reconciled · ${t.open} open`)));
  if (pts.length) { root.append(svg('text', {x: L, y: H - 8}, fmtDate(trend[0].at).split(',')[0]));
    if (pts.length > 1) root.append(svg('text', {x: W - R, y: H - 8, 'text-anchor': 'end'}, fmtDate(trend[trend.length - 1].at).split(',')[0])); }
  return root;
}
const hbar = (label, frac, value, cls) => el('div', {class: 'hbar ' + (cls || '')}, el('span', {title: label, style: 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap'}, label),
  el('div', {class: 'track'}, el('i', {style: `width:${Math.max(0, Math.min(100, frac * 100))}%`})), el('span', {class: 'v'}, value));

async function renderDashboard() {
  const body = $('dash-body'); body.replaceChildren(el('p', {class: 'muted'}, 'Loading…'));
  let d;
  try { d = await api('/api/dashboard'); } catch (err) { body.replaceChildren(el('div', {class: 'banner err'}, err.message)); return; }
  const kpi = (label, value, sub, cls) => el('div', {class: 'kpi ' + (cls || '')}, el('span', {}, label), el('b', {}, value), el('small', {}, sub || ''));
  const parts = [];
  if (!d.has_run) {
    parts.push(el('div', {class: 'card'}, el('div', {class: 'empty'}, el('b', {}, 'No reconciliation on screen yet'),
      d.sources ? `${d.sources} file(s) added: run matching to see the numbers here.` : 'Add two or more files and run matching to see the numbers here.',
      el('div', {style: 'margin-top:14px'}, el('a', {class: 'btn', href: '#/reconcile'}, 'Go to Reconcile')))));
  } else {
    const k = d.kpis, c = d.checks, rate = k.reconciled_rate;
    parts.push(d.stale ? el('div', {class: 'banner warn'}, 'The files or settings changed since the last run: the numbers below describe the previous run. Run matching again.') : null,
      el('div', {class: 'kpis'},
        kpi('Reconciled', rate + '%', `${k.with_counterpart.toLocaleString()} of ${k.transactions.toLocaleString()} items have a counterpart`, rate >= 95 ? 'ok' : rate >= 80 ? 'warn' : 'bad'),
        kpi('Open items', k.open_items.toLocaleString(), `value ${money(k.open_amount)}`, k.open_items === 0 ? 'ok' : 'warn'),
        kpi('Groups with a difference', k.differences.toLocaleString(), k.differences ? 'matched, but the totals differ' : 'every total agrees', k.differences ? 'warn' : 'ok'),
        kpi('Reliability checks', `${c.pass}/${c.total}`, c.critical ? `${c.critical} critical: sign-off blocked` : `${c.warn} warning(s) · gate open`, c.critical ? 'bad' : c.warn ? 'warn' : 'ok'),
        kpi('Sign-off', d.signoff.status[0].toUpperCase() + d.signoff.status.slice(1), d.signoff.reviewed_by ? 'by ' + d.signoff.reviewed_by : d.signoff.prepared_by ? 'prepared by ' + d.signoff.prepared_by : 'nobody has reviewed it yet',
          d.signoff.status === 'approved' ? 'ok' : d.signoff.status === 'rejected' ? 'bad' : '')),
      el('div', {class: 'grid2'},
        el('div', {class: 'card'}, el('h2', {}, 'Reconciled rate across saved runs'), el('p', {class: 'sub'}, 'Green dot: nothing left open. Amber: items still open. Hover a dot for details.'),
          d.trend.length ? trendChart(d.trend) : el('p', {class: 'muted'}, 'Saved runs will be plotted here.')),
        el('div', {class: 'card'}, el('h2', {}, 'Open items by age'), el('p', {class: 'sub'}, `Age of the transaction on the day of the run. Materiality: ${money(k.materiality)}.`),
          ...(k.open_items ? (() => { const max = Math.max(1, ...d.aging.map(b => b.count));
            return d.aging.map(b => hbar(b.label, b.count / max, `${b.count} · ${money(b.amount)}`, b.label.startsWith('90') ? 'old' : b.label.startsWith('61') ? 'mid' : '')); })()
            : [el('p', {class: 'muted'}, 'Nothing open. 🎉')]))),
      el('div', {class: 'grid2'},
        el('div', {class: 'card'}, el('h2', {}, 'Coverage by file'), el('p', {class: 'sub'}, 'Share of each file’s rows that have a counterpart (matched, or explained by a total).'),
          ...d.by_source.map(s => el('div', {}, hbar(s.name, s.counterpart_rate / 100, `${s.counterpart_rate}%`, s.counterpart_rate >= 90 ? 'good' : s.counterpart_rate >= 50 ? 'mid' : 'old'),
            el('div', {class: 'hint', style: 'margin:-4px 0 6px 130px'}, `${s.in_scope.toLocaleString()} rows · ${s.open} open (${money(s.open_amount)})` + (s.date_from ? ` · ${s.date_from} to ${s.date_to}` : ''))))),
        el('div', {class: 'card'}, el('h2', {}, 'What the open items are'), el('p', {class: 'sub'}, 'The kind of problem behind each open item.'),
          ...(d.open_by_type.length ? (() => { const max = Math.max(1, ...d.open_by_type.map(b => b.count));
            return d.open_by_type.map(b => hbar(EXC_LABEL[b.type] || b.type, b.count / max, `${b.count} · ${money(b.amount)}`)); })() : [el('p', {class: 'muted'}, 'Nothing open.')]),
          el('div', {style: 'margin-top:12px'}, el('a', {class: 'btn small', href: '#/reconcile?tab=review'}, 'Review open items'), ' ', el('a', {class: 'btn small sec', href: '#/reconcile?tab=queries'}, 'Draft queries'), ' ',
            el('a', {class: 'btn small sec', href: '#/reconcile?tab=checks'}, 'See checks')))));
  }
  parts.push(el('div', {class: 'grid2', style: 'margin-top:18px'},
    el('div', {class: 'card'}, el('h2', {}, 'Recent reconciliations'),
      d.recent_runs.length ? el('div', {class: 'tablewrap'}, el('table', {class: 'mini'}, el('thead', {}, el('tr', {}, ...['Name', 'Reconciled', 'Open', 'Sign-off'].map(h => el('th', {}, h)))),
        el('tbody', {}, d.recent_runs.map(r => el('tr', {}, el('td', {}, el('a', {href: '#/history/' + encodeURIComponent(r.id), style: 'color:var(--brand);font-weight:600;text-decoration:none'}, r.name), el('div', {class: 'muted'}, fmtDate(r.at))),
          el('td', {}, r.rate + '%'), el('td', {}, r.open), el('td', {}, spill(r.signoff))))))) : el('p', {class: 'muted'}, 'No saved reconciliations yet.')),
    el('div', {class: 'card'}, el('h2', {}, 'Recent activity'), el('p', {class: 'sub'}, 'Everything done in the app, newest first. The full trail per run is under Sign-off.'),
      d.activity.length ? el('ul', {class: 'audit'}, d.activity.map(a => el('li', {style: 'grid-template-columns:170px 90px 1fr'},el('span', {class: 't'}, fmtDate(a.at)), el('span', {class: 'who'}, a.actor),
        el('span', {class: 'what'}, el('b', {}, AUDIT_LABEL[a.action] || a.action), el('span', {}, auditDetail(a)))))) : el('p', {class: 'muted'}, 'Nothing yet.'))));
  body.replaceChildren(...parts.filter(Boolean));
}

/* ---------- RECONCILE PAGE ---------- */
let state = null, aiConfigured = false, lastIngest = {}, staged = [];
const liveVS = {tab: 'matches', status: 'open', type: 'all', q_matches: '', q_review: '', link: 0, tstatus: 'attention', q_totals: '', tlimit: 100, openRows: {}};
const usedTypes = () => new Set([...state.sources.map(s => s.type), ...staged.map(f => f.type)]);

function guessType(name) {
  const n = name.toLowerCase();
  const by = /sub[-_ ]?ledger|aging|ageing/.test(n) ? 'subledger'
    : /tally|quickbooks|zoho books|(^|[^a-z])gl([^a-z]|$)|general ledger|books|journal|vouchers?/.test(n) ? 'gl'
    : /bank|statement|stmt/.test(n) ? 'bank'
    : /stripe|paypal|razorpay|processor|payout|settlement|square/.test(n) ? 'processor'
    : /ledger/.test(n) ? 'gl' : null;
  const used = usedTypes();
  if (by && !used.has(by)) return by;
  return ['gl', 'bank', 'subledger', 'processor'].find(t => !used.has(t)) || by || 'gl';
}

const MAP_FIELDS = [['date', 'Date'], ['amount', 'Amount'], ['money_out', 'Money out (withdrawal / debit)'], ['money_in', 'Money in (deposit / credit)'],
  ['reference', 'Reference / ID'], ['vendor', 'Name / vendor'], ['description', 'Description'], ['settlement_date', 'Settlement date'],
  ['gross_amount', 'Gross amount (before fees)']];
const isInfoWarning = w => /^Amount = |were skipped/.test(w);

function defaultName(file, type) {
  let n = file.name.replace(/\.[^.]+$/, '').replace(/\([^)]*\)/g, ' ').replace(/\s+\d+$/, '').replace(/\s+/g, ' ').trim();
  if (!n || n.length > 24) n = SRC_LABEL[type] || 'Source';
  const taken = new Set([...state.sources.map(s => s.name), ...staged.filter(s => s.nameAuto !== undefined).map(s => s.name)]);
  let out = n, k = 2;
  while (taken.has(out)) out = `${n} ${k++}`;
  return out;
}

function addStaged(files) {
  const ok = /\.(csv|xlsx|xls|pdf)$/i;
  for (const f of files) {
    if (!ok.test(f.name)) { toast(`“${f.name}” is not a CSV, Excel (.xlsx / .xls) or PDF file.`, true); continue; }
    if (f.size > 50 * 1024 * 1024) { toast(`“${f.name}” is larger than 50 MB.`, true); continue; }
    const item = {file: f, type: guessType(f.name), name: '', nameAuto: true, error: '', preview: null, mapping: null, loading: false, open: false};
    item.name = defaultName(f, item.type);
    staged.push(item);
    loadPreview(item);
  }
  renderStaged();
}

async function loadPreview(s) {
  s.loading = true; renderStaged();
  try {
    const r = await api('/api/preview', {method: 'POST', body: form({file: s.file, source_type: s.type, column_mapping: s.mapping ? JSON.stringify(s.mapping) : ''})});
    s.preview = r; s.mapping = {...r.mapping}; s.error = '';
    if (r.suggested_type && r.suggested_type !== s.type && !s.typeTouched && !s.suggestedOnce) {
      s.suggestedOnce = true;                      // the file's own columns beat the file name; re-read with the right sign rules
      const was = SRC_LABEL[s.type];
      s.type = r.suggested_type;
      if (s.nameAuto) { s.name = ''; s.name = defaultName(s.file, s.type); }
      s.note = `Set to “${SRC_LABEL[s.type]}” (was “${was}”) because ${r.suggested_reason}. Change it above if that is wrong.`;
      return loadPreview(s);
    }
    if (r.header_confidence === 'low' || r.warnings.some(w => !isInfoWarning(w))) s.open = true;
  } catch (err) { s.preview = null; s.error = err.message; }
  s.loading = false; renderStaged();
}

function previewPanel(s) {
  const p = s.preview;
  if (!p) return s.loading ? el('div', {class: 'hint', style: 'margin-top:6px'}, 'Reading the file…') : null;
  const st = p.stats, attention = p.warnings.filter(w => !isInfoWarning(w)), low = p.header_confidence === 'low';
  const headline = `Table found on line ${p.header_row} · ${st.rows.toLocaleString()} rows · ` + (st.date_min ? `${st.date_min} → ${st.date_max}` : 'no valid dates')
    + (st.credits || st.debits ? ` · ${st.credits} positive / ${st.debits} negative amounts` : '');
  const pick = ([field, label]) => el('label', {}, label, el('select', {onchange: e => { s.mapping[field] = e.target.value; loadPreview(s); }},
    el('option', {value: ''}, '— none —'), p.headers.map(hd => el('option', {value: hd, selected: s.mapping[field] === hd}, hd))));
  return el('details', {class: 'cols', open: s.open, ontoggle: e => { s.open = e.target.open; }},
    el('summary', {}, (low || attention.length ? '⚠ ' : '✓ ') + headline + (s.loading ? ' (updating…)' : '')),
    low ? el('div', {class: 'warnings'}, '⚠ The header row was a close call — check the columns below.') : null,
    attention.map(w => el('div', {class: 'warnings'}, '⚠ ' + w)),
    el('div', {class: 'hint', style: 'margin-top:8px'}, 'How we read this file — change a column if it looks wrong. Use either Amount, or Money out + Money in.'),
    el('div', {class: 'map-grid'}, MAP_FIELDS.map(pick)),
    el('table', {class: 'mini'}, el('thead', {}, el('tr', {}, ...['Date', 'Amount', 'Reference', 'Name', 'Settlement', 'Gross'].map(x => el('th', {}, x)))),
      el('tbody', {}, p.parsed_sample.slice(0, 3).map(r => el('tr', {}, el('td', {}, r.date), el('td', {class: 'num'}, money(r.amount)), el('td', {}, r.reference),
        el('td', {}, (r.vendor || '').slice(0, 34)), el('td', {}, r.settlement_date || ''), el('td', {class: 'num'}, r.gross_amount == null ? '' : money(r.gross_amount)))))));
}

function renderStaged() {
  const box = $('staged'); box.replaceChildren();
  staged.forEach((s, i) => box.append(el('div', {class: 'staged-card'},
    el('div', {class: 'staged-row'},
      el('div', {class: 'fname'}, s.file.name, el('div', {class: 'hint'}, (s.file.size / 1024).toFixed(0) + ' KB')),
      el('label', {}, 'This file is a', el('select', {onchange: e => { s.type = e.target.value; s.typeTouched = true; s.note = ''; if (s.nameAuto) { s.name = ''; s.name = defaultName(s.file, s.type); } loadPreview(s); }},
        Object.entries(SRC_LABEL).map(([v, l]) => el('option', {value: v, selected: s.type === v}, l)))),
      el('label', {}, 'Display name', el('input', {type: 'text', value: s.name, maxlength: 80, oninput: e => { s.name = e.target.value; s.nameAuto = false; }})),
      el('button', {class: 'btn sec small', onclick: () => { staged.splice(i, 1); renderStaged(); }}, 'Remove'),
      s.error ? el('div', {class: 'err'}, '⚠ ' + s.error) : null,
      s.note ? el('div', {class: 'hint', style: 'grid-column:1/-1'}, 'ℹ ' + s.note) : null,
      groupHint(s)),
    previewPanel(s))));
  $('staged-actions').hidden = staged.length === 0;
  if (state) $('btn-new').hidden = !(state.sources.length || staged.length);
  $('btn-upload').disabled = staged.some(s => s.loading);
}

// Files of the same type with the same columns (e.g. one bank statement per month) are combined into ONE source.
const groupKey = s => s.preview ? `${s.type}|${s.preview.headers.join('')}` : null;
function groupOf(s) { const k = groupKey(s); return k ? staged.filter(x => groupKey(x) === k) : [s]; }
function groupHint(s) {
  const g = groupOf(s);
  return g.length > 1 && g[0] === s
    ? el('div', {class: 'hint', style: 'grid-column:1/-1'}, `ℹ These ${g.length} files have the same layout, so they will be combined into one “${SRC_LABEL[s.type]}” source.`) : null;
}

async function uploadStaged() {
  const seen = new Set(), remaining = [];
  for (const s of staged) {
    if (seen.has(s)) continue;
    const g = groupOf(s); g.forEach(x => seen.add(x));
    try {
      let r;
      if (g.length === 1) {
        r = await api('/api/ingest', {method: 'POST', body: form({file: s.file, source_type: s.type, source_name: s.name,
          column_mapping: s.mapping ? JSON.stringify(s.mapping) : ''})});
      } else {
        const fd = form({source_type: s.type, column_mapping: s.mapping ? JSON.stringify(s.mapping) : '',
          source_name: g.every(x => x.nameAuto) ? `${SRC_LABEL[s.type]} (${g.length} files)` : s.name});
        g.forEach(x => fd.append('files', x.file));
        r = await api('/api/ingest_many', {method: 'POST', body: fd});
      }
      lastIngest[r.source_id] = r;
      toast(`Added ${r.source_name}: ${r.record_count} rows` + (r.already_imported ? ' (this exact file was already added)' : ''));
    } catch (err) { g.forEach(x => { x.error = err.message; remaining.push(x); }); }
  }
  staged = remaining; renderStaged(); await refresh();
}

function renderSources() {
  const box = $('sources'); box.replaceChildren();
  for (const s of state.sources) {
    const info = lastIngest[s.id];
    box.append(el('div', {class: 'src'},
      el('h4', {}, s.name, el('button', {class: 'btn link small', title: 'Remove this file', onclick: () => deleteSource(s)}, 'Remove')),
      el('div', {class: 'meta'}, el('span', {class: 'tag ' + s.type}, SRC_LABEL[s.type] || s.type), `${s.record_count} rows`),
      info && info.warnings.some(w => !isInfoWarning(w)) ? el('div', {class: 'warnings'}, info.warnings.filter(w => !isInfoWarning(w)).map(w => el('div', {}, '⚠ ' + w))) : null,
      info && info.warnings.some(isInfoWarning) ? el('div', {class: 'hint', style: 'margin-top:4px'}, info.warnings.filter(isInfoWarning).map(w => el('div', {}, 'ℹ ' + w))) : null,
      info ? el('details', {class: 'cols'}, el('summary', {}, 'How we read this file'), Object.entries(info.columns).map(([f, h]) => el('div', {}, `${f} ← “${h}”`))) : null));
  }
}

function renderStepper() {
  const s = state.summary, n = state.sources.length;
  const steps = [['Add files', n >= 2 ? `${n} added` : 'Need at least 2', n >= 2], ['Run matching', s.has_run && !s.stale ? 'Done' : 'Ready when you are', s.has_run && !s.stale],
    ['Review', s.has_run ? (s.open_exceptions ? `${s.open_exceptions} open` : 'All clear') : '—', s.has_run && s.open_exceptions === 0], ['Download', s.has_run ? 'Excel sheet ready' : '—', false]];
  const active = n < 2 ? 0 : !s.has_run || s.stale ? 1 : s.open_exceptions ? 2 : 3;
  $('stepper').replaceChildren(...steps.map(([t, sub, done], i) => el('div', {class: 'step' + (i === active ? ' active' : '') + (done ? ' done' : '')}, el('b', {}, `${i + 1}. ${t}`), el('span', {}, sub))));
  $('dot-1').classList.toggle('done', n >= 2); $('dot-2').classList.toggle('done', s.has_run && !s.stale);
}

function renderResults() {
  const s = state.summary;
  $('results').hidden = !s.has_run;
  if (!s.has_run) return;
  const card = $('card-results');
  card.replaceChildren(
    el('div', {class: 'toolbar'}, el('h2', {class: 'grow', style: 'margin:0;display:flex;align-items:center;gap:10px;font-size:1.05rem'}, el('span', {class: 'num-dot'}, '3'), 'Review the results'),
      el('a', {class: 'btn', href: '/api/export/excel', download: ''}, '⬇ Download reconciliation sheet (.xlsx)'),
      el('details', {class: 'menu'}, el('summary', {class: 'btn sec'}, 'More exports ▾'),
        el('div', {class: 'pop'}, el('a', {href: '/api/report', download: ''}, 'Plain-text report (.txt)'), el('a', {href: '/api/evidence', download: ''}, 'Audit evidence pack (.zip)')))),
    el('p', {class: 'hint', style: 'margin-bottom:12px'}, `Run on ${fmtDate(s.ran_at)} · saved automatically to History.`),
    resultsView(state, liveVS, {readonly: false, onChange: refresh}));
}

function renderReconcile() {
  const s = state.summary, n = state.sources.length;
  renderStepper(); renderSources();
  $('btn-match').disabled = n < 2;
  $('run-hint').textContent = n < 2 ? 'Add at least two files in step 1 to enable matching.' : '';
  $('banner-stale').hidden = !s.stale;
  $('btn-new').hidden = !(n || staged.length);
  renderResults();
}

async function refresh() { state = await api('/api/results'); renderReconcile(); }

// Start over: the current files and results are cleared from the working area; saved runs stay in History.
async function newReconciliation() {
  const s = state.summary, hasFiles = state.sources.length > 0 || staged.length > 0;
  if (!hasFiles) return;
  const saved = s.has_run && !s.stale;
  const text = saved
    ? 'Your current reconciliation is already saved in History. The files and results on this page will be cleared so you can start a new one.'
    : (s.has_run
        ? 'You changed the files or settings since the last run, so those changes are not in History. The files on this page will be cleared; the last saved run stays in History.'
        : 'Matching has not been run on these files yet, so nothing from this page will be saved. The files will be cleared. Anything already in History stays.');
  if (!await dialog('Start a new reconciliation?', text, {okLabel: 'Start new', danger: !saved})) return;
  try {
    await api('/api/reset', {method: 'POST', body: form({confirm: 'yes', include_history: 'no'})});
    staged = []; lastIngest = {}; $('run-name').value = '';
    renderStaged(); await refresh(); await updateHistoryCount();
    toast(saved ? 'Saved in History. Ready for a new reconciliation: add your files.' : 'Cleared. Ready for a new reconciliation: add your files.');
    window.scrollTo({top: 0, behavior: 'smooth'});
  } catch (err) { toast(err.message, true); }
}

async function deleteSource(s) {
  if (!await dialog('Remove this file?', `“${s.name}” and its rows will be removed from the current reconciliation. Previous results in History are kept.`, {okLabel: 'Remove', danger: true})) return;
  try { await api('/api/sources/' + encodeURIComponent(s.id), {method: 'DELETE'}); delete lastIngest[s.id]; await refresh(); toast('File removed'); }
  catch (err) { toast(err.message, true); }
}

function setupReconcile() {
  const drop = $('drop'), input = $('file-input');
  drop.addEventListener('click', () => input.click());
  drop.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
  input.addEventListener('change', () => { addStaged([...input.files]); input.value = ''; });
  for (const ev of ['dragenter', 'dragover']) drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); });
  for (const ev of ['dragleave', 'drop']) drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); });
  drop.addEventListener('drop', e => addStaged([...e.dataTransfer.files]));
  $('btn-upload').addEventListener('click', ev => busy(ev.currentTarget, 'Uploading…', uploadStaged));
  $('btn-clear-staged').addEventListener('click', () => { staged = []; renderStaged(); renderReconcile(); });
  $('btn-new').addEventListener('click', newReconciliation);
  document.querySelectorAll('[data-preset]').forEach(b => b.addEventListener('click', () => {
    const [a, d, v] = PRESETS[b.dataset.preset]; $('tol-amount').value = a; $('tol-date').value = d; $('tol-vendor').value = v; }));
  $('engine').addEventListener('change', () => { $('minprob-wrap').hidden = $('engine').value !== 'probabilistic'; });
  api('/api/engine').then(e => {
    const opt = $('engine').querySelector('option[value=probabilistic]');
    if (!e.installed) { opt.disabled = true; $('engine-hint').textContent = 'Not installed. Run: ' + e.install_hint; }
    else {
      $('engine-hint').textContent = `Learns from your data (Splink ${e.version || ''}) to catch typos and unusual names the rules miss, and scores direct payments against outstanding balances. Runs last and needs real evidence; ${e.min_records}+ rows per file; adds some seconds.`;
      $('engine').value = 'probabilistic'; $('minprob-wrap').hidden = false;       // installed: use it by default
    }
  }).catch(() => {});
  $('btn-match').addEventListener('click', ev => busy(ev.currentTarget, 'Matching…', async () => {
    try {
      state = await api('/api/match', {method: 'POST', body: form({amount_tolerance: $('tol-amount').value || 0, date_tolerance: $('tol-date').value || 0,
        vendor_threshold: $('tol-vendor').value || 0, ignore_sign: $('ignore-sign').checked, period_scope: $('period-scope').checked, name: $('run-name').value,
        engine: $('engine').value, min_probability: $('min-prob').value || 0.7, totals_tolerance_pct: $('tol-totals').value || 0})});
      renderReconcile(); updateHistoryCount();
      toast(`Match rate ${state.summary.match_rate}% — ${state.summary.open_exceptions} open exception(s). Saved to History.`);
      $('results').scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (err) { toast(err.message, true); }
  }));
}

/* ---------- HISTORY PAGE ---------- */
let historyList = [];
const histVS = {tab: 'matches', status: 'all', type: 'all', q_matches: '', q_review: '', link: 0, tstatus: 'attention', q_totals: '', tlimit: 100, openRows: {}};
async function updateHistoryCount() {
  try { historyList = (await api('/api/history')).history; } catch (e) { historyList = []; }
  const c = $('nav-history').querySelector('.count'); if (c) c.textContent = historyList.length || '';
  const hc = $('nav-history').querySelector('.count'); if (hc) hc.hidden = !historyList.length;
}

async function renderHistoryList() {
  await updateHistoryCount();
  const card = $('hist-card'); card.replaceChildren();
  if (!historyList.length) {
    card.append(el('div', {class: 'empty'}, el('b', {}, 'No reconciliations yet'), 'Run your first reconciliation and it will appear here automatically.',
      el('div', {style: 'margin-top:14px'}, el('a', {class: 'btn', href: '#/reconcile'}, 'Start a reconciliation')))); return;
  }
  card.append(el('div', {class: 'toolbar'}, el('span', {class: 'muted grow'}, `${historyList.length} saved reconciliation${historyList.length === 1 ? '' : 's'}`),
    el('button', {class: 'btn danger small', onclick: deleteAllHistory}, 'Delete all history')),
    el('div', {class: 'tablewrap'}, el('table', {},
      el('thead', {}, el('tr', {}, ...['Reconciliation', 'Files used', 'Result', 'Open items', ''].map(h => el('th', {}, h)))),
      el('tbody', {}, historyList.map(h => el('tr', {},
        el('td', {}, el('a', {href: '#/history/' + encodeURIComponent(h.id), style: 'font-weight:700;color:var(--brand);text-decoration:none'}, h.name), el('div', {class: 'muted'}, fmtDate(h.updated_at || h.created_at))),
        el('td', {}, h.sources.map(s => el('div', {}, el('span', {class: 'tag ' + s.type}, SRC_LABEL[s.type] || s.type), s.file_name, el('span', {class: 'muted'}, ` · ${s.record_count} rows`)))),
        el('td', {}, el('b', {}, h.match_rate + '%'), el('div', {class: 'muted'}, `${h.matched_transactions} of ${h.total_transactions} matched`), el('div', {class: 'bar', style: 'width:110px'}, el('i', {style: `width:${Math.min(100, h.match_rate)}%`}))),
        el('td', {}, h.open_exceptions ? el('span', {class: 'typebadge fuzzy'}, h.open_exceptions + ' open') : el('span', {class: 'typebadge exact'}, 'Reconciled')),
        el('td', {}, el('div', {class: 'actions'}, el('a', {class: 'btn small', href: '#/history/' + encodeURIComponent(h.id)}, 'Open'),
          el('a', {class: 'btn small sec', href: `/api/history/${encodeURIComponent(h.id)}/excel`, download: ''}, 'Excel'),
          el('button', {class: 'btn small danger', onclick: () => deleteHistory(h)}, 'Delete')))))))));
}

async function deleteHistory(h) {
  if (!await dialog('Delete this saved reconciliation?', `“${h.name}” will be removed from History. This cannot be undone.`, {okLabel: 'Delete', danger: true})) return;
  try { await api('/api/history/' + encodeURIComponent(h.id), {method: 'DELETE'}); toast('Deleted'); route(); } catch (err) { toast(err.message, true); }
}
async function deleteAllHistory() {
  if (!await dialog('Delete ALL history?', 'Every saved reconciliation will be removed. Your current files and results are not affected.', {okLabel: 'Delete all', danger: true})) return;
  try { await api('/api/history', {method: 'DELETE'}); toast('History cleared'); route(); } catch (err) { toast(err.message, true); }
}

async function renderHistoryDetail(id) {
  const view = $('hist-detail-view'); view.replaceChildren(el('p', {class: 'muted'}, 'Loading…'));
  let h;
  try { h = await api('/api/history/' + encodeURIComponent(id)); }
  catch (err) { view.replaceChildren(el('a', {class: 'link-back', href: '#/history'}, '← Back to History'), el('div', {class: 'banner err', style: 'margin-top:12px'}, err.message)); return; }
  const p = h.params || {};
  const reload = () => renderHistoryDetail(id);
  view.replaceChildren(
    el('a', {class: 'link-back', href: '#/history'}, '← Back to History'),
    el('div', {class: 'toolbar', style: 'margin-top:8px'}, el('h1', {class: 'grow'}, h.name),
      el('button', {class: 'btn sec', onclick: async () => { const n = await dialog('Rename', '', {input: true, okLabel: 'Save', placeholder: h.name}); if (n) { try { await api(`/api/history/${encodeURIComponent(id)}/rename`, {method: 'POST', body: form({name: n})}); reload(); } catch (e) { toast(e.message, true); } } }}, 'Rename'),
      el('a', {class: 'btn', href: `/api/history/${encodeURIComponent(id)}/excel`, download: ''}, '⬇ Download Excel')),
    el('div', {class: 'card'}, el('p', {class: 'muted'}, `Run on ${fmtDate(h.updated_at || h.created_at)}. This is a read-only record of how the reconciliation looked when it was run.`),
      el('dl', {class: 'kv'}, el('dt', {}, 'Files'), el('dd', {}, h.sources.map(s => el('div', {}, el('span', {class: 'tag ' + s.type}, SRC_LABEL[s.type] || s.type), `${s.file_name} · ${s.record_count} rows`))),
        el('dt', {}, 'Settings'), el('dd', {}, `Amount ±${p.amount_tolerance} · Date ±${p.date_tolerance_days} day(s) · Name similarity ${p.vendor_threshold}` + (p.ignore_sign ? ' · ignoring +/− sign' : '') + (p.period_scope ? ' · only the dates every file covers' : '') + (p.engine === 'probabilistic' ? ` · probabilistic pass (≥ ${p.min_probability})` : ''))),
      resultsView(h.results, histVS, {readonly: true, onChange: reload, historyId: id})));
}

/* ---------- router ---------- */
function route() {
  const [path, query] = (location.hash || '#/reconcile').replace(/^#\//, '').split('?');
  const parts = path.split('/');
  const tab = new URLSearchParams(query || '').get('tab');      // deep link, e.g. #/history/<id>?tab=review
  const page = parts[0] === 'history' ? 'history' : parts[0] === 'dashboard' ? 'dashboard' : 'reconcile';
  $('page-reconcile').hidden = page !== 'reconcile'; $('page-history').hidden = page !== 'history'; $('page-dashboard').hidden = page !== 'dashboard';
  document.querySelectorAll('#nav a').forEach(a => a.classList.toggle('active', a.dataset.page === page));
  if (page === 'dashboard') {
    renderDashboard();
  } else if (page === 'history') {
    const id = parts[1] ? decodeURIComponent(parts[1]) : null;
    $('hist-list-view').hidden = !!id; $('hist-detail-view').hidden = !id;
    if (tab) histVS.tab = tab;
    if (id) renderHistoryDetail(id); else renderHistoryList();
  } else {
    if (tab) liveVS.tab = tab;
    if (state) renderReconcile();
  }
}
window.addEventListener('hashchange', route);

/* ---------- AI assistant (sidebar toggle + floating chat) ---------- */
const AI_ICON = ['M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z', 'M8 9h8', 'M8 13h5'];
const chat = {history: [], busy: false, open: false};
const CHAT_CHIPS = ['Summarize this reconciliation', 'What needs my attention first?', 'Explain the biggest open items', 'What is a timing difference?'];

function chatAdd(kind, text) {
  const m = el('div', {class: 'msg ' + kind}, text); const log = $('chat-log');
  log.append(m); log.scrollTop = log.scrollHeight; return m;
}
function chatReset() {
  chat.history = []; $('chat-log').replaceChildren();
  chatAdd('bot', 'Hi! I can summarize your reconciliation, explain open items, and answer finance questions.');
  if (!aiConfigured) chatAdd('note', 'AI is off. Open “AI settings” in the sidebar to choose a provider (or ask your administrator to set it up).');
  $('chat-log').append(el('div', {class: 'chat-chips'}, CHAT_CHIPS.map(q => el('button', {type: 'button', onclick: () => chatSend(q)}, q))));
}
async function chatSend(text) {
  text = (text || '').trim();
  if (!text || chat.busy) return;
  document.querySelectorAll('.chat-chips').forEach(c => c.remove());
  chat.history.push({role: 'user', content: text}); chatAdd('user', text); $('chat-input').value = '';
  chat.busy = true; $('chat-send').disabled = true;
  const wait = chatAdd('bot', 'Thinking…');
  try {
    const r = await api('/api/chat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({messages: chat.history, model: $('chat-model').hidden ? undefined : $('chat-model').value})});
    chat.history.push({role: 'assistant', content: r.reply}); wait.textContent = r.reply;
    const src = (r.sources || []).map(x => x.kind === 'help' ? 'Help: ' + x.label : x.label);
    const warn = (r.unverified || []).length ? 'Check these figures, they are not in your data (they may be calculated): ' + r.unverified.map(money).join(', ') : '';
    if (src.length || warn) wait.append(el('div', {class: 'src'}, src.length ? 'Based on: ' + src.join(' · ') : null, src.length && warn ? el('br') : null, warn || null));
  } catch (err) { chat.history.pop(); wait.className = 'msg err'; wait.textContent = err.message; }
  chat.busy = false; $('chat-send').disabled = false; $('chat-log').scrollTop = $('chat-log').scrollHeight; $('chat-input').focus();
}
function chatOpen(open) {
  chat.open = open; $('chat-panel').hidden = !open;
  if (open) { if (!$('chat-log').children.length) chatReset(); $('chat-input').focus(); }
}
function setupModels(ai) {
  const sel = $('chat-model'), models = ai.models || [];
  sel.replaceChildren(...models.map(m => el('option', {value: m}, m.split('/').pop())));
  const saved = localStorage.getItem('yoraito.model');
  sel.value = models.includes(saved) ? saved : (ai.model || models[0] || '');
  sel.hidden = models.length < 2;
  sel.onchange = () => localStorage.setItem('yoraito.model', sel.value);
}
function setAssistant(on) {
  localStorage.setItem('yoraito.assistant', on ? '1' : '0');
  $('ai-toggle').setAttribute('aria-checked', on ? 'true' : 'false');
  $('chat-fab').hidden = !on; if (!on) chatOpen(false);
}
function setupAssistant() {
  $('ai-toggle').append(icon(AI_ICON), 'AI assistant', el('span', {class: 'sw'}));
  $('chat-fab').append(icon(AI_ICON));
  const toggle = () => setAssistant($('ai-toggle').getAttribute('aria-checked') !== 'true');
  $('ai-toggle').addEventListener('click', toggle);
  $('ai-toggle').addEventListener('keydown', e => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); toggle(); } });
  $('chat-fab').addEventListener('click', () => chatOpen(!chat.open));
  $('chat-close').addEventListener('click', () => { chatOpen(false); $('chat-fab').focus(); });
  $('chat-clear').addEventListener('click', chatReset);
  $('chat-form').addEventListener('submit', e => { e.preventDefault(); chatSend($('chat-input').value); });
  $('chat-input').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); chatSend($('chat-input').value); } });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && chat.open) chatOpen(false); });
  setAssistant(localStorage.getItem('yoraito.assistant') === '1');
}


function updateAiBadge(ai) {
  aiConfigured = !!(ai && ai.configured);
  const managed = !!(ai && ai.managed);            // the server owner set the key: users cannot see or change it
  $('nav-ai').hidden = managed; $('ai-badge').disabled = managed; setupModels(ai || {});
  const b = $('ai-badge');
  b.textContent = aiConfigured ? `AI: on (${ai.provider || 'configured'})` : 'AI: off';
  b.className = 'badge ' + (aiConfigured ? 'on' : 'off');
  b.title = (ai && ai.hint) || 'Open AI settings';
  const note = $('privacy-note'); if (note) note.textContent = aiConfigured ? 'Your files stay on this computer. With AI on, only the questions you ask and a summary of your results go to the AI provider.' : 'Your files stay on this computer. Nothing is uploaded to the internet.';
}
async function refreshAiStatus() {
  try { const ai = await api('/api/ai/settings'); updateAiBadge(ai); return ai; }
  catch (err) { const b = $('ai-badge'); b.textContent = 'AI: unknown'; return null; }
}
let aiDlg = null;
function buildAiDialog() {
  const provider = el('select', {id: 'ai-provider', name: 'provider'},
    el('option', {value: 'off'}, 'Off'),
    el('option', {value: 'ollama'}, 'Ollama (local model)'),
    el('option', {value: 'openai'}, 'OpenAI / OpenAI-compatible'),
    el('option', {value: 'anthropic'}, 'Anthropic (Claude)'),
    el('option', {value: 'openrouter'}, 'OpenRouter (many models)'));
  const model = el('input', {type: 'text', id: 'ai-model', name: 'model', maxlength: 120, autocomplete: 'off', placeholder: 'Default for the provider'});
  const baseUrl = el('input', {type: 'text', id: 'ai-base', name: 'base_url', maxlength: 300, autocomplete: 'off', placeholder: 'https://api.openai.com/v1'});
  const apiKey = el('input', {type: 'password', id: 'ai-key', name: 'api_key', maxlength: 300, autocomplete: 'off', placeholder: 'Paste API key'});
  const help = el('p', {class: 'hint', id: 'ai-help'});
  const status = el('p', {class: 'hint', id: 'ai-msg', role: 'status'});
  const cancel = el('button', {type: 'button', class: 'btn sec'}, 'Cancel');
  const save = el('button', {type: 'submit', class: 'btn'}, 'Save');
  const form = el('form', {id: 'ai-form'},
    el('label', {for: 'ai-provider'}, 'Provider', provider),
    help,
    el('label', {for: 'ai-model'}, 'Model', model),
    el('label', {for: 'ai-base', id: 'ai-base-label'}, 'Base URL (OpenAI-compatible servers / Ollama)', baseUrl),
    el('label', {for: 'ai-key', id: 'ai-key-label'}, 'API key', apiKey),
    status,
    el('div', {class: 'row'}, cancel, save));
  const dlg = el('dialog', {id: 'ai-dialog'},
    el('h3', {}, 'AI settings'),
    el('p', {}, 'Choose one model provider for explanations, anomaly detection and suggestions. Settings are saved only on this computer; the API key is never shown again. With Ollama, data stays on this computer.'),
    form);
  document.body.append(dlg);
  const syncFields = () => {
    const p = provider.value;
    const hints = {
      off: 'AI stays off. Everything works without a model; nothing leaves this computer.',
      ollama: 'Use a model installed in Ollama on this computer. No API key needed. Leave the model blank to use the first installed one.',
      openai: 'Your API key is stored only on this computer. Set the base URL for an OpenAI-compatible server (vLLM, LM Studio, local Ollama at http://localhost:11434/v1).',
      anthropic: 'Your Anthropic API key is stored only on this computer.',
      openrouter: 'One OpenRouter key for many models (enter a model id such as provider/model-name). The key is stored only on this computer. On a shared server, the administrator sets OPENROUTER_API_KEY and OPENROUTER_MODEL instead and users need nothing.',
    };
    help.textContent = hints[p] || hints.off;
    const off = p === 'off';
    model.disabled = off; baseUrl.disabled = off || p === 'anthropic' || p === 'openrouter'; apiKey.disabled = off;
    baseUrl.parentElement.hidden = off || p === 'anthropic' || p === 'openrouter';
    baseUrl.placeholder = p === 'ollama' ? 'http://localhost:11434/v1' : 'https://api.openai.com/v1';
    model.placeholder = p === 'openrouter' ? 'provider/model-name' : 'Default for the provider';
  };
  provider.addEventListener('change', syncFields);
  cancel.addEventListener('click', () => dlg.close());
  form.addEventListener('submit', async ev => {
    ev.preventDefault();
    const btn = save; btn.disabled = true; status.textContent = 'Saving…';
    try {
      const body = {provider: provider.value, model: model.value.trim(), base_url: baseUrl.value.trim(), api_key: apiKey.value};
      const ai = await api('/api/ai/settings', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      updateAiBadge(ai); aiDlg.close(); toast(ai.configured ? `AI is on (${ai.provider})` : 'AI is off');
    } catch (err) { status.textContent = err.message; }
    finally { btn.disabled = false; }
  });
  return {dlg, provider, model, baseUrl, apiKey, apiKeyLabel: dlg.querySelector('#ai-key-label'), syncFields, status};
}
async function openAiSettings() {
  const ai = await refreshAiStatus() || {provider: 'off', configured: false};
  if (!aiDlg) aiDlg = buildAiDialog();
  const {dlg, provider, model, baseUrl, apiKey, syncFields, status} = aiDlg;
  provider.value = ai.provider || 'off';
  model.value = ai.provider === 'ollama' ? (ai.model || '') : (ai.model || '');
  baseUrl.value = ai.base_url || '';
  apiKey.value = '';
  apiKey.placeholder = ai.api_key_saved ? 'Key saved — leave blank to keep it' : 'Paste API key';
  status.textContent = ai.hint || '';
  syncFields();
  dlg.showModal();
}
(async function init() {
  $('nav-dashboard').append(icon(ICONS.dashboard), 'Dashboard');
  $('nav-reconcile').append(icon(ICONS.reconcile), 'Reconcile');
  $('nav-history').append(icon(ICONS.history), 'History', el('span', {class: 'count', hidden: true}));
  $('nav-ai').append(icon(ICONS.ai), 'AI settings');
  $('nav-ai').addEventListener('click', openAiSettings);
  $('ai-badge').addEventListener('click', openAiSettings);
  setupReconcile(); setupAssistant();
  refreshAiStatus();
  try { state = await api('/api/results'); } catch (err) { toast('Could not load data: ' + err.message, true); state = {sources: [], summary: {has_run: false, stale: false, open_exceptions: 0}, match_groups: [], unmatched: {}, exceptions: []}; }
  updateHistoryCount(); route();
})();
