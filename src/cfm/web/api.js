/* The API client: token storage, requests, and error classification.
 *
 * The API is bearer-token only and has no session or login endpoint, so the
 * token the operator pastes into the header is the whole of authentication.
 * It is kept in `localStorage` under one key so a reload does not lose it,
 * and the page says so out loud: a token in `localStorage` is readable by any
 * script that ever runs on this origin. "Forget token" removes it. When
 * `localStorage` is unavailable (private windows, blocked storage) the token
 * lives in memory for the life of the tab instead, and the page says that too.
 */

import { hasSentence, tr, trPlural } from "./i18n.js";

const TOKEN_KEY = "cfm.api-token";

/** Where the token actually ended up: "browser" (localStorage) or "memory". */
export let tokenStorage = "browser";

let memoryToken = "";

function storage() {
  try {
    const probe = "cfm.storage-probe";
    window.localStorage.setItem(probe, "1");
    window.localStorage.removeItem(probe);
    return window.localStorage;
  } catch {
    tokenStorage = "memory";
    return null;
  }
}

export function readToken() {
  const store = storage();
  if (store === null) {
    return memoryToken;
  }
  return store.getItem(TOKEN_KEY) ?? "";
}

export function writeToken(value) {
  const token = value.trim();
  memoryToken = token;
  const store = storage();
  if (store !== null) {
    if (token === "") {
      store.removeItem(TOKEN_KEY);
    } else {
      store.setItem(TOKEN_KEY, token);
    }
  }
  return token;
}

export function hasToken() {
  return readToken() !== "";
}

/** An error carrying the API's RFC 9457 problem document. */
export class ApiError extends Error {
  constructor(status, problem, retryAfter) {
    const detail = problem && typeof problem.detail === "string" ? problem.detail : "";
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.errorCode = problem && typeof problem.error_code === "string" ? problem.error_code : "";
    this.title = problem && typeof problem.title === "string" ? problem.title : "";
    this.invalidParams = (problem && problem.invalid_params) || [];
    this.retryAfter = retryAfter;
  }
}

/** The request never reached the API (offline, DNS, CORS, server down). */
export class NetworkError extends Error {
  constructor(cause) {
    super();
    this.name = "NetworkError";
    this.cause = cause;
  }
}

/** The token box is empty; no request was made. */
export class NoTokenError extends Error {
  constructor() {
    super();
    this.name = "NoTokenError";
  }
}

/** The page could not do something of its own, and says what in a sentence of the page. */
export class PageError extends Error {
  constructor(sentence) {
    super(String(sentence));
    this.name = "PageError";
    this.sentence = sentence;
  }
}

export function createClient(apiPrefix) {
  async function request(path, { method = "GET", body = undefined, params = undefined } = {}) {
    if (!hasToken()) {
      throw new NoTokenError();
    }
    const url = new URL(`${apiPrefix}${path}`, window.location.origin);
    for (const [name, value] of Object.entries(params ?? {})) {
      if (value !== null && value !== undefined) {
        url.searchParams.set(name, String(value));
      }
    }
    const headers = { Authorization: `Bearer ${readToken()}`, Accept: "application/json" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }

    let response;
    try {
      response = await fetch(url, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (cause) {
      throw new NetworkError(cause);
    }

    if (response.status === 204) {
      return null;
    }
    const contentType = response.headers.get("content-type") ?? "";
    const payload = contentType.includes("json") ? await response.json() : null;
    if (!response.ok) {
      throw new ApiError(response.status, payload, response.headers.get("retry-after"));
    }
    return payload;
  }

  /**
   * Every page of a list endpoint, in order.
   *
   * The API caps `limit` at 200, so a long list costs several round trips.
   * That is deliberate for the three views here, which show whole (small)
   * inventories; it is not a pattern to carry to an installation with tens of
   * thousands of assets. `maxPages` stops a runaway loop if `total` and the
   * returned pages ever disagree.
   */
  async function listAll(path, params = {}, { pageSize = 200, maxPages = 50 } = {}) {
    const items = [];
    let offset = 0;
    let total = 0;
    for (let page = 0; page < maxPages; page += 1) {
      const envelope = await request(path, { params: { ...params, limit: pageSize, offset } });
      items.push(...envelope.items);
      total = envelope.total;
      offset += envelope.items.length;
      if (envelope.items.length === 0 || items.length >= total) {
        break;
      }
    }
    return { items, total };
  }

  return { request, listAll };
}

/**
 * Turn any thrown error into something an operator can act on.
 *
 * The heading and the hint are the page's own, in the language of the reader.
 * A refusal is named by its `error_code` where the language files have a
 * sentence for that code (`error.code.<code>`), and by its status otherwise.
 * 401 and 403 are kept firmly apart, because they mean different things and
 * call for different reactions: 401 is about the token itself, 403 is about
 * what that (accepted) token is allowed to do. The API's own `detail` is
 * always shown underneath, as it came.
 */
export function describeError(error) {
  if (error instanceof NoTokenError) {
    return {
      level: "warning",
      heading: tr("error.no_token.heading"),
      detail: tr("error.no_token.detail"),
      code: "",
    };
  }
  if (error instanceof NetworkError) {
    return {
      level: "error",
      heading: tr("error.network.heading"),
      detail: tr("error.network.detail"),
      code: "",
    };
  }
  if (!(error instanceof ApiError)) {
    return {
      level: "error",
      heading: tr("error.unexpected.heading"),
      detail:
        error instanceof PageError
          ? error.sentence
          : String(error && error.message ? error.message : error),
      code: "",
    };
  }

  const { status, errorCode } = error;
  const named = (area) =>
    [`${area}.code.${errorCode}`, `${area}.status.${status}`].find(hasSentence);
  const headingKey = named("error");
  const hintKey = named("error.hint");
  let hint = hintKey === undefined ? undefined : tr(hintKey);
  if (status === 429 && error.retryAfter) {
    const seconds = Number(error.retryAfter);
    hint = Number.isFinite(seconds)
      ? trPlural("error.hint.retry", seconds)
      : tr("error.hint.retry.other", { count: error.retryAfter });
  }
  if (status === 422) {
    // The names of the fields and what the API says of each one, as it came.
    hint =
      error.invalidParams.map((entry) => `${entry.name}: ${entry.reason}`).join("; ") || undefined;
  }
  return {
    level: "error",
    heading: headingKey === undefined ? tr("error.status.any", { status }) : tr(headingKey),
    hint,
    detail: error.detail,
    code: errorCode,
    server: true,
  };
}
