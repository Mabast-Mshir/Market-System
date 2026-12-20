/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const api = { "/api": "http://127.0.0.1:8000" };

export default defineConfig({
  plugins: [react()],
  server: { proxy: api },
  // Same policy as deploy/Caddyfile, so the e2e run catches anything it would block.
  preview: {
    proxy: api,
    headers: { "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'" },
  },
  build: { sourcemap: false },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
