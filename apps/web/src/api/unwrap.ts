import { z } from "zod";

/** One field FastAPI refused (422), named by its path under the request: "phone: …". */
const fieldProblem = z
  .object({ loc: z.array(z.union([z.string(), z.number()])), msg: z.string() })
  .transform(({ loc, msg }) => {
    const field = loc
      .filter((part) => !["body", "query", "path"].includes(String(part)))
      .join(".");

    const message = msg.replace(/^Value error, /u, "");

    // A problem without a message says nothing, even on a named field: it is left out.
    if (message.trim() === "") {
      return "";
    }

    return field ? `${field}: ${message}` : message;
  });

// With `throwOnError: true` the generated client rejects with the raw parsed response body (for
// example FastAPI's `{ detail: ... }`), which is not an `Error`, so UI that reads `err.message`
// renders nothing. The rejection is parsed here, at the client boundary, into a message: the
// server's own, a refused form's field problems ("phone: …" · "due_on: …"), or a structured
// refusal's `message`. Only those `detail` shapes are a message: any other body (a gateway's HTML
// error page while the API is down, a proxy's plain text, JSON without a readable `detail`) reads
// as a plain sentence instead, and so does a `detail` that says nothing (blank).
const requestFailed = "The request failed.";

const rejection = z
  .union([
    z.object({ detail: z.string() }).transform(({ detail }) => detail),
    z
      .object({ detail: z.array(fieldProblem).min(1) })
      .transform(({ detail }) =>
        detail.filter((problem) => problem !== "").join(" · ")
      ),
    z
      .object({ detail: z.object({ message: z.string() }) })
      .transform(({ detail }) => detail.message),
    z.unknown().transform(() => requestFailed),
  ])
  .transform((message) => (message.trim() === "" ? requestFailed : message));

/** A refusal as a real `Error`: an `Error` as it is, any other body with the message it reads as. */
const refusal = (
  // oxlint-disable-next-line anti-slop/no-unknown-parameters -- the client boundary: it takes what the generated client rejected or returned as `error`, unparsed, and parses it with `rejection`
  body: unknown
): Error =>
  body instanceof Error
    ? body
    : new Error(rejection.parse(body), { cause: body });

/**
 * Unwraps a hey-api SDK result: the typed data, or a real `Error` carrying the server's message.
 * Call it with `throwOnError: true`; a call made without it resolves `{ data: undefined, error }`
 * when refused, which is thrown here too rather than returned as `undefined`.
 */
export const unwrap = async <T>(
  promise: Promise<{ data: T; error?: unknown }>
): Promise<T> => {
  let result: { data: T; error?: unknown };

  try {
    result = await promise;
  } catch (error) {
    throw refusal(error);
  }

  if (result.error !== undefined) {
    throw refusal(result.error);
  }

  return result.data;
};

/**
 * A hey-api result read without `throwOnError`: its data, `notFound()` for a 404 (a record that does
 * not exist, which no retry fixes), or an `Error` carrying the server's message.
 */
export const dataOr404 = <T>(
  result: { data?: T; error?: unknown; response?: Response },
  notFound: () => Error
): T => {
  if (result.response?.status === 404) {
    throw notFound();
  }

  if (result.error !== undefined || result.data === undefined) {
    throw refusal(result.error);
  }

  return result.data;
};
