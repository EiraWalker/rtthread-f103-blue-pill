import { defineConfig } from 'vitest/config';

export default defineConfig({
  // Capacitor serves the bundle from file:// inside the Android WebView, so all
  // asset URLs must stay relative.
  base: './',
  build: {
    target: 'es2022',
    outDir: 'dist',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    strictPort: true,
  },
  test: {
    environment: 'node',
    include: ['tests/**/*.test.ts'],
    passWithNoTests: true,
  },
});
