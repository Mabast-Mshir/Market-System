import { defineConfig, devices } from "@playwright/test";

const executablePath = process.env.PW_CHROMIUM_PATH;

export default defineConfig({
  testDir: "e2e",
  // The acceptance specs need the real API and database; scripts/e2e.sh provides them and sets
  // these (each phase runs against its own database; the smaller specs of phase 4 run after phase 3 on its).
  testIgnore: [
    ...(process.env.E2E_ADMIN_PASSWORD ? [] : ["phase1.spec.ts"]),
    ...(process.env.E2E_P2_ADMIN_PASSWORD ? [] : ["phase2.spec.ts"]),
    ...(process.env.E2E_P3_ADMIN_PASSWORD ? [] : ["phase3.spec.ts"]),
    ...(process.env.E2E_P4_ADMIN_PASSWORD ? [] : ["phase4-goods-in.spec.ts", "phase4-expiry.spec.ts", "phase4-count.spec.ts"]),
    ...(process.env.E2E_P4W_ADMIN_PASSWORD ? [] : ["phase4.spec.ts"]),
  ],
  fullyParallel: true,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:4173",
    ...devices["Desktop Chrome"],
    launchOptions: executablePath ? { executablePath } : {},
  },
  webServer: {
    command: "npm run build && npm run preview -- --host 127.0.0.1 --port 4173 --strictPort",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
