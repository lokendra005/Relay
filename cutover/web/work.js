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
  }
}
api('services').then(s=>$('#status').textContent=(s.model||'Model offline')+' · Knuten '+(s.knuten?'connected':'offline')).catch(error)
addEventListener('hashchange',()=>route().catch(error))
route().catch(error)
