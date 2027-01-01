import { workFragment } from './work-fragment.js'

const channel = 'BroadcastChannel' in window ? new BroadcastChannel('knotshift-account') : null
if (channel) channel.onmessage = () => redirect('/work')
window.addEventListener('pagehide', mask)
window.addEventListener('pageshow', event => { if (event.persisted) location.reload() })

function mask() {
  document.body.classList.add('account-masked')
}

function signInPath() {
  if (location.pathname === '/review') return '/signin?next=review' + (location.hash === '#new' ? '#new' : '')
  const section = workFragment(location.hash)
  return location.pathname === '/work' && section ? '/signin?next=work' + section : '/signin'
}

function redirect(url) {
  mask()
  location.replace(url)
  // Don't let the importing module render private data while the browser navigates.
  return new Promise(() => {})
}

async function profile(passive = false) {
  try {
    const response = await fetch('/api/account/me', {
      cache: 'no-store', headers: passive ? {'X-Workspace-Passive': '1'} : {}
    })
    if (response.status === 401) return redirect(signInPath())
    if (!response.ok) throw Error('Account unavailable')
    return await response.json()
  } catch {
    const message = document.createElement('p')
    message.textContent = 'Could not load your workspace. '
    const retry = document.createElement('button')
    retry.textContent = 'Try again'
    retry.onclick = () => location.reload()
    message.append(retry)
    document.body.replaceChildren(message)
    document.body.classList.remove('account-masked')
    return new Promise(() => {})
  }
}

export const account = await profile(document.hidden)

// Keep hidden tabs and expired pages covered until the server confirms access.
let expiryTimer
let lastInteraction = Date.now()
let lastCheck = lastInteraction
let checkVersion = 0
function scheduleCheck(seconds) {
  clearTimeout(expiryTimer)
  expiryTimer = setTimeout(() => recheck(true), seconds * 1000)
}

async function recheck(passive) {
  const version = ++checkVersion
  if (passive) mask()
  if (document.hidden) return
  const current = await profile(passive)
  if (document.hidden || version !== checkVersion) return
  if (current.user_id !== account.user_id || current.workspace !== account.workspace ||
      current.role !== account.role) return redirect('/work')
  scheduleCheck(current.session_seconds)
  document.body.classList.remove('account-masked')
}

function interaction() {
  lastInteraction = Date.now()
  if (lastInteraction - lastCheck > 5 * 60_000) {
    lastCheck = lastInteraction
    recheck(false)
  }
}

for (const type of ['keydown', 'pointerdown', 'wheel']) {
  document.addEventListener(type, interaction, {passive: true})
}
document.addEventListener('visibilitychange', () => recheck(true))
if (document.hidden) mask()
scheduleCheck(account.session_seconds)

export async function scopedFetch(input, init) {
  const request = new Request(input, init)
  if (new URL(request.url).origin !== location.origin) throw Error('Expected a local workspace request.')
  request.headers.set('X-Workspace', account.workspace)
  // Polling the monitor must not keep an unattended session alive.
  if (document.hidden || Date.now() - lastInteraction > 60_000) request.headers.set('X-Workspace-Passive', '1')
  const response = await fetch(request, {mode: 'same-origin'})
  if (response.status === 401) return redirect(signInPath())
  if (response.status === 409) {
    const info = await response.clone().json().catch(() => ({}))
    if (info.detail === 'Your workspace changed. Refresh this page.') return redirect('/work')
  }
  return response
}

async function api(path, payload) {
  const response = await scopedFetch('/api/account/' + path, payload === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
  })
  const info = await response.json().catch(() => ({}))
  if (!response.ok) throw Error(info.detail || info.error || 'Could not update the workspace.')
  return info
}

export {api as accountRequest}

export async function openProject(id){
  if(id!==account.workspace){
    await api('switch',{workspace:id})
    channel?.postMessage('changed')
    history.replaceState(null,'','/work#memory/engineering')
    location.reload()
  }else location.hash='memory/engineering'
}

const active = account.workspaces.find(item => item.id === account.workspace)
const trigger = document.getElementById('account')
if (trigger) {
  const label = document.createElement('span')
  label.textContent = active.name
  trigger.replaceChildren(label)
  trigger.setAttribute('aria-label', 'Workspace settings · ' + active.name)
  trigger.setAttribute('aria-haspopup', 'dialog')
  trigger.title = 'Manage workspace and account'
  trigger.onclick = openPanel
}

