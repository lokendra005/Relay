import {account, accountRequest, openProject} from './account.js'

export async function projectSetup(page, action, current){
  const projects=await accountRequest('projects')
  if(!current())return
  const active=projects.find(p=>p.id===account.workspace)
  const root=document.createElement('section')
  root.className='project-setup'
  root.innerHTML='<div class="project-top"><div><small>DESKTOP SETUP</small><h1>Connected projects</h1></div>'+
    '<button id="project-refresh">Refresh</button></div>'+
    '<p>Pick up a task in another assistant. Each project keeps its own notes and approved decisions.</p>'+
    '<section class="project-status"><div><strong id="project-state"></strong><p id="project-instruction"></p></div>'+
    '<button id="project-guide">Connect a project</button></section>'+
    '<section id="project-guide-body" class="project-guide" hidden>'+
    '<h2>Connect this Mac</h2>'+
    '<ol><li><b>Choose your folders</b><p>Open <strong>Connect agents.command</strong> in the KaryaTrail folder. Select your project folders in Finder. Linked Git worktrees share their repository’s workspace.</p></li>'+
    '<li><b>Review the connections</b><p>Setup adds hooks and a local memory server to Codex, Claude Code and Cursor. Sign in to the clients you use, restart their sessions and review the new commands in Codex <code>/hooks</code>.</p></li>'+
    '<li><b>Try a handoff</b><p>Start in a connected folder. In one assistant, enter the first prompt. In another assistant in that folder, enter the second.</p>'+
    '<div class="test-lines"><code>For TRY-42 the next step is a packaging review. Confirm the case and next step.</code><code>Continue TRY-42. What is the next step?</code></div>'+
    '<p>Expect “packaging review”. Refresh below and open memory to check the saved notes.</p></li>'+
    '<li><b>Protect a task before startup</b><p>Choose “Enable backup” during setup. In a new zsh terminal in your project, try <code>codex "TRY-42 Review packaging"</code>. You can use <code>claude</code> or <code>agent</code> the same way. Piped text works too, for example <code>claude -p &lt; task.txt</code>. Look for the saved case reference before startup. Run <code>kt list</code> and <code>kt show TRY-42</code> to recover an interrupted task on this Mac. Keep secrets out of prompts.</p></li></ol>'+
    '<p class="privacy">Only connect projects you can share with your model providers. Eligible replies and team drafts are saved automatically. After a crash, KaryaTrail checks the matching local chat for saved assistant text. Interrupted notes need review. Pause capture under Shared memory. Disconnecting retains saved history.</p></section>'+
    '<div class="project-top"><h2 id="project-count"></h2><label>Find a project<input id="project-search" type="search" autocomplete="off" placeholder="Search by name"></label></div>'+
    '<div id="project-list"></div><p id="project-empty" role="status"></p>'+
    '<p class="project-help">Client times show the last connection to the local memory service. Verify a completed handoff in Shared memory.</p>'
  page.replaceChildren(root)
  const get=id=>root.querySelector('#'+id)
  const guide=get('project-guide-body'), toggle=get('project-guide')
  function showGuide(open){
    guide.hidden=!open
    toggle.setAttribute('aria-expanded',String(open))
    toggle.textContent=open?'Hide setup':'Connect a project'
  }
  toggle.setAttribute('aria-controls',guide.id)
  toggle.onclick=()=>showGuide(guide.hidden)
  showGuide(!projects.length)
  get('project-state').textContent=active?active.name:projects.length?'Select a project':'Start with one project'
  get('project-instruction').textContent=active?'Your current workspace. Open memory to review the latest notes.':
    projects.length?'Open memory below to switch to that project’s workspace.':'The desktop owner can connect folders from this Mac.'
  get('project-refresh').onclick=e=>action(e.currentTarget,()=>projectSetup(page,action,current))
  const list=get('project-list')
  get('project-count').textContent=projects.length+' connected '+(projects.length===1?'project':'projects')
  const search=get('project-search')
  search.parentElement.hidden=!projects.length
  function render(){
    list.replaceChildren()
    for(const project of projects){
      if(!project.name.toLowerCase().includes(search.value.trim().toLowerCase()))continue
      const row=document.createElement('article')
      row.innerHTML='<div><b></b><div class="client-times"></div></div><div class="project-buttons"><button class="action">Open memory</button><button>Disconnect</button></div>'
      row.querySelector('b').textContent=project.name.replace(/^Project · /,'')
      for(const [id,name] of Object.entries({codex:'Codex',claude:'Claude',cursor:'Cursor'})){
        const chip=document.createElement('small')
        const stamp=project.clients[id]
        chip.className=stamp?'seen':''
        chip.textContent=name+(stamp?' · '+new Date(stamp).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):' · No activity')
        row.querySelector('.client-times').append(chip)
      }
      const [open,disconnect]=row.querySelectorAll('button')
      open.onclick=()=>action(open,()=>openProject(project.id))
      disconnect.onclick=()=>action(disconnect,async()=>{
        if(!confirm('Disconnect '+project.name+' and its worktrees? Saved notes stay in this workspace. Restart active client sessions.'))return
        await accountRequest('projects/disconnect',{workspace:project.id})
        if(current())await projectSetup(page,action,current)
      })
      list.append(row)
    }
    get('project-empty').textContent=list.children.length?'':projects.length?'No matching project. Clear the search to see all projects.':'No projects connected yet.'
  }
  search.oninput=render
  render()
}
