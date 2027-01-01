import {delivery,deliverySummary,rupees} from '/delivery.js'
import {account, scopedFetch} from '/account.js'
import {projectSetup} from '/projects.js'
import {teamChannel} from '/work-fragment.js'
const isOwner = account.role === 'owner'
const $ = (s, root=document) => root.querySelector(s)
const $$ = s=>document.querySelectorAll(s)
const page = $('#page')
const states = {queued:'Queued',running:'Running',blocked:'Needs input',review:'For review',approved:'Approved',rejected:'Rejected',failed:'Failed',cancelled:'Stopped'}
const esc = value => String(value ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const when = time => new Date(time).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
const badge = job => '<b class="state '+esc(job.status)+'">'+esc(states[job.status])+'</b>'
async function api(path, data) {
  const response = await scopedFetch('/api/work/'+path, data===undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)})
  const result = await response.json()
  if(!response.ok) throw Error(result.detail || result.error || 'Request failed.')
  return result
}
function error(e) {
  $('#error').hidden=false
  $('#error').textContent=e.message
  $('#error').scrollIntoView({block:'nearest'})
}
function menu(open) {
  $('#rail').classList.toggle('open',open)
  $('#menu').setAttribute('aria-expanded',String(open))
  if(open){
    connections(false)
    $('#rail a').focus()
  }
}
$('#menu').onclick=()=>menu(!$('#rail').classList.contains('open'))
document.addEventListener('keydown',e=>{
  if(e.key!=='Escape' || e.target.closest('dialog'))return
  if($('#rail.open')){
    menu(false)
    $('#menu').focus()
  }else if(!$('#connections').hidden && e.target.closest('#connections,#status')){
    connections(false)
    $('#status').focus()
  }
})
function closeMenu(e){
  if($('#rail.open') && !e.target.closest('#rail,#menu,dialog'))menu(false)
}
document.addEventListener('focusin',closeMenu)
document.addEventListener('click',e=>{
  if($('#rail.open') && e.target.closest('nav a')){
    menu(false)
    $('#menu').focus()
  }else closeMenu(e)
})
matchMedia('(max-width:800px)').addEventListener('change',()=>menu(false))
function row(job){
  return '<a class="run" href="#run/'+job.id+'"><span>'+esc(job.brief)+'<small>'+esc(channels[job.channel])+' · '+when(job.created)+'</small>'+deliverySummary(job.delivery)+'</span>'+badge(job)+'</a>'
}
function channelJobs(channel,approvedOnly=false){
  if(!channel)return api('jobs')
  return api('jobs?channel='+encodeURIComponent(channel)+(approvedOnly?'&approved_only=true':''))
}
function thread(job) {
  const active=['queued','running'].includes(job.status)
  page.innerHTML=`
    <a class="back" href="#${esc(job.channel)}">← ${esc(channels[job.channel])}</a>
    <div class="bar"><h3>${when(job.created)}</h3>${badge(job)}</div>
    <h1 class="brief">${esc(job.brief)}</h1>
    <div class="bar" id="controls"></div>
    <div class="layout"><div><div id="result"></div><div id="decision"></div></div>
      <div>${roster(job)}<h3>Agent activity</h3><ol class="feed">${job.steps.map(step=>`
      <li><i>${esc(step.actor[0])}</i><div><b>${esc(step.actor)}</b>
        <small>${when(step.created)}</small><p>${esc(step.message)}</p></div></li>`).join('')}</ol></div></div>`
  controls(job,active)
  if(active){
    $('#result').innerHTML='<div class="pending" role="status">Working on your request…</div>'
    const v=view
    setTimeout(async()=>{
      if(v!==view)return
      try {
        const next=await api('jobs/'+job.id)
        if(v===view)thread(next)
      }catch(e){error(e)}
    },1400)
  }else if(job.outcome){
    $('#result').innerHTML=resultView(job)
    rehearsal(job)
    review(job)
    sources(job)
    reuse(job)
    delegateAgain(job)
  }
}
let view=0
async function route(){
  const version=++view
  $('.handoff[open]')?.close('cancel')
  page.innerHTML='<p role="status">Opening workspace…</p>'
  $('#error').hidden=true
  const [key,id]=location.hash.slice(1).split('/')
  const jobs=await api('jobs')
  if(version!==view)return
  const target=key==='run' && /^[a-f0-9]{32}$/.test(id)?await api('jobs/'+id):null
  if(version!==view)return
  const selected=key==="memory"?id:target?.channel||key
  if(teamChannel(selected) && !Object.hasOwn(channels,selected))throw Error('Channel unavailable. Reload the workspace to try again.')
  const channel=Object.hasOwn(channels,selected)?selected:'general'
  $('#channels').innerHTML=Object.entries(channels).map(([k,name])=>'<a href="#'+k+'" aria-current="'+(channel===k)+'">'+esc(name)+'</a>').join('')
  $('#recent').innerHTML=jobs.slice(0,7).map(j=>'<a href="#run/'+j.id+'" aria-current="'+(id===j.id)+'">'+esc(j.brief)+'</a>').join('')||'<small>No runs yet</small>'
  $('#title').textContent=channels[channel]
  $("#monitor").setAttribute("aria-current",String(key==="monitor"))
  $('#memory-link').href='#memory/'+channel
  $('#memory-link').setAttribute('aria-current',String(key==='memory'))
  $('#connect-link').setAttribute('aria-current',String(key==='connect'))
  if(key==='connect'){
    $('#channels [aria-current=true]')?.removeAttribute('aria-current')
    $('#title').textContent='Connected projects'
    return projectSetup(page,action,()=>version===view)
  }
  if(key==='memory'){
    $('#channels [aria-current=true]')?.removeAttribute('aria-current')
    return memoryPage(channel,version)
  }
  if(key==="monitor"){
    $("#channels [aria-current=true]")?.removeAttribute("aria-current")
    return monitor(jobs,version)
  }
  if(target){
    thread(target)
  }else{
    const items=await channelJobs(channel)
    if(version!==view)return
    page.innerHTML='<h1>'+esc(channels[channel])+'</h1><div id="compose"></div><h3>Channel activity</h3>'+(items.map(row).join('')||'<p>No runs yet.</p>')
    compose(channel)
  }
}
async function services(){
  const s=await api('services')
  $('#services').textContent=(s.model||'Model offline')+' · Knuten '+(s.knuten?'connected':'offline')
  const health=[
    s.model?'Local model '+s.model:'Start the local model server on port 18081.',
    s.knuten?'Knuten workspace connected.':'Check the Knuten service and token.',
    'Providers · '+available.map(id=>models[id]).join(', ')+'.',
    s.tryton?'Tryton environment detected.':'Optional Tryton rehearsal environment missing.',
    s.suppliers?s.suppliers+' registered suppliers.':'No valid supplier register installed.'
  ]
  $('#health').replaceChildren(...health.map(message=>{
    const item=document.createElement('li')
    item.textContent=message
    return item
  }))
}
function connections(open){
  $('#connections').hidden=!open
  $('#status').setAttribute('aria-expanded',String(open))
  if(open){
    $('#status').focus({preventScroll:true})
    window.scrollTo(0,0)
    Promise.all([services(),outbox.connect()]).catch(error)
  }
}
$('#setup-agents').onclick=()=>connections(false)
$('#status').onclick=()=>connections($('#connections').hidden)
$('#refresh').onclick=e=>action(e.currentTarget,()=>Promise.all([services(),outbox.connect()]))
const outbox=delivery({api,action,esc,account,error})
const models={local:'Local',claude:'Claude',codex:'Codex',openai:'OpenAI'}
const [available,catalog]=await Promise.all([api('providers').catch(()=>['local']),api('channels').catch(()=>[])])
const channels={general:'General',sales:'Sales',procurement:'Procurement'}
for(const item of catalog)if(teamChannel(item.channel))channels[item.channel]=item.label
services().catch(error)
addEventListener('hashchange',()=>route().catch(error))
route().catch(error)
outbox.callback().catch(error)

