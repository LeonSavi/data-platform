// @ts-check
/**
 * The hub's browser client. One place that knows how to talk to the API.
 *
 * Plain ES module with JSDoc types rather than TypeScript, deliberately: it
 * loads straight into a browser with no build step, and it still type-checks in
 * an editor against `api.d.ts`, which `scripts/gen-contract.py` generates from
 * `openapi.json`. The work laptop never needs Node to get types.
 *
 * Three things it exists to get right, each of which the console previously got
 * wrong by hand:
 *
 *  1. **Two error envelopes.** The server answers domain failures with
 *     `{"error": "..."}` and framework failures (404, 405, 422) with
 *     `{"detail": ...}`. Reading only one - which the console did - turns a
 *     validation error into "Request failed with status 422". Everything here
 *     comes back as one `HubError`.
 *  2. **The base path.** The hub can be mounted at `/hub`, so root-absolute
 *     `/api/...` URLs are wrong. The base is derived from this module's own URL,
 *     which is correct wherever it is served from.
 *  3. **Streaming downloads.** `GET /api/export` streams; buffering the whole
 *     file into a Blob first, as the console did, caps you at whatever the tab
 *     can hold.
 *
 * @module
 */

/** @import * as API from "./api.d.ts" */

/** An API failure, with the status and the parsed body kept for the caller. */
export class HubError extends Error {
  /**
   * @param {string} message
   * @param {number} status
   * @param {unknown} [body]
   */
  constructor(message, status, body) {
    super(message);
    this.name = "HubError";
    this.status = status;
    this.body = body;
  }
}

/**
 * Flatten either error envelope into one message.
 *
 * @param {number} status
 * @param {any} body
 * @returns {string}
 */
function messageFrom(status, body) {
  if (body && typeof body.error === "string" && body.error) return body.error;
  if (body && typeof body.detail === "string" && body.detail) return body.detail;
  if (body && Array.isArray(body.detail)) {
    // FastAPI's 422: one object per invalid field.
    const parts = body.detail
      .map((d) => {
        const where = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
        return where ? `${where}: ${d.msg}` : d.msg;
      })
      .filter(Boolean);
    if (parts.length) return parts.join("; ");
  }
  if (status === 404) return "Not found.";
  if (status === 401) return "Not signed in.";
  if (status === 403) return "This token is not allowed to do that.";
  return `Request failed with status ${status}`;
}

/**
 * Where the API lives, derived from where this module was loaded from.
 *
 * Served at `<base>/static/api.js`, so two levels up is the mount point. This
 * is what makes DP_BASE_PATH work without the page having to be told.
 *
 * @returns {string} base URL with no trailing slash
 */
function defaultBase() {
  try {
    return new URL("../", import.meta.url).href.replace(/\/$/, "");
  } catch {
    return "";
  }
}

export class Hub {
  /**
   * @param {object} [options]
   * @param {string} [options.base] Override the derived base URL.
   * @param {string} [options.token] Bearer token, for non-browser callers.
   */
  constructor(options = {}) {
    this.base = options.base !== undefined ? options.base.replace(/\/$/, "") : defaultBase();
    this.token = options.token || "";
  }

  /** @param {string} path */
  url(path) {
    return `${this.base}${path}`;
  }

  /** @returns {Record<string, string>} */
  headers(extra = {}) {
    const h = { ...extra };
    if (this.token) h["Authorization"] = `Bearer ${this.token}`;
    return h;
  }

