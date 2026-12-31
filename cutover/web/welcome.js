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
  $('#motion').textContent=paused?'▷':'Ⅱ'
}
const button=$('#try')
const drift=$('#drift')
button.onclick=()=>{
  const reset=drift.disabled
  const blocked=drift.checked
  $('#demo').dataset.result=reset?'':blocked?'blocked':'verified'
  $('#outcome').textContent=reset?'Ready for review':blocked?'Stopped. Policy changed.':'Verified. Issue matches.'
  button.textContent=reset?'Approve example':'Reset example'
  drift.disabled=!reset
  if(reset)drift.checked=false
}
