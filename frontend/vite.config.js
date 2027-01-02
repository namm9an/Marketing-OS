import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.MARKETING_OS_API_TARGET || 'http://127.0.0.1:10000'
const proxyRule = { target: apiTarget, changeOrigin: true }

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': proxyRule,
      '/healthz': proxyRule,
      '/readyz': proxyRule,
      '/.well-known': proxyRule,
      '/mcp': proxyRule,
      '/a2a': proxyRule,
    },
  },
})