function openPanel() {
  const panel = document.createElement('dialog')
  panel.id = 'account-panel'
  panel.setAttribute('aria-labelledby', 'account-heading')
  panel.innerHTML = `
    <div class="acct-row">
      <h2 id="account-heading">Workspace settings</h2>
      <button id="acct-close" type="button" aria-label="Close" autofocus>×</button>
    </div>
    <div class="acct-row acct-profile">
      <div><strong id="acct-name"></strong><p id="acct-email"></p></div>
      <button id="acct-logout" type="button">Sign out</button>
    </div>
    <form id="acct-switch">
      <label>Current workspace<select name="workspace"></select></label>
      <button disabled>Switch</button>
    </form>
    <details>
      <summary>Create a workspace</summary>
      <form id="acct-create">
        <label>Workspace name<input name="name" maxlength="80" required></label>
        <button>Create</button>
      </form>
    </details>
    <details>
      <summary>Join a workspace</summary>
      <form id="acct-join">
        <label>Invitation code<input name="code" autocomplete="off" maxlength="128" spellcheck="false" required></label>
        <button>Join</button>
      </form>
    </details>
    <details>
      <summary>Change password</summary>
      <form id="acct-password" method="post">
        <input type="text" autocomplete="username" hidden readonly>
        <label>Current password<input name="current_password" type="password" autocomplete="current-password" maxlength="256" required></label>
        <label>New password<input name="new_password" type="password" autocomplete="new-password" minlength="15" maxlength="256" required></label>
        <p>Use 15 to 256 characters. Changing your password signs you out on other devices.</p>
        <label>Confirm new password<input name="confirm" type="password" autocomplete="new-password" minlength="15" maxlength="256" required></label>
        <button>Update password</button>
        <p role="status"></p>
      </form>
    </details>
    <div id="acct-team">
      <form id="acct-invite">
        <label>Invite a member<input type="email" name="email" placeholder="teammate@company.com" maxlength="254" required></label>
        <button>Create code</button>
      </form>
      <div id="acct-code" hidden>
        <p></p>
        <div class="acct-row">
          <input aria-label="Invitation code" readonly>
          <button id="acct-copy" type="button">Copy</button>
        </div>
      </div>
      <h3>Members</h3>
      <ul></ul>
    </div>
    <p role="alert"></p>`
  const find = selector => panel.querySelector(selector)
  const notice = find('[role="alert"]')
  const picker = find('select')
  const switchButton = find('#acct-switch button')
  const code = find('#acct-code')
  const owner = account.role === 'owner'
  find('#acct-name').textContent = account.name
  find('#acct-email').textContent = account.email
  find('#acct-team').hidden = !owner
  for (const item of account.workspaces) {
    picker.add(new Option(item.name + ' · ' + item.role, item.id, false, item.id === account.workspace))
  }
  picker.onchange = () => { switchButton.disabled = picker.value === account.workspace }
  find('#acct-close').onclick = () => panel.close()
  panel.onclose = () => panel.remove()

  function showError(error) {
    notice.textContent = error.message
    notice.scrollIntoView({block: 'nearest'})
  }

  async function update(button, action) {
    if (button.disabled) return
    button.disabled = true
    notice.textContent = ''
    try {
      await action()
    } catch (error) {
      showError(error)
    } finally {
      button.disabled = false
    }
  }

  function navigate(url) {
    channel?.postMessage('changed')
    redirect(url)
  }

  find('#acct-logout').onclick = event => update(event.currentTarget, async () => {
    await api('logout', {})
    navigate('/signin')
  })

  const password = find('#acct-password')
  password.querySelector('[autocomplete=username]').defaultValue = account.email
  password.onsubmit = event => {
    event.preventDefault()
    const status = password.querySelector('[role=status]')
    status.textContent = ''
    update(password.querySelector('button'), async () => {
      const {current_password, new_password, confirm} = Object.fromEntries(new FormData(password))
      if (new_password !== confirm) throw Error('The new passwords do not match.')
      await api('password', {current_password, new_password})
      password.reset()
      status.textContent = 'Password updated. All other sessions have ended.'
      channel?.postMessage('changed')
    })
  }

  for (const [id, path] of [['switch', 'switch'], ['create', 'workspaces'], ['join', 'join']]) {
    const form = find('#acct-' + id)
    form.onsubmit = event => {
      event.preventDefault()
      update(form.querySelector('button'), async () => {
        await api(path, Object.fromEntries(new FormData(form)))
        navigate('/work')
      })
    }
  }

  find('#acct-invite').onsubmit = event => {
    event.preventDefault()
    const form = event.currentTarget
    update(form.querySelector('button'), async () => {
      code.hidden = true
      const invitation = await api('invite', {email: form.elements.email.value})
      code.querySelector('p').textContent = 'Share this code privately with ' + invitation.email +
        '. It expires in 24 hours. No email was sent.'
      code.querySelector('input').value = invitation.code
      find('#acct-copy').textContent = 'Copy'
      code.hidden = false
      form.reset()
    })
  }

  find('#acct-copy').onclick = async () => {
    const input = code.querySelector('input')
    input.select()
    try {
      await navigator.clipboard.writeText(input.value)
      find('#acct-copy').textContent = 'Copied'
    } catch {
      notice.textContent = 'Copy the selected invitation code using your device controls.'
    }
  }

  async function members() {
    const list = find('ul')
    const team = await api('members')
    list.replaceChildren()
    for (const member of team) {
      const row = document.createElement('li')
      row.className = 'acct-row'
      const label = document.createElement('div')
      const email = document.createElement('p')
      email.textContent = member.email
      label.append(member.name, email)
      row.append(label)
      if (member.role === 'member') {
        const remove = document.createElement('button')
        remove.textContent = 'Remove'
        remove.onclick = () => {
          if (!confirm('Remove ' + member.email + ' from ' + active.name + '?')) return
          update(remove, async () => {
            await api('revoke', {user_id: member.user_id})
            row.remove()
          })
        }
        row.append(remove)
      } else row.append('Owner')
      list.append(row)
    }
  }

  document.body.append(panel)
  panel.showModal()
  if (owner) members().catch(showError)
}
