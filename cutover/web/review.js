const demo = location.hash === '#demo'
const {account, scopedFetch} = demo ? {account:{},scopedFetch:window.fetch} : await import('/account.js')
if (demo) document.querySelector('#account').hidden = true
const isOwner = account.role === 'owner'
'use strict';
const $ = s => document.querySelector(s);
const modal = $('dialog');
const labels = ['Source ledger', 'Approved supplier map', 'ERP export'];
const tabs = ['Invoices', 'Supplier balances', 'Evidence'];
let report, reviews, sample, historic, tab, page, timer;
const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const icon = d => `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
const arrow = icon('M4 12h16m-6-6 6 6-6 6');
const download = icon('M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5');
const fmt = n => n.toLocaleString('en-IN');
const minor = amount => BigInt(amount.replace('.', ''));
function money(amount, currency) {
  const cents = minor(amount);
  const fraction = String(cents % 100n).padStart(2, '0');
  return (currency === 'INR' ? '₹' : esc(currency) + ' ') + (cents / 100n).toLocaleString(currency === 'INR' ? 'en-IN' : 'en-GB') +
    (fraction === '00' ? '' : '.' + fraction);
}
function sum(rows) {
  const currencies = new Set(rows.map(r => r.currency));
  if (currencies.size !== 1) return currencies.size + ' currencies';
  const value = String(rows.reduce((n, r) => n + minor(r.outstanding), 0n)).padStart(3, '0');
  return money(value.slice(0,-2) + '.' + value.slice(-2), rows[0].currency);
}

async function api(path, data, method = data ? 'POST' : 'GET') {
  const resp = await scopedFetch('/api/' + path, {method, headers:{'Content-Type':'application/json'},
    body: data ? JSON.stringify(data) : undefined});
  if (!resp.ok) throw Error((await resp.json().catch(() => ({}))).error || 'Request failed. Reload and try again.');
  return resp.json();
}

function notify(text) {
  $('#notice').textContent = text;
  $('#notice').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => $('#notice').hidden = true, 4800);
}

function error(e) {
  const box = modal.open ? $('#problem') : $('#error');
  box.textContent = e.message;
  box.hidden = false;
  box.scrollIntoView({block:'nearest'});
}

async function load(id, revision) {
  $('#error').hidden = true;
  const isolated = demo || id === 'sample' && (location.hash === '#demo' || location.hash === '#new');
  if (!isolated && location.hash) history.replaceState(null, '', location.pathname);
  reviews = isolated ? [] : await api('reviews');
  const entry = reviews.find(r => r.id === id) || (id ? null : reviews[0]);
  const data = await api(`reviews/${entry?.id || 'sample'}/${revision || entry?.revision || 1}`);
  report = data;
  sample = report.id === 'sample';
  historic = !sample && report.revision < report.latest;
  modal.close();
  tab = page = 0;
  $('#search').value = '';
  $('#filter').selectedIndex = 0;
  const options = [...reviews, {company:'Aster Industries', id:'sample'}].map(r =>
    `<option value="${r.id}" ${report.id === r.id ? 'selected' : ''}>${esc(r.company)} · ${r.id === 'sample' ? 'Example' : r.id.slice(-6)}</option>`);
  $('#heading').innerHTML = `<div><div class="eyebrow">Invoice checks ${sample ? '<b>Example data</b>' : esc(report.id.slice(-6))}</div>
    <h1>${esc(report.company)}${isolated ? '' : ` <span>⌄</span><select id="review" aria-label="Switch review">${options.join('')}</select>`}</h1></div>
    <div class="actions"><select id="run" aria-label="Review run">${Array.from({length:report.latest}, (_, i) =>
      `<option value="${i+1}" ${report.revision === i+1 ? 'selected' : ''}>Run ${String(i+1).padStart(2,'0')}${sample ? [' · Original',' · Revised',' · Final'][i] : i+1===report.latest ? ' · Latest' : ''}</option>`).join('')}</select>
      <a class="button" href="/api/reviews/${report.id}/${report.revision}/packet" download>${download} Export review</a></div>`;
  if (!isolated) $('#review').onchange = e => load(e.target.value).catch(error);
  $('#run').onchange = e => load(report.id, Number(e.target.value)).catch(error);
  verdict();
  records();
  window.scrollTo(0, 0);
}

function diagram(a, b) {
  const end = (r, from) => `<div><strong>${esc(from ? r.id : r.expected)}</strong><small>${from ?
    money(r.source[0].outstanding,r.source[0].currency) : esc(r.source[0].supplier_id)}</small></div>`;
  return `<button class="diagram" data-action="pair" aria-label="Inspect the supplier swap. ${esc(a.id)} went to ${esc(b.expected)}, ${esc(b.id)} to ${esc(a.expected)}.">
    <span>Source invoice</span><span>Imported to</span>
    ${end(a,true)}${end(a,false)}
    <svg viewBox="0 0 140 100" preserveAspectRatio="none" aria-hidden="true">
    <path class="guide" d="M0 20H140M0 80H140"/>
    <path d="M0 20C74 20 66 80 140 80"/><path class="gap" d="M0 80C74 80 66 20 140 20"/>
    <path d="M0 80C74 80 66 20 140 20"/>
    <path d="M131 14l7 6-7 6M131 74l7 6-7 6"/></svg>
    ${end(b,true)}${end(b,false)}</button>`;
}

function verdict() {
  const {items, balances, issues, reviewer, revision} = report;
  const open = items.filter(r => r.reasons.length);
  const matches = balances.filter(b => b.expected === b.actual).length;
  const paired = items.find(r => r.pair);
  const good = !issues;
  const same = matches && matches === balances.length;
  const title = paired && same ? 'Two invoices switched suppliers.' : good ?
    'Every invoice checks out.' : same ? 'Balances match. Details differ.' :
    !balances.length ? 'Supplier evidence is incomplete.' : 'Supplier balances differ.';
  const text = good ? 'The supplied invoices match the approved suppliers, amounts, currencies and due dates.' :
    paired ? `${esc(paired.id)} and ${esc(paired.pair)} went to the wrong suppliers. Their amounts are equal, so the swap leaves both balances unchanged.` :
    `${fmt(issues)} invoice ${issues === 1 ? 'ID needs' : 'IDs need'} attention. ${esc(open[0].id)} — ${open[0].reasons.join(', ')}.`;
  const next = sample ? ['Check revised import','Check final import','Restart example'][revision-1] :
    historic ? 'Return to latest' : 'Recheck ERP export';
  const changes = ['Resolved', 'New issue', 'Still open'].map(c => {
    const count = items.filter(r => r.change === c).length;
    return `<span><strong>${fmt(count)}</strong> ${c.toLowerCase()}${c === 'New issue' && count !== 1 ? 's' : ''}</span>`;
  });
  const metric = (name,value) => `<div><span>${name}</span><strong>${value}</strong></div>`;
  $('#verdict').innerHTML = `<div class="summary ${good?'clear':''}"><div class="story">
    <div class="badge">${historic?'Historical · ':''}${good ? reviewer?'Reviewed':'Checks passed' : 'Sign-off on hold'}</div>
    <h2>${title}</h2><p>${text}</p>
    ${revision>1 ? `<div class="delta">${changes.join('')}</div>` : ''}
    ${reviewer ? `<p>Reviewed by ${esc(reviewer)} · ${esc(report.signed)}</p>` : ''}
    <div class="actions">${isOwner && !sample && !historic && good && !reviewer ? '<button data-action="approve" class="primary">Record sign-off</button>' : ''}
      <button data-action="next" class="${good && !sample && !reviewer ? '' : 'primary'}">${next} ${arrow}</button></div></div>
    ${paired ? diagram(paired, items.find(r => r.id === paired.pair)) :
      `<div class="breakdown"><strong>Files checked</strong>${labels.map((l,i) => `<div><span>${l}</span><strong>${fmt(report.files[i].count)} ${report.files[i].count === 1 ? 'row' : 'rows'}</strong></div>`).join('')}</div>`}
    </div>
    <div class="metrics">${metric('Source outstanding',sum(items.flatMap(i=>i.source)))}
    ${metric('Supplier balances',balances.length ? `${fmt(matches)} / ${fmt(balances.length)} match` : 'Unconfirmed')}
    ${metric('Verified invoices',`${fmt(items.filter(i=>i.status==='VERIFIED').length)} / ${fmt(report.files[0].count)}`)}
    ${metric('Open exceptions',fmt(issues))}</div>`;
}

const table = (heads, body) => `<div class="scroll"><table><thead><tr>${heads.map(h =>
  `<th>${h}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;

function records() {
  $('nav').innerHTML = tabs.map((t,i) => `<button data-tab="${i}" aria-pressed="${tab===i}">${t}</button>`).join('');
  $('#tools').hidden = tab !== 0;
  const box = $('#content');
  if (tab === 2) {
    box.innerHTML = `<div class="evidence"><p>Run ${report.revision} · ${esc(report.created)}. Source and supplier approvals are fixed across runs.</p>
      <p>${report.files[0].expected_count ? `Finance control matched ${fmt(report.files[0].expected_count)} distinct source IDs.` : 'No independent invoice count provided.'}</p>${report.files.map((file,i) =>
      `<section><strong>${labels[i]} · ${esc(file.name)}</strong><p>${fmt(file.count)} rows · SHA-256 <code>${file.sha256}</code></p>
      <small>${Object.entries(file.columns).map(([k,v])=>`${esc(k)} ← ${esc(v)}`).join(' · ')}</small></section>`).join('')}
      ${isOwner && !sample && !historic ? '<button data-action="delete" class="danger">Delete review and all runs</button>' : ''}</div>`;
    return;
  }
  const q = $('#search').value.trim().toLowerCase(), filter = $('#filter').value;
  const rows = tab ? report.balances : report.items.filter(r =>
    (!q || [r.id,r.expected,...r.source.map(a=>a.supplier_id),...r.target.map(a=>a.supplier_id)]
     .some(s => s?.toLowerCase().includes(q))) &&
    (filter==='All invoices' || (filter==='Open' && r.reasons.length) ||
    (filter==='Verified' && r.status==='VERIFIED') || filter===r.change));
  const part = rows.slice(page*50,page*50+50);
  if (!part.length) {
    box.innerHTML = `<p class="empty">${tab ? 'Resolve missing or ambiguous supplier mappings to compare balances.' : 'No invoices match these filters.'}</p>`;
    return;
  }
  box.innerHTML = (tab ? table(['ERP supplier','Expected','Imported','Balance'],part.map(r =>
    `<tr><td>${esc(r.supplier)}</td><td>${money(r.expected,r.currency)}</td><td>${money(r.actual,r.currency)}</td>
     <td>${r.expected===r.actual?'Matches':'Mismatch'}</td></tr>`).join('')) :
    table(['Invoice','Expected supplier','Imported to','Source amount','Check',''],part.map((r,i) => {
      const from = r.source[0], to = r.target[0];
      return `<tr data-row="${i}"><td><button>${esc(r.id)}</button>${r.change ? `<small>${r.change}</small>` : ''}</td>
      <td>${esc(r.expected || '—')}<small>${r.source.length>1?'Multiple rows':esc(from?.supplier_id)}</small></td>
      <td>${r.target.length>1?'Multiple rows':esc(to?.supplier_id || '—')}</td>
      <td>${r.source.length===1 ? money(from.outstanding, from.currency) : '—'}</td>
      <td><span class="tag ${r.reasons.length?'warn':''}">${r.reasons[0] || (r.status==='REMOVED'?'Removed':'Verified')}${r.reasons.length>1?' +'+(r.reasons.length-1):''}</span></td><td>›</td></tr>`;
    }).join(''))) + (rows.length>50 ? `<div class="paging"><button data-action="back" ${page?'':'disabled'}>Previous</button>
      ${page*50+1}–${page*50+part.length} of ${fmt(rows.length)}
      <button data-action="forward" ${page*50+50>=rows.length?'disabled':''}>Next</button></div>` : '');
  box.querySelectorAll('tr[data-row]').forEach(tr => tr.onclick = () => detail(part[tr.dataset.row]));
}

function dialog(title, html) {
  $('article').innerHTML = `<div class="dialog-top"><h2 id="dialog-title">${esc(title)}</h2>
    <button data-action="close" aria-label="Close">×</button></div><p role="alert" id="problem" hidden></p>${html}`;
  modal.showModal();
  modal.scrollTop = 0;
}

function detail(r) {
  const section = (rows,i) => `<section><strong>${labels[i]} · ${esc(report.files[i].name)}</strong>
    ${rows.length ? rows.map(row=>`<div><small>Line ${row.line}</small>
     ${i===1 ? `${esc(row.legacy_supplier)} → ${esc(row.erp_supplier)}` :
      `${esc(row.supplier_id)} · ${money(row.outstanding,row.currency)} · Due ${row.due_date}`}</div>`).join('') : '<p>No matching evidence</p>'}
    ${i===1 && rows.length>1 ? '<p>First two conflicting rows shown. Resolve the map and start a new review.</p>' : ''}</section>`;
  dialog(r.id,`<p>Run ${report.revision} · ${r.reasons.join(' · ') || (r.status==='REMOVED'?'ERP-only row removed':'Verified')}</p>
    ${r.changes?.length ? `<p>Since run ${report.revision-1} · ${esc(report.previous_export.name)}<br><strong>${r.changes.map(esc).join('<br>')}</strong></p>` : ''}
    ${r.expected ? `<p>Expected ERP supplier <strong>${esc(r.expected)}</strong></p>` : ''}
    ${r.pair ? `<button data-action="related">Inspect paired invoice ${esc(r.pair)} ${arrow}</button>` : ''}
    <div class="evidence">${[r.source,r.mapping,r.target].map(section).join('')}</div>
    ${r.reasons.length ? '<p>Confirm the records with finance. Correct the import upstream and recheck a fresh export.</p>' : ''}`);
  if (r.pair) $('[data-action=related]').onclick = () => detail(report.items.find(a=>a.id===r.pair));
}

const fields = ['invoice_id','supplier_id','outstanding','currency','due_date'];
const mapFields = ['legacy_supplier','erp_supplier'];
const files = ['source','approved','target'];
function upload(recheck) {
  const data = {};
  const inputs = recheck ? [2] : [0,1,2];
  dialog(recheck ? 'Recheck ERP export' : 'New invoice review',`<form>
    ${recheck ? `<p>Checking against the original source ledger and supplier map for ${esc(report.company)}. Start a new review if either has changed.</p>` :
    `<label>Company or rehearsal name<input id="company" required maxlength="90" placeholder="Company · January import"></label>
    <label>Expected invoice count (optional)<input id="expected-count" type="number" min="1" max="10000" placeholder="From a separate finance report"></label>
    <p>Use one company and cutoff date. Both ledgers need a unique invoice ID preserved across systems. Use a supplier map approved separately by finance.</p>`}
    <p>UTF-8 CSV · 4 MB and 10,000 rows per file · Positive amounts like 1200.50 · Dates as YYYY-MM-DD</p>
    ${inputs.map(i=>`<fieldset><legend>${labels[i]}</legend>
      <div class="file"><input type="file" id="${files[i]}" aria-label="${labels[i]}" accept=".csv,text/csv" required>
      <a download href="examples/${['source','approved',recheck?'corrected':'import'][i]}.csv">Example CSV</a></div>
      <div id="config-${i}"></div></fieldset>`).join('')}
    <p>Your workspace stores the review until an owner deletes it. No ERP access is required.</p>
    <button type="submit" class="primary">${recheck?'Run recheck':'Check invoices'} ${arrow}</button></form>`);
  for (const i of inputs) {
    const key = files[i], control = $('#' + key), config = $('#config-' + i);
    control.onchange = async () => {
      const file = control.files[0];
      delete data[key];
      config.innerHTML = '';
      $('#problem').hidden = true;
      if (!file) return;
      try {
        if (file.size > 4194304) throw Error('Each file can be up to 4 MB.');
        const text = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await file.arrayBuffer());
        const header = await api('columns',{name:file.name,text:text.split(/[\r\n]/,1)[0]});
        if (control.files[0] !== file || !control.isConnected) return;
        const needs = i===1 ? mapFields : fields;
        const options = needs.map(field => {
          const matches = header.filter(h => h.toLowerCase().replaceAll(' ','_')===field);
          return `<label>${field.replaceAll('_',' ')}<select required data-key="${field}"><option value="">Choose column</option>
          ${header.map(h=>`<option value="${esc(h)}" ${matches.length===1 && matches[0]===h ? 'selected':''}>${esc(h)}</option>`).join('')}</select></label>`;
        });
        config.innerHTML = `<details open><summary>Confirm column mapping</summary><div class="mapping">${options.join('')}</div></details>`;
        data[key] = {name:file.name,text,columns:{}};
      } catch (err) {
        if (!control.isConnected || control.files[0] !== file) return;
        control.value = '';
        error(err instanceof TypeError ? Error('Save the CSV in UTF-8 and try again.') : err);
      }
    };
  }
  submit(async () => {
    for (const i of inputs) {
      const file = data[files[i]];
      if (!file) throw Error('Wait for the file headings to load, then try again.');
      for (const select of document.querySelectorAll(`#config-${i} select`)) {
        file.columns[select.dataset.key] = select.value;
      }
    }
    const result = recheck ?
      await api(`reviews/${report.id}/recheck`, {...data,revision:report.revision}) :
      await api('reviews', {...data,company:$('#company').value,
        expected_count:$('#expected-count').valueAsNumber || null});
    await load(result.id, result.revision);
    if (result.unchanged) notify('This export already matches the latest run.');
  });
}

