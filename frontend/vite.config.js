import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendDirectory = dirname(fileURLToPath(import.meta.url));
const htmlInputs = Object.fromEntries(
  readdirSync(frontendDirectory)
    .filter((file) => file.endsWith('.html'))
    .map((file) => [file.replace(/\.html$/, ''), resolve(frontendDirectory, file)]),
);

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../dist',
    emptyOutDir: true,
    rollupOptions: {
      input: htmlInputs,
    },
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:3005',
      '/stream': 'http://127.0.0.1:3005',
      '/thumb': 'http://127.0.0.1:3005',
    }
  }
});
