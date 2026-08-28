import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'path';

// During dev, proxy /api -> FastAPI on 8765.
// Production build emits to ../webapp/static so FastAPI serves the SPA.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: resolve(__dirname, '..', 'webapp', 'static'),
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8765',
    },
  },
});
