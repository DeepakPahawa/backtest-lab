/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// The browser calls /api/*; Vite forwards it to the FastAPI on :8000 (no CORS needed).
// When the API runs with API_TOKEN set, export it in the shell that starts Vite: the proxy
// adds the header server-side, so the token never ships in the browser bundle.
const API_URL = process.env.BACKTESTLAB_API_URL ?? 'http://localhost:8000'
// Falls back to the repo-root env file the API also reads, so no manual export is needed.
const API_TOKEN = process.env.API_TOKEN ?? loadEnv('', '..', '').API_TOKEN

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: API_URL,
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
        headers: API_TOKEN ? { Authorization: `Bearer ${API_TOKEN}` } : {},
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
  },
})
