const preview = document.querySelector('.app-frame');
const views = preview.querySelectorAll('button');
const flow = preview.querySelector('.flow');
const imported = flow.getAttribute('aria-label');
for (const button of views) {
  button.onclick = () => {
    const approved = button.dataset.view === 'expected';
    preview.classList.toggle('aligned', approved);
    flow.setAttribute('aria-label', approved ?
      'Approved map, ₹40,000 each. INV-1042 to Aster Tools (V01), INV-1043 to Aster Services (V02).' : imported);
    for (const option of views) option.setAttribute('aria-pressed', option === button);
    preview.querySelector('.signal').textContent = approved ? '✓' : '!';
    preview.querySelector('.result strong').textContent = approved ?
      '1042 to Tools, 1043 to Services' : '2 invoices switched suppliers';
  };
}

const tabs = [...document.querySelectorAll('.steps [role=tab]')];
function select(tab) {
  for (const item of tabs) {
    const active = tab === item;
    item.setAttribute('aria-selected', active);
    item.tabIndex = active ? 0 : -1;
    document.getElementById(item.getAttribute('aria-controls')).hidden = !active;
  }
}
tabs.forEach((tab, index) => {
  tab.onclick = () => select(tab);
  tab.onkeydown = event => {
    const next = {ArrowDown:index + 1, ArrowUp:index - 1, Home:0, End:tabs.length - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = tabs[(next + tabs.length) % tabs.length];
    select(target);
    target.focus();
  };
});

const matrix = document.querySelector('.matrix');
const runs = document.querySelectorAll('.runs details');
const bills = Array.from({length:64}, () => matrix.appendChild(document.createElement('i')));
function showRun() {
  const round = Array.from(runs).findIndex(row => row.open);
  if (round < 0) return;
  const issues = [[0,1], [2], []][round];
  bills.forEach((bill, i) => bill.classList.toggle('issue', issues.includes(i)));
  const status = ['2 exceptions','1 exception','All 64 verified'][round];
  matrix.setAttribute('aria-label', '64 invoices. ' + status);
  document.querySelector('.legend strong').textContent = status;
}
runs.forEach(row => row.ontoggle = showRun);
showRun();
