import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // Heavy chart libraries get their own long-cacheable chunks, loaded only by the pages that use them
        // (pages are lazy-loaded in src/App.jsx). See FIX_PLAN P7-1.
        manualChunks(id) {
          // Rollup's CommonJS interop helper is shared by every CJS package; keep it with React so the
          // small eager chunk doesn't import (and thereby preload) the 4.8 MB Plotly chunk.
          if (id.includes('commonjsHelpers')) return 'vendor-react'
          if (!id.includes('node_modules')) return undefined
          if (id.includes('plotly')) return 'vendor-plotly'
          if (id.includes('lightweight-charts')) return 'vendor-lightweight-charts'
          if (/node_modules[\\/](react|react-dom|react-router|react-router-dom|scheduler)[\\/]/.test(id)) return 'vendor-react'
          return undefined
        },
      },
    },
    // Plotly alone is ~4.5 MB minified; it is isolated and lazy, so don't warn about it.
    chunkSizeWarningLimit: 5000,
  },
})
