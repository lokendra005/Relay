const $ = (s, root=document) => root.querySelector(s)
const page = $('#page')
const channels = {general:'General',sales:'Sales',procurement:'Procurement'}
const states = {queued:'Queued',running:'Running',blocked:'Needs input',review:'For review',approved:'Approved',rejected:'Rejected',failed:'Failed',cancelled:'Stopped'}
const esc = value => String(value ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const when = time => new Date(time).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
const badge = job => '<b class="state '+esc(job.status)+'">'+esc(states[job.status])+'</b>'
async function api(path, data) {
  const response = await fetch('/api/work/'+path, data===undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)})
  const result = await response.json()
  if(!response.ok) throw Error(result.detail || result.error || 'Request failed.')
  return result
}
function error(e) {
  $('#error').hidden=false
  $('#error').textContent=e.message
}
function menu(open) {
  $('#rail').classList.toggle('open',open)
  $('#menu').setAttribute('aria-expanded',String(open))
}
$('#menu').onclick=()=>menu(!$('#rail').classList.contains('open'))
document.addEventListener('keydown', e=>{if(e.key==='Escape')menu(false)})
document.addEventListener('click',e=>{if(e.target.closest('nav a') || !e.target.closest('#rail,#menu'))menu(false)})
function row(job){
  return '<a class="run" href="#run/'+job.id+'"><span>'+esc(job.brief)+'<small>'+channels[job.channel]+' · '+when(job.created)+'</small></span>'+badge(job)+'</a>'
}
function thread(job) {
  page.innerHTML='<h1>'+esc(job.brief)+'</h1>'+badge(job)+'<h3>Activity</h3>'+job.steps.map(step=>
    '<p><b>'+esc(step.actor)+'</b> '+esc(step.message)+'</p>').join('')
}
let view=0
async function route(){
  const version=++view
  $('#error').hidden=true
  const [key,id]=location.hash.slice(1).split('/')
  const jobs=await api('jobs')
  if(version!==view)return
  const selected=key==='run'?jobs.find(j=>j.id===id)?.channel:key
  const channel=Object.hasOwn(channels,selected)?selected:'general'
  $('#channels').innerHTML=Object.entries(channels).map(([k,name])=>'<a href="#'+k+'" aria-current="'+(channel===k)+'">'+name+'</a>').join('')
  $('#recent').innerHTML=jobs.slice(0,7).map(j=>'<a href="#run/'+j.id+'" aria-current="'+(id===j.id)+'">'+esc(j.brief)+'</a>').join('')||'<small>No runs yet</small>'
  $('#title').textContent='# '+channels[channel]
  if(key==='run' && /^[a-f0-9]{32}$/.test(id)){
    const job=await api('jobs/'+id)
    if(version===view)thread(job)
  }else{
    const items=jobs.filter(j=>j.channel===channel)
    page.innerHTML='<h1>'+channels[channel]+'</h1><div id="compose"></div><h3>Channel activity</h3>'+(items.map(row).join('')||'<p>No runs yet.</p>')
    compose(channel)
  }
}
api('services').then(s=>$('#status').textContent=(s.model||'Model offline')+' · Knuten '+(s.knuten?'connected':'offline')).catch(error)
addEventListener('hashchange',()=>route().catch(error))
route().catch(error)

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
  $('.role',el).value=data.role||''
  $('.task',el).value=data.task||''
  $('button',el).onclick=()=>{el.remove();$('#add').disabled=false}
  $('#team').append(el)
  $('#add').disabled=$('#team').childElementCount>=4
}
function general(form){
  $('h1',page).textContent='What should your team do?'
  form.innerHTML=`
    <label>Goal<textarea name="brief" required minlength="5" maxlength="900" rows="3" placeholder="Review our incident timeline and draft an action plan."></textarea></label>
    <label>Knowledge handoff<textarea name="context" rows="4" maxlength="6000" placeholder="Paste the facts, documents, constraints and acceptance criteria your team should use."></textarea></label>
    <div class="bar"><button type="button" id="plan">Suggest a team</button><button type="button" id="add">+ Add agent</button></div>
    <div id="team"></div>
    <div class="bar"><small>Up to four specialists · Runs locally</small><button class="action" type="submit">Start run →</button></div>`
  const brief=form.elements.brief, context=form.elements.context
  $('#add').onclick=()=>person()
  $('#plan').onclick=e=>action(e.currentTarget,async()=>{
    if(!brief.reportValidity())return
    const result=await api('plan',{brief:brief.value,context:context.value})
    if(!form.isConnected)return
    $('#team').replaceChildren()
    result.assignments.forEach(person)
  })
  return ()=>{
    const assignments=[...form.querySelectorAll('.person')].map(el=>({role:$('.role',el).value,task:$('.task',el).value}))
    if(!assignments.length)throw Error('Suggest a team or add an agent first.')
    return {brief:brief.value,context:context.value,assignments}
  }
}
function compose(channel){
  const render={general,sales}[channel]
  if(!render)return
  const form=document.createElement('form')
  form.className='panel'
  $('#compose').append(form)
  const collect=render(form)
  form.onsubmit=e=>{
    e.preventDefault()
    action($('[type=submit]',form),async()=>{
      const job=await api('jobs',{channel,...collect()})
      if(form.isConnected)location.hash='run/'+job.id
    })
  }
}

function sales(form){
  $('h1',page).textContent='Research prospects'
  form.innerHTML=`
    <label>Opening paragraph<textarea required minlength="5" maxlength="900" name="brief" rows="3" placeholder="Introduce your product in your own words. Relay will add a question for each team."></textarea></label>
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
