import { afterEach, describe, expect, test } from "bun:test";

import { resolveConfig } from "vite";
import { z } from "zod";

import fastapiTanstackStart from "../vite-plugins/fastapi-tanstack-start";

// Bun reads `import.meta.env` from `process.env`, so each case sets the variables there and loads a
// fresh copy of `env.ts`; a Vite build inlines the same values instead.
const saved = {
  SKIP_ENV_VALIDATION: process.env.SKIP_ENV_VALIDATION,
  VITE_API_URL: process.env.VITE_API_URL,
};

afterEach(() => {
  if (saved.SKIP_ENV_VALIDATION === undefined) {
    delete process.env.SKIP_ENV_VALIDATION;
  } else {
    process.env.SKIP_ENV_VALIDATION = saved.SKIP_ENV_VALIDATION;
  }

  if (saved.VITE_API_URL === undefined) {
    delete process.env.VITE_API_URL;
  } else {
    process.env.VITE_API_URL = saved.VITE_API_URL;
  }
});

let loads = 0;

const envModule = z.object({ env: z.object({ VITE_API_URL: z.string() }) });

/** `env.VITE_API_URL` as a fresh `env.ts` decodes it. */
const decodeApiUrl = async (
  skipEnvValidation: string,
  apiUrl: string
): Promise<string> => {
  process.env.SKIP_ENV_VALIDATION = skipEnvValidation;
  process.env.VITE_API_URL = apiUrl;
  loads += 1;

  const module: unknown = await import(`./env.ts?load=${String(loads)}`);

  return envModule.parse(module).env.VITE_API_URL;
};

/** The `import.meta.env.SKIP_ENV_VALIDATION` define the plugin gives a build. */
const defineSkipEnvValidation = async (
  shellValue: string
): Promise<string | undefined> => {
  process.env.SKIP_ENV_VALIDATION = shellValue;

  const config = await resolveConfig(
    { configFile: false, plugins: [fastapiTanstackStart] },
    "build"
  );

  return z
    .string()
    .optional()
    .parse(config.define?.["import.meta.env.SKIP_ENV_VALIDATION"]);
};

const UNUSABLE = ["not a url", "//evil.example"];

describe("env", () => {
  test.each(UNUSABLE)("rejects the unusable VITE_API_URL %p", async (value) => {
    try {
      await decodeApiUrl("", value);
      throw new Error("Expected env.ts to reject");
    } catch (error) {
      expect(String(error)).toContain("VITE_API_URL must be empty");
    }
  });

  test.each(UNUSABLE)(
    "SKIP_ENV_VALIDATION turns the unusable %p into the same-origin default",
    async (value) => {
      expect(await decodeApiUrl("1", value)).toBe("");
    }
  );

  test.each(["", "/api-base", "https://api.example.com"])(
    "keeps the usable %p with or without SKIP_ENV_VALIDATION",
    async (value) => {
      expect(await decodeApiUrl("", value)).toBe(value);
      expect(await decodeApiUrl("1", value)).toBe(value);
    }
  );
});

describe("fastapi-tanstack-start vite plugin", () => {
  // The define reaches the browser bundle too, so it decodes like the server.
  test.each(["1", ""])(
    "defines import.meta.env.SKIP_ENV_VALIDATION as %p from the shell",
    async (value) => {
      expect(await defineSkipEnvValidation(value)).toBe(JSON.stringify(value));
    }
  );
});
