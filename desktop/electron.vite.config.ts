import { readFileSync } from 'node:fs'
import { defineConfig } from 'electron-vite'
import { updateIdentity } from './src/main/manifest.ts'

const { version } = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'))
// Public values only. A build without them has no updater. A half-configured build stops here.
const identity = updateIdentity(process.env.KAKAPO_UPDATE_PUBLIC_KEY, process.env.KAKAPO_UPDATE_TAG, version)

// The renderer ships with the Python package. Never point it at a Vite dev server.
export default defineConfig({
  main: { define: { __UPDATE_IDENTITY__: JSON.stringify(identity) } },
  preload: {},
  renderer: { build: { rollupOptions: { input: ['src/renderer/index.html', 'src/renderer/update.html'] } } }
})
