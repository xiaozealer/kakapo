import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { realpathSync, statSync } from 'node:fs'
import { join, isAbsolute, relative, sep } from 'node:path'

export type Launch = { program: string; args: string[]; workspace: string; cwd: string }
const moduleArgs = ['-I', '-B', '-m', 'kakapo.studio.desktop_host']

// Installations are trusted executable code. Never infer a Python executable from a project.
function localPaths(installation: string, workspace: string) {
  if (!isAbsolute(installation) || !isAbsolute(workspace)) throw Error('Use absolute local paths.')
  if (process.platform === 'win32' && [installation, workspace].some(p => !/^[a-z]:[\\/]/i.test(p)))
    throw Error('Choose folders on a local Windows drive.')
  const root = realpathSync.native(installation)
  const cwd = realpathSync.native(workspace)
  if (process.platform === 'win32' && [root, cwd].some(p => !/^[a-z]:\\/i.test(p))) {
    throw Error('Native Windows preview requires a local drive and a separate library.')
  }
  const args = process.platform === 'win32' ? ['-X', 'utf8', ...moduleArgs] : moduleArgs
  return { root, cwd, args }
}

export function localLaunch(installation: string, workspace: string): Launch {
  const { root, cwd, args } = localPaths(installation, workspace)
  const python = process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'
  return { program: join(root, '.venv', python), args, cwd, workspace: cwd }
}

export function bundledLaunch(resources: string, workspace: string): Launch {
  const { root, cwd, args } = localPaths(resources, workspace)
  const python = process.platform === 'win32' ? 'python.exe' : 'bin/python3.13'
  try {
    const program = realpathSync.native(join(root, 'runtime', python))
    if (relative(root, program).startsWith('runtime' + sep) && statSync(program).isFile())
      return { program, args, cwd, workspace: cwd }
  } catch { /* Missing or unreadable runtime. Never fall back to a system Python. */ }
  throw Error('The bundled editor is missing or damaged. Reinstall Kakapo Preview.')
}

export type Endpoint = { origin: string; fingerprint: string }
export function endpoint(line: string, workspace: string, version: string): Endpoint {
  let frame
  try { frame = JSON.parse(line) } catch { throw Error('Invalid Studio startup response.') }
  if (frame?.type === 'error') throw Error(String(frame.message).slice(0, 500))
  if (frame?.type !== 'ready' || frame.protocol !== 1 || frame.version !== version
      || frame.workspace !== workspace || !Number.isInteger(frame.port) || frame.port < 1 || frame.port > 65535
      || typeof frame.fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(frame.fingerprint))
    throw Error('Studio version, workspace or private connection mismatch.')
  return { origin: 'https://127.0.0.1:' + frame.port, fingerprint: frame.fingerprint }
}

export function startBackend(plan: Launch, version: string) {
  const token = randomBytes(32).toString('hex')
  const env: NodeJS.ProcessEnv = { ...process.env, KAKAPO_WORKSPACE: plan.workspace }
  for (const name of ['KAKAPO_FILES_TOKEN', 'KAKAPO_PARENT_PID', 'KAKAPO_LAUNCH_ID', 'PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV']) {
    delete env[name]
  }
  const child = spawn(plan.program, plan.args, {
    cwd: plan.cwd, windowsHide: true, shell: false,
    env
  })
  // Discard raw logs, which may contain user data. Only control messages reach the shell.
  child.stderr.resume()
  let stopped = false
  let settle!: () => void
  const exited = new Promise<void>(resolve => { settle = resolve })
  const ping = () => {
    if (child.stdin.writable && !child.stdin.writableNeedDrain) child.stdin.write('{"type":"ping"}\n')
  }
  const heartbeat = setInterval(ping, 5000)
  child.once('close', () => { clearInterval(heartbeat); settle() })
  const ready = new Promise<Endpoint>((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('Studio startup timed out.')), 90000)
    const failed = () => {
      clearTimeout(timer)
      reject(Error('Studio stopped before startup. Check the selected installation or reinstall Kakapo Preview.'))
    }
    child.on('error', failed)
    child.stdin.on('error', failed)
    child.once('close', failed)
    let line = ''
    child.stdout.setEncoding('utf8')
    function receive(chunk: string) {
      line += chunk
      if (line.length <= 16384 && !line.includes('\n')) return
      clearTimeout(timer)
      child.stdout.off('data', receive)
      child.stdout.resume()
      if (line.length > 16384) return reject(Error('Oversized Studio startup response.'))
      try { resolve(endpoint(line.split('\n', 1)[0], plan.workspace, version)) }
      catch (error) { reject(error) }
    }
    child.stdout.on('data', receive)
    child.stdin.write(JSON.stringify({ type: 'start', protocol: 1, token }) + '\n')
  })
  async function stop() {
    if (!stopped) {
      stopped = true
      clearInterval(heartbeat)
      if (child.stdin.writable) child.stdin.end('{"type":"stop"}\n')
      const kill = setTimeout(() => child.kill('SIGKILL'), 25000)
      await exited
      clearTimeout(kill)
    }
    return exited
  }
  return { token, ready, exited, stop, ping }
}
