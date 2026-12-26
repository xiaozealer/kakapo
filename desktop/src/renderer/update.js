const get = id => document.getElementById(id)
let shown = ''
if (navigator.language.startsWith('zh')) document.documentElement.lang = 'zh'
window.kakapoUpdate.onView(({ title, detail, notes, progress, buttons }) => {
  get('title').textContent = title
  get('detail').textContent = detail
  // Release notes are text from outside this app. Never read them as HTML.
  get('notes').textContent = notes
  get('notes').hidden = !notes
  get('progress').hidden = progress === null
  if (progress === null || progress < 0) get('progress').removeAttribute('value')
  else get('progress').value = progress
  // Keep the same buttons, and the focus on them, while a download reports progress.
  if (shown === JSON.stringify(buttons)) return
  shown = JSON.stringify(buttons)
  get('buttons').replaceChildren(...buttons.map(({ id, label, primary }) => {
    const button = document.createElement('button')
    button.textContent = label
    button.className = primary ? 'primary' : ''
    button.onclick = () => window.kakapoUpdate.act(id)
    return button
  }))
  document.querySelector('.primary')?.focus()
})
