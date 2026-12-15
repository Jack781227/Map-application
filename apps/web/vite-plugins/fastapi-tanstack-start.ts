import { fileURLToPath } from "node:url";

import { loadEnv } from "vite";
import type { Plugin } from "vite";

/** `apps/web`, where Vite reads `.env` files. */
const WEB_ROOT = fileURLToPath(new URL("../", import.meta.url));

/**
 * Sends the dev server's `/api` requests to the FastAPI app on `:3000`, so the web app can call
 * the API same-origin under `vite dev`. The generated client's paths already start with `/api`.
 *
 * Also defines `import.meta.env.SKIP_ENV_VALIDATION`, which `src/env.ts` reads, from the shell or
 * `apps/web/.env` at build time (the shell wins), so the server and browser bundles get the same
 * value. Vite exposes only `VITE_`-prefixed variables to `import.meta.env` on its own.
 */
const fastapiTanstackStart: Plugin = {
  name: "fastapi-tanstack-start",
  config: (_config, { mode }) => ({
    define: {
      "import.meta.env.SKIP_ENV_VALIDATION": JSON.stringify(
        loadEnv(mode, WEB_ROOT, "SKIP_ENV_VALIDATION").SKIP_ENV_VALIDATION ?? ""
      ),
    },
    server: {
      proxy: {
        "/api": {
          target: "http://localhost:3000",
          changeOrigin: true,
        },
      },
    },
  }),
  // Nitro's dev middleware runs before Vite's proxy and renders every path no middleware is mounted
  // on, `/api` included. A pass-through mounted on `/api` makes Nitro step aside.
  configureServer: (server) => {
    server.middlewares.use("/api", (_req, _res, next) => {
      next();
    });
  },
};

export default fastapiTanstackStart;
