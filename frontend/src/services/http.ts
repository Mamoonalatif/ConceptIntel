// HTTP client: the ONE configured axios instance (base URL, auth header, 401 token refresh, GET cache).
// Every feature service (services/*.ts) imports `api` from here. Components import services via
// services/api.ts (a barrel that re-exports everything), so existing import paths keep working.
import axios from 'axios';

// VITE_API_URL lets a deployed build (Vercel) point at the real backend host
// instead of the local dev server - falls back to localhost so nothing has to
// change for local development. Exported so components that build a raw
// download URL (Avatar.tsx, CourseDetail.tsx) don't each hardcode their own
// copy of this same host.
// 127.0.0.1, not "localhost": on Windows "localhost" tries IPv6 (::1) first and every new connection then
// waits ~210 ms for the fallback to IPv4 (measured: 212 ms vs 2 ms to connect). Deployed builds set VITE_API_URL.
export const API_URL = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000/api';

// ── Connection status ────────────────────────────────────────────────────────
// One place that knows whether the server is reachable, so every page can show the same calm banner instead of
// each inventing its own message (or an empty state that looks like "you have no data"). "Down" = the request never
// got an answer (no network / server off) or the gateway said 502/503/504 (for example the database is unreachable).
// A slow request (timeout) is not "down", and the next successful response clears the flag.
let connectionDown = false;
export const isConnectionDown = () => connectionDown;
const setConnectionDown = (down: boolean) => {
  if (down === connectionDown) return;
  connectionDown = down;
  window.dispatchEvent(new Event('conceptintel:connection'));
};
window.addEventListener('offline', () => setConnectionDown(true));
window.addEventListener('online', () => setConnectionDown(false));

// Shared axios instance: base URL, JSON headers and a 20s timeout. All services use it.
const api = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
  // Without a timeout, a request that hangs (a dropped connection to the
  // database, a slow network blip) never resolves or rejects - the calling
  // button/form is left showing its loading spinner forever ("stuck in a
  // loading loop") instead of failing and letting the user retry.
  timeout: 20000,
});

// Inject authorization token on every request if present
// Token is stored in localStorage ("remember me") or sessionStorage (session-only);
// check both so requests keep working regardless of which one was used at login.
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token') || sessionStorage.getItem('token');
    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// ── Access-token refresh ─────────────────────────────────────────────────────
// ACCESS_TOKEN_EXPIRE_MINUTES on the backend defaults to 24h; without this, a
// session open longer than that got a hard 401 on its next request and the user
// was bounced to /login mid-task. login()/loginWithGoogle() in AuthContext now
// also store a long-lived refresh_token (see storeToken there) - on a 401 this
// interceptor exchanges it for a fresh access token via POST /auth/refresh and
// silently retries the request exactly once.
const REFRESH_EXEMPT_PATHS = ['/auth/login', '/auth/register', '/auth/google', '/auth/refresh', '/auth/2fa/verify-login'];

// Shared across every 401 that lands in the same tick, so five requests failing
// at once trigger one refresh call, not five.
let refreshPromise: Promise<string | null> | null = null;

// Reads the refresh token from whichever storage holds the session.
const getStoredRefreshToken = (): string | null =>
  localStorage.getItem('refresh_token') || sessionStorage.getItem('refresh_token');

/** Writes the new access token back into whichever storage currently holds the
 *  session, mirroring the remember-me choice made at login. */
const updateStoredAccessToken = (accessToken: string) => {
  const store = localStorage.getItem('refresh_token') ? localStorage : sessionStorage;
  store.setItem('token', accessToken);
};

// Removes all stored tokens (used when the session can no longer be refreshed).
const clearStoredAuth = () => {
  try { localStorage.removeItem(PERSIST_KEY); } catch { /* storage unavailable */ }
  localStorage.removeItem('token');
  localStorage.removeItem('refresh_token');
  sessionStorage.removeItem('token');
  sessionStorage.removeItem('refresh_token');
};

// Exchanges the refresh token for a new access token; concurrent callers share one request. Resolves null on failure.
const refreshAccessToken = (): Promise<string | null> => {
  if (!refreshPromise) {
    const refreshToken = getStoredRefreshToken();
    refreshPromise = (refreshToken
      ? axios.post(`${API_URL}/auth/refresh`, { refresh_token: refreshToken }).then((res) => res.data.access_token)
      : Promise.resolve(null)
    )
      .catch(() => null)
      .finally(() => { refreshPromise = null; });
  }
  return refreshPromise;
};

