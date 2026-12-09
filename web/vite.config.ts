import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  base: '/',
  build: {
    outDir: '../src/console/pages/dist',
    emptyOutDir: true,
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8765',
      '/health': 'http://127.0.0.1:8765',
      '/ready': 'http://127.0.0.1:8765',
      '/ws': {
        target: 'ws://127.0.0.1:8766',
        ws: true,
      },
    },
  },
});
