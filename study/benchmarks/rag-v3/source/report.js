const all = selector => [...document.querySelectorAll(selector)]
const byId = id => document.getElementById(id)
const menu = byId('menu')
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', open)
  byId('nav').classList.toggle('visible', open)
}
menu.onclick = () => toggleMenu(menu.getAttribute('aria-expanded') !== 'true')
document.addEventListener('click', e => {
  if (!menu.contains(e.target)) toggleMenu(false)
})
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
    toggleMenu(false)
    menu.focus()
  }
})
const sections = all('section')
const links = all('nav a')
let current
function mark() {
  const pos = sections.filter(el => el.getBoundingClientRect().top <= 110).length - 1
  const next = links[Math.max(0, pos)]
  if (next !== current) {
    current?.removeAttribute('aria-current')
    current = next
    current.setAttribute('aria-current', 'location')
  }
}
window.addEventListener('scroll', mark, {passive:true})
mark()

function show(split) {
  all('[data-panel]').forEach(el => el.hidden = el.dataset.panel !== split)
  all('[data-split]').forEach(el => el.setAttribute('aria-pressed', el.dataset.split === split))
}
all('[data-split]').forEach(el => el.onclick = () => show(el.dataset.split))
show('H')

const modules = all('.module')
const search = byId('search')
search.oninput = () => {
  const q = search.value.trim().toLowerCase()
  modules.forEach(el => el.hidden = !el.textContent.toLowerCase().includes(q))
  const count = modules.filter(el => !el.hidden).length
  byId('matches').textContent = count ? count + ' / 16 个模块' : '没有匹配的模块，请缩短关键词。'
}
byId('expand').onclick = () => modules.filter(el => !el.hidden).forEach(el => el.open = true)
byId('fold').onclick = () => modules.forEach(el => el.open = false)
byId('print').onclick = () => window.print()
let closed
window.addEventListener('beforeprint', () => {
  closed = all('details:not([open])')
  closed.forEach(el => el.open = true)
})
window.addEventListener('afterprint', () => closed?.forEach(el => el.open = false))
