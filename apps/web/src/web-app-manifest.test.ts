import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";

import { webAppManifest } from "./web-app-manifest";

const PNG_SIGNATURE = "89504e470d0a1a0a";

// What the Mistral apps gateway serves to people not signed in yet, see its manifest validation.
const MAX_MANIFEST_BYTES = 64 * 1024;

const icon = (size: number) =>
  readFileSync(new URL(`assets/app-icon-${size}.png`, import.meta.url));

// The `data:` URLs Vite builds for the manifest route's `?inline` imports.
const ICONS = {
  icon192: `data:image/png;base64,${icon(192).toString("base64")}`,
  icon512: `data:image/png;base64,${icon(512).toString("base64")}`,
};

describe("webAppManifest", () => {
  test("names itself and carries only inline PNG icons", () => {
    const manifest = webAppManifest("Notes", ICONS);

    expect(manifest.id).toBe("/");
    expect(manifest.icons.length).toBeGreaterThan(0);

    for (const entry of manifest.icons) {
      expect(entry.src).toStartWith("data:image/png;base64,");
    }
  });

  test("fits what the gateway serves", () => {
    const body = JSON.stringify(webAppManifest("A".repeat(100), ICONS));

    expect(new TextEncoder().encode(body).length).toBeLessThanOrEqual(
      MAX_MANIFEST_BYTES
    );
  });

  test("the icons in src/assets are PNGs", () => {
    for (const size of [192, 512]) {
      expect(icon(size).subarray(0, 8).toString("hex")).toBe(PNG_SIGNATURE);
    }
  });
});
