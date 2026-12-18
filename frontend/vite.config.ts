import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'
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
      resolveId(id: string) {
        if (id === 'virtual:pwa-register/react') return '\0gust-ios-no-pwa'
      },
      load(id: string) {
        if (id === '\0gust-ios-no-pwa') return 'export const useRegisterSW = () => ({ updateServiceWorker: async () => {} })'
      },
    }] : [VitePWA({
      injectRegister: false,
      registerType: 'prompt',
      includeAssets: [
        'icons/icon-192.png',
        'icons/icon-512.png',
        'icons/maskable-512.png',
        'icons/apple-touch-icon-180.png'
      ],
      manifest: {
        name: 'Gust',
        short_name: 'Gust',
        description: 'Voice-first task capture for Gust.',
        theme_color: '#ecf1ed',
        background_color: '#ecf1ed',
        display: 'standalone',
        orientation: 'portrait',
        scope: '/',
        start_url: '/',
        icons: [
          {
            src: '/icons/icon-192.png',
            sizes: '192x192',
            type: 'image/png',
            purpose: 'any'
          },
          {
            src: '/icons/icon-512.png',
            sizes: '512x512',
            type: 'image/png',
            purpose: 'any'
          },
          {
            src: '/icons/maskable-512.png',
            sizes: '512x512',
            type: 'image/png',
            purpose: 'maskable'
          }
        ]
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,woff2}'],
        navigateFallbackDenylist: [
          /^\/auth(?:\/|$)/,
          /^\/captures(?:\/|$)/,
          /^\/internal(?:\/|$)/,
          /^\/api(?:\/|$)/
        ],
        runtimeCaching: []
      }
    })])
  ],
  server: {
    host: '0.0.0.0',
    port: 3000
  },
  preview: {
    host: '0.0.0.0',
    port: 4173
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts'
  }
}))
