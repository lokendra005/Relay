document.documentElement.classList.add('m-enter')
setTimeout(()=>document.documentElement.classList.add('m-enter-done'),1800)

const menu = document.querySelector('#menu')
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
