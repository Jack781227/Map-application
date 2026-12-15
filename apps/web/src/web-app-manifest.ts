/** Where the root route links the web app manifest from. */
export const WEB_APP_MANIFEST_PATH = "/manifest.webmanifest";

/** The color around the icons and behind the app while it opens. */
export const WEB_APP_BACKGROUND = "#ffffff";

/**
 * The web app manifest: what people install, in a window of its own on a computer or on a phone's
 * home screen. There is no service worker, so nothing the app shows is cached.
 *
 * The icons are PNG `data:` URLs, built from src/assets/app-icon-192.png and app-icon-512.png: the
 * Mistral apps gateway serves this manifest to people not signed in yet and fetches nothing else,
 * so it only accepts icons that travel inside it. The manifest route passes them in, so the root
 * route, which reads the constants above, does not ship them to the browser.
 */
export const webAppManifest = (
  appName: string,
  icons: { icon192: string; icon512: string }
) => ({
  id: "/",
  name: appName,
  short_name: appName,
  start_url: "/",
  scope: "/",
  display: "standalone",
  background_color: WEB_APP_BACKGROUND,
  theme_color: WEB_APP_BACKGROUND,
  icons: [
    { src: icons.icon192, sizes: "192x192", type: "image/png" },
    { src: icons.icon512, sizes: "512x512", type: "image/png" },
  ],
});
