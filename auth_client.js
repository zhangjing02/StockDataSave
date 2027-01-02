// ============================================================
//  User Account, Auth (JWT) & Personal API Key Management UI
// ============================================================
(function (root) {
  'use strict';

  const authState = {
    user: null,
    dbBackend: '',
    modalOpen: false,
    guestTab: 'login',   // 'login' | 'register' | 'forgot'
    userTab: 'profile',  // 'profile' | 'keys'
    pwChangeMode: 'old', // 'old' | 'otp'
    emailOtpEnabled: false,
    minPasswordLength: 6,
    otpCooldown: 0,
    otpTimer: null,
    keys: [],
    lastCreatedKey: '',
    message: '',
    messageType: 'info', // 'info' | 'error' | 'ok'
    busy: false,
  };

  const listeners = [];

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function emitAuthChange() {
    renderHeaderBtn();
    listeners.forEach((fn) => {
      try { fn(authState.user); } catch (_) {}
    });
  }

  function onAuthChange(fn) {
    if (typeof fn === 'function') listeners.push(fn);
  }

  function getUser() {
    return authState.user;
  }

  function isLoggedIn() {
    return Boolean(authState.user && authState.user.id);
  }

  function renderHeaderBtn() {
    if (typeof document === 'undefined') return;
    const btn = document.getElementById('authHeaderBtn');
    if (!btn) return;
    if (authState.user) {
      const initial = (authState.user.display_name || authState.user.email || 'U').slice(0, 1).toUpperCase();
      btn.classList.add('logged-in');
      btn.innerHTML = `<span class="auth-avatar">${esc(initial)}</span><span class="auth-name">${esc(authState.user.display_name || authState.user.email)}</span>`;
      btn.title = `已登录：${authState.user.email}`;
    } else {
      btn.classList.remove('logged-in');
      btn.innerHTML = `<i class="far fa-user-circle"></i><span>登录 / 注册</span>`;
      btn.title = '登录或注册以保存个人策略、参数与模拟盘数据';
    }
  }

  function ensureModalEl() {
    let el = document.getElementById('authModal');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'authModal';
    el.className = 'auth-modal-backdrop';
    el.style.display = 'none';
    el.addEventListener('click', (e) => {
      if (e.target === el) closeModal();
    });
    document.body.appendChild(el);
    return el;
  }

  function setMsg(text, type) {
    authState.message = text || '';
    authState.messageType = type || 'info';
  }

  function openModal(initialTab) {
    authState.modalOpen = true;
    setMsg('', 'info');
    if (!authState.user && (initialTab === 'login' || initialTab === 'register')) {
      authState.guestTab = initialTab;
    }
    if (authState.user && (initialTab === 'profile' || initialTab === 'keys')) {
      authState.userTab = initialTab;
    }
    const el = ensureModalEl();
    el.style.display = 'flex';
    renderModal();
    if (authState.user && authState.userTab === 'keys') {
      loadKeys();
    }
  }

  function closeModal() {
    authState.modalOpen = false;
    authState.lastCreatedKey = '';
    const el = document.getElementById('authModal');
    if (el) el.style.display = 'none';
  }

  function switchGuestTab(tab) {
    authState.guestTab = (tab === 'register' || tab === 'forgot') ? tab : 'login';
    setMsg('', 'info');
    renderModal();
  }

  function switchPwChangeMode(mode) {
    authState.pwChangeMode = mode === 'otp' ? 'otp' : 'old';
    setMsg('', 'info');
    renderModal();
  }

  function startOtpCooldown(sec) {
    authState.otpCooldown = Number(sec || 60);
    if (authState.otpTimer) clearInterval(authState.otpTimer);
    authState.otpTimer = setInterval(() => {
      authState.otpCooldown = Math.max(0, authState.otpCooldown - 1);
      if (authState.otpCooldown === 0 && authState.otpTimer) {
        clearInterval(authState.otpTimer);
        authState.otpTimer = null;
      }
      const btn = document.getElementById('authSendOtpBtn');
      if (btn) {
        btn.disabled = authState.otpCooldown > 0;
        btn.textContent = authState.otpCooldown > 0 ? `${authState.otpCooldown}s 后重发` : '获取验证码';
      }
    }, 1000);
  }

  async function loadAuthConfig() {
    if (!root.QuantApi) return;
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/auth/config', undefined, { noAuth: true, timeoutMs: 10000 });
    if (res.ok && res.data) {
      authState.emailOtpEnabled = Boolean(res.data.email_otp_enabled);
      authState.minPasswordLength = Number(res.data.min_password_length || 6);
      if (authState.modalOpen) renderModal();
    }
  }

  async function sendOtpCode(purpose) {
    if (!root.QuantApi || authState.otpCooldown > 0) return;
    let email = '';
    if (purpose === 'change_password') {
      email = authState.user ? authState.user.email : '';
    } else {
      const emailEl = document.getElementById('authEmail');
      email = emailEl ? emailEl.value.trim() : '';
      if (!email) {
        setMsg('请先填写邮箱地址再获取验证码', 'error');
        renderModal();
        return;
      }
    }
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/auth/send-code', { email, purpose }, { noAuth: purpose !== 'change_password', timeoutMs: 20000 });
    if (!res.ok) {
      setMsg(res.error || '发送验证码失败', 'error');
      renderModal();
      return;
    }
    setMsg(`验证码已发送至 ${email}（10 分钟内有效）`, 'ok');
    startOtpCooldown(res.data.cooldown_seconds || 60);
    renderModal();
  }

  function switchUserTab(tab) {
    authState.userTab = tab === 'keys' ? 'keys' : 'profile';
    setMsg('', 'info');
    renderModal();
    if (authState.userTab === 'keys') loadKeys();
  }

  function dbBadgeLabel() {
    if (authState.dbBackend === 'neon_postgres') return 'Neon Postgres 云端持久化';
    if (authState.dbBackend === 'sqlite') return 'SQLite 本地开发库';
    const apiBackend = (root.QuantApi && root.QuantApi.state && root.QuantApi.state.dbBackend) || '';
    if (apiBackend === 'neon_postgres') return 'Neon Postgres 云端持久化';
    if (apiBackend === 'sqlite') return 'SQLite 本地开发库';
    return '连接云端数据库中...';
  }

  function refreshDbStatus() {
    if (authState.modalOpen) renderModal();
  }

  async function restoreSession() {
    if (!root.QuantApi || !root.QuantApi.getAuthToken()) {
      renderHeaderBtn();
      return;
    }
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/auth/me', undefined, { timeoutMs: 12000 });
    if (res.ok && res.data && res.data.user) {
      authState.user = res.data.user;
      authState.dbBackend = res.data.db_backend || '';
      emitAuthChange();
    } else if (res.status === 401) {
      root.QuantApi.setAuthToken('');
      authState.user = null;
      emitAuthChange();
    }
  }

  async function submitAuthForm(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || authState.busy) return;
    const tab = authState.guestTab;
    const emailEl = document.getElementById('authEmail');
    const pwEl = document.getElementById('authPassword');
    const nameEl = document.getElementById('authDisplayName');
    const codeEl = document.getElementById('authOtpCode');
    const email = emailEl ? emailEl.value.trim() : '';
    const password = pwEl ? pwEl.value : '';
    const display_name = nameEl ? nameEl.value.trim() : '';
    const code = codeEl ? codeEl.value.trim() : '';

    authState.busy = true;
    setMsg('', 'info');
    renderModal();

    if (tab === 'forgot') {
      const res = await root.QuantApi.requestDetailed('POST', '/api/v1/auth/reset-password', { email, code, new_password: password }, { noAuth: true, timeoutMs: 15000 });
      authState.busy = false;
      if (!res.ok) {
        setMsg(res.error || '重置密码失败', 'error');
        renderModal();
        return;
      }
      authState.guestTab = 'login';
      setMsg('密码已重置，请使用新密码登录', 'ok');
      renderModal();
      return;
    }

    const isReg = tab === 'register';
    const path = isReg ? '/api/v1/auth/register' : '/api/v1/auth/login';
    const payload = isReg ? { email, password, display_name, code } : { email, password };
    const res = await root.QuantApi.requestDetailed('POST', path, payload, { noAuth: true, timeoutMs: 15000 });
    authState.busy = false;

    if (!res.ok) {
      setMsg(res.error || '操作失败', 'error');
      renderModal();
      return;
    }
    root.QuantApi.setAuthToken(res.data.token);
    authState.user = res.data.user;
    authState.dbBackend = res.data.db_backend || '';
    authState.userTab = 'profile';
    setMsg(isReg ? '注册成功，已自动登录' : '登录成功', 'ok');
    emitAuthChange();
    renderModal();
  }

  async function submitProfileUpdate(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || !authState.user || authState.busy) return;
    const dnEl = document.getElementById('profDisplayName');
    const cpwEl = document.getElementById('profCurPw');
    const npwEl = document.getElementById('profNewPw');
    const otpEl = document.getElementById('profOtpCode');
    const body = { display_name: dnEl ? dnEl.value.trim() : '' };
    if (npwEl && npwEl.value) {
      body.new_password = npwEl.value;
      if (authState.pwChangeMode === 'otp') {
        body.email_code = otpEl ? otpEl.value.trim() : '';
      } else {
        body.current_password = cpwEl ? cpwEl.value : '';
      }
    }
    authState.busy = true;
    renderModal();
    const res = await root.QuantApi.requestDetailed('PATCH', '/api/v1/auth/me', body);
    authState.busy = false;
    if (!res.ok) {
      setMsg(res.error || '保存失败', 'error');
      renderModal();
      return;
    }
    authState.user = res.data.user;
    setMsg('资料已更新', 'ok');
    emitAuthChange();
    renderModal();
  }

  async function loadKeys() {
    if (!root.QuantApi || !authState.user) return;
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/auth/api-keys');
    if (res.ok && res.data && Array.isArray(res.data.keys)) {
      authState.keys = res.data.keys;
      renderModal();
    }
  }

  async function createApiKey(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || !authState.user || authState.busy) return;
    const lblEl = document.getElementById('newApiKeyLabel');
    const label = lblEl && lblEl.value.trim() ? lblEl.value.trim() : '量化脚本 Bot';
    authState.busy = true;
    renderModal();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/auth/api-keys', { label });
    authState.busy = false;
    if (!res.ok) {
      setMsg(res.error || '创建 API Key 失败', 'error');
      renderModal();
      return;
    }
    authState.lastCreatedKey = res.data.raw_api_key || '';
    setMsg('新 API Key 已生成，请立即复制保存（关闭后不再显示明文）', 'ok');
    await loadKeys();
  }

  async function revokeApiKey(keyId) {
    if (!root.QuantApi || !authState.user) return;
    const res = await root.QuantApi.requestDetailed('DELETE', `/api/v1/auth/api-keys/${keyId}`);
    if (!res.ok) {
      setMsg(res.error || '吊销失败', 'error');
      renderModal();
      return;
    }
    setMsg('已吊销该 API Key', 'ok');
    await loadKeys();
  }

  function copyCreatedKey() {
    if (!authState.lastCreatedKey) return;
    if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(authState.lastCreatedKey).then(() => {
        setMsg('已复制 API Key 到剪贴板', 'ok');
        renderModal();
      }).catch(() => {});
    }
  }

  function logout() {
    if (root.QuantApi) root.QuantApi.setAuthToken('');
    authState.user = null;
    authState.keys = [];
    authState.lastCreatedKey = '';
    setMsg('已退出登录', 'info');
    emitAuthChange();
    renderModal();
  }

  function renderModal() {
    const el = ensureModalEl();
    if (!authState.modalOpen) return;

    const msgHtml = authState.message
      ? `<div class="auth-msg ${authState.messageType}">${esc(authState.message)}</div>`
      : '';

    if (!authState.user) {
      const tab = authState.guestTab;
      const isReg = tab === 'register';
      const isForgot = tab === 'forgot';
      const minPw = authState.minPasswordLength || 6;
      const cdLabel = authState.otpCooldown > 0 ? `${authState.otpCooldown}s 后重发` : '获取验证码';
      el.innerHTML = `
        <div class="auth-modal-card">
          <div class="auth-modal-head">
            <h3><i class="fas fa-user-shield"></i> 量化账户中心</h3>
            <button type="button" class="auth-close-btn" onclick="window.AuthModule.closeModal()">&times;</button>
          </div>
          <div class="auth-tabs">
            <button type="button" class="auth-tab ${tab === 'login' ? 'active' : ''}" onclick="window.AuthModule.switchGuestTab('login')">登录</button>
            <button type="button" class="auth-tab ${isReg ? 'active' : ''}" onclick="window.AuthModule.switchGuestTab('register')">注册新账户</button>
            <button type="button" class="auth-tab ${isForgot ? 'active' : ''}" onclick="window.AuthModule.switchGuestTab('forgot')">忘记密码</button>
          </div>
          ${msgHtml}
          <form class="auth-form" onsubmit="window.AuthModule.submitAuthForm(event)">
            ${isReg ? `
              <label>昵称
                <input id="authDisplayName" type="text" maxlength="40" placeholder="例如：Alex Quant" />
              </label>
            ` : ''}
            <label>邮箱
              <input id="authEmail" type="email" required autocomplete="email" placeholder="you@example.com" />
            </label>
            ${(isReg || isForgot) ? `
              <label>邮箱验证码${isReg && !authState.emailOtpEnabled ? '（SMTP 待配置，当前可留空直注）' : ''}
                <div class="auth-otp-row">
                  <input id="authOtpCode" type="text" inputmode="numeric" maxlength="6" placeholder="6 位数字验证码" ${(isForgot || authState.emailOtpEnabled) ? 'required' : ''} />
                  <button type="button" id="authSendOtpBtn" class="auth-otp-btn" ${authState.otpCooldown > 0 ? 'disabled' : ''} onclick="window.AuthModule.sendOtpCode('${isForgot ? 'reset_password' : 'register'}')">${cdLabel}</button>
                </div>
              </label>
            ` : ''}
            <label>${isForgot ? '新密码' : '密码'}${(isReg || isForgot) ? `（至少 ${minPw} 位，支持简单字母/数字）` : ''}
              <input id="authPassword" type="password" required minlength="${minPw}" autocomplete="${(isReg || isForgot) ? 'new-password' : 'current-password'}" placeholder="请输入密码" />
            </label>
            <button type="submit" class="auth-primary-btn" ${authState.busy ? 'disabled' : ''}>
              ${authState.busy ? '提交中...' : (isForgot ? '验证并重置密码' : (isReg ? '创建账户并登录' : '登录账户'))}
            </button>
          </form>
          <div class="auth-foot-note">存储后端：${esc(dbBadgeLabel())}</div>
        </div>
      `;
      return;
    }

    const u = authState.user;
    const isKeys = authState.userTab === 'keys';
    const apiBase = (root.QuantApi && root.QuantApi.baseUrl) ? root.QuantApi.baseUrl : window.location.origin;

    el.innerHTML = `
      <div class="auth-modal-card wide">
        <div class="auth-modal-head">
          <h3><i class="fas fa-user-check"></i> ${esc(u.display_name)} <span class="auth-db-pill">${esc(dbBadgeLabel())}</span></h3>
          <button type="button" class="auth-close-btn" onclick="window.AuthModule.closeModal()">&times;</button>
        </div>
        <div class="auth-tabs">
          <button type="button" class="auth-tab ${!isKeys ? 'active' : ''}" onclick="window.AuthModule.switchUserTab('profile')">账号资料</button>
          <button type="button" class="auth-tab ${isKeys ? 'active' : ''}" onclick="window.AuthModule.switchUserTab('keys')">API 密钥管理</button>
        </div>
        ${msgHtml}
        ${!isKeys ? `
          <form class="auth-form" onsubmit="window.AuthModule.submitProfileUpdate(event)">
            <label>登录邮箱
              <input type="text" value="${esc(u.email)}" disabled />
            </label>
            <label>昵称
              <input id="profDisplayName" type="text" maxlength="40" value="${esc(u.display_name)}" />
            </label>
            <label>修改密码（留空则不修改）
              <div class="auth-pw-mode-bar">
                <button type="button" class="auth-pw-mode-btn ${authState.pwChangeMode === 'old' ? 'active' : ''}" onclick="window.AuthModule.switchPwChangeMode('old')">原密码验证</button>
                <button type="button" class="auth-pw-mode-btn ${authState.pwChangeMode === 'otp' ? 'active' : ''}" onclick="window.AuthModule.switchPwChangeMode('otp')">邮箱验证码验证</button>
              </div>
              ${authState.pwChangeMode === 'otp' ? `
                <div class="auth-otp-row" style="margin-top:6px;">
                  <input id="profOtpCode" type="text" inputmode="numeric" maxlength="6" placeholder="6 位邮箱验证码" />
                  <button type="button" id="authSendOtpBtn" class="auth-otp-btn" ${authState.otpCooldown > 0 ? 'disabled' : ''} onclick="window.AuthModule.sendOtpCode('change_password')">${authState.otpCooldown > 0 ? `${authState.otpCooldown}s 后重发` : '获取验证码'}</button>
                </div>
              ` : `
                <input id="profCurPw" type="password" placeholder="当前密码" autocomplete="current-password" style="margin-top:6px;" />
              `}
              <input id="profNewPw" type="password" minlength="${authState.minPasswordLength || 6}" placeholder="新密码（至少 ${authState.minPasswordLength || 6} 位）" autocomplete="new-password" style="margin-top:6px;" />
            </label>
            <div class="auth-btn-row">
              <button type="submit" class="auth-primary-btn" ${authState.busy ? 'disabled' : ''}>保存资料</button>
              <button type="button" class="auth-danger-btn" onclick="window.AuthModule.logout()">退出登录</button>
            </div>
          </form>
        ` : `
          <form class="auth-key-create" onsubmit="window.AuthModule.createApiKey(event)">
            <input id="newApiKeyLabel" type="text" maxlength="60" placeholder="输入密钥备注，例如：Python 量化脚本" />
            <button type="submit" class="auth-primary-btn" ${authState.busy ? 'disabled' : ''}>生成新 API Key</button>
          </form>
          ${authState.lastCreatedKey ? `
            <div class="auth-key-reveal">
              <div class="auth-key-reveal-head">
                <strong>新密钥（仅显示一次，请立即保存）</strong>
                <button type="button" class="auth-mini-btn" onclick="window.AuthModule.copyCreatedKey()">复制</button>
              </div>
              <code>${esc(authState.lastCreatedKey)}</code>
              <pre class="auth-snippet">import requests
hdr = {"Authorization": "Bearer ${esc(authState.lastCreatedKey)}"}
print(requests.get("${esc(apiBase)}/api/v1/auth/me", headers=hdr).json())</pre>
            </div>
          ` : ''}
          <div class="auth-key-list">
            ${authState.keys.map((k) => `
              <div class="auth-key-row ${k.revoked_at ? 'revoked' : ''}">
                <div>
                  <strong>${esc(k.label)}</strong>
                  <span class="mono">${esc(k.key_prefix)}...</span>
                  <div class="auth-key-meta">创建 ${esc((k.created_at || '').slice(0, 10))} · 最近使用 ${k.last_used_at ? esc(k.last_used_at.slice(0, 16).replace('T', ' ')) : '未使用'}</div>
                </div>
                ${k.revoked_at
                  ? '<span class="auth-status-tag revoked">已吊销</span>'
                  : `<button type="button" class="auth-danger-btn mini" onclick="window.AuthModule.revokeApiKey(${Number(k.id)})">吊销</button>`}
              </div>
            `).join('') || '<div class="auth-empty">暂无 API Key，点击上方按钮创建后即可通过 Python 调用模拟盘下单 API。</div>'}
          </div>
        `}
      </div>
    `;
  }

  function init() {
    renderHeaderBtn();
    loadAuthConfig();
    restoreSession();
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }

  root.AuthModule = {
    openModal,
    closeModal,
    switchGuestTab,
    switchUserTab,
    switchPwChangeMode,
    sendOtpCode,
    submitAuthForm,
    submitProfileUpdate,
    createApiKey,
    revokeApiKey,
    copyCreatedKey,
    logout,
    getUser,
    isLoggedIn,
    refreshDbStatus,
    onAuthChange,
    restoreSession,
  };
})(typeof window !== 'undefined' ? window : globalThis);
