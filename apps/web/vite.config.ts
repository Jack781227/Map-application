import { existsSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import { tanstackStart } from "@tanstack/react-start/plugin/vite";
import viteReact from "@vitejs/plugin-react";
import { nitro } from "nitro/vite";
import { defineConfig, loadEnv, runnerImport } from "vite";
import type { Plugin } from "vite";

/**
 * Where other capabilities plug into this build: every module in `vite-plugins/` default-exports
 * one Vite `Plugin`, or an array of them for a library that ships its plugin as several, and all of
 * them are appended after the stock plugins, in filename order. A plugin changes settings through
 * its own `config()` hook, which Vite merges; one that must run before or after the others says so
 * with `enforce`. Nothing here names a capability. The directory is read once, when the config
 * loads: restart the dev server after adding or editing a plugin.
 */
const PLUGINS_DIR = fileURLToPath(new URL("vite-plugins/", import.meta.url));

/** The generated app's root, whose `.env` holds `APP_NAME`. */
const WORKSPACE_ROOT = fileURLToPath(new URL("../../", import.meta.url));

/** The template's loader for code-split route components. */
const LAZY_ROUTE = fileURLToPath(new URL("src/lazy-route.ts", import.meta.url));

/** A route component TanStack Start's code splitter split out, loaded by `lazyRouteComponent`. */
const SPLIT_COMPONENT = /\blazyRouteComponent\(\$\$split\w*Importer\b/u;

/** The import the code splitter adds to a route file it splits. */
const ROUTER_LAZY_IMPORT =
  /import\s*\{\s*lazyRouteComponent\s*\}\s*from\s*["']@tanstack\/react-router["']/u;

/** Any import of the router's `lazyRouteComponent`, also among other names or renamed. */
const ANY_ROUTER_LAZY_IMPORT =
  /import\s*\{[^}]*\blazyRouteComponent\b[^}]*\}\s*from\s*["']@tanstack\/react-router["']/u;

/** A split route component loaded through a namespace, such as `Router.lazyRouteComponent`. */
const NAMESPACED_SPLIT_COMPONENT =
  /\.\s*lazyRouteComponent\(\$\$split\w*Importer\b/u;

/**
 * Loads every route component TanStack Start splits out with `src/lazy-route.ts` rather than the
 * router's `lazyRouteComponent`, so a missing chunk reaches `RouteError` (see `lazy-route.ts`). The
 * code splitter runs first (`enforce: "pre"`) and imports the router's loader into each route file
 * it splits; this swaps that import, on its own line, for the template's.
 */
const routeChunksThroughRouteError = (): Plugin => ({
  name: "tanstack-start:route-chunks-through-route-error",
  transform: {
    // Route files only: Nitro's bundle of the built server, in node_modules, has the loader inlined.
    filter: {
      code: SPLIT_COMPONENT,
      id: { exclude: /[\\/]node_modules[\\/]/u },
    },
    handler(code, id) {
      const templateImport = `import { lazyRouteComponent } from ${JSON.stringify(LAZY_ROUTE)}`;
      // A function, so `$` in the checkout path is not read as a replacement pattern.
      const rewritten = code.replace(ROUTER_LAZY_IMPORT, () => templateImport);

      // Left alone, a page whose chunk is gone would reload offline: fail the build instead, also
      // for a form this does not swap (renamed, among other names, or through a namespace). A file
      // that imports `lazyRouteComponent` itself, from "@/lazy-route", gets no splitter import.
      if (
        ANY_ROUTER_LAZY_IMPORT.test(rewritten) ||
        NAMESPACED_SPLIT_COMPONENT.test(rewritten)
      ) {
        this.error(
          `${id} loads a split route component without the template's loader; import { lazyRouteComponent } from "@/lazy-route" instead of @tanstack/react-router's.`
        );
      }

      // Only the import line changes, and keeps its line: the incoming source map still holds.
      return rewritten === code ? null : { code: rewritten, map: null };
    },
  },
});

/**
 * Loaded through Vite's module runner rather than a bare `import()`, so a plugin file is TypeScript
 * whatever Node version runs the build.
 */
const contributedPlugins = async (): Promise<Plugin[]> => {
  if (!existsSync(PLUGINS_DIR)) {
    return [];
  }

  const files = readdirSync(PLUGINS_DIR)
    .filter(
      (file) =>
        /\.[cm]?[jt]s$/u.test(file) && !/\.(?:test|d)\.[cm]?[jt]s$/u.test(file)
    )
    .toSorted();

  const contributed = await Promise.all(
    files.map(async (file) => {
      const { module } = await runnerImport<{ default?: Plugin | Plugin[] }>(
        `${PLUGINS_DIR}${file}`
      );

      const plugins = [module.default ?? []].flat();

      // A file here that exports no plugin is a mistake, not an opt-out: Vite would drop it silently.
      if (
        plugins.length === 0 ||
        plugins.some(
          (plugin) => plugin.name === undefined || plugin.name === ""
        )
      ) {
        throw new Error(
          `vite-plugins/${file} must default-export a Vite plugin, or an array of them.`
        );
      }

      return plugins;
    })
  );

  return contributed.flat();
};

export default defineConfig(async ({ mode }) => ({
  define: {
    // `src/app-name.ts` reads this, and falls back to a default name when it is empty. A variable
    // already in the environment (the web image's `APP_NAME` build arg) wins over the file.
    "import.meta.env.APP_NAME": JSON.stringify(
      loadEnv(mode, WORKSPACE_ROOT, "APP_NAME").APP_NAME ?? ""
    ),
  },
  server: {
    port: 3001,
  },
  resolve: {
    tsconfigPaths: true,
  },
  plugins: [
    tailwindcss(),
    tanstackStart(),
    routeChunksThroughRouteError(),
    nitro({
      // Brotli and gzip copies of each compressible build asset over 1 KB, which the server sends
      // to a browser that accepts them: `node .output/server/index.mjs` compresses nothing on the
      // fly, so without them a page's JS and CSS cross the wire uncompressed.
      compressPublicAssets: { brotli: true, gzip: true },
    }),
    viteReact({ compiler: true }),
    ...(await contributedPlugins()),
  ],
}));
