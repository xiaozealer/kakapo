// electron-builder runs this after staging Electron and before signing or compression.
const { execFileSync } = require('node:child_process')
const { join } = require('node:path')
const { Arch } = require('electron-builder')

module.exports = ({ appOutDir, packager, electronPlatformName, arch }) => {
  if (electronPlatformName !== process.platform || Arch[arch] !== process.arch)
    throw Error('Build Kakapo on the target OS and architecture to include the right editor.')
  const resources = packager.getResourcesDir(appOutDir)
  execFileSync('uv', ['run', '--no-project', '--isolated', '--python', '3.13', join(__dirname, '../scripts/windows/bundle_editor.py'),
    join(resources, 'runtime')], { stdio: 'inherit' })
}
