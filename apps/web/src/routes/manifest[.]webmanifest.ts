import { createFileRoute } from "@tanstack/react-router";

import { resolveAppName } from "../app-name";
// `?inline`: Vite builds each PNG into the server bundle as a `data:` URL.
import icon192 from "../assets/app-icon-192.png?inline";
import icon512 from "../assets/app-icon-512.png?inline";
import { webAppManifest } from "../web-app-manifest";

/**
 * Serves the web app manifest. A route rather than a file in `public/`, so it names the app the way
 * the document title does (`APP_NAME`, read at runtime too).
 */
export const Route = createFileRoute("/manifest.webmanifest")({
  server: {
    handlers: {
      GET: () =>
        Response.json(webAppManifest(resolveAppName(), { icon192, icon512 }), {
          headers: { "content-type": "application/manifest+json" },
        }),
    },
  },
});
