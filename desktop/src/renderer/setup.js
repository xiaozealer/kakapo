const bridge = window.kakapoSetup
const fields = document.forms[0]
const get = id => document.getElementById(id)
const zh = navigator.language.startsWith('zh')
const t = (en, cn) => zh ? cn : en
const mode = get('mode')
mode.setAttribute('aria-label', t('Editor', '编辑器'))
get('install').textContent = t('Trusted Kakapo installation containing .venv', '可信的 Kakapo 安装目录（包含 .venv）')
get('folder').textContent = t('Workspace folder', '工作区目录')
get('dist').textContent = t('Distribution', '发行版')
get('login').textContent = t('Linux user', 'Linux 用户')
fields.querySelector('[type=submit]').textContent = t('Open Studio', '打开工作室')
function showMode() {
  const bundled = mode.value === 'bundled'
  const wsl = mode.value === 'wsl'
  get('custom').hidden = bundled
  fields.elements.installation.disabled = bundled
  get('guest').hidden = !wsl
  for (const input of get('guest').querySelectorAll('input')) input.disabled = !wsl
  const hint = get('hint')
  if (bundled) {
    hint.textContent = t('Python and the audio editor are included. AI models are separate.', '已内置 Python 和音频编辑器。AI 模型需另行配置。')
  } else if (wsl) {
    hint.textContent = t('Requires WSL2. Use absolute Linux paths in this distribution, such as /home/alex/Kakapo.', '需要 WSL2。请使用此发行版中的 Linux 绝对路径，例如 /home/alex/Kakapo。')
  } else if (bridge.windows) {
    hint.textContent = t('Use a separate local test workspace with exported copies. Keep your WSL library separate.', '请使用独立的本地测试目录和导出的副本，保留原 WSL 工作区。')
  } else {
    hint.textContent = t('Choose an existing installation and workspace. Close other copies of Studio before opening.', '请选择现有安装目录和工作区，先关闭其他工作室窗口。')
  }
  for (const button of fields.querySelectorAll('button[type=button]')) {
    button.hidden = wsl
    button.onclick = async () => {
      const path = await bridge.browse()
      if (path) button.previousElementSibling.value = path
    }
  }
}
bridge.onStatus(({ busy, error, previous, defaultWorkspace }) => {
  if (!mode.length) {
    if (defaultWorkspace) mode.add(new Option(t('Built-in editor', '内置编辑器'), 'bundled'))
    if (bridge.windows) mode.add(new Option('WSL2', 'wsl'))
    mode.add(new Option(t('Custom installation', '自定义安装'), 'native'))
    mode.hidden = mode.length === 1
    if ([...mode.options].some(option => option.value === previous?.mode)) mode.value = previous.mode
    // Keep guest paths and executable locations separate from the built-in editor.
    function resetFields() {
      for (const input of fields.querySelectorAll('input')) {
        const saved = previous?.mode === mode.value && previous[input.name]
        const fallback = mode.value === 'bundled' && input.name === 'workspace' ? defaultWorkspace : ''
        input.value = typeof saved === 'string' ? saved : fallback
      }
    }
    resetFields()
    mode.onchange = () => {
      resetFields()
      showMode()
    }
  }
  get('heading').textContent = busy ? t('Starting Studio…', '正在启动工作室…') : t('Open your workspace', '打开工作区')
  fields.hidden = busy
  document.querySelector('progress').hidden = !busy
  get('error').textContent = error || ''
  if (busy) get('hint').textContent = t('Connecting to your local audio editor.', '正在连接本地音频编辑器。')
  else showMode()
})
fields.onsubmit = event => {
  event.preventDefault()
  bridge.start({ mode: mode.value, ...Object.fromEntries(new FormData(fields)) })
}
