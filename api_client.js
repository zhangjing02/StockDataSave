// ============================================================
//  StockDataSave Quant API Client (Cloud Run /api/v1 + Fallback)
//  Read-only public endpoints; NEVER embeds any write API keys.
// ============================================================
(function (root) {
  'use strict';

  const DEFAULT_CLOUD_API_BASE = 'https://stockdatasave-api-mwx7gzbkjq-uc.a.run.app';

  function normalizeBase(url) {
    return String(url || '').trim().replace(/\/+$/, '');
  }

  function resolveApiBase() {
    try {
      if (typeof window !== 'undefined' && window.location) {
        const params = new URLSearchParams(window.location.search || '');
        const queryApi = params.get('api');
        if (queryApi && /^https?:\/\//i.test(queryApi.trim())) {
          return normalizeBase(queryApi);
        }
        try {
          const saved = window.localStorage ? window.localStorage.getItem('sds_api_base') : '';
          if (saved && /^https?:\/\//i.test(saved.trim())) {
            return normalizeBase(saved);
          }
        } catch (_) {}

        const host = window.location.hostname || '';
        const proto = window.location.protocol || '';
        if (host === 'localhost' || host === '127.0.0.1') {
          return '';
        }
        if (proto === 'file:') {
          return DEFAULT_CLOUD_API_BASE;
        }
      }
    } catch (_) {}
    return DEFAULT_CLOUD_API_BASE;
  }

  const baseUrl = resolveApiBase();
  const isLocalOrigin = baseUrl === '';

  const TOKEN_KEY = 'sds_auth_token';

  const state = {
    connected: false,
    source: 'init',
    latestDate: '',
    objects: 0,
    totalMb: 0,
    bucket: '',
    prefix: '',
    dbBackend: '',
    dbConnected: false,
  };

  function getAuthToken() {
    try {
      return (typeof window !== 'undefined' && window.localStorage) ? (window.localStorage.getItem(TOKEN_KEY) || '') : '';
    } catch (_) {
      return '';
    }
  }

  function setAuthToken(token) {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        if (token) window.localStorage.setItem(TOKEN_KEY, String(token));
        else window.localStorage.removeItem(TOKEN_KEY);
      }
    } catch (_) {}
  }

  let watchlistPromise = null;

  function updatePill(mode, text, title) {
    if (typeof document === 'undefined') return;
    const pill = document.getElementById('apiStatusPill');
    if (!pill) return;
    pill.classList.remove('loading', 'online', 'fallback');
    pill.classList.add(mode);
    const label = pill.querySelector('.api-label');
    if (label && text) label.textContent = text;
    if (title) pill.title = title;
  }

  function buildOnlineTitle() {
    const loc = isLocalOrigin ? '本地 FastAPI 服务' : `Cloud Run (${baseUrl})`;
    const parts = [`后端已连接 · ${loc}`];
    if (state.bucket || state.prefix) {
      parts.push(`数据湖 ${state.bucket}/${state.prefix}`);
    }
    if (state.objects > 0) {
      parts.push(`${state.objects} 个对象 (${state.totalMb} MB)`);
    }
    if (state.latestDate) {
      parts.push(`最新日期 ${state.latestDate}`);
    }
    return parts.join(' | ');
  }

  function markOnline(source) {
    state.connected = true;
    if (source) state.source = source;
    const envLabel = isLocalOrigin ? '本地服务' : 'Cloud Run';
    const srcLabel = state.source === 'r2' ? 'R2' : 'API';
    updatePill('online', `${srcLabel} · ${envLabel}`, buildOnlineTitle());
  }

  function markFallback(reason) {
    if (state.connected) return;
    const msg = reason ? `后端不可用 (${reason})，已切换至 GitHub data-sync 静态兜底` : '已切换至 GitHub data-sync 静态兜底';
    updatePill('fallback', 'GitHub 静态兜底', msg);
  }

  async function requestDetailed(method, path, body, opts) {
    if (typeof fetch !== 'function') return { ok: false, status: 0, data: null, error: 'fetch unavailable' };
    const timeoutMs = (opts && opts.timeoutMs) || (method === 'POST' || method === 'PUT' || method === 'PATCH' ? 20000 : 15000);
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const headers = {};
      const tok = getAuthToken();
      if (tok && !(opts && opts.noAuth)) {
        headers.Authorization = `Bearer ${tok}`;
      }
      const fetchOpts = { method, headers };
      if (controller) fetchOpts.signal = controller.signal;
      if (body !== undefined) {
        headers['Content-Type'] = 'application/json';
        fetchOpts.body = JSON.stringify(body);
      }
      const res = await fetch(`${baseUrl}${path}`, fetchOpts);
      let json = null;
      try { json = await res.json(); } catch (_) {}
      if (!res.ok || !json || json.ok !== true) {
        return {
          ok: false,
          status: res.status,
          data: null,
          error: (json && json.error) || `HTTP ${res.status}`,
        };
      }
      markOnline((json.meta && json.meta.source) || 'api');
      return { ok: true, status: res.status, data: json.data, error: '' };
    } catch (err) {
      return { ok: false, status: 0, data: null, error: err && err.name === 'AbortError' ? '请求超时' : '网络不可用' };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function requestJson(method, path, body, opts) {
    const res = await requestDetailed(method, path, body, opts);
    return res.ok ? res.data : null;
  }

  async function getJson(path, opts) {
    return requestJson('GET', path, undefined, opts);
  }

  async function postJson(path, body, opts) {
    return requestJson('POST', path, body, opts);
  }

  async function putJson(path, body, opts) {
    return requestJson('PUT', path, body, opts);
  }

  async function patchJson(path, body, opts) {
    return requestJson('PATCH', path, body, opts);
  }

  async function deleteJson(path, opts) {
    return requestJson('DELETE', path, undefined, opts);
  }

  function getWatchlistCached() {
    if (!watchlistPromise) {
      watchlistPromise = getJson('/api/v1/market/watchlist', { timeoutMs: 15000 }).then((data) => {
        if (!data) watchlistPromise = null;
        return data;
      });
    }
    return watchlistPromise;
  }

  async function checkHealth() {
    const data = await getJson('/api/v1/health', { timeoutMs: 15000 });
    if (data && data.status === 'ok') {
      state.latestDate = data.latest_daily_date || '';
      state.objects = Number(data.quant_objects || 0);
      state.totalMb = Number(data.quant_mb || 0);
      state.bucket = data.bucket || '';
      state.prefix = data.prefix || '';
      state.dbBackend = data.db_backend || '';
      state.dbConnected = Boolean(data.db_connected);
      markOnline(data.r2_connected ? 'r2' : 'local');
      if (root.AuthModule && typeof root.AuthModule.refreshDbStatus === 'function') {
        root.AuthModule.refreshDbStatus();
      }
      return data;
    }
    markFallback('health timeout');
    return null;
  }

  root.QuantApi = {
    DEFAULT_CLOUD_API_BASE,
    baseUrl,
    isLocalOrigin,
    state,
    getAuthToken,
    setAuthToken,
    requestDetailed,
    getJson,
    postJson,
    putJson,
    patchJson,
    deleteJson,
    getWatchlistCached,
    checkHealth,
    markFallback,
  };
})(typeof window !== 'undefined' ? window : globalThis);
