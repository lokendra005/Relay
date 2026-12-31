const $=selector=>document.querySelector(selector)
document.documentElement.classList.add('m-enter')
setTimeout(()=>document.documentElement.classList.add('m-enter-done'),1800)
for(let i=-24;i<=24;i++){
  const t=i/24
  for(const side of [1,-1]){
    const path=document.createElementNS('http://www.w3.org/2000/svg','path')
    path.setAttribute('d',`M-4 ${48+t*52} C${150+t*80} ${48+t*70} ${145-t*30} ${157+t*17} 300 ${106+t*7} S${445-t*60} ${46-t*68} 604 ${170+t*65}`)
    path.setAttribute('stroke',side===1?'url(#current)':'#88a1ff')
    path.setAttribute('opacity',String(.63-Math.abs(t)*.44))
    if(side===-1)path.setAttribute('transform','translate(0,210) scale(1,-1)')
    $('#loom').append(path)
  }
}
$('#motion').onclick=()=>{
  const paused=$('#demo').classList.toggle('paused')
  $('#motion').setAttribute('aria-pressed',String(paused))
  $('#motion').setAttribute('aria-label',paused?'Resume animation':'Pause animation')
  $('#motion path').setAttribute('d', paused ? 'M3 1L15 8 3 15Z' : 'M4 2h3v12H4zM10 2h3v12h-3z')
}

const menu = $('#menu')
function setMenu(expanded) {
  menu.setAttribute('aria-expanded', String(expanded))
}
menu.onclick = () => setMenu(menu.getAttribute('aria-expanded') !== 'true')
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) setMenu(false)
})
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
    setMenu(false)
    menu.focus()
  }
})
document.addEventListener('focusin', event => {
  if (!event.target.closest('#links, #menu')) setMenu(false)
})
matchMedia('(max-width: 760px)').addEventListener('change', () => setMenu(false))

// This preview runs entirely in the browser. It never creates an action.
const examples = {
  engineering: {
    task: 'Escalate a checkout bug',
    agents: [['Local analyst', 'Read the report'], ['Claude', 'Drafted the issue']],
    action: 'GitHub issue',
    target: 'acme/checkout',
    text: 'Block duplicate orders on payment retry. Add a test for repeat submissions.',
    policy: 'release policy',
    receipt: 'Verified. Issue matches.'
  },
  sales: {
    task: 'Draft a prospect follow-up',
    agents: [['Scout', 'Checked GitHub'], ['Writer', 'Drafted a question']],
    action: 'Gmail draft',
    target: 'hello@acme.example',
    text: 'Hi Acme team, how do you check agent changes before they reach customers?',
    policy: 'outreach policy',
    receipt: 'Verified. Draft matches.'
  },
  procurement: {
    task: 'Compare supplier quotes',
    agents: [['Ledger', 'Checked eligibility'], ['Buyer', 'Reviewed the quote']],
    action: 'Slack message',
    target: '#purchasing',
    text: 'Aster Tools can deliver 15 kits in six days for ₹45,000, within our ₹50,000 budget.',
    policy: 'spending limit',
    receipt: 'Verified. Post matches.'
  }
}
const demo = $('#demo')
const button = $('#try')
const drift = $('#drift')
let example = examples.engineering

function resetDemo() {
  demo.removeAttribute('data-result')
  drift.disabled = false
  drift.checked = false
  $('#outcome').textContent = 'Ready for review'
  button.textContent = 'Approve example'
}

const controls = document.querySelectorAll('[data-case]')
for (const control of controls) {
  control.onclick = () => {
    if (control.getAttribute('aria-pressed') === 'true') return
    for (const item of controls) item.setAttribute('aria-pressed', String(item === control))
    example = examples[control.dataset.case]
    $('.sample-title').textContent = example.task
    document.querySelectorAll('.agents div').forEach((row, index) => {
      const [name, activity] = example.agents[index]
      row.querySelector('b').textContent = name
      row.querySelector('span').textContent = activity
    })
    $('.destination b').textContent = example.action
    $('.destination span').textContent = example.target
    $('.preview p').textContent = example.text
    $('.preview label span').textContent = 'Change ' + example.policy + ' before approval'
    resetDemo()
  }
}
button.onclick = () => {
  if (drift.disabled) return resetDemo()
  demo.dataset.result = drift.checked ? 'blocked' : 'verified'
  $('#outcome').textContent = drift.checked ? 'Stopped. Policy changed.' : example.receipt
  button.textContent = 'Reset example'
  drift.disabled = true
}
