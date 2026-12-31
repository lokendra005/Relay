const names={github:'GitHub issue',slack:'Slack message',gmail_draft:'Gmail draft',gmail_send:'Send email via Gmail'}
const targets={github:'Repository · owner/project',slack:'Slack channel ID',gmail:'Email address'}
const buttons={github:'Create issue',slack:'Post message',gmail_draft:'Create draft',gmail_send:'Send email'}
export const rupees = n=>new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format(n/100)

export function deliverySummary(counts={}){
  const labels={uncertain:'uncertain',failed:'failed',preview:'awaiting approval',executing:'executing',verified:'verified'}
  const parts=Object.entries(labels).filter(([key])=>Number.isInteger(counts[key]) && counts[key]>0)
    .map(([key,label])=>counts[key]+' '+label)
  if(!parts.length)return ''
  if(counts.uncertain)parts.push('Check the destination')
  const warning=counts.uncertain || counts.failed
  return '<small class="state'+(warning?' blocked':'')+'">Delivery · '+parts.join(' · ')+'</small>'
}

export function delivery({api,action,esc,account,error}){
  const owner=account.role==='owner'
  const call=(path,data)=>api('actions/'+path,data)

  async function connect(){
    const area=document.getElementById('integrations')
    area.replaceChildren()
    if(!owner){
      area.textContent='The workspace owner manages external services.'
      return
    }
    area.textContent='Checking service accounts…'
    const entries=await call('services')
    area.replaceChildren()
    for(const [key,service] of Object.entries(entries)){
      const name={github:'GitHub',slack:'Slack',gmail:'Gmail'}[key]
      const row=document.createElement('div')
      row.className='bar integration'
      row.innerHTML='<b>'+name+'</b><small>'+esc(service.connected?service.account:'Disconnected')+'</small>'
      if(service.via==='codex_apps'){
        const limits=document.createElement('small')
        limits.textContent='Via Codex · '+(service.destinations.length?'Allowed destinations · '+service.destinations.join(', '):'Delivery off')
        row.append(limits)
      }
      const disconnect=service.can_disconnect
      if(disconnect || service.can_connect){
        const btn=document.createElement('button')
        btn.textContent=disconnect?'Disconnect':'Connect'
        btn.onclick=()=>action(btn,async()=>{
          if(disconnect){
            if(!confirm('Remove this workspace’s saved '+name+' connection?'))return
            await call('oauth/'+key+'/disconnect',{})
            await connect()
          }else{
            location.assign((await call('oauth/'+key+'/start',{})).url)
          }
        })
        row.append(btn)
      }
      area.append(row)
    }
    const help=document.createElement('small')
    help.textContent='Only host-enabled accounts and destinations can be used. All outgoing actions require a separate owner approval.'
    area.append(help)
  }

  async function callback(){
    const params=new URLSearchParams(location.search)
    if(!params.has('state'))return
    history.replaceState(null,'','/work')
    if(!params.get('code'))throw Error('Connection cancelled. Reopen Connections to try again.')
    await call('oauth/complete',{code:params.get('code'),state:params.get('state')})
    document.getElementById('status').click()
  }

  async function show(job,parent){
    const container=document.createElement('section')
    container.className='delivery'
    parent.after(container)
    const path='jobs/'+job.id
    const out=job.outcome
    const summary=document.createElement('div')
    summary.setAttribute('aria-live','polite')
    parent.append(summary)
    const records=document.createElement('div')
    records.setAttribute('aria-live','polite')
    container.innerHTML='<h3>External actions</h3>'
    container.append(records)

    async function refresh(){
      const actions=await call(path)
      const counts={}
      for(const a of actions)counts[a.status]=(counts[a.status]||0)+1
      summary.innerHTML=deliverySummary(counts)
      records.replaceChildren()
      for(const a of actions){
        const box=document.createElement('article')
        box.className='panel receipt'
        const title=names[a.kind]
        const sent=a.receipt?.verified && a.status==='verified'
        box.innerHTML=`<div class="bar"><b>${title}</b><strong class="state">${esc(a.status)}</strong></div>
          <p>From ${esc(a.account)}${a.via==='codex_apps'?' via Codex':''}<br>To <b>${esc(a.target)}</b></p>
          <details ${a.status==='preview'?'open':''}><summary>${esc(a.title||'Message')}</summary>
            <pre dir="auto">${esc(a.body)}</pre><small>Fingerprint · ${esc(a.digest)}</small>
          </details>
          ${a.approved_by?'<p>Approved by '+esc(a.approved_by)+' · '+esc(new Date(a.approved_at).toLocaleString())+'</p>':''}
          ${sent?'<b>Verified receipt · <span>'+esc(a.receipt.id)+'</span></b> ':''}
          ${sent && a.kind==='gmail_draft' && a.receipt.message_id?'<small>Gmail message ID · '+esc(a.receipt.message_id)+'</small>':''}
          ${a.kind==='slack' && a.via==='codex_apps' && a.status==='preview'?'<p>Slack may append “Sent using ChatGPT” to this message.</p>':''}
          ${sent && a.receipt.attribution?'<p>Slack appended “'+esc(a.receipt.attribution)+'”.</p>':''}
          ${a.error?'<p role="alert" class="blocked">'+esc(a.error)+'</p>':''}`
        const github=sent && a.kind==='github' && /^https:\/\/github\.com\//.test(a.receipt.url)
        const slack=sent && a.kind==='slack' && /^https:\/\/(?:[a-z0-9-]+\.)?slack\.com\/archives\/[CGD][A-Z0-9]+\/p[0-9]{16}$/.test(a.receipt.url)
        if(github || slack){
          const link=document.createElement('a')
          link.href=a.receipt.url
          link.target='_blank'
          link.rel='noreferrer'
          link.textContent=github?'View issue ↗':'View Slack message ↗'
          box.append(link)
        }
        if(a.status==='uncertain' && (a.via==='codex_apps' || a.kind==='github') && a.receipt?.id && owner && a.creator===account.user_id){
          const btn=document.createElement('button')
          btn.textContent='Recheck receipt without resending'
          btn.onclick=()=>action(btn,async()=>{
            await call(a.id+'/recheck',{})
            await refresh()
          })
          box.append(btn)
        }
        if(a.status==='preview' && owner && a.creator===account.user_id){
          const btn=document.createElement('button')
          btn.className='action execute'
          btn.textContent='Approve · '+buttons[a.kind]
          btn.onclick=()=>action(btn,async()=>{
            if(!confirm(buttons[a.kind]+' for '+a.target+' using '+a.account+'? This performs a real action.'))return
            try{
              await call(a.id+'/execute',{approve:true,digest:a.digest})
            }finally{
              await refresh()
            }
          })
          box.append(btn)
        }
        records.append(box)
      }
      if(!actions.length && !owner)records.textContent='No deliveries recorded.'
    }
    await refresh()
    if(!owner || !container.isConnected)return
    const form=document.createElement('form')
    form.className='panel proposal'
    form.innerHTML=`<h2>Prepare an action</h2>
      <p>Check the exact destination and text before you approve delivery.</p>
      <label>Action<select name="kind">${Object.entries(names).map(([id,name])=>'<option value="'+id+'">'+name+'</option>').join('')}</select></label>
      <label><span></span><input name="target" required maxlength="254" autocomplete="off"></label>
      <label>Title or subject<input name="title" required maxlength="200"></label>
      ${out.required_text?.length?'<p class="wording">Keep this wording in the message body</p>'+
        out.required_text.map(value=>'<code>'+esc(value)+'</code>').join(' '):''}
      ${out.forbidden_text?.length?'<p class="wording blocked">Keep this wording out of the title and message</p>'+
        out.forbidden_text.map(value=>'<code>'+esc(value)+'</code>').join(' '):''}
      <label>Message<textarea rows="6" name="body" required maxlength="16000"></textarea></label>
      <button type="submit">Preview action</button>`
    const f=form.elements
    f.kind.value={sales:'gmail_draft',procurement:'slack'}[job.channel]||'github'
    const subject={
      sales:'A question about your team’s workflow',
      procurement:'Draft purchase request for review',
      general:'Project update'
    }[job.channel]
    f.title.value=subject
    const offer=out.winner
    f.body.value=offer?[
      'Draft purchase request awaiting operator review.',
      ...(out.required_text||[]),
      `We recommend ${offer.name} (${offer.vendor}) at ${rupees(offer.amount)} with delivery in ${offer.lead_days} ${offer.lead_days===1?'day':'days'}.`,
      `Budget ${rupees(job.inputs.budget)} · ${rupees(out.remaining_paise)} would remain.`,
      'No order placed or funds reserved.',
      '',
      'Is this an approved supplier?',
      'Do we have a valid quote?',
      'Has an independent budget check been completed?'
    ].join('\n'):out.summary||out.drafts?.[0]?.draft||''
    if(offer)f.body.rows=10
    if(out.drafts?.length>1){
      const label=document.createElement('label')
      label.textContent='Load draft'
      const options=document.createElement('select')
      out.drafts.forEach((d,i)=>options.add(new Option(d.profile.name,i)))
      options.onchange=()=>{
        f.target.value=''
        f.title.value=subject
        f.body.value=out.drafts[options.value].draft
      }
      label.append(options)
      form.querySelector('label').after(label)
    }
    f.kind.onchange=()=>{
      const service=f.kind.value.split('_')[0]
      const slack=service==='slack'
      form.querySelector('span').textContent=targets[service]
      f.target.value=''
      f.target.type=service==='gmail'?'email':'text'
      f.title.disabled=f.title.parentElement.hidden=slack
      f.body.maxLength=slack?4000:16000
    }
    f.kind.onchange()
    form.onsubmit=event=>{
      event.preventDefault()
      action(event.submitter,async()=>{
        const result=await call(path,Object.fromEntries(new FormData(form)))
        await refresh()
        records.scrollIntoView({block:'start',behavior:'instant'})
        if(result.status!=='preview')error(Error('This exact action was already recorded. Check its receipt.'))
      })
    }
    container.append(form)
  }
  return {connect,callback,show}
}
