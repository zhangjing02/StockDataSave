// ============================================================
//  Phase 3: Web Python Strategy IDE, Pyodide Backtester & Reviews
// ============================================================
(function (root) {
  'use strict';

  const DEFAULT_CODE = `import pandas as pd
import numpy as np


def generate_signals(df, params=None):
    """返回与 df 等长的目标仓位序列: 1 做多, 0 空仓, -1 做空。"""
    cfg = params or {}
    fast = int(cfg.get("fast", 10))
    slow = int(cfg.get("slow", 30))
    close = df["close"].astype(float)
    sma_fast = close.rolling(window=max(2, fast), min_periods=1).mean()
    sma_slow = close.rolling(window=max(3, slow), min_periods=1).mean()
    sig = np.where(sma_fast > sma_slow, 1, 0)
    return sig.tolist()
`;

  const FEE_MAP = {
    ibkr_tiered: { cps: 0.0035, min: 0.35, maxPct: 0.01, sec: 0.0000206, taf: 0.000195, tafCap: 9.79, bps: 1.0 },
    ibkr_fixed: { cps: 0.005, min: 1.0, maxPct: 0.01, sec: 0.0000206, taf: 0.000195, tafCap: 9.79, bps: 1.0 },
    zero_commission: { cps: 0.0, min: 0.0, maxPct: 0.0, sec: 0.0000206, taf: 0.000195, tafCap: 9.79, bps: 2.0 },
  };

  const st = {
    subTab: 'ide', // 'ide' | 'reviews'
    symbol: 'AAPL',
    templates: [],
    strategies: [],
    selectedStrategyId: null,
    name: '双均线趋势跟踪',
    slug: 'dual_sma_trend',
    description: '当短期均线高于长期均线时持有多头 (1)，否则空仓观望 (0)。',
    paramsText: '{"fast": 10, "slow": 30}',
    commitNote: '',
    code: DEFAULT_CODE,
    versions: [],
    validation: null,
    btFeePreset: 'ibkr_tiered',
    btCapital: '100000',
    btResult: null,
    btBusy: false,
    msg: '',
    msgType: 'info',
    busy: false,
    // Reviews state
    reviews: [],
    activeReview: null,
    revStrategyId: 'all',
    revPeriodType: 'weekly',
    revStartDate: '',
    revEndDate: '',
    revNotesDraft: '',
  };

  let cmInstance = null;

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtUsd(v, d) {
    const n = Number(v || 0);
    const digits = d == null ? 2 : d;
    return `${n < 0 ? '-' : ''}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  }

  function fmtSignedUsd(v) {
    const n = Number(v || 0);
    return `${n >= 0 ? '+' : '-'}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function fmtPct(v) {
    const n = Number(v || 0);
    return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`;
  }

  function pnlCls(v) {
    const n = Number(v || 0);
    return n > 0.004 ? 'pos' : (n < -0.004 ? 'neg' : '');
  }

  function isLoggedIn() {
    return Boolean(root.AuthModule && typeof root.AuthModule.isLoggedIn === 'function' && root.AuthModule.isLoggedIn());
  }

  function setMsg(text, type) {
    st.msg = text || '';
    st.msgType = type || 'info';
  }

  function readEditorCode() {
    if (cmInstance && typeof cmInstance.getValue === 'function') {
      st.code = cmInstance.getValue();
    } else {
      const ta = document.getElementById('ideCodeTextarea');
      if (ta) st.code = ta.value;
    }
    return st.code;
  }

  function readMetaFields() {
    const n = document.getElementById('ideNameInput');
    const s = document.getElementById('ideSlugInput');
    const d = document.getElementById('ideDescInput');
    const p = document.getElementById('ideParamsInput');
    const c = document.getElementById('ideCommitInput');
    if (n) st.name = n.value.trim();
    if (s) st.slug = s.value.trim();
    if (d) st.description = d.value.trim();
    if (p) st.paramsText = p.value.trim();
    if (c) st.commitNote = c.value.trim();
    readEditorCode();
  }

  function parseParamsSafe() {
    const txt = (st.paramsText || '').trim();
    if (!txt) return { ok: true, value: {} };
    try {
      const parsed = JSON.parse(txt);
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        return { ok: false, error: '参数 JSON 必须为对象格式，例如 {"fast": 10, "slow": 30}' };
      }
      return { ok: true, value: parsed };
    } catch (e) {
      return { ok: false, error: `参数 JSON 格式错误: ${e.message}` };
    }
  }

  function todayIso(offsetDays) {
    const dt = new Date(Date.now() + (offsetDays || 0) * 86400000);
    return dt.toISOString().slice(0, 10);
  }

  async function ensureTemplates() {
    if (st.templates.length > 0 || !root.QuantApi) return;
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/strategies/templates', undefined, { noAuth: true });
    if (res.ok && res.data && Array.isArray(res.data.templates)) {
      st.templates = res.data.templates;
    }
  }

  async function loadUserStrategies() {
    if (!root.QuantApi || !isLoggedIn()) {
      st.strategies = [];
      return;
    }
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/strategies');
    if (res.ok && res.data && Array.isArray(res.data.strategies)) {
      st.strategies = res.data.strategies;
    }
  }

  async function loadReviews() {
    if (!root.QuantApi || !isLoggedIn()) {
      st.reviews = [];
      return;
    }
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/reviews?limit=50');
    if (res.ok && res.data && Array.isArray(res.data.reviews)) {
      st.reviews = res.data.reviews;
      if (!st.activeReview && st.reviews.length > 0) {
        st.activeReview = st.reviews[0];
        st.revNotesDraft = st.activeReview.user_notes || '';
      }
    }
  }

  async function ensureSymbolSynced(sym) {
    if (sym) st.symbol = String(sym).trim().toUpperCase();
    if (!st.revStartDate) st.revStartDate = todayIso(-7);
    if (!st.revEndDate) st.revEndDate = todayIso(0);
    await ensureTemplates();
    if (isLoggedIn()) {
      await Promise.all([loadUserStrategies(), loadReviews()]);
    }
    renderPage();
  }

  function setActiveSymbol(sym) {
    if (sym) st.symbol = String(sym).trim().toUpperCase();
  }

  function switchSubTab(tab) {
    if (st.subTab === 'ide') readMetaFields();
    st.subTab = tab === 'reviews' ? 'reviews' : 'ide';
    setMsg('', 'info');
    renderPage();
    if (st.subTab === 'reviews' && isLoggedIn()) {
      loadReviews().then(renderPage);
    }
  }

  function loadTemplate(id) {
    const t = st.templates.find((x) => x.id === id);
    if (!t) return;
    st.selectedStrategyId = null;
    st.name = t.name;
    st.slug = t.slug;
    st.description = t.description || '';
    st.paramsText = JSON.stringify(t.default_params || {});
    st.code = t.code;
    st.versions = [];
    st.commitNote = 'From template';
    st.validation = null;
    st.btResult = null;
    setMsg(`已加载模板「${t.name}」`, 'info');
    renderPage();
  }

  async function selectSavedStrategy(stratId) {
    if (!root.QuantApi || !isLoggedIn()) return;
    const res = await root.QuantApi.requestDetailed('GET', `/api/v1/strategies/${stratId}`);
    if (!res.ok || !res.data || !res.data.strategy) {
      setMsg(res.error || '读取策略失败', 'error');
      renderPage();
      return;
    }
    const s = res.data.strategy;
    st.selectedStrategyId = s.id;
    st.name = s.name;
    st.slug = s.slug;
    st.description = s.description || '';
    st.paramsText = JSON.stringify(s.params || {});
    st.code = s.code;
    st.versions = s.versions || [];
    st.commitNote = '';
    st.validation = {
      ok: true,
      stage: 'passed',
      entrypoint: s.entrypoint,
      runtime_ms: s.last_smoke_ms,
      signal_counts: s.last_signal_summary || { buy: 0, sell: 0, flat: 0, total: 30 },
      errors: [],
      warnings: [],
    };
    setMsg(`已加载云端策略「${s.name}」 v${s.version}`, 'ok');
    renderPage();
  }

  function newBlankStrategy() {
    st.selectedStrategyId = null;
    st.name = '我的新策略';
    st.slug = `my_strat_${Date.now().toString(36).slice(-4)}`;
    st.description = '';
    st.paramsText = '{}';
    st.code = DEFAULT_CODE;
    st.versions = [];
    st.validation = null;
    st.btResult = null;
    st.commitNote = 'Initial version';
    renderPage();
  }

  function restoreVersion(verNum) {
    const v = (st.versions || []).find((x) => Number(x.version) === Number(verNum));
    if (!v) return;
    st.code = v.code;
    st.paramsText = JSON.stringify(v.params || {});
    st.commitNote = `Restore from v${v.version}`;
    setMsg(`已载入历史版本 v${v.version} 到编辑器，校验通过后点击保存即可生成新版本`, 'info');
    renderPage();
  }

  async function validateCode() {
    readMetaFields();
    if (!isLoggedIn()) {
      setMsg('请先登录以使用云端 AST 安全检查与无密钥子进程冒烟校验', 'error');
      renderPage();
      if (root.AuthModule) root.AuthModule.openModal('login');
      return null;
    }
    const pr = parseParamsSafe();
    if (!pr.ok) {
      setMsg(pr.error, 'error');
      renderPage();
      return null;
    }
    st.busy = true;
    setMsg('正在执行 AST 安全白名单与 30 根 K 线无密钥子进程冒烟校验...', 'info');
    renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/strategies/validate', {
      code: st.code,
      params: pr.value,
    }, { timeoutMs: 20000 });
    st.busy = false;
    if (!res.ok) {
      setMsg(res.error || '校验请求失败', 'error');
      renderPage();
      return null;
    }
    st.validation = res.data;
    if (res.data.ok) {
      const sc = res.data.signal_counts || {};
      setMsg(`校验通过 (${res.data.runtime_ms} ms) · 多 ${sc.buy || 0} / 空 ${sc.sell || 0} / 空仓 ${sc.flat || 0}`, 'ok');
    } else {
      const first = (res.data.errors && res.data.errors[0]) || {};
      const ln = first.line ? `第 ${first.line} 行: ` : '';
      setMsg(`校验未通过 (${res.data.stage}) · ${ln}${first.message || '未知错误'}`, 'error');
    }
    renderPage();
    return res.data;
  }

  async function saveStrategy() {
    readMetaFields();
    if (!isLoggedIn()) {
      setMsg('请先登录后再保存策略到 Neon Postgres 云端', 'error');
      renderPage();
      if (root.AuthModule) root.AuthModule.openModal('login');
      return;
    }
    const pr = parseParamsSafe();
    if (!pr.ok) {
      setMsg(pr.error, 'error');
      renderPage();
      return;
    }
    if (!st.name) {
      setMsg('请输入策略名称', 'error');
      renderPage();
      return;
    }

    st.busy = true;
    setMsg('正在校验并保存到云端...', 'info');
    renderPage();

    const baseUrl = (root.QuantApi && root.QuantApi.baseUrl) || '';
    const isUpdate = Boolean(st.selectedStrategyId);
    const url = isUpdate ? `${baseUrl}/api/v1/strategies/${st.selectedStrategyId}` : `${baseUrl}/api/v1/strategies`;
    const method = isUpdate ? 'PUT' : 'POST';
    const body = {
      name: st.name,
      slug: st.slug,
      description: st.description,
      code: st.code,
      params: pr.value,
      commit_note: st.commitNote || (isUpdate ? 'Update strategy' : 'Initial version'),
    };
    const tok = root.QuantApi.getAuthToken();
    try {
      const resp = await fetch(url, {
        method,
        headers: {
          'Content-Type': 'application/json',
          ...(tok ? { Authorization: `Bearer ${tok}` } : {}),
        },
        body: JSON.stringify(body),
      });
      const json = await resp.json();
      st.busy = false;
      if (!resp.ok || !json || json.ok !== true) {
        if (json && json.validation) st.validation = json.validation;
        const vErr = json && json.validation && json.validation.errors && json.validation.errors[0];
        const detail = vErr ? `${vErr.line ? `第 ${vErr.line} 行: ` : ''}${vErr.message}` : (json && json.error) || `HTTP ${resp.status}`;
        setMsg(`未保存：${detail}`, 'error');
        renderPage();
        return;
      }
      const saved = json.data.strategy;
      st.selectedStrategyId = saved.id;
      st.slug = saved.slug;
      st.versions = saved.versions || [];
      st.validation = json.data.validation || st.validation;
      st.commitNote = '';
      await loadUserStrategies();
      setMsg(`已保存到云端：「${saved.name}」 v${saved.version}`, 'ok');
      renderPage();
    } catch (err) {
      st.busy = false;
      setMsg(`保存失败：${err.message}`, 'error');
      renderPage();
    }
  }

  async function deleteStrategy(stratId) {
    if (!root.QuantApi || !isLoggedIn()) return;
    const res = await root.QuantApi.requestDetailed('DELETE', `/api/v1/strategies/${stratId}`);
    if (!res.ok) {
      setMsg(res.error || '删除失败', 'error');
      renderPage();
      return;
    }
    if (Number(st.selectedStrategyId) === Number(stratId)) {
      st.selectedStrategyId = null;
      st.versions = [];
    }
    await loadUserStrategies();
    setMsg('已删除云端策略', 'ok');
    renderPage();
  }

  function bindToPaper() {
    readMetaFields();
    if (typeof root.openPaperTrade === 'function') {
      root.openPaperTrade(st.symbol, 'buy', st.slug || 'custom');
    }
  }

  function calcFee(side, qty, markPx, presetId) {
    const f = FEE_MAP[presetId] || FEE_MAP.ibkr_tiered;
    const execPx = side === 'buy' ? markPx * (1 + f.bps / 10000) : markPx * (1 - f.bps / 10000);
    const notional = qty * execPx;
    let comm = 0;
    if (f.cps > 0 || f.min > 0) {
      comm = Math.max(qty * f.cps, f.min);
      if (f.maxPct > 0) comm = Math.min(comm, notional * f.maxPct);
    }
    const sec = side === 'sell' ? notional * f.sec : 0;
    const taf = side === 'sell' ? Math.min(qty * f.taf, f.tafCap) : 0;
    return { execPx, notional, totalFee: comm + sec + taf };
  }

  function simulateTargetPositions(bars, signals, initCap, presetId) {
    let cash = Number(initCap) || 100000;
    let shares = 0;
    let curPos = 0;
    let totalFees = 0;
    let entryPrice = 0;
    let entryFee = 0;
    let entryDate = '';
    const trades = [];
    const curve = [];

    for (let i = 0; i < bars.length; i += 1) {
      const b = bars[i];
      const px = Number(b.close || b.Close || 0);
      const dt = String(b.date || '').slice(0, 10);
      const target = Math.max(-1, Math.min(1, Number(signals[i] || 0)));

      if (px > 0 && target !== curPos) {
        if (curPos !== 0 && shares !== 0) {
          const closeSide = shares > 0 ? 'sell' : 'buy';
          const q = Math.abs(shares);
          const ex = calcFee(closeSide, q, px, presetId);
          cash += shares > 0 ? (ex.notional - ex.totalFee) : -(ex.notional + ex.totalFee);
          totalFees += ex.totalFee;
          const gross = shares > 0 ? q * (ex.execPx - entryPrice) : q * (entryPrice - ex.execPx);
          const net = gross - entryFee - ex.totalFee;
          trades.push({ side: curPos > 0 ? 'LONG' : 'SHORT', entryDate, exitDate: dt, qty: q, entryPrice, exitPrice: ex.execPx, fee: entryFee + ex.totalFee, netPnl: net });
          shares = 0;
          curPos = 0;
        }
        if (target !== 0) {
          const openSide = target > 0 ? 'buy' : 'sell';
          const q = Math.max(1, Math.floor((Math.max(cash, 0) * 0.98) / px));
          if (q > 0 && cash > 0) {
            const ex = calcFee(openSide, q, px, presetId);
            if (target > 0) {
              cash -= ex.notional + ex.totalFee;
              shares = q;
            } else {
              cash += ex.notional - ex.totalFee;
              shares = -q;
            }
            totalFees += ex.totalFee;
            entryPrice = ex.execPx;
            entryFee = ex.totalFee;
            entryDate = dt;
            curPos = target;
          }
        }
      }
      curve.push({ date: dt, equity: Number((cash + shares * px).toFixed(2)) });
    }

    const finalEq = curve.length ? curve[curve.length - 1].equity : initCap;
    const totalRet = ((finalEq / initCap) - 1) * 100;
    let peak = initCap;
    let mdd = 0;
    const rets = [];
    for (let i = 0; i < curve.length; i += 1) {
      const v = curve[i].equity;
      if (v > peak) peak = v;
      const dd = peak > 0 ? (v - peak) / peak : 0;
      if (dd < mdd) mdd = dd;
      if (i > 0 && curve[i - 1].equity > 0) rets.push((v - curve[i - 1].equity) / curve[i - 1].equity);
    }
    const mr = rets.length ? rets.reduce((a, b) => a + b, 0) / rets.length : 0;
    const sd = rets.length ? Math.sqrt(rets.reduce((a, b) => a + (b - mr) ** 2, 0) / rets.length) : 0;
    const sharpe = sd > 0 ? (mr / sd) * Math.sqrt(252) : 0;
    const wins = trades.filter((t) => t.netPnl > 0);
    const losses = trades.filter((t) => t.netPnl <= 0);
    const gp = wins.reduce((a, b) => a + b.netPnl, 0);
    const gl = losses.reduce((a, b) => a + Math.abs(b.netPnl), 0);
    return {
      symbol: st.symbol,
      barsCount: bars.length,
      startDate: curve.length ? curve[0].date : '',
      endDate: curve.length ? curve[curve.length - 1].date : '',
      initCap,
      finalEq,
      totalRet,
      mddPct: mdd * 100,
      sharpe,
      winRate: trades.length ? (wins.length / trades.length) * 100 : 0,
      profitFactor: gl > 0 ? gp / gl : (gp > 0 ? 99 : 0),
      totalFees,
      trades,
      curve,
    };
  }

  async function runPyodideBacktest() {
    readMetaFields();
    const pr = parseParamsSafe();
    if (!pr.ok) {
      setMsg(pr.error, 'error');
      renderPage();
      return;
    }
    if (typeof root.loadPyodideRuntime !== 'function') {
      setMsg('Pyodide 运行时加载器未就绪', 'error');
      renderPage();
      return;
    }
    st.btBusy = true;
    setMsg(`正在浏览器 Pyodide 中回测 ${st.symbol}（首次加载 numpy/pandas 约需 5-10 秒）...`, 'info');
    renderPage();

    try {
      const barsRes = await root.QuantApi.requestDetailed('GET', `/api/v1/market/bars?symbol=${encodeURIComponent(st.symbol)}&tf=1d&limit=750`);
      if (!barsRes.ok || !barsRes.data || !Array.isArray(barsRes.data.bars) || barsRes.data.bars.length < 20) {
        throw new Error(barsRes.error || `未能获取 ${st.symbol} 日线行情`);
      }
      const bars = barsRes.data.bars;
      const py = await root.loadPyodideRuntime();
      py.globals.set('sds_bars_json', JSON.stringify(bars));
      py.globals.set('sds_user_code', st.code);
      py.globals.set('sds_params_json', JSON.stringify(pr.value));

      const wrapper = `
import json, math
import numpy as np
import pandas as pd

_bars = json.loads(sds_bars_json)
_params = json.loads(sds_params_json)
_df = pd.DataFrame(_bars)
for lo, hi in [("open","Open"),("high","High"),("low","Low"),("close","Close"),("volume","Volume")]:
    if lo in _df.columns:
        _df[hi] = _df[lo]
_ns = {"pd": pd, "np": np}
exec(compile(sds_user_code, "<strategy>", "exec"), _ns, _ns)
if "generate_signals" not in _ns or not callable(_ns["generate_signals"]):
    raise ValueError("请定义 generate_signals(df, params=None)")
_raw = _ns["generate_signals"](_df.copy(), _params)
if isinstance(_raw, dict) and "signals" in _raw:
    _raw = _raw["signals"]
if hasattr(_raw, "tolist"):
    _seq = _raw.tolist()
else:
    _seq = list(_raw)
_out = []
for x in _seq:
    try:
        fv = float(x)
        if math.isnan(fv) or math.isinf(fv): _out.append(0)
        elif fv > 0: _out.append(1)
        elif fv < 0: _out.append(-1)
        else: _out.append(0)
    except Exception:
        _out.append(0)
json.dumps(_out)
`;
      const outJson = await py.runPythonAsync(wrapper);
      const signals = JSON.parse(outJson);
      if (signals.length !== bars.length) {
        throw new Error(`返回信号长度 (${signals.length}) 与 K 线长度 (${bars.length}) 不一致`);
      }
      st.btResult = simulateTargetPositions(bars, signals, Number(st.btCapital) || 100000, st.btFeePreset);
      st.btBusy = false;
      setMsg(`回测完成：${st.symbol} 共 ${bars.length} 根日K，模拟交易 ${st.btResult.trades.length} 笔，收益 ${fmtPct(st.btResult.totalRet)}`, 'ok');
      renderPage();
    } catch (err) {
      st.btBusy = false;
      setMsg(`Pyodide 回测失败：${err.message}`, 'error');
      renderPage();
    }
  }

  async function generateReview() {
    if (!root.QuantApi || !isLoggedIn()) {
      setMsg('请先登录后再生成策略复盘报告', 'error');
      renderPage();
      if (root.AuthModule) root.AuthModule.openModal('login');
      return;
    }
    const sel = document.getElementById('revStratSelect');
    const per = document.getElementById('revPeriodSelect');
    const sdEl = document.getElementById('revStartInput');
    const edEl = document.getElementById('revEndInput');
    if (sel) st.revStrategyId = sel.value;
    if (per) st.revPeriodType = per.value;
    if (sdEl) st.revStartDate = sdEl.value;
    if (edEl) st.revEndDate = edEl.value;

    st.busy = true;
    setMsg('正在聚合模拟盘成交、费率损耗与宏观波动率归因...', 'info');
    renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/reviews/generate', {
      strategy_id: st.revStrategyId,
      period_type: st.revPeriodType,
      start_date: st.revStartDate,
      end_date: st.revEndDate,
      save: true,
    });
    st.busy = false;
    if (!res.ok || !res.data || !res.data.review) {
      setMsg(res.error || '生成复盘报告失败', 'error');
      renderPage();
      return;
    }
    st.activeReview = res.data.review;
    st.revNotesDraft = st.activeReview.user_notes || '';
    await loadReviews();
    setMsg('复盘报告已生成并保存到 Neon Postgres', 'ok');
    renderPage();
  }

  function selectReview(revId) {
    const r = st.reviews.find((x) => Number(x.id) === Number(revId));
    if (!r) return;
    st.activeReview = r;
    st.revNotesDraft = r.user_notes || '';
    renderPage();
  }

  async function saveReviewNotes() {
    if (!st.activeReview || !isLoggedIn()) return;
    const ta = document.getElementById('revNotesTextarea');
    const txt = ta ? ta.value : st.revNotesDraft;
    st.revNotesDraft = txt;
    const res = await root.QuantApi.requestDetailed('PATCH', `/api/v1/reviews/${st.activeReview.id}`, { user_notes: txt });
    if (!res.ok || !res.data || !res.data.review) {
      setMsg(res.error || '保存笔记失败', 'error');
      renderPage();
      return;
    }
    st.activeReview = res.data.review;
    await loadReviews();
    setMsg('复盘反思笔记已保存', 'ok');
    renderPage();
  }

  async function deleteReview(revId) {
    if (!isLoggedIn()) return;
    const res = await root.QuantApi.requestDetailed('DELETE', `/api/v1/reviews/${revId}`);
    if (!res.ok) return;
    if (st.activeReview && Number(st.activeReview.id) === Number(revId)) {
      st.activeReview = null;
      st.revNotesDraft = '';
    }
    await loadReviews();
    setMsg('已删除该条复盘记录', 'ok');
    renderPage();
  }

  function renderCurveSvg(curve) {
    if (!curve || curve.length < 2) return '';
    const w = 680;
    const h = 165;
    const padL = 62;
    const padR = 14;
    const padT = 14;
    const padB = 24;
    const vals = curve.map((p) => Number(p.equity || 0));
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    if (Math.abs(maxV - minV) < 1) { minV -= 100; maxV += 100; }
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const xOf = (i) => padL + (i / (curve.length - 1)) * iw;
    const yOf = (v) => padT + ih - ((v - minV) / (maxV - minV)) * ih;
    const d = curve.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(p.equity).toFixed(1)}`).join(' ');
    return `
      <svg viewBox="0 0 ${w} ${h}" class="pt-equity-svg">
        <line x1="${padL}" y1="${padT + ih}" x2="${w - padR}" y2="${padT + ih}" stroke="rgba(255,255,255,0.12)" />
        <text x="${padL - 8}" y="${padT + 6}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtUsd(maxV, 0))}</text>
        <text x="${padL - 8}" y="${padT + ih}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtUsd(minV, 0))}</text>
        <text x="${padL}" y="${h - 6}" fill="#94a3b8" font-size="10">${esc(curve[0].date)}</text>
        <text x="${w - padR}" y="${h - 6}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(curve[curve.length - 1].date)}</text>
        <path d="${d}" fill="none" stroke="#00f5d4" stroke-width="2" />
      </svg>
    `;
  }

  function mountCodeMirror() {
    cmInstance = null;
    const ta = document.getElementById('ideCodeTextarea');
    if (!ta) return;
    if (typeof root.CodeMirror === 'function') {
      cmInstance = root.CodeMirror.fromTextArea(ta, {
        mode: 'python',
        theme: 'material-darker',
        lineNumbers: true,
        indentUnit: 4,
        tabSize: 4,
        lineWrapping: false,
      });
      cmInstance.setSize('100%', '260px');
      cmInstance.on('change', () => {
        st.code = cmInstance.getValue();
      });
    }
  }

  function renderIdeTab() {
    const val = st.validation;
    let valHtml = '';
    if (val) {
      if (val.ok) {
        const sc = val.signal_counts || {};
        valHtml = `
          <div class="ide-val ok">
            <strong><i class="fas fa-check-circle"></i> AST 安全检查与 30 根 K 线冒烟测试通过</strong>
            <span>入口 <code>${esc(val.entrypoint)}</code> · 耗时 ${Number(val.runtime_ms || 0).toFixed(1)} ms · 多 ${sc.buy || 0} / 空 ${sc.sell || 0} / 平 ${sc.flat || 0}</span>
          </div>
        `;
      } else {
        const errs = (val.errors || []).map((e) => `<li>${e.line ? `<strong>第 ${e.line} 行</strong> ` : ''}${esc(e.message)}</li>`).join('');
        valHtml = `<div class="ide-val err"><strong><i class="fas fa-shield-alt"></i> 校验失败 (${esc(val.stage)})</strong><ul>${errs}</ul></div>`;
      }
    }

    const bt = st.btResult;
    const btHtml = bt ? `
      <div class="ide-bt-panel">
        <div class="ide-bt-kpis">
          <div class="pt-kpi"><div class="k-label">回测收益 (${esc(bt.symbol)})</div><div class="k-val mono ${pnlCls(bt.totalRet)}">${fmtPct(bt.totalRet)}</div><div class="k-sub">${esc(bt.startDate)} ~ ${esc(bt.endDate)}</div></div>
          <div class="pt-kpi"><div class="k-label">夏普比率</div><div class="k-val mono">${bt.sharpe.toFixed(2)}</div><div class="k-sub">最大回撤 ${bt.mddPct.toFixed(2)}%</div></div>
          <div class="pt-kpi"><div class="k-label">胜率 / 盈亏比</div><div class="k-val mono">${bt.winRate.toFixed(1)}%</div><div class="k-sub">PF ${bt.profitFactor.toFixed(2)}</div></div>
          <div class="pt-kpi"><div class="k-label">模拟交易 / 费用</div><div class="k-val mono">${bt.trades.length} 笔</div><div class="k-sub">费 ${fmtUsd(bt.totalFees)}</div></div>
        </div>
        ${renderCurveSvg(bt.curve)}
      </div>
    ` : '';

    return `
      <div class="ide-layout">
        <aside class="ide-rail">
          <div class="ide-rail-head">
            <span>示例模板</span>
            <button type="button" class="pt-mini-btn" onclick="window.StrategyIdeModule.newBlankStrategy()">+ 新建</button>
          </div>
          <div class="ide-list">
            ${st.templates.map((t) => `<button type="button" class="ide-item" onclick="window.StrategyIdeModule.loadTemplate('${esc(t.id)}')"><strong>${esc(t.name)}</strong><span>${esc(t.slug)}</span></button>`).join('') || '<div class="muted" style="font-size:11px;">加载中...</div>'}
          </div>
          <div class="ide-rail-head" style="margin-top:10px;">
            <span>我的云端策略 (${st.strategies.length})</span>
          </div>
          <div class="ide-list">
            ${isLoggedIn()
              ? (st.strategies.map((s) => `
                  <div class="ide-saved-row ${Number(st.selectedStrategyId) === Number(s.id) ? 'active' : ''}">
                    <button type="button" class="ide-saved-btn" onclick="window.StrategyIdeModule.selectSavedStrategy(${Number(s.id)})">
                      <strong>${esc(s.name)} <em class="ide-ver">v${s.version}</em></strong>
                      <span>${esc(s.slug)} · ${Number(s.last_smoke_ms || 0).toFixed(0)}ms</span>
                    </button>
                    <button type="button" class="ide-del-btn" title="删除" onclick="window.StrategyIdeModule.deleteStrategy(${Number(s.id)})">&times;</button>
                  </div>
                `).join('') || '<div class="muted" style="font-size:11px;">暂无已保存策略，编译通过后点击保存。</div>')
              : '<div class="muted" style="font-size:11px;">登录后可持久保存个人策略版本。</div>'}
          </div>
          ${st.versions.length > 0 ? `
            <div class="ide-rail-head" style="margin-top:10px;"><span>历史版本</span></div>
            <div class="ide-ver-list">
              ${st.versions.map((v) => `<button type="button" class="pt-chip" onclick="window.StrategyIdeModule.restoreVersion(${Number(v.version)})" title="${esc(v.commit_note || '')}">v${v.version}</button>`).join('')}
            </div>
          ` : ''}
        </aside>

        <section class="ide-main">
          <div class="ide-meta-grid">
            <label>策略名称<input id="ideNameInput" type="text" maxlength="80" value="${esc(st.name)}" /></label>
            <label>策略标识 (strategy_id)<input id="ideSlugInput" type="text" maxlength="50" value="${esc(st.slug)}" ${st.selectedStrategyId ? 'disabled' : ''} /></label>
            <label>默认参数 (JSON)<input id="ideParamsInput" type="text" value="${esc(st.paramsText)}" /></label>
            <label>版本备注<input id="ideCommitInput" type="text" maxlength="160" placeholder="例如：优化均线周期" value="${esc(st.commitNote)}" /></label>
          </div>
          <label class="ide-desc-label">简介<input id="ideDescInput" type="text" maxlength="400" value="${esc(st.description)}" /></label>

          <div class="ide-editor-wrap">
            <textarea id="ideCodeTextarea" class="ide-textarea">${esc(st.code)}</textarea>
          </div>

          <div class="ide-toolbar">
            <div class="ide-toolbar-left">
              <button type="button" class="pt-btn ghost" ${st.busy ? 'disabled' : ''} onclick="window.StrategyIdeModule.validateCode()"><i class="fas fa-shield-alt"></i> 编译与冒烟校验</button>
              <button type="button" class="pt-btn ok" ${st.busy ? 'disabled' : ''} onclick="window.StrategyIdeModule.saveStrategy()"><i class="fas fa-cloud-upload-alt"></i> 保存策略到云端</button>
              <button type="button" class="pt-btn ghost" onclick="window.StrategyIdeModule.bindToPaper()"><i class="fas fa-link"></i> 绑定到模拟盘</button>
            </div>
            <div class="ide-toolbar-right">
              <select class="ide-select" onchange="window.StrategyIdeModule.onBtFeeChange(this.value)">
                <option value="ibkr_tiered" ${st.btFeePreset === 'ibkr_tiered' ? 'selected' : ''}>IBKR 阶梯费率</option>
                <option value="ibkr_fixed" ${st.btFeePreset === 'ibkr_fixed' ? 'selected' : ''}>IBKR 固定费率</option>
                <option value="zero_commission" ${st.btFeePreset === 'zero_commission' ? 'selected' : ''}>零佣金+滑点</option>
              </select>
              <button type="button" class="pt-btn warn" ${st.btBusy ? 'disabled' : ''} onclick="window.StrategyIdeModule.runPyodideBacktest()"><i class="fas fa-play"></i> ${st.btBusy ? '回测中...' : `Pyodide 回测 (${esc(st.symbol)})`}</button>
            </div>
          </div>

          ${valHtml}
          ${btHtml}
          <div id="labConsole" class="ide-console">安全提示：云端保存前执行 AST 白名单与无密钥隔离子进程校验；回测完全在浏览器 Pyodide 中运行，不触及服务端密钥与数据库。</div>
        </section>
      </div>
    `;
  }

  function renderReviewsTab() {
    if (!isLoggedIn()) {
      return `
        <div class="pt-gate-card" style="margin:24px auto;">
          <h3>登录后查看策略周度与自定义周期复盘</h3>
          <p>自动聚合你的模拟盘成交、佣金与监管费损耗、滑点以及 VIX 波动率环境归因，并持久化保存个人复盘笔记。</p>
          <button type="button" class="pt-btn ok" onclick="window.AuthModule && window.AuthModule.openModal('login')">立即登录</button>
        </div>
      `;
    }
    const slugOpts = ['all', 'manual', ...new Set(st.strategies.map((s) => s.slug))];
    const r = st.activeReview;
    const m = (r && r.metrics) || {};
    const buckets = (r && r.regime && r.regime.buckets) || [];
    const findings = (r && r.findings) || [];

    return `
      <div class="rev-controls">
        <label>策略筛选
          <select id="revStratSelect">
            ${slugOpts.map((k) => `<option value="${esc(k)}" ${st.revStrategyId === k ? 'selected' : ''}>${k === 'all' ? '全部策略 (all)' : esc(k)}</option>`).join('')}
          </select>
        </label>
        <label>周期类型
          <select id="revPeriodSelect" onchange="window.StrategyIdeModule.onPeriodChange(this.value)">
            <option value="weekly" ${st.revPeriodType === 'weekly' ? 'selected' : ''}>周度复盘 (近 7 天)</option>
            <option value="monthly" ${st.revPeriodType === 'monthly' ? 'selected' : ''}>月度复盘 (近 30 天)</option>
            <option value="custom" ${st.revPeriodType === 'custom' ? 'selected' : ''}>自定义区间</option>
          </select>
        </label>
        <label>开始日期<input id="revStartInput" type="date" value="${esc(st.revStartDate)}" /></label>
        <label>结束日期<input id="revEndInput" type="date" value="${esc(st.revEndDate)}" /></label>
        <button type="button" class="pt-btn ok" ${st.busy ? 'disabled' : ''} onclick="window.StrategyIdeModule.generateReview()">生成并保存复盘</button>
      </div>

      <div class="rev-layout">
        <aside class="rev-history">
          <h4>历史复盘 (${st.reviews.length})</h4>
          ${st.reviews.map((item) => `
            <div class="ide-saved-row ${r && Number(r.id) === Number(item.id) ? 'active' : ''}">
              <button type="button" class="ide-saved-btn" onclick="window.StrategyIdeModule.selectReview(${Number(item.id)})">
                <strong>${esc(item.strategy_id)} · ${esc(item.period_type)}</strong>
                <span>${esc(item.start_date)} ~ ${esc(item.end_date)}</span>
              </button>
              <button type="button" class="ide-del-btn" onclick="window.StrategyIdeModule.deleteReview(${Number(item.id)})">&times;</button>
            </div>
          `).join('') || '<div class="muted" style="font-size:11.5px;">暂无复盘记录，点击上方按钮生成。</div>'}
        </aside>

        <section class="rev-detail">
          ${!r ? '<div class="pt-empty">选择左侧历史复盘，或点击「生成并保存复盘」创建最新报告。</div>' : `
            <div class="pt-kpi-grid">
              <div class="pt-kpi"><div class="k-label">已实现净盈亏</div><div class="k-val mono ${pnlCls(m.realized_pnl_net)}">${fmtSignedUsd(m.realized_pnl_net)}</div><div class="k-sub">毛盈亏 ${fmtSignedUsd(m.realized_pnl_gross)}</div></div>
              <div class="pt-kpi"><div class="k-label">胜率 / 盈亏比</div><div class="k-val mono">${Number(m.win_rate_pct || 0).toFixed(1)}%</div><div class="k-sub">PF ${Number(m.profit_factor || 0).toFixed(2)}</div></div>
              <div class="pt-kpi"><div class="k-label">成交笔数 / 换手</div><div class="k-val mono">${m.fills_count || 0} 笔</div><div class="k-sub">换手 ${fmtUsd(m.turnover_notional, 0)}</div></div>
              <div class="pt-kpi"><div class="k-label">总费息与滑点</div><div class="k-val mono">${fmtUsd(Number(m.total_fees || 0) + Number(m.total_slippage || 0))}</div><div class="k-sub">${Number(m.total_cost_bps || 0).toFixed(2)} bps</div></div>
              <div class="pt-kpi"><div class="k-label">夏普 / 索提诺</div><div class="k-val mono">${Number(m.sharpe || 0).toFixed(2)} / ${Number(m.sortino || 0).toFixed(2)}</div><div class="k-sub">回撤 ${Number(m.max_drawdown_pct || 0).toFixed(2)}%</div></div>
              <div class="pt-kpi"><div class="k-label">T+0 日内次数</div><div class="k-val mono">${m.day_trades_count || 0}</div><div class="k-sub">涉及 ${(m.symbols_traded || []).length} 只标的</div></div>
            </div>

            <div class="rev-card">
              <h4>得失诊断</h4>
              <ul class="rev-findings">
                ${findings.map((f) => `<li class="${esc(f.level)}"><strong>${esc(f.title)}</strong>：${esc(f.detail)}</li>`).join('')}
              </ul>
            </div>

            <div class="rev-card">
              <h4>VIX 波动率环境归因</h4>
              <div class="pt-table-wrap">
                <table class="pt-table">
                  <thead><tr><th>波动率环境</th><th>成交笔数</th><th>平仓样本</th><th>胜率</th><th>净盈亏</th></tr></thead>
                  <tbody>
                    ${buckets.map((b) => `<tr><td>${esc(b.label)}</td><td class="mono">${b.fills}</td><td class="mono">${b.closed}</td><td class="mono">${Number(b.win_rate_pct || 0).toFixed(1)}%</td><td class="mono ${pnlCls(b.net_pnl)}">${fmtSignedUsd(b.net_pnl)}</td></tr>`).join('') || '<tr><td colspan="5" class="muted">本周期无成交归因数据</td></tr>'}
                  </tbody>
                </table>
              </div>
            </div>

            <div class="rev-card">
              <div class="ide-rail-head"><h4>个人复盘反思笔记</h4><button type="button" class="pt-btn ok" onclick="window.StrategyIdeModule.saveReviewNotes()">保存笔记</button></div>
              <textarea id="revNotesTextarea" class="rev-notes" placeholder="记录本期策略执行纪律、参数调整想法与下周观察重点...">${esc(st.revNotesDraft)}</textarea>
            </div>
          `}
        </section>
      </div>
    `;
  }

  function renderPage() {
    const container = document.getElementById('tabLab');
    if (!container) return;
    if (!st.revStartDate) st.revStartDate = todayIso(-7);
    if (!st.revEndDate) st.revEndDate = todayIso(0);

    const msgHtml = st.msg ? `<div class="pt-msg ${st.msgType}">${esc(st.msg)}</div>` : '';
    container.innerHTML = `
      <div class="ide-page">
        <div class="pt-header-row">
          <h2>
            <button type="button" class="btn btn-sm btn-outline" style="margin-right:10px;" onclick="switchMainTab('chart')">
              <i class="fas fa-arrow-left"></i> 返回图表
            </button>
            <i class="fab fa-python"></i> 策略实验室 · Python IDE 与周期复盘
          </h2>
          <div class="pt-subtabs" style="border:none;padding:0;margin:0;">
            <button type="button" class="pt-subtab ${st.subTab === 'ide' ? 'active' : ''}" onclick="window.StrategyIdeModule.switchSubTab('ide')">Python 策略 IDE & 回测</button>
            <button type="button" class="pt-subtab ${st.subTab === 'reviews' ? 'active' : ''}" onclick="window.StrategyIdeModule.switchSubTab('reviews')">策略周度 / 自定义复盘</button>
          </div>
        </div>
        ${msgHtml}
        ${st.subTab === 'ide' ? renderIdeTab() : renderReviewsTab()}
      </div>
    `;
    if (st.subTab === 'ide') mountCodeMirror();
  }

  function onBtFeeChange(val) {
    st.btFeePreset = val;
  }

  function onPeriodChange(val) {
    st.revPeriodType = val;
    if (val === 'weekly') { st.revStartDate = todayIso(-7); st.revEndDate = todayIso(0); }
    else if (val === 'monthly') { st.revStartDate = todayIso(-30); st.revEndDate = todayIso(0); }
    renderPage();
  }

  function init() {
    if (root.AuthModule && typeof root.AuthModule.onAuthChange === 'function') {
      root.AuthModule.onAuthChange(() => {
        if (isLoggedIn()) {
          Promise.all([loadUserStrategies(), loadReviews()]).then(renderPage);
        } else {
          st.strategies = [];
          st.reviews = [];
          st.activeReview = null;
          st.selectedStrategyId = null;
          st.versions = [];
          renderPage();
        }
      });
    }
    ensureTemplates().then(renderPage);
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }

  root.StrategyIdeModule = {
    renderPage,
    ensureSymbolSynced,
    setActiveSymbol,
    switchSubTab,
    loadTemplate,
    selectSavedStrategy,
    newBlankStrategy,
    restoreVersion,
    validateCode,
    saveStrategy,
    deleteStrategy,
    bindToPaper,
    runPyodideBacktest,
    onBtFeeChange,
    onPeriodChange,
    generateReview,
    selectReview,
    saveReviewNotes,
    deleteReview,
  };
})(typeof window !== 'undefined' ? window : globalThis);
