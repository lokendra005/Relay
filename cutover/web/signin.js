import { workFragment } from './work-fragment.js'

const form = document.querySelector('form')
const submit = form.querySelector('button')
const notice = form.querySelector('[role="alert"]')
const toggle = document.querySelector('.signin-toggle a')
const password = form.elements.password
const joining = () => location.hash === '#join'

// Capture the intended destination before toggling between join and sign-in.
const next = new URLSearchParams(location.search).get('next')
const destination = next === 'review' ? '/review' + (location.hash === '#new' ? '#new' : '')
  : next === 'work' ? '/work' + workFragment(location.hash) : '/work'

function render() {
  const join = joining()
  const title = join ? 'Join a workspace' : 'Sign in'
  for (const input of [form.elements.code, form.elements.name]) {
    input.disabled = input.parentElement.hidden = !join
  }
  const recovery = document.querySelector('#recovery')
  recovery.hidden = join
  recovery.open = false
  password.value = ''
  password.autocomplete = join ? 'new-password' : 'current-password'
  password.minLength = join ? 15 : 1
  form.querySelector('small').hidden = !join
  document.querySelector('h1').textContent = title
  document.title = title + ' · KaryaTrail'
  document.querySelector('#signin-hint').textContent = join
    ? 'Use your invitation code. On your first Mac setup, open owner-setup.txt in the Finder window shown by Start Relay.command and paste the code.'
    : 'Open your workspace to pick up where you left off.'
  document.querySelector('.signin-toggle span').textContent = join ? 'Already have an account?' : 'Have a code?'
  toggle.textContent = join ? 'Sign in' : 'Join a workspace'
  toggle.href = join ? '#login' : '#join'
  submit.textContent = title
  notice.textContent = ''
  submit.disabled = false
}

form.addEventListener('submit', async event => {
  event.preventDefault()
  if (submit.disabled) return
  const join = joining()
  submit.disabled = true
  submit.textContent = join ? 'Joining…' : 'Signing in…'
  notice.textContent = ''
  try {
    const response = await fetch(join ? '/api/account/join' : '/api/account/login', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(Object.fromEntries(new FormData(form)))
    })
    if (response.ok) {
      if ('BroadcastChannel' in window) new BroadcastChannel('knotshift-account').postMessage('changed')
      const profile=await response.json()
      const welcome=join && profile.workspace==='personal' && profile.role==='owner' && !next
      location.replace(welcome?'/work#connect':destination)
      return
    }
    const result = await response.json().catch(() => ({}))
    notice.textContent = typeof result.detail === 'string' ? result.detail
      : result.error || 'Check your details and try again.'
  } catch {
    notice.textContent = 'Could not reach the server. Check your connection and try again.'
  }
  submit.disabled = false
  submit.textContent = joining() ? 'Join a workspace' : 'Sign in'
})

window.addEventListener('hashchange', render)
render()
