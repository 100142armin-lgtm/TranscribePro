import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import electron from 'vite-plugin-electron'
import renderer from 'vite-plugin-electron-renderer'
import path from 'path'

export default defineConfig(() => {
  return {
    plugins: [
      {
        name: 'development-csp',
        apply: 'serve',
        transformIndexHtml: html => html.replace("script-src 'self';", "script-src 'self' 'unsafe-inline';"),
      },
      {
        name: 'production-csp',
        apply: 'build',
        transformIndexHtml: html => html.replace(
          ' http://localhost:5175 ws://localhost:5175 ws://localhost:5173 http://localhost:5173',
          '',
        ),
      },
      react(),
      electron([
        {
          entry: 'electron/main/index.ts',
          onclean: true,
          vite: { build: { outDir: 'dist-electron/electron/main' } },
        },
        {
          entry: 'electron/preload/index.ts',
          onclean: true,
          vite: { build: { outDir: 'dist-electron/electron/preload' } },
        },
      ]),
      renderer(),
    ],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, 'src'),
      },
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
    },
  }
})