function submit(callback) {
  const form = $('form');
  form.onsubmit = async e => {
    e.preventDefault();
    const btn = form.querySelector('[type=submit]');
    btn.disabled = true;
    try { await callback(); } catch (err) { error(err); }
    finally { btn.disabled = false; }
  };
}

function decision(remove) {
  const {id,revision,company} = report;
  dialog(remove?'Delete entire review?':'Record sign-off', `<form><p>${esc(company)} · Run ${revision}</p>
    ${remove ? '<p>All runs and reviewer records will be permanently removed from this workspace. Downloaded copies remain.</p>' :
    `<label>Signed in as<input readonly id="reviewer" value="${esc(account.email)}"></label>
    <label class="check"><input type="checkbox" required> I checked export completeness and confirmed the supplier map with finance. This decision covers only this snapshot.</label>
    <p>This is a local reviewer record. It does not authorize any payment.</p>`}
    <button type="submit" class="${remove?'danger':'primary'}">${remove?'Delete all runs':'Confirm sign-off'}</button></form>`);
  submit(async () => {
    if (remove) {
      await api(`reviews/${id}/${revision}`,{},'DELETE');
      await load();
    } else {
      await api(`reviews/${id}/approve`,{revision,reviewer:$('#reviewer').value});
      await load(id);
    }
  });
}

