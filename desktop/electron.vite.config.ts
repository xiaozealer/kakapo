import { defineConfig } from 'electron-vite'

// The renderer ships with the Python package. Never point it at a Vite dev server.
export default defineConfig({ main: {}, preload: {}, renderer: {} })
