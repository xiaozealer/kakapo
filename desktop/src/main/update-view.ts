import type { State } from './updates.ts'

export type Action = 'check' | 'download' | 'cancel' | 'skip' | 'install' | 'show' | 'releases' | 'close'
export type View = {
  title: string; detail: string; notes: string; progress: number | null
  buttons: { id: Action; label: string; primary?: boolean }[]
}

const size = (bytes: number) => `${Math.max(1, Math.round(bytes / 1e6))} MB`

function problem(code: string, zh: boolean) {
  const texts: Record<string, [string, string]> = {
    network: ['Could not reach GitHub. Check your connection and try again.', '无法连接 GitHub。请检查网络后重试。'],
    signature: ['The update is not signed by Kakapo, so it was not used.', '更新未通过 Kakapo 签名验证，因此未使用。'],
    manifest: ['The update information is not valid, so it was not used.', '更新信息无效，因此未使用。'],
    missing: ['This version is not available to download right now. Try again later.', '此版本暂时无法下载，请稍后再试。'],
    damaged: ['The download did not match the signed release and was deleted. Download it again.', '下载内容与已签名的版本不符，已删除。请重新下载。'],
    space: ['There is not enough free disk space to update safely.', '磁盘空间不足，无法安全更新。'],
    busy: ['Kakapo cannot restart yet. Finish or stop current work, send or clear any unsent message and close open dialogs, then try again. You can also restart Kakapo and update before opening Studio.',
      'Kakapo 暂时无法重新启动。请完成或停止当前任务，发送或清除未发送的消息，并关闭打开的对话框，然后重试。也可以重新启动 Kakapo，在打开工作室之前更新。'],
    declined: ['The update was not installed because permission was not given.', '未获得授权，更新尚未安装。'],
    permission: ['Kakapo could not ask for permission to install. You can open the downloaded package yourself.', '无法请求安装权限。您可以自行打开已下载的安装包。'],
    installer: ['The installer could not finish. You can open the downloaded package yourself.', '安装程序未能完成。您可以自行打开已下载的安装包。'],
    unfinished: ['The last update did not finish. Your current version is still in use.', '上次更新未完成，仍在使用当前版本。']
  }
  const [en, cn] = texts[code] ?? ['The update could not continue.', '更新无法继续。']
  return zh ? cn : en
}

/** Everything the update window shows. Pure, so both languages can be tested without a window. */
export function updateView(state: State, current: string, platform: string, zh: boolean): View {
  const t = (en: string, cn: string) => zh ? cn : en
  const { phase, release, back, received = 0, error } = state
  const tag = release?.tag ?? state.target ?? ''
  const close = { id: 'close' as const, label: t('Close', '关闭') }
  const later = { id: 'close' as const, label: t('Later', '稍后') }
  const view: View = { title: '', detail: '', notes: '', progress: null, buttons: [close] }
  // Going back keeps the projects as they are, so say what that means before anything is downloaded or installed.
  const caution = t(`Your projects stay where they are. Changes made in ${current} may not open correctly in ${tag}.`,
    `您的项目会保留在原处。在 ${current} 中所做的更改可能无法在 ${tag} 中正常打开。`)
  switch (phase) {
    case 'checking':
      Object.assign(view, { title: t('Checking for updates…', '正在检查更新…'), progress: -1,
        buttons: [{ id: 'cancel', label: t('Cancel', '取消') }] })
      break
    case 'latest':
      Object.assign(view, { title: t('Kakapo is up to date', 'Kakapo 已是最新版本'), detail: current })
      break
    case 'available':
      Object.assign(view, { title: t(`Kakapo ${tag} is available`, `Kakapo ${tag} 可供更新`), notes: release!.notes,
        detail: t(`You have ${current}. The download is ${size(release!.size)}.`, `当前版本为 ${current}。下载大小为 ${size(release!.size)}。`),
        buttons: [{ id: 'skip', label: t('Skip this version', '跳过此版本') }, later,
          { id: 'download', label: t('Download', '下载'), primary: true }] })
      break
    case 'confirm':
      Object.assign(view, { title: t(`Go back to ${tag}?`, `恢复到 ${tag}？`), detail: caution,
        buttons: [{ id: 'close', label: t('Cancel', '取消') }, { id: 'download', label: t('Download', '下载'), primary: true }] })
      break
    case 'downloading':
      Object.assign(view, { title: t(`Downloading Kakapo ${tag}…`, `正在下载 Kakapo ${tag}…`),
        detail: release ? `${size(received)} / ${size(release.size)}` : '', progress: release ? received / release.size : -1,
        buttons: [{ id: 'cancel', label: t('Cancel', '取消') }] })
      break
    case 'ready':
      Object.assign(view, { title: t(`Kakapo ${tag} is ready to install`, `Kakapo ${tag} 已可安装`), notes: back ? '' : release!.notes,
        detail: (back ? caution + ' ' : '') + t('Kakapo saves your work, closes and opens again.', 'Kakapo 会保存您的工作，然后关闭并重新打开。')
          + (platform === 'linux' ? t(' Your system will ask for your password.', '系统会要求输入密码。') : ''),
        buttons: [later, { id: 'install', label: t('Restart and install', '重新启动并安装'), primary: true }] })
      break
    case 'installing':
      Object.assign(view, { title: t(`Installing Kakapo ${tag}…`, `正在安装 Kakapo ${tag}…`), progress: -1, buttons: [],
        detail: t('Keep your computer on until Kakapo opens again.', '请勿关闭电脑，直到 Kakapo 重新打开。') })
      break
    case 'updated':
      Object.assign(view, { title: back ? t(`Kakapo is back on ${current}`, `Kakapo 已恢复到 ${current}`)
        : t(`Kakapo was updated to ${current}`, `Kakapo 已更新到 ${current}`) })
      break
    default:
      view.title = error ? t('Update problem', '更新遇到问题') : t('Software update', '软件更新')
      view.detail = error ? '' : current
      view.buttons = [close, { id: 'check', label: t('Check again', '重新检查'), primary: true }]
  }
  if (error) {
    view.detail = [problem(error, zh), view.detail].filter(Boolean).join('\n\n')
    if (release && (error === 'installer' || error === 'permission'))
      view.buttons.unshift({ id: 'show', label: t('Show package', '显示安装包') })
    else if (error === 'unfinished' || error === 'missing')
      view.buttons.unshift({ id: 'releases', label: t('Open Releases', '打开发布页面') })
  }
  return view
}