// Response interceptor: on a 401, refresh the token once and retry the original request; if that fails, broadcast 'session-expired'.
api.interceptors.response.use(
  (response) => { setConnectionDown(false); return response; },
  async (error) => {
    const config = error.config;
    if (error.response) {
      if ([502, 503, 504].includes(error.response.status)) setConnectionDown(true);
      else setConnectionDown(false); // the server answered, so the connection itself is fine
    } else if (error.code !== 'ECONNABORTED' && error.code !== 'ERR_CANCELED') {
      setConnectionDown(true);
    }
    const isAuthExempt = !config || REFRESH_EXEMPT_PATHS.some((p) => config.url?.includes(p));
    // A session for an unverified account: drop it and send them to verification.
    if (
      error.response?.status === 403 && !isAuthExempt &&
      /verify your email/i.test(String(error.response?.data?.detail ?? ''))
    ) {
      clearStoredAuth();
      window.location.assign('/verify-email');
      return Promise.reject(error);
    }
    if (error.response?.status !== 401 || isAuthExempt || config._retriedAfterRefresh) {
      return Promise.reject(error);
    }
    config._retriedAfterRefresh = true;

    const newAccessToken = await refreshAccessToken();
    if (!newAccessToken) {
      // No refresh token, or the refresh token itself is invalid/expired - the
      // session is genuinely over. AuthContext listens for this to sign the user
      // out and redirect, rather than leaving every open tab quietly broken.
      clearStoredAuth();
      window.dispatchEvent(new Event('conceptintel:session-expired'));
      return Promise.reject(error);
    }

    updateStoredAccessToken(newAccessToken);
    config.headers = { ...config.headers, Authorization: `Bearer ${newAccessToken}` };
    return api(config);
  }
);

// ── GET response cache ───────────────────────────────────────────────────────
// Every page re-fetched everything from scratch on mount, so navigating back to
// a screen you opened seconds ago showed the same spinner all over again. This
// wraps api.get with two things:
//
//   1. In-flight de-duplication - when several components mount at once and each
//      asks for the same URL (dashboards do this constantly), they share ONE
//      request instead of firing N identical ones.
//   2. A short freshness window - a repeat GET for the same URL within TTL is
//      served from memory, so going back to an already-visited page is instant.
//
// Correctness rules, deliberately conservative:
//   - Only successful GETs with a JSON body are cached; downloads/blobs are not.
//   - ANY write (post/put/patch/delete) empties the whole cache. Blunt, but it
//     makes it impossible to show data that a mutation has just invalidated -
//     the alternative (per-URL invalidation) is where cache bugs actually live.
//   - The window is short, so nothing can be more than TTL out of date anyway.
//   - The cache is in memory only: a hard refresh always re-fetches.
// Long on purpose: any write empties the cache, and the live-sync poll (lib/liveSync.ts) empties it whenever anyone else
// changes something, so a longer window is safe and makes going back to a page instant.
const CACHE_TTL_MS = 10 * 60_000;

// One cached GET response and when it was stored.
interface CacheEntry { at: number; response: any }

// In-memory cache of GET responses, and a map of requests currently in flight (for de-duplication).
const responseCache = new Map<string, CacheEntry>();
const inFlight = new Map<string, Promise<any>>();

// Builds the cache key from URL + params, or null when caching is disabled for this call.
const cacheKeyFor = (url: string, config?: any): string | null => {
  // Explicit opt-out, for callers that must see live server state on every tick
  // (status polling, "did this finish yet?" checks). Pass { cache: false }.
  if (config?.cache === false) return null;
  // Anything that isn't a plain JSON read is not safe (or useful) to memoize.
  if (config?.responseType && config.responseType !== 'json') return null;
  const params = config?.params ? JSON.stringify(config.params) : '';
  return `${url}|${params}`;
};

/** Drops every cached GET. Called on any write, and on logout so a second user
 *  signing in on the same browser can never see the first user's data. */
export const clearApiCache = () => {
  responseCache.clear();
  inFlight.clear();
  try { localStorage.removeItem(PERSIST_KEY); } catch { /* storage unavailable */ }
};

// ── Persistent copy of the cache (survives reload, new tabs, and coming back later) ──
// The in-memory cache above is lost on every reload, so each reload showed spinners while everything was fetched again.
// A copy of recent GET answers is kept in localStorage, stamped with the server's change counter (lib/liveSync.ts reads it
// from /sync/version: `boot:version`). On reload the page paints from that copy at once; the first counter check then proves
// it is still current (same stamp: nothing was saved anywhere since) or throws it away (and reloads once, so nothing stale
// stays on screen). Any write, logout or expired session also clears it.
const PERSIST_KEY = 'ci:getcache:v1';
const PERSIST_MAX_AGE_MS = 6 * 60 * 60_000;      // never trust a copy older than 6 hours
const PERSIST_MAX_ENTRY_CHARS = 250_000;           // one answer
const PERSIST_MAX_TOTAL_CHARS = 2_000_000;         // the whole copy (localStorage holds ~5 MB)
const NEVER_PERSIST = ['/auth/', '/sync/', '/notifications', '/upload', '/download'];
let syncStamp: string | null = null;               // the server's current `boot:version`, once known
let persisted: { stamp: string; entries: Record<string, { at: number; status: number; data: any }> } | null = null;
let servedFromPersisted = false;                   // did this page paint from the stored copy?
let persistTimer: ReturnType<typeof setTimeout> | undefined;

