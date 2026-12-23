import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({
  base: '/next/',
  plugins: [vue()],
  define: { __VUE_I18N_LEGACY_API__: false, __INTLIFY_PROD_DEVTOOLS__: false },
  build: {
    target: 'safari15',
    outDir: '../src/kakapo/studio/web',
    emptyOutDir: true,
    license: { fileName: 'licenses.txt' },
  },
})
