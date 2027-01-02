// ============================================================
//  Options, Macro, PIT Fundamentals & Data Quality Dashboard
// ============================================================
(function (root) {
  'use strict';

  const runtime = {
    symbol: 'AAPL',
    lastUsSymbol: 'AAPL',
    nonOptionNotice: '',
    loading: false,
    quality: null,
    macro: null,
    optOverview: null,
    optSummary: null,
    optChain: null,
    optFlow: [],
    pitData: null,
    panelMeta: null,
    factorIc: null,
    shortData: null,
    insiderData: null,
    orderflowData: null,
    chainExp: 'ALL',
    chainType: 'all',
    chainMoneyness: 'all',
    chainMinOi: 0,
    strikeChartMetric: 'oi', // 'oi' | 'book' | 'vol'
    selectedContract: '',
    payoffSide: 'buy', // 'buy' | 'sell'
    payoffQty: 1,
    flowDirectionalOnly: true,
    flowType: 'all',
    lastLoadedSym: '',
    lastOverviewTs: 0,
    detailReqSeq: 0,
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtNum(v, nd = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    return Number(v).toFixed(nd);
  }

  function fmtInt(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    return Math.round(Number(v)).toLocaleString('en-US');
  }

  function fmtCompactUsd(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    const n = Number(v);
    const abs = Math.abs(n);
    const sign = n < 0 ? '-' : (n > 0 ? '+' : '');
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
    return `${sign}$${abs.toFixed(0)}`;
  }

  function fmtUnsignedUsd(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    const abs = Math.abs(Number(v));
    if (abs >= 1e9) return `$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `$${(abs / 1e3).toFixed(1)}K`;
    return `$${abs.toFixed(0)}`;
  }

  function normCdf(x) {
    const sign = x < 0 ? -1 : 1;
    const ax = Math.abs(x) / Math.SQRT2;
    const t = 1.0 / (1.0 + 0.3275911 * ax);
    const y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
    return 0.5 * (1.0 + sign * y);
  }

  function bsTheoPrice(spot, strike, tYears, r, iv, optType) {
    if (spot <= 0 || strike <= 0 || tYears <= 0 || iv <= 0.001) {
      return optType === 'call' ? Math.max(0, spot - strike) : Math.max(0, strike - spot);
    }
    const sqrtT = Math.sqrt(tYears);
    const d1 = (Math.log(spot / strike) + (r + 0.5 * iv * iv) * tYears) / (iv * sqrtT);
    const d2 = d1 - iv * sqrtT;
    const disc = Math.exp(-r * tYears);
    if (optType === 'call') {
      return Math.max(0, spot * normCdf(d1) - strike * disc * normCdf(d2));
    }
    return Math.max(0, strike * disc * normCdf(-d2) - spot * normCdf(-d1));
  }

  function getRiskFreeRate() {
    const dgs3 = runtime.macro && runtime.macro.latest && runtime.macro.latest.series && runtime.macro.latest.series.DGS3MO;
    if (dgs3 && Number.isFinite(Number(dgs3.latest_value))) {
      return Math.max(0, Math.min(0.2, Number(dgs3.latest_value) / 100));
    }
    return 0.045;
  }

  function getOptionPrice(contract, side) {
    const bid = Number(contract.bid || 0);
    const ask = Number(contract.ask || 0);
    const mid = Number(contract.mid || 0);
    const last = Number(contract.last_price || 0);
    if (side === 'buy') {
      if (ask > 0) return ask;
      if (mid > 0) return mid;
      if (last > 0) return last;
      return bid > 0 ? bid : 0;
    }
    if (bid > 0) return bid;
    if (mid > 0) return mid;
    if (last > 0) return last;
    return ask > 0 ? ask : 0;
  }

  function classifyMoneyness(contract, spot) {
    const k = Number(contract.strike || 0);
    const isCall = contract.option_type === 'call';
    if (!spot || spot <= 0 || !k) {
      return { code: 'OTM', label: '未知', cls: 'otm', distPct: 0, intrinsic: 0, timeValue: 0 };
    }
    const rawDiffPct = ((k - spot) / spot) * 100;
    const intrinsic = isCall ? Math.max(0, spot - k) : Math.max(0, k - spot);
    const refPx = Number(contract.mid || 0) > 0 ? Number(contract.mid) : Number(contract.last_price || 0);
    const timeValue = Math.max(0, refPx - intrinsic);
    if (Math.abs(rawDiffPct) <= 2.0) {
      return { code: 'ATM', label: '平值 ATM', cls: 'atm', distPct: rawDiffPct, intrinsic, timeValue };
    }
    const isItm = isCall ? (spot > k) : (spot < k);
    return isItm
      ? { code: 'ITM', label: '价内 ITM', cls: 'itm', distPct: rawDiffPct, intrinsic, timeValue }
      : { code: 'OTM', label: '价外 OTM', cls: 'otm', distPct: rawDiffPct, intrinsic, timeValue };
  }

  function computeContractAnalysis(contract, spot, side, qty) {
    const safeQty = Math.max(1, Math.round(Number(qty) || 1));
    const mult = 100 * safeQty;
    const isCall = contract.option_type === 'call';
    const isBuy = side === 'buy';
    const k = Number(contract.strike || 0);
    const s0 = spot && spot > 0 ? Number(spot) : Number(contract.spot || k);
    const entry = getOptionPrice(contract, side);
    const premiumTotal = entry * mult;
    const breakeven = isCall ? (k + entry) : Math.max(0, k - entry);
    const beDistPct = s0 > 0 ? ((breakeven / s0 - 1) * 100) : 0;
    const m = classifyMoneyness(contract, s0);

    let maxLossUsd = null;
    let maxLossLabel = '';
    let maxGainUsd = null;
    let maxGainLabel = '';
    if (isBuy) {
      maxLossUsd = premiumTotal;
      maxLossLabel = `-${fmtUnsignedUsd(premiumTotal)}`;
      if (isCall) {
        maxGainLabel = '理论无限（随股价上涨）';
      } else {
        maxGainUsd = Math.max(0, (k - entry) * mult);
        maxGainLabel = `+${fmtUnsignedUsd(maxGainUsd)}`;
      }
    } else {
      maxGainUsd = premiumTotal;
      maxGainLabel = `+${fmtUnsignedUsd(premiumTotal)}`;
      if (isCall) {
        maxLossLabel = '理论无限（裸卖看涨风险极高）';
      } else {
        maxLossUsd = Math.max(0, (k - entry) * mult);
        maxLossLabel = `-${fmtUnsignedUsd(maxLossUsd)}`;
      }
    }

    const deltaAbs = contract.delta != null ? Math.abs(Number(contract.delta)) : null;
    const itmProbPct = deltaAbs != null ? (deltaAbs * 100) : null;
    const dailyThetaUsd = contract.theta != null ? (Number(contract.theta) * mult * (isBuy ? 1 : -1)) : null;

    // X-axis range covering Spot, Strike, Breakeven comfortably
    const spanBase = Math.max(Math.abs(s0 - k), Math.abs(breakeven - s0), s0 * 0.14, entry * 2.5, 2);
    const pMin = Math.max(0.01, Math.min(s0, k, breakeven) - spanBase * 0.7);
    const pMax = Math.max(s0, k, breakeven) + spanBase * 0.7;
    const steps = 90;
    const dte = Math.max(0, Number(contract.dte || 0));
    const iv = Number(contract.iv || 0);
    const r = getRiskFreeRate();
    const expiryPts = [];
    const t0Pts = [];
    for (let i = 0; i <= steps; i++) {
      const px = pMin + ((pMax - pMin) * i) / steps;
      const intr = isCall ? Math.max(0, px - k) : Math.max(0, k - px);
      const pnl = (isBuy ? (intr - entry) : (entry - intr)) * mult;
      expiryPts.push({ price: px, pnl });
      if (iv > 0.001 && dte >= 1) {
        const theo = bsTheoPrice(px, k, dte / 365.0, r, iv, contract.option_type);
        const t0Pnl = (isBuy ? (theo - entry) : (entry - theo)) * mult;
        t0Pts.push({ price: px, pnl: t0Pnl });
      }
    }

    return {
      qty: safeQty,
      side,
      isCall,
      isBuy,
      spot: s0,
      strike: k,
      entry,
      premiumTotal,
      breakeven,
      beDistPct,
      maxLossUsd,
      maxLossLabel,
      maxGainUsd,
      maxGainLabel,
      itmProbPct,
      dailyThetaUsd,
      moneyness: m,
      pMin,
      pMax,
      expiryPts,
      t0Pts,
    };
  }

  function isUsOptionable(sym) {
    if (!sym) return false;
    const s = String(sym).toUpperCase();
    if (s.endsWith('.SS') || s.endsWith('.SZ') || s.includes('-')) return false;
    return true;
  }

  function getOptionableSymbols() {
    if (runtime.optOverview && runtime.optOverview.symbols) {
      return Object.keys(runtime.optOverview.symbols).sort();
    }
    const cfg = root.APP_CONFIG || {};
    return Array.from(new Set([...(cfg.stocks || []), ...(cfg.etfs || [])])).sort();
  }

  function pickDefaultContract(contracts, spot) {
    if (!Array.isArray(contracts) || !contracts.length) return '';
    if (runtime.selectedContract && contracts.some((c) => c.contract_symbol === runtime.selectedContract)) {
      return runtime.selectedContract;
    }
    const s0 = Number(spot || 0);
    const pool = contracts.filter((c) => (Number(c.open_interest || 0) > 0 || Number(c.volume || 0) > 0) && Number(c.dte || 0) >= 7 && Number(c.dte || 0) <= 60);
    const src = pool.length ? pool : contracts;
    const ranked = src.slice().sort((a, b) => {
      const distA = s0 > 0 ? Math.abs(Number(a.strike) - s0) / s0 : 0;
      const distB = s0 > 0 ? Math.abs(Number(b.strike) - s0) / s0 : 0;
      const liqA = Math.log10(Number(a.open_interest || 0) + Number(a.volume || 0) + 10);
      const liqB = Math.log10(Number(b.open_interest || 0) + Number(b.volume || 0) + 10);
      const scoreA = liqA - distA * 18 + (a.option_type === 'call' ? 0.2 : 0);
      const scoreB = liqB - distB * 18 + (b.option_type === 'call' ? 0.2 : 0);
      return scoreB - scoreA;
    });
    return ranked[0] ? ranked[0].contract_symbol : '';
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    if (isUsOptionable(sym)) {
      runtime.symbol = sym.toUpperCase();
      runtime.lastUsSymbol = runtime.symbol;
      runtime.nonOptionNotice = '';
    } else {
      runtime.symbol = runtime.lastUsSymbol || 'AAPL';
      runtime.nonOptionNotice = `当前主图 ${sym} 无美股期权，已展示 ${runtime.symbol}（可在下拉框切换任意美股/ETF）。`;
    }
    const tab = typeof document !== 'undefined' ? document.getElementById('tabOptions') : null;
    if (tab && tab.style.display !== 'none' && runtime.symbol !== runtime.lastLoadedSym) {
      runtime.chainExp = 'ALL';
      runtime.selectedContract = '';
      if (root.OptionsStrategyModule && typeof root.OptionsStrategyModule.onSymbolChanged === 'function') {
        root.OptionsStrategyModule.onSymbolChanged(runtime.symbol);
      }
      refreshSymbolView(runtime.symbol);
    }
  }

  async function refreshSymbolView(sym) {
    if (!sym) return;
    const mySeq = ++runtime.detailReqSeq;
    runtime.loading = true;
    renderPage();
    await loadSymbolDetails(sym, mySeq);
    if (mySeq !== runtime.detailReqSeq) return;
    runtime.loading = false;
    renderPage();
  }

  function ensureSymbolSynced(sym) {
    setActiveSymbol(sym);
    renderPage();
    loadAll(false);
  }

  async function apiGet(path) {
    if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
      return root.QuantApi.getJson(path, { timeoutMs: 25000 });
    }
    return null;
  }

  async function loadAll(force) {
    const now = Date.now();
    const needOverview = force || !runtime.quality || (now - runtime.lastOverviewTs > 60000);
    runtime.loading = true;
    renderPage();

    const tasks = [];
    if (needOverview) {
      tasks.push(
        apiGet('/api/v1/data/quality').then((d) => { if (d) runtime.quality = d; }),
        apiGet('/api/v1/macro/series?ids=VIXCLS,DGS10,DGS2,T10Y2Y,BAMLH0A0HYM2,DTWEXBGS&start=2026-01-01&include_breadth=true').then((d) => { if (d) runtime.macro = d; }),
        apiGet('/api/v1/options/summary').then((d) => { if (d) runtime.optOverview = d; }),
        apiGet('/api/v1/research/factor-ic').then((d) => { if (d) runtime.factorIc = d; }),
        loadFlowOnly(),
      );
      runtime.lastOverviewTs = now;
    }
    await Promise.all(tasks);

    const avail = getOptionableSymbols();
    if (avail.length > 0 && !avail.includes(runtime.symbol)) {
      runtime.symbol = avail.includes('AAPL') ? 'AAPL' : avail[0];
      runtime.lastUsSymbol = runtime.symbol;
    }
    await loadSymbolDetails(runtime.symbol);
    runtime.loading = false;
    renderPage();
  }

  async function loadFlowOnly() {
    const dir = runtime.flowDirectionalOnly ? 'true' : 'false';
    const tp = runtime.flowType !== 'all' ? `&option_type=${encodeURIComponent(runtime.flowType)}` : '';
    const d = await apiGet(`/api/v1/options/flow?directional_only=${dir}${tp}&limit=80`);
    if (d && Array.isArray(d.flow)) {
      runtime.optFlow = d.flow;
    }
  }

  async function loadSymbolDetails(sym, reqSeq) {
    if (!sym) return;
    const seq = typeof reqSeq === 'number' ? reqSeq : ++runtime.detailReqSeq;
    runtime.lastLoadedSym = sym;
    const [sumRes, chainRes, pitRes, panelRes, shortRes, insRes, ofRes] = await Promise.all([
      apiGet(`/api/v1/options/summary?symbol=${encodeURIComponent(sym)}`),
      apiGet(`/api/v1/options/chain?symbol=${encodeURIComponent(sym)}&limit=1500`),
      apiGet(`/api/v1/fundamentals/pit?symbol=${encodeURIComponent(sym)}`),
      apiGet(`/api/v1/features/panel?symbol=${encodeURIComponent(sym)}&start=2025-01-01&limit=10`),
      apiGet(`/api/v1/market/short-volume?symbol=${encodeURIComponent(sym)}&limit=30`),
      apiGet(`/api/v1/fundamentals/insiders?symbol=${encodeURIComponent(sym)}&limit=20`),
      apiGet(`/api/v1/market/orderflow?symbol=${encodeURIComponent(sym)}&limit=30`),
    ]);
    if (seq !== runtime.detailReqSeq) return;
    runtime.optSummary = sumRes ? sumRes.latest : ((runtime.optOverview && runtime.optOverview.symbols) ? runtime.optOverview.symbols[sym] : null);
    runtime.optChain = chainRes || null;
    runtime.pitData = pitRes || null;
    runtime.shortData = shortRes || null;
    runtime.insiderData = insRes || null;
    runtime.orderflowData = ofRes || null;
    if (panelRes && panelRes.meta) runtime.panelMeta = panelRes.meta;
    const spot = runtime.optSummary ? runtime.optSummary.spot : 0;
    const cList = (runtime.optChain && Array.isArray(runtime.optChain.contracts)) ? runtime.optChain.contracts : [];
    runtime.selectedContract = pickDefaultContract(cList, spot);
  }

  async function selectOptionSymbol(sym) {
    if (!sym) return;
    const target = sym.toUpperCase();
    runtime.symbol = target;
    runtime.lastUsSymbol = target;
    runtime.nonOptionNotice = '';
    runtime.chainExp = 'ALL';
    runtime.selectedContract = '';
    if (root.OptionsStrategyModule && typeof root.OptionsStrategyModule.onSymbolChanged === 'function') {
      root.OptionsStrategyModule.onSymbolChanged(target);
    }
    if (typeof root.onSelectSymbol === 'function' && String(root.currentSymbol || '').toUpperCase() !== target) {
      runtime.lastLoadedSym = '';
      root.onSelectSymbol(target);
      return;
    }
    await refreshSymbolView(target);
  }

  function selectContract(contractSymbol) {
    if (!contractSymbol) return;
    runtime.selectedContract = contractSymbol;
    renderPage();
    setTimeout(() => {
      const el = document.getElementById('omPayoffInspector');
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    }, 30);
  }

  function setPayoffSide(side) {
    runtime.payoffSide = side === 'sell' ? 'sell' : 'buy';
    renderPage();
  }

  function setPayoffQty(val) {
    runtime.payoffQty = Math.max(1, Math.min(500, Math.round(Number(val) || 1)));
    renderPage();
  }

  function setStrikeChartMetric(metric) {
    runtime.strikeChartMetric = (metric === 'book' || metric === 'vol') ? metric : 'oi';
    renderPage();
  }

  async function toggleFlowDirectional(checked) {
    runtime.flowDirectionalOnly = Boolean(checked);
    await loadFlowOnly();
    renderPage();
  }

  async function setFlowType(val) {
    runtime.flowType = val || 'all';
    await loadFlowOnly();
    renderPage();
  }

  function setChainExp(val) {
    runtime.chainExp = val || 'ALL';
    renderPage();
  }

  function setChainType(val) {
    runtime.chainType = val || 'all';
    renderPage();
  }

  function setChainMoneyness(val) {
    runtime.chainMoneyness = val || 'all';
    renderPage();
  }

  function setChainMinOi(val) {
    runtime.chainMinOi = Math.max(0, Number(val) || 0);
    renderPage();
  }

  async function exportPanelCsv() {
    const sym = runtime.symbol || 'AAPL';
    const btn = document.getElementById('omExportBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> 导出中...';
    }
    try {
      const res = await apiGet(`/api/v1/features/panel?symbol=${encodeURIComponent(sym)}&start=2020-01-01&limit=2000`);
      const rows = (res && res.rows) || [];
      if (!rows.length) {
        alert(`暂无 ${sym} 的回归面板数据`);
        return;
      }
      const cols = Object.keys(rows[0]);
      const lines = [cols.join(',')];
      rows.forEach((r) => {
        lines.push(cols.map((c) => {
          const v = r[c];
          if (v === null || v === undefined) return '';
          const s = String(v);
          return s.includes(',') ? `"${s.replace(/"/g, '""')}"` : s;
        }).join(','));
      });
      const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${sym}_daily_panel.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-download"></i> 导出回归面板 CSV';
      }
    }
  }

  function renderOrderBookStrip(contracts) {
    let callOi = 0, putOi = 0, callBid = 0, callAsk = 0, putBid = 0, putAsk = 0, callVol = 0, putVol = 0, trades = 0;
    contracts.forEach((c) => {
      if (runtime.chainExp !== 'ALL' && c.expiration !== runtime.chainExp) return;
      const oi = Number(c.open_interest || 0);
      const vol = Number(c.volume || 0);
      const bs = Number(c.bid_size || 0);
      const as = Number(c.ask_size || 0);
      trades += Number(c.trade_count || 0);
      if (c.option_type === 'call') {
        callOi += oi;
        callVol += vol;
        callBid += bs;
        callAsk += as;
      } else {
        putOi += oi;
        putVol += vol;
        putBid += bs;
        putAsk += as;
      }
    });
    const totOi = callOi + putOi;
    const totBid = callBid + putBid;
    const totAsk = callAsk + putAsk;
    const totVol = callVol + putVol;
    const callOiPct = totOi > 0 ? (callOi / totOi) * 100 : 50;
    const bidPct = (totBid + totAsk) > 0 ? (totBid / (totBid + totAsk)) * 100 : 50;
    const callVolPct = totVol > 0 ? (callVol / totVol) * 100 : 50;
    const imb = totAsk > 0 ? (totBid / totAsk) : null;
    const hasBook = (totBid + totAsk) > 0;
    const expLabel = runtime.chainExp === 'ALL' ? '全部到期日' : runtime.chainExp;

    return `
      <div class="om-book-strip">
        <div class="om-book-card">
          <div class="om-book-head"><span>持有订单量 (OI · ${esc(expLabel)})</span><strong>${fmtInt(totOi)} 张</strong></div>
          <div class="om-ratio-bar"><span class="seg-call" style="width:${callOiPct.toFixed(1)}%"></span><span class="seg-put" style="width:${(100 - callOiPct).toFixed(1)}%"></span></div>
          <div class="om-book-foot"><span class="c-call">看涨 ${fmtInt(callOi)}</span><span class="c-put">看跌 ${fmtInt(putOi)}</span></div>
        </div>
        <div class="om-book-card">
          <div class="om-book-head"><span>挂买单量 (Bid Size)</span><strong>${hasBook ? `${fmtInt(totBid)} 张` : '待同步'}</strong></div>
          <div class="om-ratio-bar"><span class="seg-bid" style="width:${bidPct.toFixed(1)}%"></span><span class="seg-ask" style="width:${(100 - bidPct).toFixed(1)}%"></span></div>
          <div class="om-book-foot"><span class="c-call">Call 挂买 ${fmtInt(callBid)}</span><span class="c-put">Put 挂买 ${fmtInt(putBid)}</span></div>
        </div>
        <div class="om-book-card">
          <div class="om-book-head"><span>挂卖单量 (Ask Size)</span><strong>${hasBook ? `${fmtInt(totAsk)} 张` : '待同步'}</strong></div>
          <div class="om-book-sub">${hasBook && imb !== null ? `买/卖挂单比 <strong>${imb.toFixed(2)}</strong>（${imb >= 1.15 ? '买盘偏厚' : (imb <= 0.85 ? '卖压偏重' : '相对均衡')}）` : '下次期权同步后显示真实买卖一挂单张数'}</div>
          <div class="om-book-foot"><span class="c-call">Call 挂卖 ${fmtInt(callAsk)}</span><span class="c-put">Put 挂卖 ${fmtInt(putAsk)}</span></div>
        </div>
        <div class="om-book-card">
          <div class="om-book-head"><span>当日成交量 (Vol)</span><strong>${fmtInt(totVol)} 张</strong></div>
          <div class="om-ratio-bar"><span class="seg-call" style="width:${callVolPct.toFixed(1)}%"></span><span class="seg-put" style="width:${(100 - callVolPct).toFixed(1)}%"></span></div>
          <div class="om-book-foot"><span class="c-call">Call ${fmtInt(callVol)}</span><span class="c-put">Put ${fmtInt(putVol)}</span>${trades > 0 ? `<span class="om-muted">${fmtInt(trades)} 笔</span>` : ''}</div>
        </div>
      </div>
    `;
  }

  function renderStrikeChartSvg(chain, summary) {
    const contracts = (chain && Array.isArray(chain.contracts)) ? chain.contracts : [];
    const spot = summary && Number(summary.spot) > 0 ? Number(summary.spot) : 0;
    const metric = runtime.strikeChartMetric;
    if (!contracts.length || !spot) {
      return '<div class="om-empty">暂无足够的期权数据用于绘制行权价结构图</div>';
    }
    const lowK = spot * 0.75;
    const highK = spot * 1.25;
    const buckets = new Map();
    contracts.forEach((c) => {
      if (runtime.chainExp !== 'ALL' && c.expiration !== runtime.chainExp) return;
      const k = Number(c.strike);
      if (k < lowK || k > highK) return;
      const leftV = metric === 'book'
        ? Number(c.bid_size || 0)
        : (metric === 'vol' ? (c.option_type === 'call' ? Number(c.volume || 0) : 0) : (c.option_type === 'call' ? Number(c.open_interest || 0) : 0));
      const rightV = metric === 'book'
        ? Number(c.ask_size || 0)
        : (metric === 'vol' ? (c.option_type === 'put' ? Number(c.volume || 0) : 0) : (c.option_type === 'put' ? Number(c.open_interest || 0) : 0));
      if (leftV <= 0 && rightV <= 0) return;
      if (!buckets.has(k)) buckets.set(k, { strike: k, left: 0, right: 0 });
      const b = buckets.get(k);
      b.left += leftV;
      b.right += rightV;
    });
    const list = Array.from(buckets.values()).sort((a, b) => a.strike - b.strike);
    if (!list.length) {
      return `<div class="om-empty">Spot ±25% 区间内暂无有效${metric === 'book' ? '挂单' : (metric === 'vol' ? '成交' : '持仓 OI')}分布</div>`;
    }
    const maxV = Math.max(...list.map((d) => Math.max(d.left, d.right)), 1);
    const W = 820;
    const H = 220;
    const padL = 56;
    const padR = 20;
    const padT = 26;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const minS = list[0].strike;
    const maxS = list[list.length - 1].strike;
    const spanS = Math.max(maxS - minS, 1);
    const xOf = (s) => padL + ((s - minS) / spanS) * plotW;
    const barW = Math.max(3, Math.min(14, (plotW / list.length) * 0.42));
    const lblL = metric === 'book' ? '挂买单 Bid' : (metric === 'vol' ? 'Call 成交' : 'Call OI');
    const lblR = metric === 'book' ? '挂卖单 Ask' : (metric === 'vol' ? 'Put 成交' : 'Put OI');
    const colL = metric === 'book' ? 'rgba(16,185,129,0.82)' : 'rgba(0,245,212,0.78)';
    const colR = metric === 'book' ? 'rgba(251,113,133,0.82)' : 'rgba(255,94,94,0.78)';

    let barsSvg = '';
    list.forEach((d) => {
      const x = xOf(d.strike);
      const lh = (d.left / maxV) * plotH;
      const rh = (d.right / maxV) * plotH;
      barsSvg += `<rect x="${(x - barW).toFixed(1)}" y="${(padT + plotH - lh).toFixed(1)}" width="${barW.toFixed(1)}" height="${lh.toFixed(1)}" fill="${colL}" rx="1"><title>行权价 ${d.strike} · ${lblL} ${fmtInt(d.left)}</title></rect>`;
      barsSvg += `<rect x="${x.toFixed(1)}" y="${(padT + plotH - rh).toFixed(1)}" width="${barW.toFixed(1)}" height="${rh.toFixed(1)}" fill="${colR}" rx="1"><title>行权价 ${d.strike} · ${lblR} ${fmtInt(d.right)}</title></rect>`;
    });

    const markers = [];
    const hasSpot = spot >= minS && spot <= maxS;
    const mp = summary && summary.max_pain != null ? Number(summary.max_pain) : null;
    const hasMp = mp !== null && mp >= minS && mp <= maxS;
    const closeLabels = hasSpot && hasMp && Math.abs(xOf(mp) - xOf(spot)) < 68;
    if (hasSpot) {
      const sx = xOf(spot);
      const sAnchor = closeLabels ? (sx <= xOf(mp) ? 'end' : 'start') : 'middle';
      const sxText = closeLabels ? (sx <= xOf(mp) ? sx - 4 : sx + 4) : sx;
      markers.push(`<line x1="${sx.toFixed(1)}" y1="${padT}" x2="${sx.toFixed(1)}" y2="${padT + plotH}" stroke="#38bdf8" stroke-width="1.6" stroke-dasharray="4,3" /><text x="${sxText.toFixed(1)}" y="${padT - 8}" fill="#38bdf8" font-size="10" text-anchor="${sAnchor}">现价 ${spot.toFixed(1)}</text>`);
    }
    if (hasMp) {
      const mx = xOf(mp);
      const mAnchor = closeLabels ? (mx < xOf(spot) ? 'end' : 'start') : 'middle';
      const mxText = closeLabels ? (mx < xOf(spot) ? mx - 4 : mx + 4) : mx;
      const myText = closeLabels ? padT + 14 : padT - 8;
      markers.push(`<line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${padT + plotH}" stroke="#f59e0b" stroke-width="1.4" stroke-dasharray="2,2" /><text x="${mxText.toFixed(1)}" y="${myText}" fill="#fbbf24" font-size="9.5" text-anchor="${mAnchor}">最大痛点 ${mp}</text>`);
    }

    const tickStep = Math.max(1, Math.ceil(list.length / 8));
    let xTicks = '';
    list.forEach((d, idx) => {
      if (idx % tickStep === 0 || idx === list.length - 1) {
        xTicks += `<text x="${xOf(d.strike).toFixed(1)}" y="${H - 12}" fill="rgba(255,255,255,0.55)" font-size="10" text-anchor="middle">${d.strike}</text>`;
      }
    });

    return `
      <svg viewBox="0 0 ${W} ${H}" class="om-svg-chart" preserveAspectRatio="xMidYMid meet">
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.16)" />
        <text x="${padL - 6}" y="${padT + 8}" fill="rgba(255,255,255,0.5)" font-size="9.5" text-anchor="end">${fmtInt(maxV)}</text>
        <text x="${padL - 6}" y="${padT + plotH}" fill="rgba(255,255,255,0.45)" font-size="9.5" text-anchor="end">0</text>
        ${barsSvg}
        ${markers.join('')}
        ${xTicks}
      </svg>
    `;
  }

  function renderPayoffSvg(contract, a) {
    const W = 820;
    const H = 258;
    const padL = 68;
    const padR = 24;
    const padT = 38;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allPnl = a.expiryPts.map((p) => p.pnl).concat(a.t0Pts.map((p) => p.pnl)).concat([0]);
    let yMin = Math.min(...allPnl);
    let yMax = Math.max(...allPnl);
    const ySpan = Math.max(yMax - yMin, a.premiumTotal, 100);
    yMin -= ySpan * 0.12;
    yMax += ySpan * 0.12;
    const xSpan = Math.max(a.pMax - a.pMin, 1);

    const xOf = (px) => padL + ((px - a.pMin) / xSpan) * plotW;
    const yOf = (pnl) => padT + ((yMax - pnl) / (yMax - yMin)) * plotH;
    const y0 = yOf(0);

    // Top ITM / OTM band split at Strike
    const kx = Math.max(padL, Math.min(W - padR, xOf(a.strike)));
    const leftIsItm = !a.isCall;
    const itmBand = `
      <rect x="${padL}" y="8" width="${Math.max(0, kx - padL).toFixed(1)}" height="18" fill="${leftIsItm ? 'rgba(0,245,212,0.16)' : 'rgba(148,163,184,0.12)'}" rx="3" />
      <rect x="${kx.toFixed(1)}" y="8" width="${Math.max(0, W - padR - kx).toFixed(1)}" height="18" fill="${leftIsItm ? 'rgba(148,163,184,0.12)' : 'rgba(0,245,212,0.16)'}" rx="3" />
      <text x="${((padL + kx) / 2).toFixed(1)}" y="20" fill="${leftIsItm ? '#34d399' : 'rgba(255,255,255,0.55)'}" font-size="10" font-weight="600" text-anchor="middle">${leftIsItm ? '价内区 ITM（有内在价值）' : '价外区 OTM（到期归零）'}</text>
      <text x="${((kx + W - padR) / 2).toFixed(1)}" y="20" fill="${leftIsItm ? 'rgba(255,255,255,0.55)' : '#34d399'}" font-size="10" font-weight="600" text-anchor="middle">${leftIsItm ? '价外区 OTM（到期归零）' : '价内区 ITM（有内在价值）'}</text>
    `;

    // Profit (green) and Loss (red) polygons around y0
    const profitPts = [`${xOf(a.expiryPts[0].price).toFixed(1)},${y0.toFixed(1)}`];
    const lossPts = [`${xOf(a.expiryPts[0].price).toFixed(1)},${y0.toFixed(1)}`];
    a.expiryPts.forEach((p) => {
      const xp = xOf(p.price).toFixed(1);
      profitPts.push(`${xp},${Math.min(y0, yOf(p.pnl)).toFixed(1)}`);
      lossPts.push(`${xp},${Math.max(y0, yOf(p.pnl)).toFixed(1)}`);
    });
    const lastX = xOf(a.expiryPts[a.expiryPts.length - 1].price).toFixed(1);
    profitPts.push(`${lastX},${y0.toFixed(1)}`);
    lossPts.push(`${lastX},${y0.toFixed(1)}`);

    const expLine = a.expiryPts.map((p) => `${xOf(p.price).toFixed(1)},${yOf(p.pnl).toFixed(1)}`).join(' ');
    const t0Line = a.t0Pts.length ? a.t0Pts.map((p) => `${xOf(p.price).toFixed(1)},${yOf(p.pnl).toFixed(1)}`).join(' ') : '';

    // Vertical markers (staggered vertically to prevent overlap)
    const rawMarkers = [
      { key: 'spot', px: a.spot, label: `现价 $${a.spot.toFixed(2)}`, color: '#38bdf8', dash: '4,3', row: 0 },
      { key: 'strike', px: a.strike, label: `行权 $${a.strike.toFixed(1)}`, color: '#a78bfa', dash: '2,2', row: 1 },
      { key: 'be', px: a.breakeven, label: `平衡 $${a.breakeven.toFixed(2)}`, color: '#fbbf24', dash: '5,2', row: 2 },
    ].filter((m) => m.px >= a.pMin && m.px <= a.pMax).sort((x, y) => x.px - y.px);

    const laneRight = [-999, -999, -999];
    const markerSvg = rawMarkers.map((m) => {
      const mx = xOf(m.px);
      const anchor = mx < padL + 62 ? 'start' : (mx > W - padR - 62 ? 'end' : 'middle');
      const tx = anchor === 'start' ? mx + 4 : (anchor === 'end' ? mx - 4 : mx);
      const estW = Math.max(66, String(m.label || '').length * 8.5);
      const labelLeft = anchor === 'start' ? tx : (anchor === 'end' ? tx - estW : tx - estW / 2);
      const labelRight = labelLeft + estW;
      let lane = 0;
      while (lane < laneRight.length - 1 && laneRight[lane] + 8 >= labelLeft) lane++;
      laneRight[lane] = labelRight;
      const yTxt = padT + 12 + lane * 15;
      return `<line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${padT + plotH}" stroke="${m.color}" stroke-width="1.35" stroke-dasharray="${m.dash}" /><text x="${tx.toFixed(1)}" y="${yTxt.toFixed(1)}" fill="${m.color}" font-size="10" font-weight="600" text-anchor="${anchor}">${esc(m.label)}</text>`;
    }).join('');

    // X ticks
    const tickCount = 7;
    let xTicks = '';
    for (let i = 0; i <= tickCount; i++) {
      const px = a.pMin + (xSpan * i) / tickCount;
      xTicks += `<text x="${xOf(px).toFixed(1)}" y="${H - 12}" fill="rgba(255,255,255,0.52)" font-size="10" text-anchor="middle">$${px.toFixed(0)}</text>`;
    }

    return `
      <svg viewBox="0 0 ${W} ${H}" class="om-svg-chart om-payoff-svg" preserveAspectRatio="xMidYMid meet">
        ${itmBand}
        <polygon points="${profitPts.join(' ')}" fill="rgba(16,185,129,0.22)" />
        <polygon points="${lossPts.join(' ')}" fill="rgba(248,113,113,0.20)" />
        <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${W - padR}" y2="${y0.toFixed(1)}" stroke="rgba(255,255,255,0.34)" stroke-width="1.1" />
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.12)" />
        ${t0Line ? `<polyline points="${t0Line}" fill="none" stroke="#c084fc" stroke-width="1.6" stroke-dasharray="5,4" />` : ''}
        <polyline points="${expLine}" fill="none" stroke="#22d3ee" stroke-width="2.3" />
        ${markerSvg}
        <text x="${padL - 7}" y="${padT + 9}" fill="#34d399" font-size="9.5" text-anchor="end">${fmtCompactUsd(yMax)}</text>
        <text x="${padL - 7}" y="${(y0 + 3).toFixed(1)}" fill="rgba(255,255,255,0.75)" font-size="9.5" text-anchor="end">$0</text>
        <text x="${padL - 7}" y="${padT + plotH}" fill="#f87171" font-size="9.5" text-anchor="end">${fmtCompactUsd(yMin)}</text>
        ${xTicks}
      </svg>
    `;
  }

  function renderPayoffInspector(contracts, summary) {
    if (!contracts.length) return '';
    const spot = summary && Number(summary.spot) > 0 ? Number(summary.spot) : 0;
    const activeSym = pickDefaultContract(contracts, spot);
    const c = contracts.find((r) => r.contract_symbol === activeSym) || contracts[0];
    if (!c) return '';

    const a = computeContractAnalysis(c, spot, runtime.payoffSide, runtime.payoffQty);
    const sideLabel = a.isBuy ? '做多买方' : '做空卖方';
    const typeLabel = a.isCall ? '看涨期权 Call' : '看跌期权 Put';
    const bs = Number(c.bid_size || 0);
    const as = Number(c.ask_size || 0);
    const bidPct = (bs + as) > 0 ? (bs / (bs + as)) * 100 : 50;
    const spreadTxt = c.spread_pct != null ? `${fmtNum(c.spread_pct, 1)}%` : '--';
    const beVerb = a.beDistPct >= 0 ? '需涨' : '需跌';

    return `
      <div id="omPayoffInspector" class="om-inspector">
        <div class="om-inspector-head">
          <div class="om-inspector-title">
            <span class="om-cp ${a.isCall ? 'call' : 'put'}">${a.isCall ? 'CALL 看涨' : 'PUT 看跌'}</span>
            <strong>${esc(c.underlying)} · ${esc(c.expiration)}（剩 ${c.dte} 天）· $${fmtNum(a.strike, 2)} ${esc(typeLabel)}</strong>
            <span class="om-mny ${a.moneyness.cls}">${esc(a.moneyness.label)}</span>
            <span class="om-muted mono">${esc(c.contract_symbol)}</span>
          </div>
          <div class="om-inspector-controls">
            <div class="om-seg">
              <button type="button" class="${a.isBuy ? 'active buy' : ''}" onclick="window.OptionsMonitorModule.setPayoffSide('buy')">买入开仓 (${a.isCall ? '看大涨' : '看大跌'})</button>
              <button type="button" class="${!a.isBuy ? 'active sell' : ''}" onclick="window.OptionsMonitorModule.setPayoffSide('sell')">卖出开仓 (${a.isCall ? '收租/看滞涨' : '收租/看支撑'})</button>
            </div>
            <label class="om-qty-lbl">张数
              <input class="om-input" type="number" min="1" max="500" value="${a.qty}" onchange="window.OptionsMonitorModule.setPayoffQty(this.value)" />
              <span class="om-muted">= ${a.qty * 100} 股</span>
            </label>
            <button type="button" class="pt-mini-btn" onclick="window.openPaperOptionTrade && window.openPaperOptionTrade('${esc(c.underlying)}', '${esc(c.contract_symbol)}', '${a.isBuy ? 'buy' : 'sell'}')"><i class="fas fa-bolt"></i> 模拟盘下单</button>
          </div>
        </div>

        <div class="om-kpi-grid four" style="margin-bottom:10px;">
          <div class="om-kpi">
            <div class="om-kpi-lbl">状态与价值拆解</div>
            <div class="om-kpi-val">${esc(a.moneyness.label)} <span class="om-small">距现价 ${a.moneyness.distPct >= 0 ? '+' : ''}${fmtNum(a.moneyness.distPct, 1)}%</span></div>
            <div class="om-kpi-sub">内在 $${fmtNum(a.moneyness.intrinsic, 2)} · 时间 $${fmtNum(a.moneyness.timeValue, 2)}</div>
          </div>
          <div class="om-kpi">
            <div class="om-kpi-lbl">盈亏平衡点（${esc(sideLabel)}）</div>
            <div class="om-kpi-val">$${fmtNum(a.breakeven, 2)}</div>
            <div class="om-kpi-sub">${beVerb} ${Math.abs(a.beDistPct).toFixed(2)}% 回本（成本 $${fmtNum(a.entry, 2)}/股）</div>
          </div>
          <div class="om-kpi risk">
            <div class="om-kpi-lbl">最大承担风险</div>
            <div class="om-kpi-val neg">${esc(a.maxLossLabel)}</div>
            <div class="om-kpi-sub">${a.isBuy ? '权利金全亏即为上限' : (a.isCall ? '建议仅备兑或价差使用' : '跌至 $0 需按行权价接股')}</div>
          </div>
          <div class="om-kpi gain">
            <div class="om-kpi-lbl">潜在收益 / 胜率估 / 时间损耗</div>
            <div class="om-kpi-val pos">${esc(a.maxGainLabel)}</div>
            <div class="om-kpi-sub">价内概率 ${a.itmProbPct != null ? `${fmtNum(a.itmProbPct, 1)}%` : '--'} · Theta ${a.dailyThetaUsd != null ? `${a.dailyThetaUsd >= 0 ? '+' : ''}$${fmtNum(a.dailyThetaUsd, 1)}/天` : '--'}</div>
          </div>
        </div>

        <div class="om-chart-box" style="margin-top:0;">
          <div class="om-chart-legend">
            <span class="leg exp-line">到期盈亏曲线（实线）</span>
            <span class="leg t0-line">当前理论盈亏 T+0（虚线）</span>
            <span class="leg spot">现价</span>
            <span class="leg mp">盈亏平衡点</span>
            <span class="leg note">绿区盈利 · 红区亏损 · 顶部色带区分价内/价外</span>
          </div>
          ${renderPayoffSvg(c, a)}
        </div>

        <div class="om-micro-book">
          <div class="om-micro-side">
            <span class="c-call">买一挂单</span>
            <strong>$${fmtNum(c.bid, 2)}</strong>
            <span class="om-pill-cnt">${bs > 0 ? `${fmtInt(bs)} 张` : '待同步'}</span>
          </div>
          <div class="om-micro-bar-wrap">
            <div class="om-ratio-bar thick"><span class="seg-bid" style="width:${bidPct.toFixed(1)}%"></span><span class="seg-ask" style="width:${(100 - bidPct).toFixed(1)}%"></span></div>
            <div class="om-micro-meta">
              <span>持有量 OI <strong>${fmtInt(c.open_interest)}</strong></span>
              <span>当日成交 <strong>${fmtInt(c.volume)}</strong></span>
              <span>价差 <strong>${spreadTxt}</strong></span>
              <span>最新成交 <strong>$${fmtNum(c.last_price, 2)}</strong>${Number(c.last_size || 0) > 0 ? ` × ${fmtInt(c.last_size)}` : ''}</span>
            </div>
          </div>
          <div class="om-micro-side right">
            <span class="om-pill-cnt">${as > 0 ? `${fmtInt(as)} 张` : '待同步'}</span>
            <strong>$${fmtNum(c.ask, 2)}</strong>
            <span class="c-put">卖一挂单</span>
          </div>
        </div>
      </div>
    `;
  }

  function renderQualityMacroSection() {
    const q = runtime.quality;
    const m = runtime.macro && runtime.macro.latest;
    const score = q ? Number(q.health_score || 0) : null;
    const scoreCls = score === null ? '' : (score >= 85 ? 'good' : (score >= 60 ? 'warn' : 'bad'));
    const b = q && q.bars ? q.bars : {};
    const mc = q && q.macro ? q.macro : {};
    const op = q && q.options ? q.options : {};
    const fd = q && q.fundamentals ? q.fundamentals : {};
    const pn = q && q.panel ? q.panel : {};
    const reg = m && m.regime ? m.regime : {};
    const ser = m && m.series ? m.series : {};
    const br = m && m.latest_breadth ? m.latest_breadth : {};

    const macroCards = [
      { label: 'VIX 恐慌指数', v: ser.VIXCLS ? fmtNum(ser.VIXCLS.latest_value, 2) : '--', sub: ser.VIXCLS ? `1日 ${ser.VIXCLS.chg_1d >= 0 ? '+' : ''}${fmtNum(ser.VIXCLS.chg_1d, 2)} · 分位 ${fmtNum(ser.VIXCLS.pct_rank_1y, 0)}%` : '' },
      { label: '10Y 美债利率', v: ser.DGS10 ? `${fmtNum(ser.DGS10.latest_value, 2)}%` : '--', sub: ser.DGS10 ? `${ser.DGS10.latest_date}` : '' },
      { label: '10Y-2Y 利差', v: ser.T10Y2Y ? `${fmtNum(ser.T10Y2Y.latest_value, 2)}%` : '--', sub: reg.yield_curve_state ? `形态 ${reg.yield_curve_state}` : '' },
      { label: '高收益信用利差', v: ser.BAMLH0A0HYM2 ? `${fmtNum(ser.BAMLH0A0HYM2.latest_value, 2)}%` : '--', sub: reg.credit_regime ? `状态 ${reg.credit_regime}` : '' },
      { label: '美股宽度 >MA50', v: br.pct_above_ma50 != null ? `${fmtNum(br.pct_above_ma50, 1)}%` : '--', sub: br.n_symbols ? `涨跌比 ${fmtNum(br.adv_dec_ratio, 2)} (${br.date})` : '' },
    ];

    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-database"></i> R2 数据湖完整性监控 & 宏观状态</div>
          <div class="om-badges">
            <span class="om-score-pill ${scoreCls}">质量分 ${score !== null ? score.toFixed(1) : '--'} / 100</span>
            ${reg.vix_regime ? `<span class="om-tag">波动 ${esc(reg.vix_regime)}</span>` : ''}
            ${reg.breadth_regime ? `<span class="om-tag">宽度 ${esc(reg.breadth_regime)}</span>` : ''}
            <button type="button" class="om-btn" onclick="window.OptionsMonitorModule.loadAll(true)"><i class="fas fa-sync-alt"></i> 刷新</button>
          </div>
        </div>
        <div class="om-kpi-grid six">
          <div class="om-kpi"><div class="om-kpi-lbl">日K量价新鲜度</div><div class="om-kpi-val">${b.fresh_1d_symbols ?? '--'} / ${b.total_symbols ?? '--'}</div><div class="om-kpi-sub">最新 ${(b.asset_latest_dates && b.asset_latest_dates.us) || '--'}</div></div>
          <div class="om-kpi"><div class="om-kpi-lbl">FRED 宏观序列</div><div class="om-kpi-val">${mc.series_count ?? '--'} / ${mc.expected_series ?? 12}</div><div class="om-kpi-sub">最新 ${mc.latest_date || '--'}</div></div>
          <div class="om-kpi"><div class="om-kpi-lbl">美股期权覆盖</div><div class="om-kpi-val">${op.covered_symbols ?? '--'} / ${op.target_symbols ?? 65}</div><div class="om-kpi-sub">${fmtInt(op.total_contracts)} 合约 · ${op.latest_dt || '--'}</div></div>
          <div class="om-kpi"><div class="om-kpi-lbl">Greeks 覆盖率</div><div class="om-kpi-val">${op.avg_greeks_coverage_pct != null ? `${fmtNum(op.avg_greeks_coverage_pct, 1)}%` : '--'}</div><div class="om-kpi-sub">含本地 BS IV 反解</div></div>
          <div class="om-kpi"><div class="om-kpi-lbl">SEC PIT 财报</div><div class="om-kpi-val">${fd.covered_symbols ?? '--'} / ${fd.target_symbols ?? 54}</div><div class="om-kpi-sub">${fmtInt(fd.total_rows)} 份 · ${fmtInt(fd.corporate_actions_count)} 分红拆股</div></div>
          <div class="om-kpi"><div class="om-kpi-lbl">回归宽表特征</div><div class="om-kpi-val">${pn.rows ? fmtInt(pn.rows) : '--'} 行</div><div class="om-kpi-sub">${pn.symbols || '--'} 标的 · ${pn.parquet_mb || 0} MB</div></div>
        </div>
        <div class="om-kpi-grid five" style="margin-top:10px;">
          ${macroCards.map((c) => `<div class="om-kpi macro"><div class="om-kpi-lbl">${esc(c.label)}</div><div class="om-kpi-val">${esc(c.v)}</div><div class="om-kpi-sub">${esc(c.sub)}</div></div>`).join('')}
        </div>
      </div>
    `;
  }

  function renderOptionsStructureSection() {
    const s = runtime.optSummary;
    const ch = runtime.optChain;
    const syms = getOptionableSymbols();
    const exps = (ch && Array.isArray(ch.expirations)) ? ch.expirations : [];
    const contracts = (ch && Array.isArray(ch.contracts)) ? ch.contracts : [];
    const spot = s && Number(s.spot) > 0 ? Number(s.spot) : 0;

    const filtered = contracts
      .filter((r) => {
        if (runtime.chainExp !== 'ALL' && r.expiration !== runtime.chainExp) return false;
        if (runtime.chainType !== 'all' && r.option_type !== runtime.chainType) return false;
        if (runtime.chainMinOi > 0 && Number(r.open_interest || 0) < runtime.chainMinOi) return false;
        if (runtime.chainMoneyness !== 'all' && classifyMoneyness(r, spot).code.toLowerCase() !== runtime.chainMoneyness) return false;
        return true;
      })
      .sort((a, b) => (Number(b.volume || 0) + Number(b.open_interest || 0)) - (Number(a.volume || 0) + Number(a.open_interest || 0)))
      .slice(0, 60);

    const kpis = s ? [
      { l: '标的现价 Spot', v: s.spot != null ? `$${fmtNum(s.spot, 2)}` : '--', sub: `${fmtInt(s.contract_count)} 合约` },
      { l: 'IV30 / 期限斜率', v: s.iv_atm_30d != null ? `${fmtNum(s.iv_atm_30d, 1)}%` : '--', sub: `斜率 ${s.term_slope != null ? `${s.term_slope >= 0 ? '+' : ''}${fmtNum(s.term_slope, 1)}%` : '--'}` },
      { l: '25D Skew (P-C)', v: s.iv_skew_25d != null ? `${s.iv_skew_25d >= 0 ? '+' : ''}${fmtNum(s.iv_skew_25d, 2)}` : '--', sub: '正值代表看跌偏度溢价' },
      { l: 'P/C Vol · OI', v: `${s.pc_vol_ratio != null ? fmtNum(s.pc_vol_ratio, 2) : '--'} / ${s.pc_oi_ratio != null ? fmtNum(s.pc_oi_ratio, 2) : '--'}`, sub: `Vol ${fmtInt(s.total_vol)}` },
      { l: 'Net GEX', v: fmtCompactUsd(s.net_gex), sub: `Abs ${fmtUnsignedUsd(s.abs_gex)}` },
      { l: 'Max Pain (偏离)', v: s.max_pain != null ? `$${fmtNum(s.max_pain, 1)}` : '--', sub: s.max_pain_dist_pct != null ? `${s.max_pain_dist_pct >= 0 ? '+' : ''}${fmtNum(s.max_pain_dist_pct, 2)}%` : '' },
      { l: 'Call / Put Wall', v: `${s.call_wall != null ? `$${s.call_wall}` : '--'} / ${s.put_wall != null ? `$${s.put_wall}` : '--'}`, sub: '最大持仓阻力/支撑' },
      { l: 'Net ΔOI (C-P)', v: s.net_delta_oi != null ? `${s.net_delta_oi > 0 ? '+' : ''}${fmtInt(s.net_delta_oi)}` : '--', sub: `异动 ${fmtInt(s.unusual_count)} 笔` },
    ] : [];

    const m = runtime.strikeChartMetric;
    const legL = m === 'book' ? '挂买单 Bid' : (m === 'vol' ? 'Call 成交量' : 'Call OI 持仓');
    const legR = m === 'book' ? '挂卖单 Ask' : (m === 'vol' ? 'Put 成交量' : 'Put OI 持仓');

    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-chart-bar"></i> 期权结构与链明细 · ${esc(runtime.symbol)}</div>
          <div class="om-badges">
            <select class="om-select" onchange="window.OptionsMonitorModule.selectOptionSymbol(this.value)">
              ${syms.map((tk) => `<option value="${esc(tk)}" ${tk === runtime.symbol ? 'selected' : ''}>${esc(tk)}</option>`).join('')}
            </select>
            ${s ? `<span class="om-tag">快照 ${esc(s.dt)} · ${esc(s.snapshot_mode)} · Greeks ${fmtNum(s.greeks_coverage_pct, 1)}%</span>` : ''}
          </div>
        </div>
        ${runtime.nonOptionNotice ? `<div class="om-notice"><i class="fas fa-info-circle"></i> ${esc(runtime.nonOptionNotice)}</div>` : ''}
        ${s ? `
          <div class="om-kpi-grid four">
            ${kpis.map((k) => `<div class="om-kpi"><div class="om-kpi-lbl">${esc(k.l)}</div><div class="om-kpi-val">${esc(k.v)}</div><div class="om-kpi-sub">${esc(k.sub)}</div></div>`).join('')}
          </div>

          ${renderOrderBookStrip(contracts)}

          <div class="om-chart-box">
            <div class="om-chart-legend">
              <span class="leg call">${legL}</span>
              <span class="leg put">${legR}</span>
              <span class="leg spot">现价 Spot</span>
              <span class="leg mp">最大痛点 MP</span>
              <div class="om-seg compact" style="margin-left:auto;">
                <button type="button" class="${m === 'oi' ? 'active' : ''}" onclick="window.OptionsMonitorModule.setStrikeChartMetric('oi')">持仓量 OI</button>
                <button type="button" class="${m === 'book' ? 'active' : ''}" onclick="window.OptionsMonitorModule.setStrikeChartMetric('book')">挂买 / 挂卖单</button>
                <button type="button" class="${m === 'vol' ? 'active' : ''}" onclick="window.OptionsMonitorModule.setStrikeChartMetric('vol')">当日成交量</button>
              </div>
            </div>
            ${renderStrikeChartSvg(ch, s)}
          </div>

          ${renderPayoffInspector(contracts, s)}

          <div class="om-filter-row">
            <label>到期日
              <select class="om-select" onchange="window.OptionsMonitorModule.setChainExp(this.value)">
                <option value="ALL" ${runtime.chainExp === 'ALL' ? 'selected' : ''}>全部 (${exps.length})</option>
                ${exps.map((e) => `<option value="${esc(e)}" ${runtime.chainExp === e ? 'selected' : ''}>${esc(e)}</option>`).join('')}
              </select>
            </label>
            <label>类型
              <select class="om-select" onchange="window.OptionsMonitorModule.setChainType(this.value)">
                <option value="all" ${runtime.chainType === 'all' ? 'selected' : ''}>全部</option>
                <option value="call" ${runtime.chainType === 'call' ? 'selected' : ''}>Call 看涨</option>
                <option value="put" ${runtime.chainType === 'put' ? 'selected' : ''}>Put 看跌</option>
              </select>
            </label>
            <label>状态
              <select class="om-select" onchange="window.OptionsMonitorModule.setChainMoneyness(this.value)">
                <option value="all" ${runtime.chainMoneyness === 'all' ? 'selected' : ''}>全部状态</option>
                <option value="itm" ${runtime.chainMoneyness === 'itm' ? 'selected' : ''}>价内 ITM</option>
                <option value="atm" ${runtime.chainMoneyness === 'atm' ? 'selected' : ''}>平值 ATM</option>
                <option value="otm" ${runtime.chainMoneyness === 'otm' ? 'selected' : ''}>价外 OTM</option>
              </select>
            </label>
            <label>最小 OI
              <input class="om-input" type="number" min="0" step="100" value="${runtime.chainMinOi}" onchange="window.OptionsMonitorModule.setChainMinOi(this.value)" />
            </label>
            <span class="om-muted">点击任意行可在上方查看盈亏平衡图与挂单详情（当前 ${filtered.length} 条）</span>
          </div>
          <div class="om-table-wrap">
            <table class="om-table">
              <thead><tr><th>合约 & 状态</th><th>到期</th><th>方向</th><th>行权价</th><th>买价 × 挂买</th><th>卖价 × 挂卖</th><th>持有量 OI / ΔOI</th><th>成交</th><th>盈亏平衡</th><th>IV%</th><th>价内概率 |Δ|</th><th>Vol/OI</th></tr></thead>
              <tbody>
                ${filtered.map((r) => {
                  const mny = classifyMoneyness(r, spot);
                  const entry = getOptionPrice(r, 'buy');
                  const be = r.option_type === 'call' ? (Number(r.strike) + entry) : Math.max(0, Number(r.strike) - entry);
                  const isSel = r.contract_symbol === runtime.selectedContract;
                  const bs = Number(r.bid_size || 0);
                  const as = Number(r.ask_size || 0);
                  const prob = r.delta != null ? `${(Math.abs(Number(r.delta)) * 100).toFixed(0)}%` : '--';
                  return `
                    <tr class="clickable ${isSel ? 'selected-row' : ''}" onclick="window.OptionsMonitorModule.selectContract('${esc(r.contract_symbol)}')">
                      <td class="mono">${esc(r.contract_symbol)} <span class="om-mny mini ${mny.cls}">${esc(mny.label.split(' ')[0])}</span></td>
                      <td>${esc(r.expiration)}</td>
                      <td><span class="om-cp ${r.option_type === 'call' ? 'call' : 'put'}">${esc(String(r.option_type || '').toUpperCase())}</span></td>
                      <td>$${fmtNum(r.strike, 2)}</td>
                      <td><span class="c-call">$${fmtNum(r.bid, 2)}</span>${bs > 0 ? ` <span class="om-muted">×${fmtInt(bs)}</span>` : ''}</td>
                      <td><span class="c-put">$${fmtNum(r.ask, 2)}</span>${as > 0 ? ` <span class="om-muted">×${fmtInt(as)}</span>` : ''}</td>
                      <td>${fmtInt(r.open_interest)}${r.delta_oi != null ? ` <span class="${Number(r.delta_oi) > 0 ? 'pos' : (Number(r.delta_oi) < 0 ? 'neg' : 'om-muted')}">(${Number(r.delta_oi) > 0 ? '+' : ''}${fmtInt(r.delta_oi)})</span>` : ''}</td>
                      <td>${fmtInt(r.volume)}</td>
                      <td>$${fmtNum(be, 2)}</td>
                      <td>${r.iv != null ? `${(Number(r.iv) * 100).toFixed(1)}%` : '--'}</td>
                      <td>${prob}</td>
                      <td>${fmtNum(r.vol_oi_ratio, 2)}</td>
                    </tr>
                  `;
                }).join('') || '<tr><td colspan="12" class="om-empty">筛选条件下无匹配合约</td></tr>'}
              </tbody>
            </table>
          </div>
          ${(root.OptionsStrategyModule && typeof root.OptionsStrategyModule.renderSection === 'function') ? root.OptionsStrategyModule.renderSection(contracts, s, exps) : ''}
        ` : `<div class="om-empty">${runtime.loading ? '正在加载期权数据...' : '暂无该标的期权快照数据'}</div>`}
      </div>
    `;
  }

  function renderFlowSection() {
    const flow = runtime.optFlow || [];
    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-bolt"></i> 全市场期权异动榜单 (64 标的)</div>
          <div class="om-badges">
            <label class="om-check">
              <input type="checkbox" ${runtime.flowDirectionalOnly ? 'checked' : ''} onchange="window.OptionsMonitorModule.toggleFlowDirectional(this.checked)" />
              仅方向性异动 (0.10≤|Δ|≤0.85)
            </label>
            <select class="om-select" onchange="window.OptionsMonitorModule.setFlowType(this.value)">
              <option value="all" ${runtime.flowType === 'all' ? 'selected' : ''}>全部</option>
              <option value="call" ${runtime.flowType === 'call' ? 'selected' : ''}>Call</option>
              <option value="put" ${runtime.flowType === 'put' ? 'selected' : ''}>Put</option>
            </select>
          </div>
        </div>
        <div class="om-table-wrap">
          <table class="om-table">
            <thead><tr><th>标的</th><th>合约</th><th>到期</th><th>方向</th><th>行权价</th><th>成交</th><th>OI</th><th>Vol/OI</th><th>权利金名义额</th><th>IV%</th><th>Delta</th><th>异动分</th></tr></thead>
            <tbody>
              ${flow.slice(0, 40).map((r) => `
                <tr class="clickable" onclick="window.OptionsMonitorModule.selectOptionSymbol('${esc(r.underlying)}')">
                  <td><strong>${esc(r.underlying)}</strong></td>
                  <td class="mono">${esc(r.contract_symbol)}</td>
                  <td>${esc(r.expiration)}</td>
                  <td><span class="om-cp ${r.option_type === 'call' ? 'call' : 'put'}">${esc(String(r.option_type || '').toUpperCase())}</span></td>
                  <td>${fmtNum(r.strike, 2)}</td>
                  <td>${fmtInt(r.volume)}</td>
                  <td>${fmtInt(r.open_interest)}</td>
                  <td>${fmtNum(r.vol_oi_ratio, 2)}</td>
                  <td>${fmtUnsignedUsd(r.notional_vol)}</td>
                  <td>${r.iv != null ? `${(Number(r.iv) * 100).toFixed(1)}%` : '--'}</td>
                  <td>${fmtNum(r.delta, 3)}</td>
                  <td class="pos">${fmtNum(r.unusual_score, 2)}</td>
                </tr>
              `).join('') || '<tr><td colspan="12" class="om-empty">当前过滤条件下暂无异动合约</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderFundamentalsAndPanelSection() {
    const pit = runtime.pitData;
    const filings = (pit && Array.isArray(pit.filings)) ? pit.filings.slice(0, 12) : [];
    const pm = runtime.panelMeta;
    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-file-invoice-dollar"></i> SEC Point-in-Time 财报 & 回归特征宽表 · ${esc(runtime.symbol)}</div>
          <div class="om-badges">
            <span class="om-tag good">按 filed_date 公告日对齐 · 零未来函数</span>
            <button type="button" id="omExportBtn" class="om-btn primary" onclick="window.OptionsMonitorModule.exportPanelCsv()"><i class="fas fa-download"></i> 导出回归面板 CSV</button>
          </div>
        </div>
        ${pm ? `
          <div class="om-panel-meta">
            <span>宽表总行数 <strong>${fmtInt(pm.rows)}</strong></span>
            <span>覆盖标的 <strong>${pm.symbols}</strong></span>
            <span>日期区间 <strong>${esc(pm.date_min)} ~ ${esc(pm.date_max)}</strong></span>
            <span>字段数 <strong>${(pm.columns || []).length}</strong></span>
            <span>体积 <strong>${pm.parquet_mb} MB</strong></span>
          </div>
        ` : ''}
        <div class="om-table-wrap">
          <table class="om-table">
            <thead><tr><th>公告日 (PIT)</th><th>报告期</th><th>报表</th><th>期别</th><th>营收</th><th>营收同比%</th><th>净利率%</th><th>稀释 EPS</th><th>D/E 杠杆</th></tr></thead>
            <tbody>
              ${filings.map((f) => `
                <tr>
                  <td class="mono">${esc(f.filed_date)}</td>
                  <td>${esc(f.period_end)}</td>
                  <td>${esc(f.form)}</td>
                  <td>${esc(f.fiscal_period)} ${esc(f.fiscal_year)}</td>
                  <td>${fmtUnsignedUsd(f.revenue)}</td>
                  <td class="${Number(f.rev_yoy_pct) > 0 ? 'pos' : (Number(f.rev_yoy_pct) < 0 ? 'neg' : '')}">${f.rev_yoy_pct != null ? `${f.rev_yoy_pct >= 0 ? '+' : ''}${fmtNum(f.rev_yoy_pct, 1)}%` : '--'}</td>
                  <td>${f.net_margin_pct != null ? `${fmtNum(f.net_margin_pct, 1)}%` : '--'}</td>
                  <td>${f.eps_diluted != null ? fmtNum(f.eps_diluted, 2) : '--'}</td>
                  <td>${f.debt_to_equity != null ? fmtNum(f.debt_to_equity, 2) : '--'}</td>
                </tr>
              `).join('') || '<tr><td colspan="9" class="om-empty">该标的暂无 SEC EDGAR XBRL 财报（ETF 或未披露）</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderResearchIcSection() {
    const ic = runtime.factorIc;
    const sh = runtime.shortData && runtime.shortData.latest;
    const ins = runtime.insiderData;
    const insLat = ins && ins.latest;
    const trades = (ins && Array.isArray(ins.trades)) ? ins.trades.slice(0, 8) : [];
    const factors = (ic && Array.isArray(ic.factors)) ? ic.factors.slice(0, 20) : [];
    const res = (ic && Array.isArray(ic.resonance)) ? ic.resonance : [];

    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-flask"></i> 3年因子回归 IC 检验 · FINRA 卖空与 Form 4 高管交易 · ${esc(runtime.symbol)}</div>
          <div class="om-badges">
            ${ic ? `<span class="om-tag good">${esc(ic.window_start)} ~ ${esc(ic.window_end)} · ${ic.trading_days} 交易日 · ${fmtInt(ic.total_panel_rows)} 样本</span>` : '<span class="om-tag">待同步</span>'}
          </div>
        </div>
        <div class="om-kpi-grid four" style="margin-bottom:10px;">
          <div class="om-kpi">
            <div class="om-kpi-lbl">FINRA 卖空成交比</div>
            <div class="om-kpi-val">${sh && sh.short_ratio_pct != null ? `${fmtNum(sh.short_ratio_pct, 1)}%` : '--'}</div>
            <div class="om-kpi-sub">${sh ? `${esc(sh.date)} · 20日 Z分 ${sh.short_ratio_z20 != null ? (sh.short_ratio_z20 >= 0 ? '+' : '') + fmtNum(sh.short_ratio_z20, 2) : '--'}` : '待同步 FINRA'}</div>
          </div>
          <div class="om-kpi">
            <div class="om-kpi-lbl">豁免卖空比 (Short Exempt)</div>
            <div class="om-kpi-val">${sh && sh.short_exempt_ratio_pct != null ? `${fmtNum(sh.short_exempt_ratio_pct, 2)}%` : '--'}</div>
            <div class="om-kpi-sub">放量往往对应逼空或做市商承接</div>
          </div>
          <div class="om-kpi">
            <div class="om-kpi-lbl">Form 4 高管近90日净额</div>
            <div class="om-kpi-val ${insLat && Number(insLat.net_usd_90d) > 0 ? 'pos' : (insLat && Number(insLat.net_usd_90d) < 0 ? 'neg' : '')}">${insLat ? fmtCompactUsd(insLat.net_usd_90d) : '--'}</div>
            <div class="om-kpi-sub">${insLat ? `买入 ${insLat.buy_cnt_90d} 笔 / 卖出 ${insLat.sell_cnt_90d} 笔${insLat.cluster_buy_90d ? ' · 集群买入' : ''}` : '仅统计公开市场 P/S 交易'}</div>
          </div>
          <div class="om-kpi">
            <div class="om-kpi-lbl">全市场3年 4日基线均值</div>
            <div class="om-kpi-val">${ic && ic.baseline_4d_pct != null ? `${ic.baseline_4d_pct >= 0 ? '+' : ''}${fmtNum(ic.baseline_4d_pct, 2)}%` : '--'}</div>
            <div class="om-kpi-sub">统计显著阈值 |t| ≥ 2.0</div>
          </div>
        </div>

        ${factors.length ? `
          <div class="om-sub-title">横截面 Spearman Rank IC 排行（按 4日 |t| 排序）</div>
          <div class="om-table-wrap" style="margin-bottom:12px;">
            <table class="om-table">
              <thead><tr><th>因子</th><th>分类</th><th>4日 IC</th><th>4日 t值</th><th>4日 Q5−Q1</th><th>20日 IC</th><th>20日 t值</th><th>显著性</th></tr></thead>
              <tbody>
                ${factors.map((f) => `
                  <tr>
                    <td><strong>${esc(f.label)}</strong> <span class="om-muted mono">${esc(f.factor)}</span></td>
                    <td>${esc(f.category)}</td>
                    <td class="${Number(f.h4.mean_ic) > 0 ? 'pos' : (Number(f.h4.mean_ic) < 0 ? 'neg' : '')}">${fmtNum(f.h4.mean_ic, 4)}</td>
                    <td>${fmtNum(f.h4.t_stat, 2)}</td>
                    <td class="${Number(f.h4.q5_q1_pct) > 0 ? 'pos' : (Number(f.h4.q5_q1_pct) < 0 ? 'neg' : '')}">${f.h4.q5_q1_pct != null ? `${f.h4.q5_q1_pct >= 0 ? '+' : ''}${fmtNum(f.h4.q5_q1_pct, 2)}%` : '--'}</td>
                    <td class="${Number(f.h20.mean_ic) > 0 ? 'pos' : (Number(f.h20.mean_ic) < 0 ? 'neg' : '')}">${fmtNum(f.h20.mean_ic, 4)}</td>
                    <td>${fmtNum(f.h20.t_stat, 2)}</td>
                    <td>${f.significant ? '<span class="om-tag good">显著</span>' : '<span class="om-muted">一般</span>'}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        ` : ''}

        ${res.length ? `
          <div class="om-sub-title">长下影 + 卖空 / 宏观 / 基本面 共振回测（3年样本）</div>
          <div class="om-table-wrap" style="margin-bottom:12px;">
            <table class="om-table">
              <thead><tr><th>条件组合</th><th>样本数</th><th>4日胜率</th><th>4日均值</th><th>相对基线超额</th><th>t值</th><th>20日胜率</th><th>20日均值</th></tr></thead>
              <tbody>
                ${res.map((b) => `
                  <tr>
                    <td><strong>${esc(b.label)}</strong></td>
                    <td>${fmtInt(b.n)}</td>
                    <td>${b.win_4d_pct != null ? `${fmtNum(b.win_4d_pct, 1)}%` : '--'}</td>
                    <td class="${Number(b.mean_4d_pct) > 0 ? 'pos' : (Number(b.mean_4d_pct) < 0 ? 'neg' : '')}">${b.mean_4d_pct != null ? `${b.mean_4d_pct >= 0 ? '+' : ''}${fmtNum(b.mean_4d_pct, 2)}%` : '--'}</td>
                    <td class="${Number(b.edge_4d_pct) > 0 ? 'pos' : (Number(b.edge_4d_pct) < 0 ? 'neg' : '')}">${b.edge_4d_pct != null ? `${b.edge_4d_pct >= 0 ? '+' : ''}${fmtNum(b.edge_4d_pct, 2)}%` : '--'}</td>
                    <td>${fmtNum(b.t_stat_4d, 2)}</td>
                    <td>${b.win_20d_pct != null ? `${fmtNum(b.win_20d_pct, 1)}%` : '--'}</td>
                    <td class="${Number(b.mean_20d_pct) > 0 ? 'pos' : (Number(b.mean_20d_pct) < 0 ? 'neg' : '')}">${b.mean_20d_pct != null ? `${b.mean_20d_pct >= 0 ? '+' : ''}${fmtNum(b.mean_20d_pct, 2)}%` : '--'}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        ` : ''}

        ${trades.length ? `
          <div class="om-sub-title">${esc(runtime.symbol)} 近期 Form 4 公开市场高管买卖</div>
          <div class="om-table-wrap">
            <table class="om-table">
              <thead><tr><th>公告日</th><th>交易日</th><th>方向</th><th>姓名</th><th>职务</th><th>股数</th><th>均价</th><th>金额</th></tr></thead>
              <tbody>
                ${trades.map((t) => `
                  <tr>
                    <td class="mono">${esc(t.filing_date)}</td>
                    <td>${esc(t.transaction_date)}</td>
                    <td><span class="om-cp ${t.tx_code === 'P' ? 'call' : 'put'}">${t.tx_code === 'P' ? '买入 P' : '卖出 S'}</span></td>
                    <td>${esc(t.owner_name)}</td>
                    <td>${esc(t.owner_title || (t.is_director ? 'Director' : 'Insider'))}</td>
                    <td>${fmtInt(t.shares)}</td>
                    <td>$${fmtNum(t.price, 2)}</td>
                    <td class="${t.tx_code === 'P' ? 'pos' : 'neg'}">${fmtUnsignedUsd(t.value_usd)}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        ` : ''}
      </div>
    `;
  }

  function renderOrderflowSection() {
    const od = runtime.orderflowData;
    const lat = od && od.latest ? od.latest : null;
    const hist = (od && Array.isArray(od.history)) ? od.history.slice(-12).reverse() : [];
    const signedPct = (v, nd = 2) => (v != null ? `${Number(v) >= 0 ? '+' : ''}${fmtNum(v, nd)}%` : '--');
    const signedCls = (v) => (v == null ? '' : (Number(v) > 0 ? 'pos' : (Number(v) < 0 ? 'neg' : '')));

    return `
      <div class="om-card">
        <div class="om-card-head">
          <div class="om-card-title"><i class="fas fa-stream"></i> 美股高精度分钟与订单流微结构 · ${esc(runtime.symbol)}</div>
          <div class="om-badges">
            <span class="om-tag good">Databento EQUS.MINI · 1m/BBO/TBBO</span>
            ${od && od.bars_range ? `<span class="om-tag">1m/BBO ${esc(od.bars_range)}</span>` : ''}
            ${od && od.tbbo_range ? `<span class="om-tag">TBBO ${esc(od.tbbo_range)}</span>` : ''}
          </div>
        </div>
        ${lat ? `
          <div class="om-kpi-grid six" style="margin-bottom:10px;">
            <div class="om-kpi">
              <div class="om-kpi-lbl">收盘偏离日内 VWAP</div>
              <div class="om-kpi-val ${signedCls(lat.close_vs_vwap_pct)}">${signedPct(lat.close_vs_vwap_pct, 2)}</div>
              <div class="om-kpi-sub">${lat.intraday_vwap != null ? `VWAP $${fmtNum(lat.intraday_vwap, 2)}` : '--'} · ${esc(lat.date || '')}</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">1分钟已实现波动率</div>
              <div class="om-kpi-val">${lat.rv_1m_ann != null ? `${fmtNum(lat.rv_1m_ann, 1)}%` : '--'}</div>
              <div class="om-kpi-sub">低点后放量占比 ${lat.low_recovery_vol_share != null ? `${fmtNum(Number(lat.low_recovery_vol_share) * 100, 1)}%` : '--'}</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">盘口平均价差</div>
              <div class="om-kpi-val">${lat.avg_spread_bps != null ? `${fmtNum(lat.avg_spread_bps, 2)} bps` : '--'}</div>
              <div class="om-kpi-sub">流动性摩擦指标</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">日内盘口不平衡 OBI</div>
              <div class="om-kpi-val ${signedCls(lat.bbo_obi_mean)}">${lat.bbo_obi_mean != null ? `${Number(lat.bbo_obi_mean) >= 0 ? '+' : ''}${fmtNum(lat.bbo_obi_mean, 3)}` : '--'}</div>
              <div class="om-kpi-sub">尾盘30分 ${lat.bbo_obi_close30m != null ? `${Number(lat.bbo_obi_close30m) >= 0 ? '+' : ''}${fmtNum(lat.bbo_obi_close30m, 3)}` : '--'}</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">主动买卖订单流失衡</div>
              <div class="om-kpi-val ${signedCls(lat.of_imbalance_pct)}">${signedPct(lat.of_imbalance_pct, 2)}</div>
              <div class="om-kpi-sub">${lat.tbbo_latest_date ? `${esc(lat.tbbo_latest_date)} · ${fmtInt(lat.of_trade_count)} 笔` : '待同步 TBBO'}</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">鲸鱼大单净流入 ($50k+)</div>
              <div class="om-kpi-val ${signedCls(lat.of_whale_net_usd)}">${lat.of_whale_net_usd != null ? fmtCompactUsd(lat.of_whale_net_usd) : '--'}</div>
              <div class="om-kpi-sub">低位区主动买盘 ${lat.of_low_absorption_pct != null ? `${fmtNum(lat.of_low_absorption_pct, 1)}%` : '--'}</div>
            </div>
          </div>
        ` : ''}
        <div class="om-table-wrap">
          <table class="om-table">
            <thead><tr><th>日期</th><th>VWAP偏离</th><th>1m RV</th><th>低点后量比</th><th>价差(bps)</th><th>盘口 OBI</th><th>尾盘 OBI</th><th>订单流失衡</th><th>鲸鱼净额</th><th>低位买盘%</th></tr></thead>
            <tbody>
              ${hist.map((r) => `
                <tr>
                  <td class="mono">${esc(r.date)}</td>
                  <td class="${signedCls(r.close_vs_vwap_pct)}">${signedPct(r.close_vs_vwap_pct, 2)}</td>
                  <td>${r.rv_1m_ann != null ? `${fmtNum(r.rv_1m_ann, 1)}%` : '--'}</td>
                  <td>${r.low_recovery_vol_share != null ? `${fmtNum(Number(r.low_recovery_vol_share) * 100, 1)}%` : '--'}</td>
                  <td>${r.avg_spread_bps != null ? fmtNum(r.avg_spread_bps, 2) : '--'}</td>
                  <td class="${signedCls(r.bbo_obi_mean)}">${r.bbo_obi_mean != null ? `${Number(r.bbo_obi_mean) >= 0 ? '+' : ''}${fmtNum(r.bbo_obi_mean, 3)}` : '--'}</td>
                  <td class="${signedCls(r.bbo_obi_close30m)}">${r.bbo_obi_close30m != null ? `${Number(r.bbo_obi_close30m) >= 0 ? '+' : ''}${fmtNum(r.bbo_obi_close30m, 3)}` : '--'}</td>
                  <td class="${signedCls(r.of_imbalance_pct)}">${signedPct(r.of_imbalance_pct, 2)}</td>
                  <td class="${signedCls(r.of_whale_net_usd)}">${r.of_whale_net_usd != null ? fmtCompactUsd(r.of_whale_net_usd) : '--'}</td>
                  <td>${r.of_low_absorption_pct != null ? `${fmtNum(r.of_low_absorption_pct, 1)}%` : '--'}</td>
                </tr>
              `).join('') || '<tr><td colspan="10" class="om-empty">该标的暂无 Databento 订单流数据（等待回补任务完成）</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderPage() {
    const host = typeof document !== 'undefined' ? document.getElementById('tabOptions') : null;
    if (!host) return;
    host.innerHTML = `
      <div class="om-wrap">
        <div class="om-top-bar">
          <button type="button" class="om-btn" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回 K 线</button>
          <h2>期权结构 · 宏观宽度 · Point-in-Time 基本面与数据质量中心</h2>
        </div>
        ${renderQualityMacroSection()}
        ${renderOptionsStructureSection()}
        ${renderResearchIcSection()}
        ${renderOrderflowSection()}
        ${renderFlowSection()}
        ${renderFundamentalsAndPanelSection()}
      </div>
    `;
  }

  root.OptionsMonitorModule = {
    setActiveSymbol,
    ensureSymbolSynced,
    renderPage,
    loadAll,
    selectOptionSymbol,
    selectContract,
    setPayoffSide,
    setPayoffQty,
    setStrikeChartMetric,
    toggleFlowDirectional,
    setFlowType,
    setChainExp,
    setChainType,
    setChainMoneyness,
    setChainMinOi,
    exportPanelCsv,
  };
})(typeof window !== 'undefined' ? window : globalThis);
