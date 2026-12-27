// Thin fetch wrapper. The password (if the deployment sets one) lives in this tab's sessionStorage only, or just in memory where the
// browser refuses storage (a Studio shown inside another site's frame).
const TOKEN_KEY = 'aro.token';
let inMemory = '';
export const token = {
  get() { try { return sessionStorage.getItem(TOKEN_KEY) || inMemory; } catch { return inMemory; } },
  set(v) { inMemory = v; try { v ? sessionStorage.setItem(TOKEN_KEY, v) : sessionStorage.removeItem(TOKEN_KEY); } catch { /* memory only */ } },
};

export class ApiError extends Error {
  constructor(status, body) {
    const e = (body && body.error) || {};
    super(e.message || `Request failed (${status})`);
    this.status = status; this.code = e.code || 'ERROR'; this.action = e.recommended_action || null; this.details = e.details || {};
  }
}

let onLocked = () => {};
export const setLockedHandler = (fn) => { onLocked = fn; };

// 401: a password is needed. 403 STUDIO_LOCKED: none has been set, so nobody outside the Studio's own computer gets in.
function reportLock(error, used) {
  if (error.status === 401) {
    const kept = token.get();
    if (kept && used !== kept) return error;   // a late answer to a request sent before the right password was typed
    token.set('');   // stop repeating a wrong password: every try counts against the limit
    onLocked('password');
  } else if (error.code === 'STUDIO_LOCKED') onLocked('setup');
  return error;
}

async function request(method, url, body, opts = {}) {
  const headers = { Accept: 'application/json' };
  const t = opts.token ?? token.get();
  if (t) headers.Authorization = `Bearer ${t}`;
  let payload;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  const res = await fetch(url, { method, headers, body: payload, signal: opts.signal });
  if (opts.raw) { if (!res.ok) throw reportLock(new ApiError(res.status, await res.json().catch(() => null)), t); return res; }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => null);
  if (!res.ok) throw reportLock(new ApiError(res.status, data), t);
  return data;
}

export const api = {
  get: (u, o) => request('GET', u, undefined, o),
  post: (u, b, o) => request('POST', u, b ?? {}, o),
  patch: (u, b) => request('PATCH', u, b),
  del: (u) => request('DELETE', u),
  // one request that tries a password without keeping it; throws ApiError when it is refused
  checkToken(t) {
    if (!/^[\x20-\x7e]+$/.test(t)) return Promise.reject(new Error('The password can only have plain letters, numbers and symbols.'));
    return request('GET', '/api/system', undefined, { token: t });
  },
  upload: (u, file, fields = {}) => { const f = new FormData(); f.append('file', file); for (const [k, v] of Object.entries(fields)) if (v != null) f.append(k, v); return request('POST', u, f); },
  async blob(u) { const r = await request('GET', u, undefined, { raw: true }); return r.blob(); },
  async buffer(u) { const r = await request('GET', u, undefined, { raw: true }); return r.arrayBuffer(); },
  // authenticated download (an <a href> cannot send the Authorization header)
  async download(u, filename) {
    const b = await api.blob(u); const a = document.createElement('a');
    a.href = URL.createObjectURL(b); a.download = filename; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  },
};
