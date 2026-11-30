const apiBaseUrl = '/api/v1';

type ApiError = {
  detail?: string | { msg?: string; code?: string; message?: string }[] | {
    msg?: string;
    code?: string;
    message?: string;
  };
};

export class ApiRequestError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) {
    super(message);
    this.name = 'ApiRequestError';
  }
}

function csrfToken(): string | undefined {
  const cookie = document.cookie
    .split('; ')
    .find((value) => value.startsWith('csrf_token='));
  return cookie ? decodeURIComponent(cookie.slice('csrf_token='.length)) : undefined;
}

const inFlightRequests = new Map<string, Promise<unknown>>();

/** Requests that have taken longer than SLOW_AFTER_MS, so the app can say "backend is slow, still loading" instead of showing blank panels. */
export const SLOW_AFTER_MS = 8000;
/** A read that has not answered by now is abandoned with an error, so no page can spin for ever. Writes are never cut off. */
export const READ_TIMEOUT_MS = 30_000;
let slowCount = 0;
let pendingCount = 0;
const pendingListeners = new Set<(count: number) => void>();
/** Number of API requests in flight, for the thin loading bar under the header. */
export function subscribePending(listener: (count: number) => void): () => void {
  pendingListeners.add(listener); listener(pendingCount);
  return () => { pendingListeners.delete(listener); };
}
const setPending = (delta: number) => { pendingCount = Math.max(0, pendingCount + delta); pendingListeners.forEach((l) => l(pendingCount)); };
const slowListeners = new Set<(count: number) => void>();
export function subscribeSlowRequests(listener: (count: number) => void): () => void {
  slowListeners.add(listener); listener(slowCount);
  return () => { slowListeners.delete(listener); };
}
const setSlow = (delta: number) => { slowCount = Math.max(0, slowCount + delta); slowListeners.forEach((l) => l(slowCount)); };

function safeRequestUrlForLog(rawUrl: string): string {
  const url = new URL(rawUrl, window.location.origin);
  for (const key of [...url.searchParams.keys()]) {
    if (/token|password|pin|otp|secret|authorization|client_id|code/i.test(key)) {
      url.searchParams.set(key, '[redacted]');
    }
  }
  return `${url.pathname}${url.search}`;
}

export function isAbortError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && 'name' in error
    && error.name === 'AbortError';
}

async function performApiRequest<T>(path: string, options: RequestInit): Promise<T> {
  let slow = false;
  setPending(1);
  const timer = window.setTimeout(() => { slow = true; setSlow(1); }, SLOW_AFTER_MS);
  try { return await performApiRequestInner<T>(path, options); } finally { window.clearTimeout(timer); setPending(-1); if (slow) setSlow(-1); }
}

async function performApiRequestInner<T>(path: string, options: RequestInit): Promise<T> {
  const method = (options.method ?? 'GET').toUpperCase();
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const token = csrfToken();
    if (token) headers.set('X-CSRF-Token', token);
  }

  const requestUrl = `${apiBaseUrl}${path}`;
  let response: Response;
  try {
    const timeout = !options.signal && method === 'GET' && typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(READ_TIMEOUT_MS) : undefined;
    response = await fetch(requestUrl, {
      ...options,
      method,
      headers,
      credentials: 'include',
      ...(timeout ? { signal: timeout } : {}),
    });
  } catch (error) {
    if (typeof error === 'object' && error !== null && 'name' in error && error.name === 'TimeoutError') {
      throw new ApiRequestError(`The server did not answer within ${READ_TIMEOUT_MS / 1000} seconds. Try again.`, 0, 'timeout');
    }
    console.error('[api] network request failed', { method, url: safeRequestUrlForLog(requestUrl), error });
    throw error;
  }
  if (response.status === 204) return undefined as T;
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ApiError;
    const detail = body.detail;
    const code = detail && !Array.isArray(detail) && typeof detail === 'object'
      ? detail.code
      : undefined;
    const message = typeof body.detail === 'string'
      ? body.detail
      : Array.isArray(body.detail)
        ? body.detail.map((issue) => issue.msg ?? 'Invalid request').join(', ')
        : body.detail && typeof body.detail === 'object'
          ? body.detail.message ?? 'The request could not be completed.'
          : `Request failed (${response.status})`;
    throw new ApiRequestError(message, response.status, code);
  }
  return (await response.json()) as T;
}

export function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const url = `${apiBaseUrl}${path}`;
  const method = (options.method ?? 'GET').toUpperCase();
  const body = typeof options.body === 'string' ? options.body : '';
  const key = `${method}:${url}:${body}`;
  if (options.signal || (options.body !== undefined && typeof options.body !== 'string')) {
    return performApiRequest<T>(path, options);
  }
  if (method !== 'GET') inFlightRequests.clear();      // a write makes every read already in flight stale: the next read must go to the server, not join an older request
  const existing = inFlightRequests.get(key);
  if (existing) return existing as Promise<T>;

  const request = performApiRequest<T>(path, options);
  inFlightRequests.set(key, request);
  void request.finally(() => {
    if (inFlightRequests.get(key) === request) inFlightRequests.delete(key);
  }).catch(() => undefined);
  return request;
}

export async function downloadCsv(path: string, filename: string): Promise<void> {
  const requestUrl = `${apiBaseUrl}${path}`;
  let response: Response;
  try {
    response = await fetch(requestUrl, { credentials: 'include' });
  } catch (error) {
    console.error('[api] network request failed', { method: 'GET', url: safeRequestUrlForLog(requestUrl), error });
    throw error;
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ApiError;
    const message = typeof body.detail === 'string'
      ? body.detail
      : Array.isArray(body.detail)
        ? body.detail.map((issue) => issue.msg ?? 'Request failed').join(', ')
        : body.detail
          ? JSON.stringify(body.detail)
          : `Request failed (${response.status})`;
    throw new Error(message);
  }

  const objectUrl = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
}
