// Fetch wrapper, error mapping, a long-poll helper and a visualViewport
// helper (design.md §2). Every unsafe request carries the CSRF header the
// backend requires (spec/backend/web-service.md "CSRF"); every request is
// same-origin only.

import { LANGUAGE, STRINGS } from "./strings.js";

const CSRF_HEADER_NAME = "X-Requested-With";
const CSRF_HEADER_VALUE = "soc-web";
// The server answers, analyses and writes reports in this request's language.
const LANGUAGE_HEADER_NAME = "X-Socionics-Language";
const UNSAFE_METHODS = new Set(["POST", "PUT", "DELETE", "PATCH"]);

export class ApiError extends Error {
  constructor(errorCode, status, messageZh) {
    super(messageZh || errorCode);
    this.errorCode = errorCode;
    this.status = status;
    this.messageZh = messageZh;
  }
}

// Always prefer the local, reviewable map over the server's own
// message_zh: the server text can change independently of this file, and a
// raw network failure has no server body to read from at all.
export function errorMessage(error) {
  const code = error && error.errorCode;
  return (code && STRINGS.errors[code]) || STRINGS.errors.generic;
}

async function parseJsonBody(response) {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * One request against the JSON API. `body` may be a plain object (sent as
 * JSON) or a `FormData` instance (sent as multipart, e.g. run creation with
 * an import file); the caller never sets Content-Type itself, so the
 * browser can add the multipart boundary when needed.
 */
export async function request(path, { method = "GET", body, headers = {}, signal } = {}) {
  const init = {
    method,
    credentials: "same-origin",
    headers: { ...headers, [LANGUAGE_HEADER_NAME]: LANGUAGE },
    signal,
  };
  if (UNSAFE_METHODS.has(method.toUpperCase())) {
    init.headers[CSRF_HEADER_NAME] = CSRF_HEADER_VALUE;
  }
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(path, init);
  } catch (cause) {
    throw new ApiError("network_error", 0, STRINGS.errors.network_error);
  }

  const data = await parseJsonBody(response);
  if (!response.ok) {
    const errorCode = (data && data.error_code) || "generic";
    throw new ApiError(errorCode, response.status, data && data.message_zh);
  }
  return { status: response.status, data };
}

export const api = {
  get: (path, options) => request(path, { ...options, method: "GET" }),
  post: (path, body, options) => request(path, { ...options, method: "POST", body }),
  put: (path, body, options) => request(path, { ...options, method: "PUT", body }),
};

/**
 * Repeatedly calls `task()` (typically one long-poll HTTP request that
 * already waits server-side): `onResult`/`onError` run for each outcome, and
 * the loop schedules its next attempt after `successDelayMs` on success or
 * an exponential `minErrorDelayMs` -> `maxErrorDelayMs` backoff on failure
 * (design.md §2: "backoff 1 s -> 8 s on failures"). `onResult` returning
 * `false` stops the loop (e.g. once a run reaches a finished status).
 */
export function createPollLoop({
  task,
  onResult,
  onError,
  successDelayMs = 200,
  minErrorDelayMs = 1000,
  maxErrorDelayMs = 8000,
}) {
  let stopped = false;
  let errorDelay = minErrorDelayMs;
  let timer = null;

  async function tick() {
    if (stopped) return;
    let nextDelay = successDelayMs;
    try {
      const result = await task();
      // A request still in flight when stop() ran belongs to a page that has
      // been torn down; its outcome must not reach that page's callbacks.
      if (stopped) return;
      errorDelay = minErrorDelayMs;
      const shouldContinue = onResult ? onResult(result) : true;
      if (shouldContinue === false) {
        stopped = true;
        return;
      }
    } catch (error) {
      if (stopped) return;
      if (onError) onError(error);
      nextDelay = errorDelay;
      errorDelay = Math.min(errorDelay * 2, maxErrorDelayMs);
    }
    if (!stopped) {
      timer = setTimeout(tick, nextDelay);
    }
  }

  tick();

  return {
    stop() {
      stopped = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    },
  };
}

/**
 * Keeps `--soc-keyboard-offset` on the document root equal to however much
 * an on-screen keyboard currently covers, so a composer pinned near the
 * bottom of the viewport (via that custom property) stays visible above it
 * on iOS/Android (PRD R4). A no-op (returns a no-op unsubscribe) when
 * `visualViewport` is unavailable (older browsers, or a non-mobile test
 * environment).
 */
export function bindVisualViewportOffset() {
  const viewport = window.visualViewport;
  if (!viewport) {
    return () => {};
  }
  const update = () => {
    const offset = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
    document.documentElement.style.setProperty("--soc-keyboard-offset", `${offset}px`);
  };
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
  update();
  return () => {
    viewport.removeEventListener("resize", update);
    viewport.removeEventListener("scroll", update);
    document.documentElement.style.setProperty("--soc-keyboard-offset", "0px");
  };
}
