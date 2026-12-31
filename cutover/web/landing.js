import liquidType from './assets/moments/liquid-type/moment.js';

const mesh = document.querySelector('.mesh');
for (let i = 0; i < 54; i++) {
  const curve = document.createElementNS(mesh.namespaceURI, 'path');
  curve.setAttribute('d', `M-10 ${165+i*12} C${110+i*3} ${-205+i*22} ${350-i*6} ${500+i*10} 620 ${-70+i*12}`);
  mesh.append(curve);
}

const preview = document.querySelector('.app-frame');
const views = preview.querySelectorAll('button');
for (const button of views) {
  button.onclick = () => {
    const approved = button.dataset.view === 'expected';
    preview.classList.toggle('aligned', approved);
    for (const option of views) option.setAttribute('aria-pressed', option === button);
    preview.querySelector('.signal').textContent = approved ? '✓' : '!';
    preview.querySelector('.result strong').textContent = approved ?
      '1042 to Tools, 1043 to Services' : '2 invoices switched suppliers';
  };
}

const menu = document.querySelector('#menu');
const links = document.querySelector('#links');
function toggle(open) {
  menu.setAttribute('aria-expanded', open);
  links.classList.toggle('open', open);
}
menu.onclick = () => toggle(!links.classList.contains('open'));
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) toggle(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && links.classList.contains('open')) {
    toggle(false);
    menu.focus();
  }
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

liquidType(document.querySelector('[data-moment="liquid-type"]'), {strength:0.35}, {
  reduced: () => matchMedia('(prefers-reduced-motion: reduce)').matches,
  coarse: () => matchMedia('(pointer: coarse)').matches,
  clamp: (n, low=0, high=1) => Math.max(low, Math.min(high, n))
});
