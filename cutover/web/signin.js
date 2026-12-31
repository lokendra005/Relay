const form = document.querySelector('form')
const submit = form.querySelector('button')
const notice = form.querySelector('[role="alert"]')
const toggle = document.querySelector('.signin-toggle a')
const password = form.elements.password
const joining = () => location.hash === '#join'

function render() {
  const join = joining()
  const title = join ? 'Join a workspace' : 'Sign in'
  for (const input of [form.elements.code, form.elements.name]) {
    input.disabled = input.parentElement.hidden = !join
  }
  password.value = ''
  password.autocomplete = join ? 'new-password' : 'current-password'
  password.minLength = join ? 15 : 1
  form.querySelector('small').hidden = !join
  document.querySelector('h1').textContent = title
  document.title = title + ' · Knotlane'
  document.querySelector('#signin-hint').textContent = join
    ? 'Use your invitation code. For first-time setup, use the code from your server.'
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
      if ('BroadcastChannel' in window) new BroadcastChannel('knotlane-account').postMessage('changed')
      location.replace(new URLSearchParams(location.search).get('next')==='review'?'/review'+(location.hash==='#new'?'#new':''):'/work')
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