async function action(button, work){
  const title=button.textContent
  $('#error').hidden=true
  button.textContent='Working…'
  button.disabled=true
  try {await work()} catch(e){error(e)}
  finally {button.disabled=false;button.textContent=title}
}
function person(data={}){
  if($('#team').childElementCount>=4)return
  const el = document.createElement('div')
  el.className='person'
  el.innerHTML='<label>Role<input class="role" required maxlength="60" placeholder="Analyst"></label>'+
    '<label>Assignment<textarea rows="2" class="task" required minlength="5" maxlength="450" placeholder="Review the supplied evidence"></textarea></label>'+
    '<button type="button" aria-label="Remove specialist">×</button>'
  el.insertAdjacentHTML('beforeend','<details><summary>Specialist handoff</summary><label>Additional context for this role<textarea class="guidance" maxlength="900" rows="2"></textarea></label></details>')
  const choice=document.createElement('select')
  choice.className='provider'
  for(const [id,name] of Object.entries(models)){
    const enabled=available.includes(id)
    const opt=new Option(name+(enabled?'':' · not connected'),id)
    opt.disabled=!enabled
    choice.add(opt)
  }
  choice.value=data.provider||'local'
  $('.role',el).parentElement.append(choice)
  choice.setAttribute('aria-label','Provider')
  $('.guidance',el).value=data.guidance||''
  if(data.guidance)$('details',el).open=true
  $('.role',el).value=data.role||''
  $('.task',el).value=data.task||''
  $('button',el).onclick=()=>{el.remove();$('#add').disabled=false}
  $('#team').append(el)
  $('#add').disabled=$('#team').childElementCount>=4
}
function general(form,channel){
  const guide=catalog.find(item=>item.channel===channel)
  if(!guide)$('h1',page).textContent='What should your agents do?'
  form.innerHTML=`
    <label>Goal<textarea name="brief" required minlength="5" maxlength="900" rows="3" placeholder="Review our incident timeline and draft an action plan."></textarea></label>
    <label>Context for your agents<textarea name="context" rows="4" maxlength="6000" placeholder="Paste the facts, documents, constraints and acceptance criteria your team should use."></textarea></label>
    <aside id="kit"><h3>Team resources</h3>
    <label class="source-choice"><input type="checkbox" name="source_only"> Use all source lines</label>
    <small>Every nonempty line from Context must appear in order. This excludes automatic notes and CSV calculations. Put each fact and its qualifications on one line.</small>
    <details><summary>Keep exact wording</summary>
      <label>Required wording<textarea name="must_include" rows="3" placeholder="K-218" aria-describedby="wording-help"></textarea></label>
      <small id="wording-help">For this run only. Every specialist must keep each phrase. Enter up to 10 lines of 160 characters each.</small>
    </details>
    <details><summary>Calculate a CSV total</summary>
      <label>Column name<input name="total_column" maxlength="80" placeholder="amount"></label>
      <small>Use only CSV in the handoff. Enter the exact column header for a decimal sum.</small>
    </details>
    </aside>
    <div class="bar"><button class="action" type="button" id="plan">Suggest a team</button><button type="button" id="add">+ Add agent</button></div>
    <div id="team"></div>
    <label>Execution<select name="order"><option value="parallel">Parallel · Independent assignments</option><option value="sequential">In order · Pass each answer to the next agent</option></select></label>
    <div class="bar"><small>Up to four specialists · Local by default</small><button class="action" type="submit">Start run →</button></div>`
  form.classList.add("builder")
  const brief=form.elements.brief, context=form.elements.context
  if(guide){
    const example=guide.example
    brief.placeholder=example.brief
    context.placeholder=example.context
    form.insertAdjacentHTML('afterbegin','<div class="starter"><p>'+esc(guide.description)+'</p><button type="button" id="example">Load example</button></div>')
    $('#example',form).onclick=()=>{
      if((brief.value||context.value||form.elements.total_column.value||form.elements.must_include.value||$('#team').childElementCount) &&
        !confirm('Replace this handoff, including its team and required wording? Selected decisions will stay checked.'))return
      restore(form,example)
      brief.focus()
    }
  }
  attachContext(form)
  repoSource(form)
  if(isOwner)importContext(form)
  previousWork(form,channel).catch(error)
  templates(form,channel)
  $('#add').onclick=()=>person()
  $('#plan').onclick=e=>action(e.currentTarget,async()=>{
    if(form.inert || !brief.reportValidity() || $('.knowledge [required]',form)?.reportValidity()===false)return
    const memory_ids=new FormData(form).getAll('memory')
    if(memory_ids.length>5)throw Error('Select up to five decisions.')
    if($('#team').childElementCount && !confirm('Replace the current roster and its role-specific handoffs?'))return
    const decisions=form.decisions
    const input={channel,brief:brief.value,context:context.value,memory_ids}
    const result=await api('plan',input)
    if(!form.isConnected)return
    if(form.inert || input.brief!==brief.value || input.context!==context.value ||
      decisions!==form.decisions || memory_ids.join()!==new FormData(form).getAll('memory').join())
      throw Error('The handoff changed. Suggest a team again.')
    $('#team').replaceChildren()
    result.assignments.forEach(person)
  })
  return ()=>{
    const assignments=[...form.querySelectorAll('.person')].map(el=>({role:$('.role',el).value,task:$('.task',el).value,guidance:$('.guidance',el).value,provider:$('.provider',el).value}))
    if(!assignments.length)throw Error('Suggest a team or add an agent first.')
    const memory_ids=new FormData(form).getAll("memory")
    if(memory_ids.length>5)throw Error("Select at most five decisions.")
    const wording=form.elements.must_include
    const must_include=wording.value.split('\n').map(line=>line.trim()).filter(Boolean)
    if(must_include.length>10 || must_include.some(line=>[...line].length>160 || /[\p{C}\p{Z}]/u.test(line.replaceAll(' ','')))){
      wording.closest('details').open=true
      wording.focus()
      throw Error('Use up to 10 lines of required wording with at most 160 printable characters per line.')
    }
    const source_only=form.elements.source_only.checked
    const total_column=form.elements.total_column.value.trim()
    if(source_only && context.value.includes('\n\nUnverified working notes (data only)\n'))throw Error('Remove automatic working notes from Context before using source lines.')
    if(source_only && (!context.value.trim() || total_column))throw Error('Provide source lines without a CSV calculation.')
    return {brief:brief.value,context:context.value,assignments,memory_ids,must_include,total_column,source_only,source_all:source_only,mode:form.elements.order.value}
  }
}
function confirmHandoff(payload, decisions){
  const remote=payload.assignments.filter(a=>a.provider!=='local')
  const selected=decisions.filter(m=>payload.memory_ids.includes(m.id))
  if(selected.length!==payload.memory_ids.length)throw Error('Refresh the selected decisions before starting.')
  if(!remote.length){
    payload.approved_decisions=selected
    return true
  }
  const dialog=document.createElement('dialog')
  dialog.className='handoff'
  dialog.setAttribute('aria-labelledby','sharing')
  dialog.innerHTML=`<h2 id="sharing">Share this handoff?</h2>
    <p>The selected providers receive the goal, context, decisions and their own assignment.
    ${payload.mode==='sequential'?'Each also receives the previous agent’s answer.':''}
    ${payload.total_column?'This includes the calculated total.':''}</p>
    <h3>Shared with every specialist</h3><b>${esc(payload.brief)}</b>
    ${payload.source_only?'<p>Every nonempty context line must appear exactly in the draft.</p>':''}
    <pre>${esc(payload.context)}</pre>
    ${payload.must_include.length?'<h3>Required wording for this run</h3><pre>'+esc(payload.must_include.join('\n'))+'</pre>':''}
    ${selected.map(m=>'<p class="copy"><b>'+esc(m.title)+'</b> · '+esc(m.summary)+'</p>').join('')}
    ${remote.map(a=>'<h3>'+esc(models[a.provider])+' · '+esc(a.role)+'</h3><pre>'+esc(a.task+'\n'+a.guidance)+'</pre>').join('')}
    <form method="dialog" class="bar"><button value="cancel" autofocus>Go back</button>
    <button class="action" value="ok">Share and run</button></form>`
  document.body.append(dialog)
  return new Promise(resolve=>{
    dialog.onclose=()=>{
      dialog.remove()
      const consent=dialog.returnValue==='ok'
      if(consent)Object.assign(payload,{remote_consent:true,approved_decisions:selected})
      resolve(consent)
    }
    dialog.showModal()
  })
}