  /**
   * Every JSON call goes through here, so error handling exists once.
   *
   * @param {string} method
   * @param {string} path
   * @param {unknown} [body]
   * @returns {Promise<any>}
   */
  async request(method, path, body) {
    const init = { method, headers: this.headers() };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(this.url(path), init);
    } catch (cause) {
      // A network failure is not an HTTP status; say so rather than inventing one.
      throw new HubError("Could not reach the hub. Is it still running?", 0, cause);
    }
    const parsed = await response.json().catch(() => null);
    if (!response.ok) throw new HubError(messageFrom(response.status, parsed), response.status, parsed);
    return parsed;
  }

  // -- catalog -------------------------------------------------------------

  /** @returns {Promise<API.HealthResponse>} */
  health() {
    return this.request("GET", "/healthz");
  }

  /** @returns {Promise<API.CatalogResponse>} */
  catalog() {
    return this.request("GET", "/api/catalog");
  }

  /** Rescan the folders. Same payload as {@link catalog}.
   * @returns {Promise<API.CatalogResponse>} */
  refresh() {
    return this.request("POST", "/api/refresh");
  }

  // -- query ---------------------------------------------------------------

  /**
   * @param {string} sql
   * @param {number} [limit] Server-capped; omit to use its default.
   * @returns {Promise<API.QueryResponse>}
   */
  query(sql, limit) {
    return this.request("POST", "/api/query", limit === undefined ? { sql } : { sql, limit });
  }

  /**
   * A URL that streams the result as a file.
   *
   * Prefer this to fetching a Blob: the server streams from disk, so a large
   * export never has to fit in the tab's memory.
   *
   * @param {string} sql
   * @param {string} format
   */
  exportUrl(sql, format) {
    const q = new URLSearchParams({ sql, format });
    return this.url(`/api/export?${q}`);
  }

  /**
   * Ask the browser to save the result. Returns once the download has started.
   *
   * Uses a link rather than `window.location` so an error page cannot replace
   * the console, and streams rather than buffering.
   *
   * @param {string} sql
   * @param {string} format
   */
  download(sql, format) {
    const a = document.createElement("a");
    a.href = this.exportUrl(sql, format);
    a.rel = "noopener";
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  /**
   * Fetch an export as a Blob, keeping the server's row count and filename.
   *
   * Use this when the UI reports what was written. Use {@link download} for
   * large results: it streams, where this necessarily buffers the whole file
   * in memory first.
   *
   * @param {string} sql
   * @param {string} format
   * @returns {Promise<{blob: Blob, name: string, rows: number}>}
   */
  async fetchExport(sql, format) {
    let response;
    try {
      response = await fetch(this.exportUrl(sql, format), { headers: this.headers() });
    } catch (cause) {
      throw new HubError("Could not reach the hub. Is it still running?", 0, cause);
    }
    if (!response.ok) {
      const parsed = await response.json().catch(() => null);
      throw new HubError(messageFrom(response.status, parsed), response.status, parsed);
    }
    return {
      blob: await response.blob(),
      name: response.headers.get("X-Export-Name") || `query.${format}`,
      rows: Number(response.headers.get("X-Export-Rows") || 0),
    };
  }

  // -- assistant -----------------------------------------------------------

  /**
   * @param {string} question
   * @param {string} [sql] What the analyst is currently editing.
   * @returns {Promise<API.AskResponse>}
   */
  ask(question, sql = "") {
    return this.request("POST", "/api/ask", { question, sql });
  }

  // -- identity ------------------------------------------------------------

  /** @returns {Promise<API.MeResponse>} */
  me() {
    return this.request("GET", "/api/me");
  }

  // -- views ---------------------------------------------------------------

  /** @returns {Promise<API.ViewListResponse>} */
  views() {
    return this.request("GET", "/api/views");
  }

  /**
   * @param {string} schema
   * @param {string} name
   * @returns {Promise<API.ViewResponse>}
   */
  view(schema, name) {
    return this.request("GET", `/api/views/${encodeURIComponent(schema)}/${encodeURIComponent(name)}`);
  }

  /**
   * @param {{schema: string, name: string, sql: string, description?: string}} view
   * @returns {Promise<API.ViewResponse>}
   */
  saveView(view) {
    return this.request("POST", "/api/views", view);
  }

  /**
   * @param {string} schema
   * @param {string} name
   * @returns {Promise<API.DeletedResponse>}
   */
  deleteView(schema, name) {
    return this.request(
      "DELETE",
      `/api/views/${encodeURIComponent(schema)}/${encodeURIComponent(name)}`,
    );
  }

  /**
   * Render a saved view as a dbt model. Does not write anything.
   *
   * @param {string} schema
   * @param {string} name
   * @param {{layer?: string, materialized?: string}} [options]
   * @returns {Promise<API.PromoteResponse>}
   */
  promote(schema, name, options) {
    const path = `/api/views/${encodeURIComponent(schema)}/${encodeURIComponent(name)}/promote`;
    return this.request("POST", path, options);
  }

  // -- tokens --------------------------------------------------------------

  /** @returns {Promise<API.TokenListResponse>} */
  tokens() {
    return this.request("GET", "/api/tokens");
  }

  /**
   * The secret is in the response and is never retrievable again.
   *
   * @param {{name?: string, scopes?: string[], expires_days?: number | null}} [request]
   * @returns {Promise<API.IssuedTokenResponse>}
   */
  createToken(request) {
    return this.request("POST", "/api/tokens", request ?? {});
  }

  /**
   * @param {string} prefix
   * @returns {Promise<API.RevokedResponse>}
   */
  revokeToken(prefix) {
    return this.request("DELETE", `/api/tokens/${encodeURIComponent(prefix)}`);
  }
}

/** A ready-made client for the page that loaded this module. */
export const hub = new Hub();

export default hub;
