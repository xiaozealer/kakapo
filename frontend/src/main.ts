import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import App from './App.vue'
import { messages } from './locales/messages'
import { useStudio } from './stores/studio'
import { editor } from './api/editor'
import { lineActions, clearActions } from './features/chapters/actions'
import { surfaces } from './surfaces'
import './native/bridge'
import './styles/studio.css'

const pinia = createPinia()
const i18n = createI18n({ legacy: false, locale: editor.locale(), fallbackLocale: 'en', messages })
const store = useStudio(pinia)
const ui = { views: surfaces, refresh: store.refresh, lineActions, clearActions }
declare function startStudio(controls: typeof ui): void

declare function desktopPrepare(): Promise<void>
async function mountStudio() {
  if ('kakapoDesktop' in window) await desktopPrepare()
  createApp(App).use(pinia).use(i18n).mount('#studio-app')
  startStudio(ui)
}
void mountStudio()
