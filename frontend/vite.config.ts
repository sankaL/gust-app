import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig(({ mode }) => ({
  plugins: [
    react(),
    ...(mode === 'ios' ? [{
      name: 'gust-ios-assets',
      enforce: 'pre' as const,
      transform(source: string, id: string) {
        if (!id.endsWith('/src/styles.css')) return
        return source.replace(/^@import url\([^\n]+\);\n/m, '')
          .replaceAll("'Inter', sans-serif", 'system-ui, sans-serif')
          .replaceAll('Inter, sans-serif', 'system-ui, sans-serif')
      },
    }] : []),
  ],
  server: {
    host: '0.0.0.0',
    port: 3000,
  },
  preview: {
    host: '0.0.0.0',
    port: 4173,
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
  },
}))