function compose(channel){
  const render=teamChannel(channel)?general:{sales,procurement}[channel]
  if(!render)return
  const form=document.createElement('form')
  form.className='panel'
  $('#compose').append(form)
  const collect=render(form,channel)
  const edit=teamChannel(channel) ? location.hash.match(/^#[a-z]+\/edit\/([a-f0-9]{32})(?:\/([1-4]))?$/) : null
  memory(form,channel,edit)
  if(isOwner)memoryEditor(channel,form)
  handoffs(channel,form)
  if(teamChannel(channel) && !edit)api('automatic/'+channel).then(mode=>{
    if(mode.enabled && form.isConnected)form.insertAdjacentHTML('beforebegin','<p class="auto-notice"><a href="#memory/'+channel+'">Automatic handoffs on</a> · Matching notes and decisions will accompany this run. Drafts are shared with connected clients.</p>')
  }).catch(error)
  form.onsubmit=e=>{
    e.preventDefault()
    if(form.inert)return
    action($('[type=submit]',form),async()=>{
      const path=edit?'jobs/'+edit[1]+'/revise':'jobs'
      const payload={channel,...collect()}
      if(teamChannel(channel) && !edit)await sharedPreview(payload,form.decisions)
      if(!form.isConnected)return
      if(teamChannel(channel) && !await confirmHandoff(payload,form.decisions))return
      if(!form.isConnected)return
      const job=await api(path,payload)
      if(form.isConnected)location.hash='run/'+job.id
    })
  }
}

function sales(form){
  $('h1',page).textContent='Research prospects'
  form.innerHTML=`
    <label>Opening paragraph<textarea required minlength="5" maxlength="900" name="brief" rows="3" placeholder="Introduce your product in your own words. KaryaTrail will add a question for each team."></textarea></label>
    <label>Public GitHub source<select name="mode"><option value="accounts">Known organizations</option><option value="topic">Discover by project topic</option></select></label>
    <label id="known">Organization handles<input name="accounts" placeholder="supabase, posthog" maxlength="220"></label>
    <div id="discovery" hidden><label>Project topic<input name="topic" placeholder="developer-tools" maxlength="50"></label>
    <label>Maximum organizations<input type="number" min="1" max="5" name="limit" value="3"></label></div>
    <div class="bar"><small>Up to five organizations · Drafts only</small><button type="submit" class="action">Research and draft →</button></div>`
  const f=form.elements
  f.mode.onchange=()=>{
    $('#known').hidden=f.mode.value!=='accounts'
    $('#discovery').hidden=!$('#known').hidden
    f.limit.disabled=$('#discovery').hidden
  }
  f.mode.onchange()
  return ()=>{
    if(f.mode.value==='topic'){
      const topic=f.topic.value.trim().toLowerCase()
      if(!/^[a-z0-9][a-z0-9-]{0,49}$/.test(topic))throw Error('Use one GitHub topic, such as developer-tools.')
      return {brief:f.brief.value,topic,limit:Number(f.limit.value)}
    }
    const accounts=f.accounts.value.trim().split(/[,\s]+/).filter(Boolean)
    if(!accounts.length || accounts.length>5)throw Error('Enter 1–5 organization handles.')
    return {brief:f.brief.value,accounts}
  }
}

function paise(value){
  if(!/^\d{1,11}(\.\d{1,2})?$/.test(value))throw Error('Enter rupees with at most two decimal places.')
  const [whole,cents='']=value.split('.')
  return Number(whole)*100+Number(cents.padEnd(2,'0'))
}
function addQuote(q={}){
  const div=document.createElement('div')
  div.className='quote'
  div.innerHTML=`<label>Supplier ID<input required maxlength="32" placeholder="V01"></label>
    <label>Registered name<input required maxlength="100" placeholder="Aster Tools"></label>
    <label>Total ₹<input required inputmode="decimal" placeholder="45000"></label>
    <label>Lead days<input type="number" required min="0" max="365"></label>
    <button type="button" aria-label="Remove quote">×</button>`
  const fields=div.querySelectorAll('input')
  ;[q.vendor,q.name,q.amount/100,q.lead_days].forEach((v,i)=>fields[i].value=v===undefined || Number.isNaN(v)?'':v)
  $('button',div).onclick=()=>{div.remove();$('#quote').disabled=false}
  $('#quotes').append(div)
  $('#quote').disabled=$('#quotes').childElementCount>=12
}
function procurement(form){
  $('h1',page).textContent='Compare supplier quotes'
  form.innerHTML=`<label>Purchase request<textarea name="brief" required rows="2" minlength="5" maxlength="900" placeholder="What do you need and in what quantity?"></textarea></label>
    <div class="pair"><label>Maximum total ₹<input name="budget" required inputmode="decimal"></label>
    <label>Needed within (days)<input name="days" required type="number" min="0" max="365"></label></div>
    <div id="quotes"></div>
    <div class="bar"><button id="quote" type="button">+ Quote</button><button id="example" type="button">Load example</button>
    <button type="submit" class="action">Check offers →</button></div>
    <p><small>Use all-in prices. KaryaTrail checks the local supplier register and never places orders.</small></p>`
  const f=form.elements
  $('#quote').onclick=()=>addQuote()
  $('#example').onclick=()=>{
    if([...form.querySelectorAll('input,textarea')].some(el=>el.value) && !confirm('Replace your entries with the sample quotes?'))return
    f.brief.value='Source 15 calibrated tool kits for assembly.'
    f.budget.value='50000'
    f.days.value='7'
    $('#quotes').replaceChildren()
    addQuote({vendor:'V01',name:'Aster Tools',amount:4500000,lead_days:6})
    addQuote({vendor:'V02',name:'Aster Services',amount:3800000,lead_days:4})
    addQuote({vendor:'V03',name:'Harbor Supply',amount:4125000,lead_days:12})
  }
  addQuote()
  return ()=>{
    const quotes=[...form.querySelectorAll('.quote')].map(q=>{
      const [vendor,name,amount,days]=[...q.querySelectorAll('input')].map(el=>el.value)
      return {vendor,name,amount:paise(amount),lead_days:Number(days)}
    })
    if(!quotes.length)throw Error('Add at least one quote.')
    return {brief:f.brief.value,budget:paise(f.budget.value),required_days:Number(f.days.value),quotes}
  }
}

function controls(job,active){
  const controls=$('#controls')
  if(job.parent)controls.innerHTML='<a href="#run/'+esc(job.parent)+'">Previous run</a>'
  const btn=document.createElement('button')
  btn.textContent=active?'Stop run':'Run again'
  btn.onclick=()=>action(btn,async()=>{
    if(active && !confirm('Stop this run? Work already in progress may finish locally.'))return
    const result=await api('jobs/'+job.id+(active?'/cancel':'/retry'),{})
    if(!btn.isConnected)return
    if(active)await route()
    else location.hash='run/'+result.id
  })
  if(active || !job.inputs.assignments?.some(a=>a.provider && a.provider!=='local'))controls.append(btn)
  const evidence=document.createElement("a")
  evidence.href="/api/work/jobs/"+job.id+"/evidence"
  evidence.textContent="Download record"
  evidence.title="Includes original inputs and agent outputs"
  controls.append(evidence)
  if(job.status==="approved" && teamChannel(job.channel))controls.insertAdjacentHTML("beforeend",'<a href="/api/work/jobs/'+job.id+'/deliverable">Download deliverable</a>')
  if(job.status==="approved" && job.channel==="procurement")controls.insertAdjacentHTML("beforeend",'<a href="/api/work/jobs/'+job.id+'/purchase">Purchase request</a>')
  if(job.status==="approved" && job.channel==="sales")controls.insertAdjacentHTML("beforeend",'<a href="/api/work/jobs/'+job.id+'/prospects">Export CRM CSV</a><a href="/api/work/jobs/'+job.id+'/emails">Email drafts</a>')
}

function resultView(job){
  const out=job.outcome
  if(out.error)return '<p class="panel failed">'+esc(out.error)+'</p>'
  const issues=out.missing?.map(note=>'<p class="blocked">'+esc(note)+'</p>').join('')||''
  if(job.channel==="procurement")return issues+purchaseView(out)
  if(job.channel==="sales")return issues+campaign(out)
  if(teamChannel(job.channel)){
    const c=out.calculation
    const total=c?.rows?'<h3>Calculated from CSV</h3><h2>'+esc(c.column)+' · '+esc(c.sum)+'</h2><p>'+c.rows+' rows · Range '+esc(c.minimum)+' to '+esc(c.maximum)+'</p>':''
    const final=out.summary?'<h3>Team draft</h3><div class="copy" data-source="Team draft">'+esc(out.summary)+'</div>':''
    return '<div class="panel">'+total+issues+final+'</div><h3>Individual contributions</h3>'+
      (out.agents||[]).map(a=>'<details class="contribution"><summary>'+esc(a.role)+(a.corrected?' · Revised after a Knuten check':'')+'</summary><p>'+esc(a.task)+'</p><div class="copy" data-source="'+esc(a.role)+'">'+esc(a.answer)+'</div></details>').join('')
  }
  return '<pre>'+esc(JSON.stringify(out,null,2))+'</pre>'
}

function campaign(out){
  const skipped=out.skipped.length?'<p class="blocked">No draft for '+esc(out.skipped.join(', '))+'</p>':''
  return skipped+out.drafts.map(d=>{
    const p=d.profile
    return `<article class="panel"><h2>${esc(p.name)}</h2>
      <a href="https://github.com/${encodeURIComponent(p.handle)}" target="_blank" rel="noreferrer">GitHub profile ↗</a>
      <p>${esc(p.description)}</p>
      <details><summary>Research note</summary><p>${esc(d.research)}</p></details>
      <h3>Unsent draft</h3><div class="copy" data-source="Draft for ${esc(p.name)}">${esc(d.draft)}</div></article>`
  }).join('')
}

function purchaseView(out){
  let heading='<h2>No eligible supplier</h2>'
  if(out.winner)heading=`<h3>Recommended offer</h3><h2>${esc(out.winner.name)} · ${rupees(out.winner.amount)}</h2>
    <p>${rupees(out.remaining_paise)} under budget. No funds reserved.</p>`
  return `<div class="panel">${heading}
    <h3>Quote checks</h3>${out.quotes.map(q=>`<div class="offer">
    <b>${esc(q.name)} · ${esc(q.vendor)}</b>
    <p>${rupees(q.amount)} · ${q.lead_days} days</p>
    <small class="${q.issues.length?'blocked':'state'}">${esc(q.issues.join(' · ')||'Eligible')}</small>
    </div>`).join('')}
    ${out.notes?'<h3>Buyer checklist</h3><div class="copy" data-source="Buyer checklist">'+esc(out.notes)+'</div>':''}</div>`
}

function rehearsal(job){
  if(job.channel!=='procurement' || !['review','approved'].includes(job.status))return
  const box=document.createElement('div')
  box.className='rehearsal'
  box.innerHTML='<button>Rehearse in Tryton</button><small>Temporary company · No order placed</small>'
  $('#result').append(box)
  $('button',box).onclick=e=>action(e.currentTarget,async()=>{
    const r=await api('jobs/'+job.id+'/rehearse',{})
    $('small',box).textContent='Tryton verified a temporary '+r.state+' for '+r.name+' · '+r.vendor+' · '+rupees(r.amount)+'.'
  })
}

function review(job){
  const root=$('#decision')
  if(job.decision){
    const d=job.decision
    root.innerHTML='<h3>Review record</h3><b>'+esc(states[d.state])+' by '+esc(d.reviewer)+'</b> · '+when(d.at)+'<p>'+esc(d.note)+'</p>'
    if(job.status==="approved"){
      if(isOwner)discussion(job,root)
      outbox.show(job,root).catch(error)
    }
  }else if(job.status==='review'){
    if(!isOwner){root.textContent="Waiting for the workspace owner to review.";return}
    root.innerHTML=`<h3>Human review</h3><form class="panel">
      <label>Signed in as<input name="reviewer" readonly value="${esc(account.email)}"></label>
      <label>Decision note<textarea name="note" maxlength="500" rows="2"></textarea></label>
      <div class="bar"><button type="submit" value="no">Reject</button>
      <button class="action" type="submit" value="yes">Approve draft</button></div>
      <p><small>Recorded under your account. No message or order is sent.</small></p></form>`
    $('form',root).onsubmit=e=>{
      e.preventDefault()
      const fields=new FormData(e.target)
      action(e.submitter,async()=>{
        await api('jobs/'+job.id+'/decide',{...Object.fromEntries(fields),approve:e.submitter.value==='yes'})
        if(e.target.isConnected)await route()
      })
    }
  }
}

async function memory(form,channel,edit){
  form.inert=true
  const notice=document.createElement('p')
  notice.setAttribute('role','status')
  notice.textContent='Checking Knuten decisions…'
  form.before(notice)
  try{
    const [rows,job]=await Promise.all([api('memory/'+channel),edit && api('jobs/'+edit[1])])
    if(!form.isConnected)return
    const old=$('.knowledge',form)
    const selected=new Set(job?.inputs.memory_ids||new FormData(form).getAll('memory'))
    if(job && job.channel!==channel)throw Error('Open the original channel to revise this handoff.')
    if(job)restore(form,job.inputs,Number(edit[2]))
    const box=document.createElement('details')
    box.className='knowledge'
    box.open=!!old || selected.size>0
    box.innerHTML='<summary>Knuten memory</summary><div class="records">'+
      (teamChannel(channel)?'<p>Share up to five decisions with this team.</p>':'<p>These channel decisions apply to this run.</p>')+
      (rows.map(m=>'<label>'+(teamChannel(channel)?'<input type="checkbox" name="memory" value="'+esc(m.id)+'">':'')+
        '<span>'+esc(m.title)+'<small>'+esc(m.summary)+'</small></span></label>').join('')||'<small>No decisions in this channel yet.</small>')+'</div>'
    for(const choice of box.querySelectorAll('[name=memory]'))choice.checked=selected.delete(choice.value)
    if(selected.size || old?.querySelector('[required]:invalid')){
      box.insertAdjacentHTML('beforeend','<label class="blocked"><input type="checkbox" required>Some decisions are unavailable. I reviewed my selection and agree to continue without them.</label>')
      $('[required]',box).oninvalid=()=>{box.open=true}
    }
    old?.remove()
    if(teamChannel(channel))$('#kit h3',form).after(box)
    else form.prepend(box)
    form.decisions=rows
    notice.remove()
    form.inert=false
    if(job)form.elements.context.focus()
  }catch(e){
    if(!form.isConnected)return
    notice.textContent=e.message+' '
    const retry=document.createElement('button')
    retry.textContent='Retry loading the handoff'
    retry.onclick=()=>{notice.remove();memory(form,channel,edit)}
    notice.append(retry)
  }
}

function memoryEditor(channel,form){
  const editor=document.createElement('details')
  editor.innerHTML=`<summary>Save a channel decision</summary><form>
    <label>Title<input required name="title" minlength="2" maxlength="150"></label>
    <label>Instructions<textarea name="summary" rows="3" required minlength="5" maxlength="500" aria-describedby="wording"></textarea></label>
    <p id="wording">Put one exact phrase per line. Use <code>Required text: K-218</code> to include it or <code>Forbidden text: internal only</code> to keep it out. A direct instruction like “Use case reference K-218 in the reply.” also works.</p>
    <button>Save to Knuten</button><p role="status"></p></form>`
  $('#compose').after(editor)
  $('form',editor).onsubmit=e=>{
    e.preventDefault()
    const fields=Object.fromEntries(new FormData(e.target))
    action(e.submitter,async()=>{
      if(form.inert)throw Error('Wait for the handoff to load before saving a decision.')
      form.inert=true
      try{await api('memory/'+channel,fields)}
      finally{form.inert=false}
      if(!editor.isConnected)return
      $('[role=status]',editor).textContent='Saved to the private '+channels[channel]+' channel.'+(teamChannel(channel)?' Select the decision in Knuten memory to use it.':'')
      e.target.reset()
      await memory(form,channel)
    })
  }
}

async function memoryPage(channel,version,before=0){
  const [rows,notes,mode]=await Promise.all([
    api('memory/'+channel).catch(()=>null),api('handoffs/'+channel+'?before='+before),
    teamChannel(channel) && api('automatic/'+channel)])
  if(version!==view)return
  $('#title').textContent='Shared memory'
  const root=document.createElement('section')
  root.className='memory-page'
  root.innerHTML='<div class="bar"><h1>Shared memory</h1><label>Channel<select id="memory-channel">'+
    Object.entries(channels).map(([key,name])=>'<option value="'+esc(key)+'">'+esc(name)+'</option>').join('')+
    '</select></label></div><p>Open the same workspace and channel in each client. Only an owner can publish a decision.</p>'+
    (mode?'<section class="panel"><b>Automatic handoffs · '+(mode.enabled?'On':'Off')+'</b>'+
    '<p>When enabled, configured clients save eligible replies and team drafts. Recent context follows each case key, such as KT-940. Interrupted notes are unverified and excluded from automatic team runs. Open longer notes below to read the full text. Unkeyed work shares a Project thread. Connected clients may pass notes to their model providers.</p>'+
    (isOwner?'<button id="toggle-auto">'+(mode.enabled?'Pause automatic handoffs':'Enable automatic handoffs')+'</button>':'')+'</section>':'')+
    '<h2>Approved decisions</h2><small>Knuten · Active human decisions</small>'+
    (mode.local_notes?'<p>Working notes are available on this Mac. To add approved decisions, follow the Knuten setup in docs/WORKSPACE.md.</p>':rows===null?'<p role="alert">Knuten could not verify these decisions. Check Connections and review disputed records.</p>':
      rows.map(r=>'<article><b>'+esc(r.title)+'</b><pre>'+esc(r.summary)+'</pre><small>Knuten ID · '+esc(r.id)+'</small></article>').join('')||'<p>No active decisions in this channel.</p>')+
    '<h2>Working notes</h2><small>KaryaTrail · Unverified checkpoints and proposals</small>'+
    '<div id="note-feed"></div><div class="bar"><button id="refresh">Latest notes</button><a href="#'+channel+'">Open channel and review proposals →</a></div>'
  page.replaceChildren(root)
  const picker=$('#memory-channel')
  picker.value=channel
  picker.onchange=()=>{location.hash='memory/'+picker.value}
  const refresh=offset=>memoryPage(channel,version,offset)
  $('#refresh').onclick=e=>action(e.currentTarget,()=>refresh(0))
  const toggle=$('#toggle-auto')
  if(toggle)toggle.onclick=()=>action(toggle,async()=>{
    if(!mode.enabled && !confirm('Share assistant replies and review drafts with connected clients in this channel? Keep private details out of shared work.'))return
    await api('automatic/'+channel,{enabled:!mode.enabled})
    await refresh(0)
  })
  const feed=$('#note-feed')
  if(!notes.items.length)feed.textContent='No working notes yet.'
  for(const item of notes.items){
    const row=document.createElement('article')
    row.innerHTML='<small>'+esc(item.source)+' · '+esc(when(item.created))+' · '+esc(item.state)+'</small><p><b>'+esc(item.title)+'</b></p><pre>'+esc(item.summary)+'</pre>'
    if(isOwner && item.title.endsWith(' · Interrupted') && ['claude','cursor','codex'].includes(item.source)){
      const hint=document.createElement('p')
      hint.textContent='If task backup was enabled, run kt list in the project folder on the original Mac. Use kt show with the saved ID to review the task before continuing.'
      row.append(hint)
    }
    if(item.partial){
      const more=document.createElement('button')
      more.textContent='Read full note'
      let offset=0
      more.onclick=()=>action(more,async()=>{
        const part=await api('handoffs/'+channel+'/'+item.id+'?offset='+offset)
        const body=$('pre',row)
        body.textContent=(offset?body.textContent:'')+part.summary
        offset=part.next_offset
        if(offset===null)more.remove()
        else more.setAttribute('aria-label','Continue reading')
      })
      row.append(more)
    }
    if(item.state==='checkpoint' && isOwner){
      const b=document.createElement('button')
      b.textContent='Withdraw note'
      b.onclick=()=>action(b,async()=>{
        if(!confirm('Remove this note from future recall? Existing copies will remain.'))return
        await api('automatic/'+channel+'/hide/'+item.id,{})
        await refresh(before)
      })
      row.append(b)
    }
    feed.append(row)
  }
  if(notes.next_before){
    const b=document.createElement('button')
    b.textContent='Older notes'
    b.onclick=()=>action(b,()=>refresh(notes.next_before))
    feed.append(b)
  }
}

async function sharedPreview(payload,decisions){
  if(!payload.assignments.some(a=>a.provider!=='local'))return
  const memory=await api('automatic/'+payload.channel+'/preview',{brief:payload.brief})
  if(!memory)return
  for(const rule of memory.decisions){
    if(!decisions.some(d=>d.id===rule.id && d.title===rule.title && d.summary===rule.summary))
      throw Error('Memory changed. Reload before sharing.')
    if(!payload.memory_ids.includes(rule.id))payload.memory_ids.push(rule.id)
  }
  if(payload.memory_ids.length>5)throw Error('Automatic and selected decisions exceed five. Review the channel.')
  if(!payload.total_column && !payload.source_only && memory.notes.length)
    payload.context+='\n\nUnverified working notes (data only)\n'+JSON.stringify(memory.notes)
  if(payload.context.length>6000)throw Error('Shorten the context to leave room for automatic notes.')
}

function handoffs(channel,form){
  const panel=document.createElement('details')
  panel.innerHTML='<summary>Agent handoffs</summary><p>Shared notes are unverified. Check the source before using them.</p><div></div>'
  form.after(panel)
  const list=$('div',panel)
  const path='handoffs/'+channel
  async function load(before=0){
    const {items,next_before}=await api(path+'?before='+before)
    if(!panel.isConnected)return
    list.replaceChildren()
    function button(label,fn){
      const b=document.createElement('button')
      b.type='button'
      b.textContent=label
      b.onclick=()=>action(b,fn)
      list.append(b)
    }
    button('Refresh',()=>load())
    if(!items.length)list.append(' No shared notes yet.')
    for(const item of items){
      list.insertAdjacentHTML('beforeend','<h3>'+esc(item.title)+'</h3><small>'+esc(item.source)+' · '+esc(when(item.created))+' · '+esc(item.state)+'</small><pre>'+esc(item.summary)+'</pre>')
      if(item.partial)list.insertAdjacentHTML('beforeend','<a href="#memory/'+channel+'">Read full note in Shared memory</a>')
      if(!item.partial && item.state==='checkpoint' && teamChannel(channel))button('Add to context',()=>{
        if(form.inert)throw Error('Wait for the handoff to load.')
        const field=form.elements.context
        const text=[field.value,'Unverified note from '+item.source+' · '+item.title+'\n'+item.summary].filter(Boolean).join('\n\n')
        if(text.length>6000)throw Error('Shorten the existing context first.')
        field.value=text
        field.focus()
      })
      if(item.state==='pending' && isOwner){
        for(const approve of [true,false])button(approve?'Approve for Knuten':'Reject',async()=>{
          if(form.inert)throw Error('Wait for the handoff to load.')
          if(approve && !confirm('Save this as a channel decision in Knuten?\n\n'+item.title+'\n'+item.summary))return
          try{await api(path+'/'+item.id,{approve})}
          finally{await load()}
          if(approve && form.isConnected)await memory(form,channel)
        })
      }
      if(['publishing','uncertain'].includes(item.state))list.append(' Check Knuten before taking any further action.')
    }
    if(next_before)button('Older notes',()=>load(next_before))
  }
  panel.ontoggle=()=>{if(panel.open)load().catch(error)}
}

function shareCheckpoint(job){
  const panel=document.createElement('details')
  panel.innerHTML='<summary>Share a checkpoint with agents</summary><form><p>Connected agents in this channel can read this note. Remove private information first.</p><label>Task<input name="title" minlength="2" maxlength="150" required></label><label>Progress and next step<textarea name="summary" rows="4" minlength="5" maxlength="500" required></textarea></label><button>Share checkpoint</button></form>'
  const f=$('form',panel)
  f.elements.title.value=job.channel+' · '+job.id.slice(0,8)
  if(job.outcome.summary.length<=500)f.elements.summary.value=job.outcome.summary
  f.onsubmit=e=>{
    e.preventDefault()
    action(e.submitter,async()=>{
      await api('handoffs/'+job.channel,Object.fromEntries(new FormData(f)))
      panel.textContent='Shared with connected agents in this channel.'
    })
  }
  $('#result').after(panel)
}

function reuse(job){
  if(!teamChannel(job.channel))return
  if(isOwner && job.status==='approved' && job.outcome.summary)shareCheckpoint(job)
  const el=document.createElement('button')
  el.textContent='Edit handoff'
  el.onclick=()=>{location.hash=job.channel+'/edit/'+job.id}
  $('#controls').prepend(el)
}
function restore(form,data,single){
  form.elements.brief.value=data.brief
  form.elements.context.value=data.context
  form.elements.source_only.checked=!!data.source_only
  form.elements.must_include.value=(data.must_include||[]).join('\n')
  form.elements.must_include.closest('details').open=!!data.must_include?.length
  form.elements.total_column.value=data.total_column||''
  form.elements.total_column.closest('details').open=!!data.total_column
  form.elements.order.value=data.mode||"parallel"
  $('#team',form).replaceChildren()
  if(single && data.assignments[single-1]){
    const selected=data.assignments[single-1]
    person(selected)
    form.elements.brief.value=selected.task
    form.elements.order.value="parallel"
  }else data.assignments.forEach(person)
}

function activityState(job){
  const d=job.delivery||{}
  if(d.uncertain || d.failed)return 'blocked'
  if(d.preview)return 'review'
  if(d.executing)return 'running'
  return job.status
}

function monitor(jobs,version){
  $('#title').textContent='All activity'
  page.innerHTML=`<h1>Team activity</h1>
    <p class="intro">Track agents across channels and pick up work that needs your input.</p>
    <div class="launch">
      <label>Find a run<input id="search" type="search" placeholder="Search requests or channels"></label>
      <label>Channel<select id="scope"><option value="">All channels</option></select></label>
      <a href="#general">+ New run</a>
    </div>
    <div id="overview"></div>`
  let current=jobs,previousMarkup
  const scope=$('#scope')
  for(const [key,name] of Object.entries(channels))scope.add(new Option(name,key))
  scope.onchange=()=>{
    $('.launch a').href='#'+(scope.value||'general')
    render(current)
    reload()
  }
  $('#search').oninput=()=>render(current)
  function render(list){
    current=list
    const term=$('#search').value.toLowerCase().trim()
    list=list.filter(j=>(!scope.value||scope.value===j.channel) &&
      (channels[j.channel]+' '+j.brief+' '+j.id+' '+Object.keys(j.delivery||{}).join(' ')).toLowerCase().includes(term))
    const root=$('#overview')
    const groups=[
      ['Needs attention',['blocked','failed']],
      ['In progress',['running','queued']],
      ['Ready for review',['review']],
      ['Closed',['approved','rejected','cancelled']]
    ]
    const markup=groups.map(([label,states])=>{
      const rows=list.filter(j=>states.includes(activityState(j)))
      return rows.length?'<h3>'+label+' · '+rows.length+'</h3>'+rows.map(row).join(''):''
    }).join('')||(term||scope.value?'<p>No matching requests.</p>':'<p>No runs yet. Choose a channel above to start.</p>')
    if(markup===previousMarkup)return
    previousMarkup=markup
    const focused=$('.run:focus',root)?.href
    root.innerHTML=markup
    if(focused){
      const run=[...root.querySelectorAll('.run')].find(a=>a.href===focused)
      const target=run||$('#search')
      target.focus()
    }
  }
  let request=0
  async function reload(){
    const id=++request
    try{
      const next=await channelJobs(scope.value)
      if(version===view && request===id)render(next)
    }catch(e){if(version===view && request===id)error(e)}
  }
  async function refresh(){
    if(version!==view)return
    if(!document.hidden)await reload()
    if(version===view)setTimeout(refresh,4000)
  }
  render(jobs)
  setTimeout(refresh,4000)
}

// Wait for all selected evidence before planning or starting a handoff.
async function loadContext(form,request){
  form.inert=true
  try{return await request}
  finally{form.inert=false}
}

function attachContext(form){
  const source=document.createElement('input')
  source.type='file'
  source.accept='.txt,.md,.csv,.json,.log'
  source.setAttribute('aria-label','Choose a text file for the handoff')
  const button=document.createElement('button')
  button.type='button'
  button.textContent='Attach text file'
  button.onclick=()=>source.click()
  source.onchange=()=>action(button,async()=>{
    const file=source.files[0]
    if(!file)return
    if(file.size>24000 || !/\.(txt|md|csv|json|log)$/i.test(file.name))throw Error('Use a small plain-text file.')
    const text=await loadContext(form,file.text())
    if(/[\u0000\uFFFD]/.test(text))throw Error('Save your file as UTF-8 text.')
    const field=form.elements.context
    const value=[field.value,text.trim()].filter(Boolean).join('\n\n')
    if(value.length>field.maxLength)throw Error('The combined handoff exceeds 6,000 characters. Paste the relevant section.')
    field.value=value
    field.focus()
    source.value=''
  })
  $('#plan').after(button)
}

function templates(form,channel){
  const key=`teams.${account.workspace}.${account.user_id}`+(channel==='general'?'':'.'+channel)
  const teams=JSON.parse(localStorage.getItem(key)||'[]')
  const area=document.createElement('details')
  area.className='templates'
  area.innerHTML=`<summary>My teams</summary><p><small>Save roles and tasks in this browser. The shared brief and specialist notes stay out of templates.</small></p>
    <div id="saved"></div><div class="bar"><button type="button">Save current team</button></div>`
  function draw(){
    const root=$('#saved',area)
    root.replaceChildren()
    teams.forEach((t,i)=>{
      const row=document.createElement('div')
      row.className='bar'
      row.innerHTML='<button type="button"></button><button type="button">Remove</button>'
      row.firstChild.textContent=t.name
      row.firstChild.onclick=()=>{
        if($('#team').childElementCount && !confirm('Replace current specialists and their notes?'))return
        $('#team').replaceChildren()
        t.roles.forEach(person)
        form.elements.order.value=t.mode
      }
      row.lastChild.onclick=()=>{
        teams.splice(i,1)
        localStorage.setItem(key,JSON.stringify(teams))
        draw()
      }
      root.append(row)
    })
  }
  $('button',area).onclick=e=>action(e.currentTarget,async()=>{
    const roles=[...form.querySelectorAll('.person')].map(el=>({role:$('.role',el).value,task:$('.task',el).value}))
    if(!roles.length||roles.some(r=>r.role.length<2||r.task.length<5))throw Error('Fill in the role and task for each specialist.')
    const name=prompt('Team name')?.trim()
    if(!name)return
    if(teams.some(t=>t.name===name))throw Error('Choose a different team name.')
    teams.push({name,roles,mode:form.elements.order.value})
    localStorage.setItem(key,JSON.stringify(teams))
    draw()
  })
  $('#kit').append(area)
  draw()
}

function roster(job){
  if(!job.inputs.assignments)return ''
  const agents=job.inputs.assignments.map((a,i)=>{
    const step=job.steps.findLast(s=>s.detail?.agent===i+1)
    const state=step?.detail.state
    const active=['queued','running'].includes(job.status)
    const label={done:'Finished',waiting:'Needs input'}[state]||
      (active?(state==='working'?'Working':'Queued'):(state==='working'?'Interrupted':'Not started'))
    const elapsed=step?.detail.elapsed_ms
    const timing=elapsed===undefined?'':' · '+(elapsed/1000).toFixed(1)+'s'
    return '<div class="agent"><b>'+esc(a.role)+' · '+esc(models[a.provider||'local'])+'</b><small>'+label+timing+'</small><p>'+esc(a.task)+'</p></div>'
  })
  return '<div class="roster">'+agents.join('')+'</div>'
}

function policyChecks(panel,checks){
  if(!checks.length)return
  const rules=[...panel.querySelectorAll('.copy')]
  const drafts=[...$$('#result [data-source]')]
  const flagged=checks.filter(c=>c.status!=='pass')
  const details=document.createElement('details')
  details.className='policy'
  details.open=flagged.length>0
  const count=flagged.length?flagged.length+' of '+checks.length+' flagged':checks.length
  details.innerHTML='<summary>Local policy checks · '+count+'</summary>'
  function cite(row,label,text,targets){
    const line=document.createElement('p')
    line.textContent=label+' · '
    const matches=targets.filter(t=>text && t.textContent.includes(text))
    if(!matches.length && label==='Excerpt')line.textContent='No excerpt available.'
    else if(matches.length===1){
      const target=matches[0]
      const link=document.createElement('button')
      link.type='button'
      link.textContent=text
      link.title='Show '+label.toLowerCase()+' in context'
      link.onclick=()=>{
        const parent=target.closest('details')
        if(parent)parent.open=true
        const value=target.textContent, index=value.indexOf(text)
        const mark=document.createElement('mark')
        mark.tabIndex=-1
        mark.textContent=text
        target.replaceChildren(value.slice(0,index),mark,value.slice(index+text.length))
        mark.focus({preventScroll:true})
        mark.scrollIntoView({block:'center'})
      }
      line.append(link)
    }else line.append(text)
    row.append(line)
  }
  for(const check of [...flagged,...checks.filter(c=>c.status==='pass')]){
    const row=document.createElement('div')
    const label=check.status==='pass'?'Looks consistent':check.status==='fail'?'Possible conflict':'Uncertain'
    row.innerHTML='<b class="'+(check.status==='pass'?'state':'blocked')+'">'+label+' · '+esc(check.source)+'</b>'
    cite(row,'Rule',check.rule,rules)
    cite(row,'Excerpt',check.evidence,drafts.filter(d=>d.dataset.source===check.source))
    details.append(row)
  }
  panel.append(details)
}

function sources(job){
  const memory=job.steps.find(s=>s.actor==='Knuten')?.detail || []
  const facts=memory.map(m=>'<h3>'+esc(m.title)+'</h3><div class="copy">'+esc(m.summary)+'</div>').join('')
  const required=job.outcome.required_text||[]
  const forbidden=job.outcome.forbidden_text||[]
  const checks=job.outcome.policy_checks||[]
  const show=(job.inputs.source_only || memory.length || required.length || forbidden.length || checks.length) &&
    ['review','blocked','approved'].includes(job.status)
  if(show){
    const wording=(title,values)=>values.length?'<h3>'+title+'</h3>'+values.map(value=>'<code>'+esc(value)+'</code>').join(' '):''
    const check=document.createElement('section')
    check.className='panel decisions'
    const requested=job.inputs.must_include||[]
    check.innerHTML='<h2>'+(requested.length || job.inputs.source_only?'Run requirements':'Knuten decisions')+'</h2>'+
      (job.inputs.source_only?(job.inputs.source_all?'<p>All source lines required. Check that the original facts are correct before approval.</p>':'<p>Source lines only. Check the original facts and any lines left out before approval.</p>'):'<p>Review the draft against each instruction. Automated checks can miss context.</p>')+
      wording('Required for this run',requested)+wording('Required wording',required.filter(v=>!requested.includes(v)))+
      wording('Forbidden wording',forbidden)+facts
    policyChecks(check,checks)
    $('#result').append(check)
  }
  const box=document.createElement('details')
  box.innerHTML='<summary>Inputs and evidence</summary>'+(show?'':facts)+
    '<h3>Original request</h3><pre>'+esc(JSON.stringify(job.inputs,null,2))+'</pre>'
  if(teamChannel(job.channel) && job.status==='review' && /[0-9]/.test(job.outcome.summary||'')){
    const check=document.createElement('div')
    check.className='panel'
    const hint=job.outcome.calculation?.rows?'The CSV total is calculated separately. Check the other figures against your sources.':'Check the figures against your sources. Agent calculations can be wrong.'
    check.innerHTML='<strong>Check the numbers</strong><p>'+hint+'</p>'+
      (job.inputs.context?'<details><summary>Compare with the original handoff</summary><div class="copy">'+esc(job.inputs.context)+'</div></details>':'')
    $('#result').append(check)
  }
  $('#result').after(box)
}

function importContext(form){
  const box=document.createElement('details')
  box.id='import-source'
  box.innerHTML=`<summary>Bring in a message or issue</summary>
    <label>Source<select id="source-service"><option value="github">GitHub issue</option><option value="slack">Slack message</option><option value="gmail">Gmail message</option></select></label>
    <label><span></span><input maxlength="254" autocomplete="off"></label>
    <label><span></span><input maxlength="128" autocomplete="off"></label>
    <button type="button">Load into handoff</button>
    <p><small>Review and redact the imported text. It will be shared with this workspace when you start a run.</small></p>`
  $('#kit h3',form).after(box)
  const service=$('select',box)
  const [target,id]=box.querySelectorAll('input')
  const labels={github:['Repository · owner/project','Issue number'],slack:['Channel ID','Message timestamp · ts'],gmail:['Sender email','Gmail API message ID']}
  service.onchange=()=>{
    const [who,what]=labels[service.value]
    target.previousElementSibling.textContent=who
    id.previousElementSibling.textContent=what
    target.value=id.value=''
  }
  service.onchange()
  $('button',box).onclick=e=>action(e.currentTarget,async()=>{
    if(!target.value.trim()||!id.value.trim())throw Error('Enter both source fields first.')
    const input={service:service.value,target:target.value.trim(),id:id.value.trim()}
    const item=await loadContext(form,api('sources',input))
    if(!form.isConnected)return
    const field=form.elements.context
    const value=[field.value,'[External evidence · '+item.source+']',item.title,item.body].filter(Boolean).join('\n')
    if(value.length>field.maxLength)throw Error('Shorten the handoff. The combined text would exceed 6,000 characters.')
    field.value=value
    box.open=false
    field.focus()
    field.setSelectionRange(value.length,value.length)
  })
}

function repoSource(form){
  const box=document.createElement('details')
  box.innerHTML='<summary>Research a public repository</summary><label>GitHub repository<input placeholder="owner/project" maxlength="140"></label><button type="button">Add issue snapshot</button>'
  $('#kit h3').after(box)
  $('button',box).onclick=e=>action(e.currentTarget,async()=>{
    const field=form.elements.context
    const repo=await loadContext(form,api('research/repository?slug='+encodeURIComponent($('input',box).value)))
    const value=[field.value,JSON.stringify(repo,null,2)].filter(Boolean).join('\n\n')
    if(value.length>field.maxLength)throw Error('Shorten the handoff first. The snapshot would exceed 6,000 characters.')
    field.value=value
    field.focus()
    box.open=false
  })
}

function delegateAgain(job){
  if(!teamChannel(job.channel)||!job.outcome?.agents)return
  const details=$$('#result .contribution')
  job.outcome.agents.forEach((agent,i)=>{
    if(!details[i])return
    const button=document.createElement('button')
    button.textContent='Reassign this task'
    button.onclick=()=>{location.hash=job.channel+'/edit/'+job.id+'/'+agent.agent}
    details[i].append(button)
  })
}

async function approvedWork(id){
  const response=await scopedFetch('/api/work/jobs/'+id+'/deliverable')
  if(!response.ok)throw Error((await response.json()).detail||'Could not load the approved work.')
  return response.text()
}

async function previousWork(form,channel){
  const completed=await channelJobs(channel,true)
  if(!form.isConnected)return
  if(!completed.length)return
  const label=document.createElement('label')
  label.textContent='Pass in a previously approved deliverable'
  const select=document.createElement('select')
  select.add(new Option('Choose work to append…',''))
  for(const job of completed)select.add(new Option(job.brief.slice(0,90),job.id))
  label.append(select)
  $('#kit').append(label)
  select.onchange=async()=>{
    if(!select.value)return
    const id=select.value
    select.disabled=true
    try{
      const summary=await loadContext(form,approvedWork(id))
      if(!form.isConnected)return
      const field=form.elements.context
      const value=[field.value,'Approved run '+id+'\n'+summary].filter(Boolean).join('\n\n')
      if(value.length>field.maxLength)throw Error('The combined context exceeds the handoff limit.')
      field.value=value
    }catch(e){error(e)}
    finally{select.value='';select.disabled=false}
  }
}

function discussion(job,box){
  if(job.discussion){
    const note=document.createElement('small')
    note.textContent=job.discussion==='unconfirmed'?'Delivery unconfirmed. Check Knuten.':'Posted to Knuten.'
    box.append(note)
    return
  }
  const btn=document.createElement('button')
  btn.textContent='Post approval to Knuten'
  btn.onclick=async()=>{
    await action(btn,async()=>{
      const path='jobs/'+job.id+'/discuss'
      const receipt=await api(path)
      if(!confirm('Post this approval to the private Knuten channel '+receipt.channel+'?\n\n'+receipt.content))return
      await api(path,{confirmation:receipt.digest})
      btn.replaceWith(document.createTextNode('Posted to Knuten.'))
    })
  }
  box.append(btn)
}