try {
  const raw = localStorage.getItem(PERSIST_KEY);
  if (raw) persisted = JSON.parse(raw);
} catch { persisted = null; }

const schedulePersist = () => {
  if (!syncStamp) return;
  clearTimeout(persistTimer);
  persistTimer = setTimeout(() => {
    try {
      const entries: Record<string, { at: number; status: number; data: any }> = {};
      let total = 0;
      // newest first, so the budget keeps the pages you opened most recently
      const rows = [...responseCache.entries()].sort((a, b) => b[1].at - a[1].at);
      for (const [key, e] of rows) {
        if (NEVER_PERSIST.some((p) => key.includes(p))) continue;
        const text = JSON.stringify(e.response.data);
        if (text === undefined || text.length > PERSIST_MAX_ENTRY_CHARS || total + text.length > PERSIST_MAX_TOTAL_CHARS) continue;
        total += text.length;
        entries[key] = { at: e.at, status: e.response.status, data: e.response.data };
      }
      localStorage.setItem(PERSIST_KEY, JSON.stringify({ stamp: syncStamp, entries }));
    } catch { /* storage full or unavailable: the in-memory cache still works */ }
  }, 800);
};

/** Called by liveSync with the server's `boot:version` each time it checks. */
export const setSyncStamp = (stamp: string) => {
  const first = syncStamp === null;
  syncStamp = stamp;
  if (!first) return;
  if (persisted && persisted.stamp === stamp) {
    // Nothing was saved anywhere since this copy was made: it is exactly what the server would answer.
    const now = Date.now();
    for (const [key, e] of Object.entries(persisted.entries)) {
      if (now - e.at < PERSIST_MAX_AGE_MS && !responseCache.has(key)) {
        responseCache.set(key, { at: now, response: { data: e.data, status: e.status, statusText: 'OK', headers: {}, config: {} } });
      }
    }
  } else if (persisted) {
    try { localStorage.removeItem(PERSIST_KEY); } catch { /* ignore */ }
    // This page may already have painted from the old copy: show the fresh data by loading once more.
    if (servedFromPersisted && !sessionStorage.getItem('ci:reloaded-for-sync')) {
      sessionStorage.setItem('ci:reloaded-for-sync', '1');
      window.location.reload();
      return;
    }
  }
  sessionStorage.removeItem('ci:reloaded-for-sync');
  persisted = null;
};

// Keep the original axios methods; the wrappers below add caching / invalidation around them.
const rawGet = api.get.bind(api);
const rawPost = api.post.bind(api);
const rawPut = api.put.bind(api);
const rawPatch = api.patch.bind(api);
const rawDelete = api.delete.bind(api);

// Cached GET: return a fresh cached response, share an in-flight request, or fetch and store it.
api.get = ((url: string, config?: any) => {
  const key = cacheKeyFor(url, config);
  if (!key) return rawGet(url, config);

  const hit = responseCache.get(key);
  if (hit && Date.now() - hit.at < CACHE_TTL_MS) {
    return Promise.resolve(hit.response);
  }
  // Right after a reload, before the first counter check, paint from the stored copy (verified a moment later).
  if (persisted && syncStamp === null) {
    const old = persisted.entries[key];
    if (old && Date.now() - old.at < PERSIST_MAX_AGE_MS) {
      servedFromPersisted = true;
      return Promise.resolve({ data: old.data, status: old.status, statusText: 'OK', headers: {}, config: {} });
    }
  }

  const pending = inFlight.get(key);
  if (pending) return pending;

  const request = rawGet(url, config)
    .then((response: any) => {
      responseCache.set(key, { at: Date.now(), response });
      schedulePersist();
      return response;
    })
    .finally(() => {
      inFlight.delete(key);
    });

  inFlight.set(key, request);
  return request;
}) as typeof api.get;

// Writes invalidate everything. Cleared on the way out too (not just on success)
// so a failed-but-partially-applied request can't leave stale reads behind.
const invalidatingWrite = <T extends (...args: any[]) => Promise<any>>(fn: T): T =>
  ((...args: any[]) => fn(...args).finally(() => clearApiCache())) as T;

api.post = invalidatingWrite(rawPost) as typeof api.post;
api.put = invalidatingWrite(rawPut) as typeof api.put;
api.patch = invalidatingWrite(rawPatch) as typeof api.patch;
api.delete = invalidatingWrite(rawDelete) as typeof api.delete;

// The configured axios instance is also the default export.
export default api;
