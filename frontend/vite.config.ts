import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig(({ mode }) => ({
  plugins: [
    react(),
    ...(mode === 'ios' ? [{
      name: 'gust-ios-assets',
      enforce: 'pre' as const,
      // The iPhone app has native speech engines, so the browser recognizer and its download access stay out.
      load: (id: string) => id.endsWith('/src/lib/speech/webSpeech.ts') ? 'export {}' : undefined,
      transformIndexHtml: (html: string) => html.replace(' https://huggingface.co https://*.hf.co', ''),
      transform(source: string, id: string) {
        if (!id.endsWith('/src/styles.css')) return
        return source.replace(/^@import url\([^\n]+\);\n/m, '')
          .replaceAll("'Inter', sans-serif", '-apple-system, BlinkMacSystemFont, system-ui, sans-serif')
          .replaceAll('Inter, sans-serif', '-apple-system, BlinkMacSystemFont, system-ui, sans-serif')
          .replaceAll("'Manrope', sans-serif", '-apple-system, BlinkMacSystemFont, system-ui, sans-serif')
          .replaceAll('Manrope, sans-serif', '-apple-system, BlinkMacSystemFont, system-ui, sans-serif')
          .replace(/^\s*background-attachment:\s*fixed;\s*\n/m, '')
      },
    }] : []),
  ],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules/react/') || id.includes('node_modules/react-dom/') || id.includes('node_modules/scheduler/')) {
            return 'vendor-react'
          }
          if (id.includes('node_modules/react-router') || id.includes('node_modules/@tanstack/')) {
            return 'vendor-app'
          }
          return undefined
        },
      },
    },
  },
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
