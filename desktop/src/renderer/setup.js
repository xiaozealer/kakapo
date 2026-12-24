const bridge = window.kakapoSetup
const fields = document.forms[0]
const get = id => document.getElementById(id)
const zh = navigator.language.startsWith('zh')
const t = (en, cn) => zh ? cn : en
const mode = get('mode')
mode.hidden = !bridge.windows
if (!bridge.windows) mode.value = 'native'
get('install').textContent = t('Trusted Kakapo installation containing .venv', '可信的 Kakapo 安装目录（包含 .venv）')
get('folder').textContent = t('Workspace folder', '工作区目录')
get('dist').textContent = t('Distribution', '发行版')
get('login').textContent = t('Linux user', 'Linux 用户')
fields.querySelector('[type=submit]').textContent = t('Open Studio', '打开工作室')
mode.onchange = () => {
  const wsl = mode.value === 'wsl'
  get('guest').hidden = !wsl
  get('hint').textContent = wsl
    ? t('Requires WSL2. Use absolute Linux paths in this distribution, such as /home/alex/Kakapo.', '需要 WSL2。请使用此发行版中的 Linux 绝对路径，例如 /home/alex/Kakapo。')
    : bridge.windows
      ? t('Use a separate local test workspace with exported copies. Keep your WSL library separate.', '请使用独立的本地测试目录和导出的副本，保留原 WSL 工作区。')
      : t('Choose an existing installation and workspace. Close other copies of Studio before opening.', '请选择现有安装目录和工作区，先关闭其他工作室窗口。')
  for (const button of fields.querySelectorAll('button[type=button]')) {
    button.hidden = wsl
    button.onclick = async () => {
      const path = await bridge.browse()
      if (path) button.previousElementSibling.value = path
    }
  }
}
bridge.onStatus(({ busy, error, previous }) => {
  if (previous) {
    if (bridge.windows && ['native', 'wsl'].includes(previous.mode)) mode.value = previous.mode
    for (const input of fields.querySelectorAll('input')) {
      if (typeof previous[input.name] === 'string') input.value = previous[input.name]
    }
  }
  get('heading').textContent = busy ? t('Starting Studio…', '正在启动工作室…') : t('Open your workspace', '打开工作区')
  fields.hidden = busy
  document.querySelector('progress').hidden = !busy
  get('error').textContent = error || ''
  if (busy) get('hint').textContent = t('Connecting to your local audio editor.', '正在连接本地音频编辑器。')
  else mode.onchange()
})
fields.onsubmit = event => {
  event.preventDefault()
  bridge.start({ mode: mode.value, ...Object.fromEntries(new FormData(fields)) })
}
