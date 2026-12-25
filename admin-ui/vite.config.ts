import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  base: '/',
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // Mirrors the Caddy routing: /api/eval/* is served by the gateway, the rest of /api by the control plane.
      '/api/eval': { target: 'http://localhost:8000', changeOrigin: true },
      '/api': { target: 'http://localhost:8001', changeOrigin: true },
      '/v1': { target: 'http://localhost:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 1500,
  },
})