$('#filter').onchange = $('#search').oninput = () => { page = 0; records(); };
document.addEventListener('click', async e => {
  const btn = e.target.closest('button');
  if (!btn) return;
  if (btn.dataset.tab !== undefined) {
    tab = Number(btn.dataset.tab);
    page = 0;
    records();
    $('nav').children[tab].focus();
    return;
  }
  try {
    switch (btn.dataset.action) {
      case 'new': if(demo)location.assign('/review?start=1#new'); else upload(false); break;
      case 'close': modal.close(); break;
      case 'pair': detail(report.items.find(i=>i.pair)); break;
      case 'approve': decision(false); break;
      case 'delete': decision(true); break;
      case 'forward': page++; records(); break;
      case 'back': page--; records(); break;
      case 'next':
        if (sample) await load('sample',report.revision%3+1);
        else if (historic) await load(report.id);
        else upload(true);
    }
  } catch (err) { error(err); }
});
// Switching between a public sample and a private review must rerun the account check.
window.addEventListener('hashchange', () => {
  if (demo !== (location.hash === '#demo') || location.hash === '#new') location.reload();
});
const entry = location.hash;
if (entry === '#demo' || entry === '#new') {
  load('sample', 1).then(() => {
    if (entry === '#new') upload(false);
  }).catch(error);
} else load().catch(error);
