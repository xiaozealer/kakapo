const bridge = window.kakapoSetup
const fields = document.forms[0]
const get = id => document.getElementById(id)
const zh = navigator.language.startsWith('zh')
const t = (en, cn) => zh ? cn : en
const mode = get('mode')
mode.setAttribute('aria-label', t('Editor', '编辑器'))
get('install').textContent = t('Trusted Kakapo installation containing .venv', '可信的 Kakapo 安装目录（包含 .venv）')
get('folder').textContent = t('Workspace folder', '工作区目录')
fields.querySelector('[type=submit]').textContent = t('Open Studio', '打开工作室')
function showMode() {
  const bundled = mode.value === 'bundled'
  get('custom').hidden = bundled
  fields.elements.installation.disabled = bundled
  const hint = get('hint')
  if (bundled) {
    hint.textContent = t('Python and the audio editor are included. AI models are separate.', '已内置 Python 和音频编辑器。AI 模型需另行配置。')
  } else if (bridge.windows) {
    hint.textContent = t('Use a separate local workspace and import exported project copies.', '请使用独立的本地工作区并导入已导出的项目副本。')
  } else {
    hint.textContent = t('Choose an existing installation and workspace. Close other copies of Studio before opening.', '请选择现有安装目录和工作区，先关闭其他工作室窗口。')
  }
  for (const button of fields.querySelectorAll('button[type=button]')) {
    button.onclick = async () => {
      const path = await bridge.browse()
      if (path) button.previousElementSibling.value = path
    }
  }
}
get('check').textContent = t('Check for updates', '检查更新')
get('check').onclick = () => bridge.update('check')
get('back').onclick = () => bridge.update('back')
bridge.onStatus(({ busy, error, previous, defaultWorkspace, updates }) => {
  // Kept outside the editor, so a version that cannot open Studio can still be replaced.
  get('updates').hidden = busy || !updates
  get('back').hidden = !updates?.back
  get('back').textContent = t(`Go back to ${updates?.back}`, `恢复到 ${updates?.back}`)

  if (!mode.length) {
    if (defaultWorkspace) mode.add(new Option(t('Built-in editor', '内置编辑器'), 'bundled'))
    mode.add(new Option(t('Custom installation', '自定义安装'), 'native'))
    mode.hidden = mode.length === 1
    if ([...mode.options].some(option => option.value === previous?.mode)) mode.value = previous.mode
    if (bridge.windows && previous?.mode === 'wsl') {
      get('migrationText').textContent = t(
        'Your projects are still in WSL. To bring one here, export it as a .vsproj file in your previous Studio, then open the file in Windows.',
        '原项目仍保存在 WSL 中。请在旧版工作室中将项目导出为 .vsproj 文件，再在 Windows 中打开该文件。'
      )
      get('location').textContent = [previous.distro, previous.workspace]
        .filter(value => typeof value === 'string' && value.trim()).join(' · ')
      get('migration').hidden = false
    }
    // Ignore saved paths from unavailable modes, including older preview installations.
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
