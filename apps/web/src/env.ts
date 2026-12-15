/**
 * The one client-side setting, decoded at module load. `import.meta.env.VITE_API_URL` and
 * `import.meta.env.SKIP_ENV_VALIDATION` stay literal accesses: Vite substitutes them statically, so
 * a computed key is undefined. Both are build-time values, the same in the server and browser
 * bundles, so the page the server renders and the bundle that hydrates it decode alike.
 */

import { z } from "zod";

const API_BASE_URL_HINT =
  "VITE_API_URL must be empty, an absolute URL, or a same-origin path beginning with a single /";

/** One leading slash only — `//host` is protocol-relative, which is a different origin. */
const SAME_ORIGIN_PATH = /^\/(?!\/)/u;

const isAbsoluteUrl = (value: string): boolean => {
  try {
    return Boolean(new URL(value).protocol);
  } catch {
    return false;
  }
};

// Undefined and empty both mean "no override, talk to this origin"; anything else must be a
// same-origin path or an absolute URL.
const apiBaseUrl = z
  .string()
  .refine(
    (value) =>
      value === "" || SAME_ORIGIN_PATH.test(value) || isAbsoluteUrl(value),
    {
      message: API_BASE_URL_HINT,
    }
  )
  .optional()
  .default("");

// Defined at build time by `vite-plugins/fastapi-tanstack-start.ts`: a `process.env` read here
// would be `({})` in the browser bundle, so only the server would skip validation.
const skipValidation = (import.meta.env.SKIP_ENV_VALIDATION ?? "") !== "";

// When validation is skipped, anything unusable becomes the same-origin default instead of failing
// at module load.
const envSchema = z.object({
  VITE_API_URL: skipValidation ? apiBaseUrl.catch("") : apiBaseUrl,
});

export const env = envSchema.parse({
  VITE_API_URL: import.meta.env.VITE_API_URL,
});
