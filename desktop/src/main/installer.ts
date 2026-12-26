import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { UpdateError } from './manifest.ts'

const linuxApp = '/opt/Kakapo Preview/'

/** Only copies that an installer put in place can be replaced by one. Not AppImages, unpacked builds or other CPUs. */
export function installed(platform: string, arch: string, program: string, env: NodeJS.ProcessEnv = process.env, exists = existsSync) {
  if (arch !== 'x64') return false
  if (platform === 'win32') return exists(join(dirname(program), 'Uninstall Kakapo Preview.exe'))
  return platform === 'linux' && !env.APPIMAGE && program.startsWith(linuxApp) && exists('/var/lib/dpkg/info/kakapo-desktop.list')
}

// Runs as root, with the package and its verified hash as arguments. Copy first and check the copy, so that nothing can
// swap the file while the password prompt is open. An equal package version still has to be replaced, because every
// preview of a release has the same one.
export const linuxScript = `set -eu
umask 022
dir=$(mktemp -d /var/tmp/kakapo-update.XXXXXX)
trap 'rm -rf "$dir"' EXIT
cp -- "$1" "$dir/kakapo.deb"
echo "$2  $dir/kakapo.deb" | sha256sum -c - >/dev/null 2>&1 || exit 90
chmod 755 "$dir"
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=120 install -y --reinstall --allow-downgrades "$dir/kakapo.deb" || exit 91
`

/** Windows: resolves once the installer has started, and it then waits for this app to quit. Linux: once it has finished. */
export function runInstaller(platform: string, file: string, sha256: string, run = spawn) {
  return new Promise<void>((resolve, reject) => {
    const failed = (code: string) => reject(new UpdateError(code))
    // Neither may hold the installation folder open as its working directory.
    const cwd = dirname(file)
    if (platform === 'win32') {
      const child = run(file, ['/S', '--updated', '--force-run'], { cwd, detached: true, stdio: 'ignore', shell: false })
      child.once('error', () => failed('installer'))
      child.once('spawn', () => { child.unref(); resolve() })
      return
    }
    const child = run('/usr/bin/pkexec', ['/bin/sh', '-c', linuxScript, 'kakapo-update', file, sha256],
      { cwd, stdio: 'ignore', shell: false })
    child.once('error', () => failed('permission'))
    child.once('close', code => {
      if (code === 0) resolve()
      else failed({ 90: 'damaged', 126: 'declined', 127: 'permission' }[code as number] ?? 'installer')
    })
  })
}
