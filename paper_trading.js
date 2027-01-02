// ============================================================
//  Multi-Market Paper Trading Engine & US Options Ticket (Wave B)
// ============================================================
(function (root) {
  'use strict';

  const MARKET_META = {
    us: { label: '美股账户 (USD)', short: '美股', currency: 'USD', sym: '$', defSymbol: 'AAPL', defQty: '10', defCash: '100000', quickCaps: [10000, 50000, 100000, 250000, 1000000], color: '#00f5d4' },
    cn: { label: 'A股账户 (CNY)', short: 'A股', currency: 'CNY', sym: '¥', defSymbol: '600519.SS', defQty: '100', defCash: '500000', quickCaps: [50000, 100000, 300000, 500000, 1000000], color: '#fbbf24' },
    crypto: { label: '币圈账户 (USDT)', short: '币圈', currency: 'USDT', sym: '$', defSymbol: 'BTC-USD', defQty: '0.05', defCash: '50000', quickCaps: [5000, 10000, 25000, 50000, 100000], color: '#a78bfa' },
  };

  const st = {
    market: 'us',       // 'us' | 'cn' | 'crypto' | 'compare'
    ticketMode: 'equity', // 'equity' | 'option' | 'combo' (US only)
    subTab: 'positions', // 'positions' | 'orders' | 'fills' | 'cash' | 'config' | 'api'
    symbol: 'AAPL',
    side: 'buy',
    orderType: 'market',
    qty: '10',
    limitPrice: '',
    strategyId: 'manual',
    note: '',
    quote: null,
    // US Options single-leg state
    optUnderlying: 'AAPL',
    optChain: [],
    optChainLoadedFor: '',
    optChainLoading: false,
    optExps: [],
    optExpFilter: 'ALL',
    optTypeFilter: 'ALL',
    optContract: '',
    optAction: 'BTO', // BTO | STC | STO | BTC
    optQty: '1',
    optQuote: null,
    // US Options combo state
    comboTemplate: 'bull_call', // bull_call | bear_put | covered_call
    comboExp: '',
    comboLeg1: '',
    comboLeg2: '',
    comboQty: '1',
    // Account & History state
    account: null,
    summary: null,
    positions: [],
    orders: [],
    fills: [],
    ledger: [],
    curve: [],
    overview: null,
    presets: null,
    marketsCfg: null,
    regT: null,
    busy: false,
    msg: '',
    msgType: 'info',
    cashAmount: '100000',
    cashNote: '',
    cfgDraft: null,
    _skipNextSync: false,
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function activeMkt() {
    return st.market === 'compare' ? 'us' : (MARKET_META[st.market] ? st.market : 'us');
  }

  function curSym(mktOverride) {
    const m = mktOverride || activeMkt();
    if (st.summary && !mktOverride && st.summary.currency_symbol) return st.summary.currency_symbol;
    return (MARKET_META[m] && MARKET_META[m].sym) || '$';
  }

  function fmtMoney(v, digits, ccySym) {
    const n = Number(v || 0);
    const d = digits == null ? 2 : digits;
    const cs = ccySym || curSym();
    const sign = n < 0 ? '-' : '';
    return `${sign}${cs}${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })}`;
  }

  function fmtSignedMoney(v, ccySym) {
    const n = Number(v || 0);
    const cs = ccySym || curSym();
    return `${n >= 0 ? '+' : '-'}${cs}${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function fmtUsd(v, digits) { return fmtMoney(v, digits, '$'); }
  function fmtPct(v) {
    const n = Number(v || 0);
    return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`;
  }
  function pnlCls(v) {
    const n = Number(v || 0);
    return n > 0.004 ? 'pos' : (n < -0.004 ? 'neg' : '');
  }
  function setMsg(text, type) {
    st.msg = text || '';
    st.msgType = type || 'info';
  }
  function isLoggedIn() {
    return Boolean(root.AuthModule && typeof root.AuthModule.isLoggedIn === 'function' && root.AuthModule.isLoggedIn());
  }
  function inferMarketFromSym(sym) {
    const s = String(sym || '').trim().toUpperCase();
    if (s.endsWith('.SS') || s.endsWith('.SZ')) return 'cn';
    if (s.endsWith('-USD')) return 'crypto';
    return 'us';
  }
  function isCnEtf(sym) {
    const code = String(sym || '').trim().toUpperCase().split('.')[0];
    return /^(51|56|58|15)/.test(code);
  }

  function defaultFeeCfg() {
    if (st.account && st.account.fee_config) return st.account.fee_config;
    const m = activeMkt();
    if (m === 'cn') {
      return { commission_rate: 0.00025, min_commission: 5.0, stamp_duty_rate: 0.0005, transfer_fee_rate: 0.00001, slippage_bps: 2.0, margin_interest_apr: 0.055, short_borrow_apr: 0.08, t_plus_1: 1.0 };
    }
    if (m === 'crypto') {
      return { commission_rate: 0.001, min_commission: 0.0, slippage_bps: 3.0, margin_interest_apr: 0.05, short_borrow_apr: 0.05, t_plus_1: 0.0 };
    }
    return {
      commission_per_share: 0.0035, min_commission: 0.35, max_commission_pct: 0.01,
      sec_fee_rate: 0.0000206, finra_taf_per_share: 0.000195, finra_taf_cap: 9.79,
      option_commission_per_contract: 0.65, option_min_commission: 1.0,
      option_occ_fee: 0.02, option_orf_fee: 0.02905, option_finra_taf: 0.00279,
      slippage_bps: 1.0, margin_interest_apr: 0.0683, short_borrow_apr: 0.015, t_plus_1: 0.0,
    };
  }

  function estimateEquityPreview() {
    const m = activeMkt();
    const qty = Math.max(0, Number(st.qty) || 0);
    const basePx = st.orderType === 'limit' && Number(st.limitPrice) > 0
      ? Number(st.limitPrice)
      : Number((st.quote && st.quote.mark_price) || 0);
    if (qty <= 0 || basePx <= 0) return null;
    const cfg = defaultFeeCfg();
    const bps = Number(cfg.slippage_bps || 0);
    const execPx = st.orderType === 'limit'
      ? basePx
      : (st.side === 'buy' ? basePx * (1 + bps / 10000) : basePx * (1 - bps / 10000));
    const notional = qty * execPx;
    const slip = Math.abs(execPx - basePx) * qty;
    let comm = 0; let reg1 = 0; let reg2 = 0; let reg1Lbl = 'SEC 监管费'; let reg2Lbl = 'FINRA TAF';
    if (m === 'cn') {
      comm = Math.max(notional * Number(cfg.commission_rate || 0.00025), Number(cfg.min_commission || 5));
      reg1 = (st.side === 'sell' && !isCnEtf(st.symbol)) ? notional * Number(cfg.stamp_duty_rate || 0.0005) : 0;
      reg2 = notional * Number(cfg.transfer_fee_rate || 0.00001);
      reg1Lbl = isCnEtf(st.symbol) ? '印花税 (ETF免)' : '印花税 (仅卖)';
      reg2Lbl = '过户费';
    } else if (m === 'crypto') {
      comm = Math.max(notional * Number(cfg.commission_rate || 0.001), Number(cfg.min_commission || 0));
      reg1Lbl = '监管/印花税';
      reg2Lbl = '过户费';
    } else {
      if (Number(cfg.commission_per_share || 0) > 0 || Number(cfg.min_commission || 0) > 0) {
        const raw = Math.max(qty * Number(cfg.commission_per_share || 0), Number(cfg.min_commission || 0));
        const maxPct = Number(cfg.max_commission_pct || 0);
        comm = maxPct > 0 ? Math.min(raw, notional * maxPct) : raw;
      }
      reg1 = st.side === 'sell' ? notional * Number(cfg.sec_fee_rate || 0) : 0;
      reg2 = st.side === 'sell' ? qty * Number(cfg.finra_taf_per_share || 0) : 0;
      if (st.side === 'sell' && Number(cfg.finra_taf_cap || 0) > 0) reg2 = Math.min(reg2, Number(cfg.finra_taf_cap));
    }
    const totalFee = comm + reg1 + reg2;
    const acctType = (st.account && st.account.account_type) || 'margin';
    const marginReq = (acctType === 'cash' || m === 'cn') ? notional : notional * 0.5;
    return { execPx, notional, slip, comm, reg1, reg2, reg1Lbl, reg2Lbl, totalFee, marginReq };
  }

  function estimateOptionPreview() {
    const qty = Math.max(0, Math.round(Number(st.optQty) || 0));
    const q = st.optQuote || findChainContract(st.optContract);
    if (!q || qty <= 0) return null;
    const isBuy = st.optAction === 'BTO' || st.optAction === 'BTC';
    const bid = Number(q.bid || 0);
    const ask = Number(q.ask || 0);
    const mid = (bid > 0 && ask > 0) ? (bid + ask) / 2 : Number(q.mark_price || q.last_price || ask || bid || 0);
    const execPx = st.orderType === 'limit' && Number(st.limitPrice) > 0
      ? Number(st.limitPrice)
      : (isBuy ? (ask > 0 ? ask : mid) : (bid > 0 ? bid : mid));
    if (execPx <= 0) return null;
    const cfg = defaultFeeCfg();
    const notional = qty * execPx * 100;
    const optCps = Number(cfg.option_commission_per_contract != null ? cfg.option_commission_per_contract : 0.65);
    const optMin = Number(cfg.option_min_commission != null ? cfg.option_min_commission : 1.0);
    const comm = (optCps === 0 && optMin === 0) ? 0 : Math.max(qty * optCps, optMin);
    const occOrf = qty * (Number(cfg.option_occ_fee != null ? cfg.option_occ_fee : 0.02) + Number(cfg.option_orf_fee != null ? cfg.option_orf_fee : 0.02905));
    const sec = isBuy ? 0 : notional * Number(cfg.sec_fee_rate || 0.0000206);
    const taf = isBuy ? 0 : qty * Number(cfg.option_finra_taf != null ? cfg.option_finra_taf : 0.00279);
    const totalFee = comm + occOrf + sec + taf;
    return { execPx, notional, comm, occOrf, sec, taf, totalFee, isBuy, mid, bid, ask };
  }

  function findChainContract(sym) {
    if (!sym) return null;
    const up = String(sym).toUpperCase();
    return st.optChain.find((c) => String(c.contract_symbol || '').toUpperCase() === up) || null;
  }

  async function ensurePresets() {
    if (st.presets || !root.QuantApi) return;
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/paper/fee-presets', undefined, { noAuth: true });
    if (res.ok && res.data) {
      st.presets = res.data.presets || {};
      st.marketsCfg = res.data.markets || {};
      st.regT = res.data.reg_t || {};
    }
  }

  async function fetchOverview() {
    if (!root.QuantApi || !isLoggedIn()) { renderPage(); return; }
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/paper/overview');
    if (res.ok && res.data) st.overview = res.data;
    renderPage();
  }

  async function fetchQuote(sym) {
    if (!root.QuantApi || !isLoggedIn() || !sym) return;
    const res = await root.QuantApi.requestDetailed('GET', `/api/v1/paper/quote?symbol=${encodeURIComponent(sym)}`);
    if (res.ok && res.data) {
      if (res.data.asset_class === 'option') st.optQuote = res.data;
      else st.quote = res.data;
      if (!st.limitPrice) st.limitPrice = Number(res.data.mark_price).toFixed(2);
    } else if (st.ticketMode === 'option') {
      st.optQuote = null;
    } else {
      st.quote = null;
    }
    renderPage();
  }

  async function loadOptionChain(und, keepContract) {
    const target = String(und || st.optUnderlying || 'AAPL').trim().toUpperCase();
    if (!target || !root.QuantApi) return;
    st.optUnderlying = target;
    st.optChainLoading = true;
    renderPage();
    const res = await root.QuantApi.requestDetailed('GET', `/api/v1/options/chain?symbol=${encodeURIComponent(target)}&limit=1500`, undefined, { timeoutMs: 25000 });
    st.optChainLoading = false;
    if (res.ok && res.data && Array.isArray(res.data.contracts)) {
      st.optChain = res.data.contracts;
      st.optExps = res.data.expirations || [];
      st.optChainLoadedFor = target;
      if (!st.comboExp && st.optExps.length) st.comboExp = st.optExps[0];
      const keepUp = keepContract ? String(keepContract).toUpperCase() : '';
      if (keepUp) {
        st.optContract = keepUp;
        st.optExpFilter = 'ALL';
        st.optTypeFilter = 'ALL';
        if (!findChainContract(keepUp) && isLoggedIn()) {
          const qr0 = await root.QuantApi.requestDetailed('GET', `/api/v1/paper/quote?symbol=${encodeURIComponent(keepUp)}&asset_class=option`);
          if (qr0.ok && qr0.data) {
            st.optQuote = qr0.data;
            st.optChain.unshift(qr0.data);
          }
        }
      } else if (!findChainContract(st.optContract)) {
        const filtered = getFilteredChain();
        const picked = filtered.find((c) => Number(c.bid) > 0 && Number(c.ask) > 0) || filtered[0];
        st.optContract = picked ? picked.contract_symbol : '';
      }
      autoPickComboLegs();
      if (st.optContract) {
        const c = findChainContract(st.optContract);
        if (c) st.optQuote = Object.assign({ mark_price: (Number(c.bid) + Number(c.ask)) / 2 || Number(c.last_price) || 0 }, c);
        if (isLoggedIn()) {
          const qr = await root.QuantApi.requestDetailed('GET', `/api/v1/paper/quote?symbol=${encodeURIComponent(st.optContract)}&asset_class=option`);
          if (qr.ok && qr.data) st.optQuote = qr.data;
        }
      }
    } else {
      st.optChain = [];
      st.optExps = [];
      st.optContract = '';
      setMsg(res.error || `未能加载 ${target} 期权链`, 'error');
    }
    renderPage();
  }

  function getFilteredChain() {
    return st.optChain.filter((c) => {
      if (st.optExpFilter !== 'ALL' && c.expiration !== st.optExpFilter) return false;
      if (st.optTypeFilter !== 'ALL' && String(c.option_type).toLowerCase() !== st.optTypeFilter) return false;
      return true;
    }).sort((a, b) => (Number(a.strike) - Number(b.strike)) || String(a.option_type).localeCompare(String(b.option_type)));
  }

  function autoPickComboLegs() {
    const exp = st.comboExp || (st.optExps && st.optExps[0]) || '';
    if (!exp) return;
    st.comboExp = exp;
    const sameExp = st.optChain.filter((c) => c.expiration === exp);
    const wantType = st.comboTemplate === 'bear_put' ? 'put' : 'call';
    const typed = sameExp.filter((c) => String(c.option_type).toLowerCase() === wantType && Number(c.ask) > 0)
      .sort((a, b) => Number(a.strike) - Number(b.strike));
    if (st.comboTemplate === 'covered_call') {
      const spot = Number((typed[0] && typed[0].underlying_price) || (st.quote && st.quote.mark_price) || 0);
      const otm = typed.find((c) => Number(c.strike) >= spot * 1.02) || typed[Math.floor(typed.length / 2)] || typed[0];
      st.comboLeg1 = st.optUnderlying;
      st.comboLeg2 = otm ? otm.contract_symbol : '';
    } else if (typed.length >= 2) {
      const midIdx = Math.max(0, Math.min(typed.length - 2, Math.floor(typed.length / 2)));
      st.comboLeg1 = typed[midIdx].contract_symbol;
      st.comboLeg2 = typed[midIdx + 1].contract_symbol;
    } else if (typed.length === 1) {
      st.comboLeg1 = typed[0].contract_symbol;
      st.comboLeg2 = typed[0].contract_symbol;
    }
  }

  async function refreshAccount(loadHistory) {
    if (!root.QuantApi || !isLoggedIn()) { renderPage(); return; }
    await ensurePresets();
    if (st.market === 'compare') {
      await fetchOverview();
      return;
    }
    const m = activeMkt();
    const res = await root.QuantApi.requestDetailed('GET', `/api/v1/paper/account?market=${m}`);
    if (res.ok && res.data) {
      st.account = res.data.account;
      st.summary = res.data.summary;
      st.positions = res.data.positions || [];
      if (!st.cfgDraft && st.account) syncCfgDraftFromAccount();
    }
    if (loadHistory !== false) {
      const [ordRes, fillRes, ledRes, eqRes] = await Promise.all([
        root.QuantApi.requestDetailed('GET', `/api/v1/paper/orders?market=${m}&limit=100`),
        root.QuantApi.requestDetailed('GET', `/api/v1/paper/fills?market=${m}&limit=100`),
        root.QuantApi.requestDetailed('GET', `/api/v1/paper/ledger?market=${m}&limit=100`),
        root.QuantApi.requestDetailed('GET', `/api/v1/paper/equity-curve?market=${m}&limit=365`),
      ]);
      if (ordRes.ok && ordRes.data) st.orders = ordRes.data.orders || [];
      if (fillRes.ok && fillRes.data) st.fills = fillRes.data.fills || [];
      if (ledRes.ok && ledRes.data) st.ledger = ledRes.data.ledger || [];
      if (eqRes.ok && eqRes.data) st.curve = eqRes.data.curve || [];
    }
    if (m === 'us' && st.ticketMode === 'option' && st.optContract) {
      await fetchQuote(st.optContract);
    } else if (m === 'us' && st.ticketMode === 'option' && !st.optChain.length) {
      await loadOptionChain(st.optUnderlying, false);
    } else {
      await fetchQuote(st.symbol);
    }
  }

  function syncCfgDraftFromAccount() {
    if (!st.account) return;
    st.cfgDraft = {
      account_type: st.account.account_type || (activeMkt() === 'cn' ? 'cash' : 'margin'),
      fee_preset: st.account.fee_preset || (activeMkt() === 'cn' ? 'cn_standard' : (activeMkt() === 'crypto' ? 'crypto_binance' : 'ibkr_tiered')),
      pdt_enforced: Boolean(st.account.pdt_enforced),
      fee_config: Object.assign({}, st.account.fee_config || defaultFeeCfg()),
    };
  }

  function switchMarket(mkt) {
    if (!['us', 'cn', 'crypto', 'compare'].includes(mkt)) return;
    st.market = mkt;
    st.cfgDraft = null;
    st.quote = null;
    st.limitPrice = '';
    st.side = 'buy';
    setMsg('', 'info');
    if (mkt === 'compare') {
      renderPage();
      fetchOverview();
      return;
    }
    const meta = MARKET_META[mkt];
    st.symbol = meta.defSymbol;
    st.qty = meta.defQty;
    st.cashAmount = meta.defCash;
    if (mkt !== 'us') st.ticketMode = 'equity';
    renderPage();
    if (isLoggedIn()) refreshAccount(true);
  }

  function setTicketMode(mode) {
    if (activeMkt() !== 'us') return;
    st.ticketMode = ['equity', 'option', 'combo'].includes(mode) ? mode : 'equity';
    setMsg('', 'info');
    if ((st.ticketMode === 'option' || st.ticketMode === 'combo') && st.optChainLoadedFor !== st.optUnderlying) {
      loadOptionChain(st.optUnderlying, st.optContract);
      return;
    }
    if (st.ticketMode === 'combo') autoPickComboLegs();
    renderPage();
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    const up = String(sym).trim().toUpperCase();
    const symMkt = inferMarketFromSym(up);
    if (symMkt === activeMkt() && up !== st.symbol) {
      st.symbol = up;
      st.quote = null;
      st.limitPrice = '';
    }
    if (symMkt === 'us' && !up.includes(' ')) {
      st.optUnderlying = up;
    }
  }

  function ensureSymbolSynced(sym) {
    if (st._skipNextSync) {
      st._skipNextSync = false;
      return;
    }
    if (sym) {
      const m = inferMarketFromSym(sym);
      if (st.market !== 'compare' && m === st.market) setActiveSymbol(sym);
    }
    if (isLoggedIn()) refreshAccount(true);
    else renderPage();
  }

  function openTradeTicket(sym, side, strategyId) {
    const target = String(sym || st.symbol || 'AAPL').trim().toUpperCase();
    const m = inferMarketFromSym(target);
    st._skipNextSync = true;
    st.market = m;
    st.ticketMode = 'equity';
    st.symbol = target;
    st.qty = MARKET_META[m].defQty;
    st.cashAmount = MARKET_META[m].defCash;
    st.cfgDraft = null;
    st.quote = null;
    st.limitPrice = '';
    if (side === 'buy' || side === 'sell') st.side = side;
    if (strategyId) st.strategyId = String(strategyId).trim().slice(0, 60);
    if (isLoggedIn()) refreshAccount(true);
    else renderPage();
  }

  async function openOptionTrade(underlying, contractSymbol, side) {
    const und = String(underlying || 'AAPL').trim().toUpperCase();
    const cs = String(contractSymbol || '').trim().toUpperCase();
    st._skipNextSync = true;
    st.market = 'us';
    st.ticketMode = 'option';
    st.cfgDraft = null;
    st.optUnderlying = und;
    st.optContract = cs;
    st.optAction = side === 'sell' ? 'STO' : 'BTO';
    st.optQty = '1';
    st.limitPrice = '';
    setMsg('', 'info');
    if (isLoggedIn()) {
      await refreshAccount(false);
      await loadOptionChain(und, cs);
    } else {
      renderPage();
    }
  }

  function switchSubTab(tab) {
    st.subTab = tab;
    if (tab === 'config' && st.account && !st.cfgDraft) syncCfgDraftFromAccount();
    setMsg('', 'info');
    renderPage();
  }

  function setSide(side) {
    st.side = side === 'sell' ? 'sell' : 'buy';
    renderPage();
  }

  function setOptAction(act) {
    if (!['BTO', 'STC', 'STO', 'BTC'].includes(act)) return;
    st.optAction = act;
    renderPage();
  }

  function setOrderType(ot) {
    st.orderType = ot === 'limit' ? 'limit' : 'market';
    renderPage();
  }

  function onSymbolInputChange(val) { st.symbol = String(val || '').trim().toUpperCase(); }
  function onQtyInput(val) { st.qty = val; renderTicketPreviewOnly(); }
  function onOptQtyInput(val) { st.optQty = val; renderTicketPreviewOnly(); }
  function onLimitPriceInput(val) { st.limitPrice = val; renderTicketPreviewOnly(); }
  function onStrategyChange(val) { st.strategyId = val; }
  function onNoteChange(val) { st.note = val; }

  function onOptExpChange(val) {
    st.optExpFilter = val || 'ALL';
    const filtered = getFilteredChain();
    const picked = filtered[0];
    st.optContract = picked ? picked.contract_symbol : '';
    renderPage();
    if (st.optContract && isLoggedIn()) fetchQuote(st.optContract);
  }

  function onOptTypeChange(val) {
    st.optTypeFilter = val || 'ALL';
    const filtered = getFilteredChain();
    const picked = filtered[0];
    st.optContract = picked ? picked.contract_symbol : '';
    renderPage();
    if (st.optContract && isLoggedIn()) fetchQuote(st.optContract);
  }

  function onOptContractChange(val) {
    st.optContract = String(val || '').toUpperCase();
    const c = findChainContract(st.optContract);
    if (c) st.optQuote = Object.assign({ mark_price: (Number(c.bid) + Number(c.ask)) / 2 || Number(c.last_price) || 0 }, c);
    renderPage();
    if (st.optContract && isLoggedIn()) fetchQuote(st.optContract);
  }

  function onComboTemplateChange(val) {
    st.comboTemplate = val || 'bull_call';
    autoPickComboLegs();
    renderPage();
  }

  function onComboExpChange(val) {
    st.comboExp = val || '';
    autoPickComboLegs();
    renderPage();
  }

  function onComboLegChange(idx, val) {
    if (idx === 1) st.comboLeg1 = String(val || '').toUpperCase();
    else st.comboLeg2 = String(val || '').toUpperCase();
    renderTicketPreviewOnly();
  }

  function onComboQtyInput(val) {
    st.comboQty = val;
    renderTicketPreviewOnly();
  }

  function quickSetQty(qStr) {
    st.qty = String(qStr);
    const el = document.getElementById('ptQtyInput');
    if (el) el.value = st.qty;
    renderTicketPreviewOnly();
  }

  function quickSizePct(pct) {
    const bp = Number((st.summary && st.summary.buying_power) || 0);
    const px = st.orderType === 'limit' && Number(st.limitPrice) > 0
      ? Number(st.limitPrice)
      : Number((st.quote && st.quote.mark_price) || 0);
    if (bp <= 0 || px <= 0) return;
    let qtyNum = (bp * pct) / px;
    if (activeMkt() === 'cn') {
      qtyNum = Math.max(100, Math.floor(qtyNum / 100) * 100);
      st.qty = String(qtyNum);
    } else if (activeMkt() === 'crypto') {
      st.qty = Math.max(0.0001, Math.floor(qtyNum * 10000) / 10000).toFixed(4);
    } else {
      st.qty = String(Math.max(1, Math.floor(qtyNum)));
    }
    const el = document.getElementById('ptQtyInput');
    if (el) el.value = st.qty;
    renderTicketPreviewOnly();
  }

  function quickCloseSymbol(sym) {
    const pos = st.positions.find((p) => p.symbol === sym);
    if (!pos) return;
    if (pos.asset_class === 'option') {
      st.ticketMode = 'option';
      st.optContract = sym;
      st.optUnderlying = (pos.option_meta && pos.option_meta.underlying) || st.optUnderlying;
      st.optAction = Number(pos.qty) > 0 ? 'STC' : 'BTC';
      st.optQty = String(Math.abs(Number(pos.qty)));
      st.strategyId = 'manual_close';
      renderPage();
      fetchQuote(sym);
      return;
    }
    st.ticketMode = 'equity';
    st.symbol = sym;
    st.side = Number(pos.qty) > 0 ? 'sell' : 'buy';
    st.orderType = 'market';
    st.qty = String(Math.abs(Number(pos.qty)));
    st.strategyId = 'manual_close';
    renderPage();
    fetchQuote(sym);
  }

  function renderTicketPreviewOnly() {
    const box = document.getElementById('ptFeePreview');
    if (!box) return;
    if (activeMkt() === 'us' && st.ticketMode === 'option') {
      const p = estimateOptionPreview();
      if (!p) { box.innerHTML = '<div class="pt-prev-empty">选择期权合约并加载报价后预估权利金与费用</div>'; return; }
      box.innerHTML = `
        <div class="pt-prev-row"><span>${p.isBuy ? '预估买入价 (Ask)' : '预估卖出价 (Bid)'}</span><strong class="mono">${fmtUsd(p.execPx, 2)} × 100</strong></div>
        <div class="pt-prev-row"><span>合约名义权利金 (100x)</span><strong class="mono">${fmtUsd(p.notional)}</strong></div>
        <div class="pt-prev-row"><span>期权佣金</span><span class="mono">${fmtUsd(p.comm)}</span></div>
        <div class="pt-prev-row"><span>OCC / ORF 清算规费</span><span class="mono">${fmtUsd(p.occOrf, 4)}</span></div>
        <div class="pt-prev-row"><span>SEC / FINRA TAF (卖)</span><span class="mono">${fmtUsd(p.sec + p.taf, 4)}</span></div>
        <div class="pt-prev-row total"><span>现金费用合计</span><strong class="mono">${fmtUsd(p.totalFee)}</strong></div>
      `;
      return;
    }
    if (activeMkt() === 'us' && st.ticketMode === 'combo') {
      const q1 = findChainContract(st.comboLeg1);
      const q2 = findChainContract(st.comboLeg2);
      const cnt = Math.max(1, Math.round(Number(st.comboQty) || 1));
      if (!q2) { box.innerHTML = '<div class="pt-prev-empty">加载期权链并选择组合腿后预估</div>'; return; }
      if (st.comboTemplate === 'covered_call') {
        const spot = Number(q2.underlying_price || (st.quote && st.quote.mark_price) || 0);
        const credit = Number(q2.bid || q2.last_price || 0) * 100 * cnt;
        box.innerHTML = `
          <div class="pt-prev-row"><span>Leg1 买入 ${esc(st.optUnderlying)}</span><strong class="mono">${cnt * 100} 股</strong></div>
          <div class="pt-prev-row"><span>Leg2 卖出备兑 Call</span><strong class="mono">-${cnt} 张 @ ${fmtUsd(q2.bid || q2.last_price || 0)}</strong></div>
          <div class="pt-prev-row"><span>收取权利金 (估算)</span><span class="mono pos">+${fmtUsd(credit)}</span></div>
          <div class="pt-prev-row total"><span>正股成本净额</span><strong class="mono">${fmtUsd(spot * 100 * cnt - credit)}</strong></div>
        `;
      } else if (q1) {
        const debit = (Number(q1.ask || q1.last_price || 0) - Number(q2.bid || q2.last_price || 0)) * 100 * cnt;
        const width = Math.abs(Number(q2.strike) - Number(q1.strike)) * 100 * cnt;
        box.innerHTML = `
          <div class="pt-prev-row"><span>Leg1 BTO 行权价 $${Number(q1.strike).toFixed(1)}</span><span class="mono">${fmtUsd(q1.ask || q1.last_price || 0)}</span></div>
          <div class="pt-prev-row"><span>Leg2 STO 行权价 $${Number(q2.strike).toFixed(1)}</span><span class="mono">${fmtUsd(q2.bid || q2.last_price || 0)}</span></div>
          <div class="pt-prev-row"><span>最大价差宽度</span><span class="mono">${fmtUsd(width)}</span></div>
          <div class="pt-prev-row total"><span>${debit >= 0 ? '预估净支出 (Debit)' : '预估净收入 (Credit)'}</span><strong class="mono">${fmtUsd(Math.abs(debit))}</strong></div>
        `;
      }
      return;
    }
    const p = estimateEquityPreview();
    if (!p) { box.innerHTML = '<div class="pt-prev-empty">输入数量并获取行情后实时预估费用与保证金</div>'; return; }
    box.innerHTML = `
      <div class="pt-prev-row"><span>预估成交价</span><strong class="mono">${fmtMoney(p.execPx, 4)}</strong></div>
      <div class="pt-prev-row"><span>成交金额 (Notional)</span><strong class="mono">${fmtMoney(p.notional)}</strong></div>
      <div class="pt-prev-row"><span>滑点损耗</span><span class="mono">${fmtMoney(p.slip)}</span></div>
      <div class="pt-prev-row"><span>券商佣金</span><span class="mono">${fmtMoney(p.comm)}</span></div>
      <div class="pt-prev-row"><span>${esc(p.reg1Lbl)} / ${esc(p.reg2Lbl)}</span><span class="mono">${fmtMoney(p.reg1, 4)} / ${fmtMoney(p.reg2, 4)}</span></div>
      <div class="pt-prev-row total"><span>现金手续费合计</span><strong class="mono">${fmtMoney(p.totalFee)}</strong></div>
      <div class="pt-prev-row"><span>预计占用资金/保证金</span><span class="mono">${fmtMoney(p.marginReq)}</span></div>
    `;
  }

  async function submitOrder(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    const m = activeMkt();

    if (m === 'us' && st.ticketMode === 'combo') {
      await submitComboOrder();
      return;
    }

    if (m === 'us' && st.ticketMode === 'option') {
      const qty = Math.round(Number(st.optQty));
      if (!st.optContract || !(qty > 0)) {
        setMsg('请选择有效的期权合约与正整数张数', 'error'); renderPage(); return;
      }
      const payload = {
        market: 'us',
        asset_class: 'option',
        action: st.optAction,
        symbol: st.optContract,
        side: (st.optAction === 'BTO' || st.optAction === 'BTC') ? 'buy' : 'sell',
        order_type: st.orderType,
        qty,
        strategy_id: (st.strategyId || 'opt_manual').trim(),
        note: (st.note || '').trim(),
        client_order_id: `opt_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      };
      if (st.orderType === 'limit') {
        const lp = Number(st.limitPrice);
        if (!(lp > 0)) { setMsg('限价单必须输入大于 0 的限价', 'error'); renderPage(); return; }
        payload.limit_price = lp;
      }
      st.busy = true; setMsg('', 'info'); renderPage();
      const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/orders', payload);
      st.busy = false;
      if (!res.ok) { setMsg(res.error || '期权下单失败', 'error'); renderPage(); return; }
      const ord = res.data.order || {};
      const fill = res.data.fill;
      if (ord.status === 'filled' && fill) {
        setMsg(`期权成交：${ord.action} ${ord.filled_qty}张 ${ord.symbol} @ ${fmtUsd(fill.exec_price, 2)} (100x 名义 ${fmtUsd(fill.notional)})，总费用 ${fmtUsd(fill.total_fee)}`, 'ok');
      } else if (ord.status === 'open') {
        setMsg(`期权限价挂单已提交：${ord.action} ${ord.qty}张 ${ord.symbol} @ ${fmtUsd(ord.limit_price, 2)}`, 'info');
      } else if (ord.status === 'rejected') {
        setMsg(`期权订单被拒：${ord.reject_reason || '保证金/风控限制'}`, 'error');
      }
      await refreshAccount(true);
      return;
    }

    const symEl = document.getElementById('ptSymbolInput');
    const sym = (symEl ? symEl.value : st.symbol).trim().toUpperCase();
    st.symbol = sym;
    const qty = Number(st.qty);
    if (!sym || !(qty > 0)) {
      setMsg('请输入有效的标的代码和大于 0 的数量', 'error'); renderPage(); return;
    }
    const payload = {
      market: m,
      symbol: sym,
      side: st.side,
      order_type: st.orderType,
      qty,
      strategy_id: (st.strategyId || 'manual').trim(),
      note: (st.note || '').trim(),
      client_order_id: `ui_${m}_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
    };
    if (st.orderType === 'limit') {
      const lp = Number(st.limitPrice);
      if (!(lp > 0)) { setMsg('限价单必须输入大于 0 的限价价格', 'error'); renderPage(); return; }
      payload.limit_price = lp;
    }
    st.busy = true; setMsg('', 'info'); renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/orders', payload);
    st.busy = false;
    if (!res.ok) { setMsg(res.error || '下单失败', 'error'); renderPage(); return; }
    const ord = res.data.order || {};
    const fill = res.data.fill;
    if (ord.status === 'filled' && fill) {
      setMsg(`成交成功：${ord.side.toUpperCase()} ${ord.filled_qty} ${ord.symbol} @ ${fmtMoney(fill.exec_price, 4)}，手续费 ${fmtMoney(fill.total_fee)}`, 'ok');
    } else if (ord.status === 'open') {
      setMsg(`已挂单：限价 ${ord.side.toUpperCase()} ${ord.qty} ${ord.symbol} @ ${fmtMoney(ord.limit_price)}`, 'info');
    } else if (ord.status === 'rejected') {
      setMsg(`订单被拒：${ord.reject_reason || '风控限制'}`, 'error');
    }
    await refreshAccount(true);
  }

  async function submitComboOrder() {
    const qty = Math.max(1, Math.round(Number(st.comboQty) || 1));
    let legs = [];
    let stratName = st.comboTemplate;
    if (st.comboTemplate === 'covered_call') {
      if (!st.optUnderlying || !st.comboLeg2) { setMsg('请选择正股与备兑 Call 合约', 'error'); renderPage(); return; }
      legs = [
        { symbol: st.optUnderlying, asset_class: 'equity', side: 'buy', qty: qty * 100 },
        { symbol: st.comboLeg2, asset_class: 'option', action: 'STO', side: 'sell', qty },
      ];
      stratName = 'covered_call';
    } else {
      if (!st.comboLeg1 || !st.comboLeg2 || st.comboLeg1 === st.comboLeg2) {
        setMsg('请为价差组合选择两条不同的期权合约', 'error'); renderPage(); return;
      }
      legs = [
        { symbol: st.comboLeg1, asset_class: 'option', action: 'BTO', side: 'buy', qty },
        { symbol: st.comboLeg2, asset_class: 'option', action: 'STO', side: 'sell', qty },
      ];
    }
    st.busy = true; setMsg('', 'info'); renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/orders/combo', {
      market: 'us',
      strategy_name: stratName,
      strategy_id: stratName,
      legs,
      client_order_id: `cmb_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
    });
    st.busy = false;
    if (!res.ok) { setMsg(res.error || '组合下单失败', 'error'); renderPage(); return; }
    if (res.data.status === 'rejected') {
      setMsg(`组合被拒：${res.data.reject_reason || '保证金不足'}`, 'error');
      renderPage();
      return;
    }
    setMsg(`组合单成交 (${res.data.combo_id})：净现金变动 ${fmtSignedMoney(res.data.net_cash_delta, '$')}，总费用 ${fmtUsd(res.data.total_fees)}`, 'ok');
    await refreshAccount(true);
  }

  async function cancelOrder(orderId) {
    if (!root.QuantApi || !isLoggedIn()) return;
    const res = await root.QuantApi.requestDetailed('DELETE', `/api/v1/paper/orders/${orderId}`);
    if (!res.ok) { setMsg(res.error || '撤单失败', 'error'); renderPage(); return; }
    setMsg(`已撤销挂单 #${orderId}`, 'ok');
    await refreshAccount(true);
  }

  async function runMarkToMarket(accrueInterest) {
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    const m = activeMkt();
    st.busy = true; renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/mark-to-market', { market: m, accrue_interest: Boolean(accrueInterest) });
    st.busy = false;
    if (!res.ok) { setMsg(res.error || '盯市结算失败', 'error'); renderPage(); return; }
    setMsg(`盯市刷新完成：成交限价单 ${res.data.filled_limit_orders || 0} 笔，到期结算期权 ${res.data.settled_expired_options || 0} 笔，计提利息 ${fmtMoney(res.data.interest_charged || 0)}`, 'ok');
    await refreshAccount(true);
  }

  async function submitCashAction(action) {
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    const m = activeMkt();
    const amtEl = document.getElementById('ptCashAmount');
    const noteEl = document.getElementById('ptCashNote');
    const amount = Number(amtEl ? amtEl.value : st.cashAmount);
    const note = noteEl ? noteEl.value.trim() : st.cashNote;
    st.cashAmount = amtEl ? amtEl.value : st.cashAmount;
    st.cashNote = note;
    if (!(amount > 0)) { setMsg('请输入大于 0 的金额', 'error'); renderPage(); return; }
    st.busy = true; renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/account/cash', { market: m, action, amount, note });
    st.busy = false;
    if (!res.ok) { setMsg(res.error || '资金操作失败', 'error'); renderPage(); return; }
    const labelMap = { deposit: '已追加资金', withdraw: '已提取资金', reset: '已重置模拟盘资金至' };
    setMsg(`${labelMap[action] || '操作完成'} ${fmtMoney(amount)}`, 'ok');
    await refreshAccount(true);
  }

  function onPresetSelect(presetId) {
    if (!st.cfgDraft) syncCfgDraftFromAccount();
    st.cfgDraft.fee_preset = presetId;
    if (st.presets && st.presets[presetId]) {
      st.cfgDraft.fee_config = Object.assign({}, st.cfgDraft.fee_config, st.presets[presetId]);
    }
    renderPage();
  }

  function onCfgField(field, val) {
    if (!st.cfgDraft) syncCfgDraftFromAccount();
    if (field === 'account_type') st.cfgDraft.account_type = val;
    else if (field === 'pdt_enforced') st.cfgDraft.pdt_enforced = Boolean(val);
    else {
      st.cfgDraft.fee_preset = 'custom';
      st.cfgDraft.fee_config[field] = val === '' ? 0 : Number(val);
    }
  }

  async function saveAccountConfig(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || !isLoggedIn() || !st.cfgDraft || st.busy) return;
    const m = activeMkt();
    st.busy = true; renderPage();
    const payload = Object.assign({ market: m }, st.cfgDraft);
    const res = await root.QuantApi.requestDetailed('PATCH', '/api/v1/paper/account/config', payload);
    st.busy = false;
    if (!res.ok) { setMsg(res.error || '保存费率设置失败', 'error'); renderPage(); return; }
    st.account = res.data.account;
    st.summary = res.data.summary;
    st.positions = res.data.positions || [];
    syncCfgDraftFromAccount();
    setMsg('账户类型与费率设置已保存至云端', 'ok');
    renderPage();
  }

  function copyApiSnippet() {
    const pre = document.getElementById('ptApiSnippet');
    if (!pre || !navigator || !navigator.clipboard) return;
    navigator.clipboard.writeText(pre.textContent || '').then(() => { setMsg('已复制 Python 下单代码', 'ok'); renderPage(); }).catch(() => {});
  }

  function renderEquitySvg() {
    const pts = st.curve || [];
    if (pts.length < 1) return '<div class="pt-empty">暂无净值快照</div>';
    const w = 680; const h = 190; const padL = 66; const padR = 16; const padT = 18; const padB = 28;
    const vals = pts.map((p) => Number(p.equity || 0));
    let minV = Math.min(...vals); let maxV = Math.max(...vals);
    if (Math.abs(maxV - minV) < 1) { minV -= Math.max(100, minV * 0.01); maxV += Math.max(100, maxV * 0.01); }
    const iw = w - padL - padR; const ih = h - padT - padB;
    const xOf = (i) => pts.length === 1 ? padL + iw / 2 : padL + (i / (pts.length - 1)) * iw;
    const yOf = (v) => padT + ih - ((v - minV) / (maxV - minV)) * ih;
    const lineD = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(Number(p.equity)).toFixed(1)}`).join(' ');
    const areaD = `${lineD} L${xOf(pts.length - 1).toFixed(1)},${(padT + ih).toFixed(1)} L${xOf(0).toFixed(1)},${(padT + ih).toFixed(1)} Z`;
    const color = MARKET_META[activeMkt()].color;
    return `
      <svg viewBox="0 0 ${w} ${h}" class="pt-equity-svg" preserveAspectRatio="xMidYMid meet">
        <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="3,3" />
        <line x1="${padL}" y1="${padT + ih}" x2="${w - padR}" y2="${padT + ih}" stroke="rgba(255,255,255,0.12)" />
        <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtMoney(maxV, 0))}</text>
        <text x="${padL - 8}" y="${padT + ih}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtMoney(minV, 0))}</text>
        <text x="${padL}" y="${h - 8}" fill="#94a3b8" font-size="10">${esc(pts[0].snap_date || '')}</text>
        <text x="${w - padR}" y="${h - 8}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(pts[pts.length - 1].snap_date || '')}</text>
        <path d="${areaD}" fill="${color}" fill-opacity="0.14" />
        <path d="${lineD}" fill="none" stroke="${color}" stroke-width="2.2" />
        <circle cx="${xOf(pts.length - 1).toFixed(1)}" cy="${yOf(vals[vals.length - 1]).toFixed(1)}" r="4" fill="${color}" />
      </svg>
    `;
  }

  function renderCompareSvg(markets) {
    const w = 760; const h = 220; const padL = 56; const padR = 20; const padT = 20; const padB = 30;
    const allDates = Array.from(new Set(markets.flatMap((m) => (m.curve || []).map((pt) => pt.snap_date)))).sort();
    if (!allDates.length) return '<div class="pt-empty">暂无跨市场净值数据</div>';
    const allVals = markets.flatMap((m) => (m.curve || []).map((pt) => Number(pt.return_pct || 0)));
    let minV = Math.min(0, ...allVals); let maxV = Math.max(0, ...allVals);
    if (Math.abs(maxV - minV) < 1) { minV -= 2; maxV += 2; }
    const iw = w - padL - padR; const ih = h - padT - padB;
    const xOf = (dt) => {
      const idx = allDates.indexOf(dt);
      return allDates.length === 1 ? padL + iw / 2 : padL + (idx / (allDates.length - 1)) * iw;
    };
    const yOf = (v) => padT + ih - ((v - minV) / (maxV - minV)) * ih;
    const y0 = yOf(0);
    const lines = markets.map((m) => {
      const c = MARKET_META[m.market] ? MARKET_META[m.market].color : '#00f5d4';
      const pts = m.curve || [];
      if (!pts.length) return '';
      const d = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.snap_date).toFixed(1)},${yOf(Number(p.return_pct || 0)).toFixed(1)}`).join(' ');
      const last = pts[pts.length - 1];
      return `<path d="${d}" fill="none" stroke="${c}" stroke-width="2.2" /><circle cx="${xOf(last.snap_date).toFixed(1)}" cy="${yOf(Number(last.return_pct || 0)).toFixed(1)}" r="4" fill="${c}" />`;
    }).join('');
    return `
      <svg viewBox="0 0 ${w} ${h}" class="pt-compare-svg" preserveAspectRatio="xMidYMid meet">
        <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${w - padR}" y2="${y0.toFixed(1)}" stroke="rgba(255,255,255,0.22)" stroke-dasharray="4,3" />
        <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#94a3b8" font-size="10">${maxV.toFixed(1)}%</text>
        <text x="${padL - 8}" y="${(y0 + 3).toFixed(1)}" text-anchor="end" fill="#cbd5e1" font-size="10">0.0%</text>
        <text x="${padL - 8}" y="${padT + ih}" text-anchor="end" fill="#94a3b8" font-size="10">${minV.toFixed(1)}%</text>
        <text x="${padL}" y="${h - 8}" fill="#94a3b8" font-size="10">${esc(allDates[0])}</text>
        <text x="${w - padR}" y="${h - 8}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(allDates[allDates.length - 1])}</text>
        ${lines}
      </svg>
    `;
  }

  function renderMarketTabs() {
    const items = [
      ['us', '美股账户 (USD)', '#00f5d4'],
      ['cn', 'A股账户 (CNY)', '#fbbf24'],
      ['crypto', '币圈账户 (USDT)', '#a78bfa'],
      ['compare', '跨市场收益对比', '#38bdf8'],
    ];
    return `
      <div class="pt-mkt-tabs">
        ${items.map(([id, lbl, clr]) => `
          <button type="button" class="pt-mkt-tab ${st.market === id ? 'active' : ''}" style="--pt-mkt-clr:${clr}" onclick="window.PaperTradingModule.switchMarket('${id}')">
            <span class="pt-mkt-dot" style="background:${clr}"></span>${lbl}
          </button>
        `).join('')}
      </div>
    `;
  }

  function renderCompareView() {
    const ov = st.overview;
    if (!ov || !Array.isArray(ov.markets)) {
      return '<div class="pt-empty"><i class="fas fa-spinner fa-spin"></i> 正在加载三市场账户汇总...</div>';
    }
    const cb = ov.combined_usd || {};
    return `
      <div class="pt-compare-banner">
        <div>
          <div class="k-label">跨市场折合总资产 (USD 估值 · 参考汇率 1 USD = ${ov.usdcny || 7.25} CNY)</div>
          <div class="pt-compare-total mono">${fmtUsd(cb.equity_usd)}</div>
        </div>
        <div class="pt-compare-pnl ${pnlCls(cb.total_pnl_usd)}">
          <div class="mono">${fmtSignedMoney(cb.total_pnl_usd, '$')}</div>
          <div class="mono">${fmtPct(cb.total_pnl_pct)}</div>
        </div>
      </div>
      <div class="pt-compare-grid">
        ${ov.markets.map((m) => {
          const s = m.summary || {};
          const clr = MARKET_META[m.market] ? MARKET_META[m.market].color : '#00f5d4';
          return `
            <div class="pt-compare-card" style="border-top:3px solid ${clr}">
              <div class="pt-compare-card-head">
                <strong>${esc(m.label)}</strong>
                <span class="pt-pill neutral">${esc(m.currency)}</span>
              </div>
              <div class="pt-compare-eq mono">${fmtMoney(s.equity, 2, m.currency_symbol)}</div>
              <div class="pt-compare-sub mono ${pnlCls(s.total_pnl)}">${fmtSignedMoney(s.total_pnl, m.currency_symbol)} (${fmtPct(s.total_pnl_pct)})</div>
              <div class="pt-compare-meta">
                <span>持仓 ${m.positions_count || 0}</span>
                <span>费息 ${fmtMoney(Number(s.total_fees_paid || 0) + Number(s.total_interest_paid || 0), 2, m.currency_symbol)}</span>
                <span>折合 ${fmtUsd(m.equity_usd, 0)}</span>
              </div>
              <button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.switchMarket('${esc(m.market)}')">进入${esc(m.short_label)}账户</button>
            </div>
          `;
        }).join('')}
      </div>
      <div class="pt-card-sub">
        <div class="pt-compare-legend">
          <h4>归一化收益率曲线 (%)</h4>
          <span><i style="background:#00f5d4"></i>美股</span>
          <span><i style="background:#fbbf24"></i>A股</span>
          <span><i style="background:#a78bfa"></i>币圈</span>
        </div>
        ${renderCompareSvg(ov.markets)}
      </div>
    `;
  }

  function renderSubTabBody() {
    const m = activeMkt();
    const cs = curSym();
    if (st.subTab === 'positions') {
      if (!st.positions.length) return `<div class="pt-empty">当前${esc(MARKET_META[m].label)}无持仓。</div>`;
      return `
        <div class="pt-table-wrap">
          <table class="pt-table">
            <thead>
              <tr><th>标的</th><th>方向</th><th>数量</th><th>均价</th><th>最新价</th><th>市值</th><th>未实现盈亏</th><th>已实现盈亏</th><th>操作</th></tr>
            </thead>
            <tbody>
              ${st.positions.map((p) => {
                const isOpt = p.asset_class === 'option';
                const om = p.option_meta || {};
                const subTag = isOpt
                  ? `<div class="pt-opt-sub"><span class="pt-opt-badge">OPT 100x</span> ${esc((om.option_type || '').toUpperCase())} $${esc(om.strike || '')} · ${esc(om.expiration || '')} ${p.pos_delta != null ? `· Δ ${p.pos_delta}` : ''}</div>`
                  : '';
                return `
                  <tr>
                    <td class="mono"><strong>${esc(p.symbol)}</strong>${subTag}</td>
                    <td><span class="pt-pill ${p.side}">${p.side === 'long' ? '多头' : '空头'}</span></td>
                    <td class="mono">${Math.abs(Number(p.qty)).toLocaleString('en-US', { maximumFractionDigits: 6 })}${isOpt ? ' 张' : ''}</td>
                    <td class="mono">${fmtMoney(p.avg_cost, isOpt ? 2 : 4, cs)}</td>
                    <td class="mono">${fmtMoney(p.mark_price, isOpt ? 2 : 4, cs)}</td>
                    <td class="mono">${fmtMoney(p.market_value, 2, cs)}</td>
                    <td class="mono ${pnlCls(p.unrealized_pnl)}">${fmtSignedMoney(p.unrealized_pnl, cs)} (${fmtPct(p.unrealized_pnl_pct)})</td>
                    <td class="mono ${pnlCls(p.realized_pnl)}">${fmtSignedMoney(p.realized_pnl, cs)}</td>
                    <td><button type="button" class="pt-mini-btn danger" onclick="window.PaperTradingModule.quickCloseSymbol('${esc(p.symbol)}')">平仓</button></td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      `;
    }

    if (st.subTab === 'orders') {
      if (!st.orders.length) return '<div class="pt-empty">暂无委托记录。</div>';
      return `
        <div class="pt-table-wrap">
          <table class="pt-table">
            <thead>
              <tr><th>#</th><th>标的</th><th>指令</th><th>类型</th><th>数量/成交</th><th>价格</th><th>状态</th><th>策略</th><th>时间</th><th>操作</th></tr>
            </thead>
            <tbody>
              ${st.orders.map((o) => `
                <tr>
                  <td class="mono">${o.id}</td>
                  <td class="mono"><strong>${esc(o.symbol)}</strong>${o.asset_class === 'option' ? ' <span class="pt-opt-badge">OPT</span>' : ''}</td>
                  <td><span class="pt-pill ${o.side}">${esc(o.action || o.side.toUpperCase())}</span></td>
                  <td>${esc(o.order_type === 'limit' ? '限价' : (o.order_type === 'combo' ? '组合' : (o.order_type === 'expiry_settlement' ? '到期结算' : '市价')))}</td>
                  <td class="mono">${o.qty} / ${o.filled_qty || 0}</td>
                  <td class="mono">${o.avg_fill_price != null ? fmtMoney(o.avg_fill_price, 4, cs) : (o.limit_price ? fmtMoney(o.limit_price, 2, cs) : '市价')}</td>
                  <td><span class="pt-status ${esc(o.status)}" title="${esc(o.reject_reason || '')}">${esc(o.status)}</span></td>
                  <td class="mono">${esc(o.strategy_id || '-')}</td>
                  <td class="mono">${esc(String(o.created_at || '').slice(0, 16).replace('T', ' '))}</td>
                  <td>${o.status === 'open' ? `<button type="button" class="pt-mini-btn danger" onclick="window.PaperTradingModule.cancelOrder(${Number(o.id)})">撤单</button>` : '<span class="muted">-</span>'}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;
    }

    if (st.subTab === 'fills') {
      if (!st.fills.length) return '<div class="pt-empty">暂无成交明细。</div>';
      return `
        <div class="pt-table-wrap">
          <table class="pt-table">
            <thead>
              <tr><th>标的</th><th>指令</th><th>数量</th><th>成交价</th><th>金额</th><th>佣金</th><th>规费/税</th><th>已实现净盈亏</th><th>时间</th></tr>
            </thead>
            <tbody>
              ${st.fills.map((f) => `
                <tr>
                  <td class="mono"><strong>${esc(f.symbol)}</strong>${f.asset_class === 'option' ? ' <span class="pt-opt-badge">OPT</span>' : ''}</td>
                  <td><span class="pt-pill ${f.side}">${esc(f.action || f.side.toUpperCase())}</span></td>
                  <td class="mono">${f.qty}${f.asset_class === 'option' ? '张' : ''}</td>
                  <td class="mono">${fmtMoney(f.exec_price, 4, cs)}</td>
                  <td class="mono">${fmtMoney(f.notional, 2, cs)}</td>
                  <td class="mono">${fmtMoney(f.commission, 2, cs)}</td>
                  <td class="mono">${fmtMoney(Number(f.sec_fee) + Number(f.finra_taf), 4, cs)}</td>
                  <td class="mono ${pnlCls(f.realized_pnl_net)}">${fmtSignedMoney(f.realized_pnl_net, cs)}</td>
                  <td class="mono">${esc(String(f.filled_at || '').slice(0, 16).replace('T', ' '))}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;
    }

    if (st.subTab === 'cash') {
      return `
        <div class="pt-cash-controls">
          <div class="pt-cash-inputs">
            <label>金额 (${esc(MARKET_META[m].currency)})
              <input id="ptCashAmount" type="number" min="1" max="1000000000" step="1000" value="${esc(st.cashAmount)}" />
            </label>
            <label>备注
              <input id="ptCashNote" type="text" maxlength="160" placeholder="例如：策略初始化资金" value="${esc(st.cashNote)}" />
            </label>
          </div>
          <div class="pt-cash-btns">
            <button type="button" class="pt-btn ok" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('deposit')">追加充值</button>
            <button type="button" class="pt-btn ghost" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('withdraw')">提取资金</button>
            <button type="button" class="pt-btn warn" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('reset')">重置此市场账户</button>
          </div>
          <div class="pt-quick-caps">
            ${MARKET_META[m].quickCaps.map((v) => `<button type="button" class="pt-chip" onclick="document.getElementById('ptCashAmount').value='${v}'">${cs}${v.toLocaleString('en-US')}</button>`).join('')}
          </div>
        </div>
        <div class="pt-card-sub"><h4>净值曲线 (${esc(MARKET_META[m].currency)})</h4>${renderEquitySvg()}</div>
        <div class="pt-card-sub">
          <h4>资金流水</h4>
          <div class="pt-table-wrap">
            <table class="pt-table">
              <thead><tr><th>类型</th><th>变动金额</th><th>变动后现金</th><th>备注</th><th>时间</th></tr></thead>
              <tbody>
                ${st.ledger.map((l) => `
                  <tr>
                    <td><span class="pt-pill neutral">${esc(l.entry_type)}</span></td>
                    <td class="mono ${pnlCls(l.amount)}">${fmtSignedMoney(l.amount, cs)}</td>
                    <td class="mono">${fmtMoney(l.balance_after, 2, cs)}</td>
                    <td>${esc(l.note || '')}</td>
                    <td class="mono">${esc(String(l.created_at || '').slice(0, 16).replace('T', ' '))}</td>
                  </tr>
                `).join('') || '<tr><td colspan="5" class="muted">暂无流水</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
      `;
    }

    if (st.subTab === 'config') {
      const d = st.cfgDraft || { account_type: m === 'cn' ? 'cash' : 'margin', fee_preset: 'ibkr_tiered', pdt_enforced: false, fee_config: defaultFeeCfg() };
      const fc = d.fee_config || defaultFeeCfg();
      const presetEntries = st.presets ? Object.values(st.presets).filter((p) => (p.market || 'us') === m || p.id === 'custom') : [];
      return `
        <form class="pt-cfg-form" onsubmit="window.PaperTradingModule.saveAccountConfig(event)">
          <div class="pt-cfg-grid">
            <label>账户类型
              <select ${m === 'cn' ? 'disabled' : ''} onchange="window.PaperTradingModule.onCfgField('account_type', this.value)">
                <option value="margin" ${d.account_type === 'margin' ? 'selected' : ''}>保证金账户 (Margin)</option>
                <option value="cash" ${d.account_type === 'cash' ? 'selected' : ''}>现金账户 (Cash)</option>
              </select>
            </label>
            <label>费率模板
              <select onchange="window.PaperTradingModule.onPresetSelect(this.value)">
                ${presetEntries.map((p) => `<option value="${esc(p.id)}" ${d.fee_preset === p.id ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}
              </select>
            </label>
          </div>
          ${m === 'us' ? `
            <div class="pt-cfg-grid cols-3">
              <label>正股每股佣金<input type="number" step="0.0001" min="0" value="${fc.commission_per_share || 0}" onchange="window.PaperTradingModule.onCfgField('commission_per_share', this.value)" /></label>
              <label>正股最低佣金<input type="number" step="0.01" min="0" value="${fc.min_commission || 0}" onchange="window.PaperTradingModule.onCfgField('min_commission', this.value)" /></label>
              <label>期权每张佣金<input type="number" step="0.01" min="0" value="${fc.option_commission_per_contract != null ? fc.option_commission_per_contract : 0.65}" onchange="window.PaperTradingModule.onCfgField('option_commission_per_contract', this.value)" /></label>
              <label>期权最低佣金<input type="number" step="0.01" min="0" value="${fc.option_min_commission != null ? fc.option_min_commission : 1.0}" onchange="window.PaperTradingModule.onCfgField('option_min_commission', this.value)" /></label>
              <label>OCC 清算费/张<input type="number" step="0.001" min="0" value="${fc.option_occ_fee != null ? fc.option_occ_fee : 0.02}" onchange="window.PaperTradingModule.onCfgField('option_occ_fee', this.value)" /></label>
              <label>市价滑点 (bps)<input type="number" step="0.5" min="0" value="${fc.slippage_bps || 0}" onchange="window.PaperTradingModule.onCfgField('slippage_bps', this.value)" /></label>
            </div>
            <label class="pt-check-row">
              <input type="checkbox" ${d.pdt_enforced ? 'checked' : ''} onchange="window.PaperTradingModule.onCfgField('pdt_enforced', this.checked)" />
              <span>启用美股 PDT 规则限制（权益低于 $25,000 时，5日内禁止第 4 次日内回转）</span>
            </label>
          ` : `
            <div class="pt-cfg-grid cols-3">
              <label>按成交额费率<input type="number" step="0.00005" min="0" value="${fc.commission_rate || 0}" onchange="window.PaperTradingModule.onCfgField('commission_rate', this.value)" /></label>
              <label>单笔最低佣金<input type="number" step="0.5" min="0" value="${fc.min_commission || 0}" onchange="window.PaperTradingModule.onCfgField('min_commission', this.value)" /></label>
              <label>市价滑点 (bps)<input type="number" step="0.5" min="0" value="${fc.slippage_bps || 0}" onchange="window.PaperTradingModule.onCfgField('slippage_bps', this.value)" /></label>
            </div>
          `}
          <button type="submit" class="pt-btn ok" ${st.busy ? 'disabled' : ''}>保存设置到云端</button>
        </form>
      `;
    }

    const apiBase = (root.QuantApi && root.QuantApi.baseUrl) ? root.QuantApi.baseUrl : window.location.origin;
    const snippet = `import requests, uuid

API_BASE = "${apiBase}"
API_KEY = "sds_live_替换为你在账户中心生成的密钥"
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

# 1) 查看当前市场模拟账户 (market=us | cn | crypto)
print(requests.get(f"{API_BASE}/api/v1/paper/account?market=${m}", headers=HEADERS).json())

# 2) 下单示例
order = {
    "market": "${m}",
    "symbol": "${st.symbol}",
    "side": "buy",
    "order_type": "market",
    "qty": ${m === 'cn' ? 100 : (m === 'crypto' ? 0.05 : 5)},
    "client_order_id": str(uuid.uuid4()),
}
print(requests.post(f"{API_BASE}/api/v1/paper/orders", json=order, headers=HEADERS).json())`;

    return `
      <div class="pt-api-guide">
        <div class="pt-api-head">
          <div>
            <h4>Python 程序化模拟盘下单 API</h4>
            <p class="muted">支持美股正股、美股期权单腿/组合单 (<code>/api/v1/paper/orders/combo</code>)、A股及币圈隔离账户。</p>
          </div>
          <div class="pt-api-btns">
            <button type="button" class="pt-btn ghost" onclick="window.AuthModule && window.AuthModule.openModal('keys')">管理 API Key</button>
            <button type="button" class="pt-btn ok" onclick="window.PaperTradingModule.copyApiSnippet()">复制代码</button>
          </div>
        </div>
        <pre id="ptApiSnippet" class="pt-snippet">${esc(snippet)}</pre>
      </div>
    `;
  }

  function renderOrderTicket() {
    const m = activeMkt();
    const cs = curSym();
    const modeTabs = m === 'us' ? `
      <div class="pt-mode-tabs">
        <button type="button" class="${st.ticketMode === 'equity' ? 'active' : ''}" onclick="window.PaperTradingModule.setTicketMode('equity')">正股/ETF</button>
        <button type="button" class="${st.ticketMode === 'option' ? 'active' : ''}" onclick="window.PaperTradingModule.setTicketMode('option')">美股期权</button>
        <button type="button" class="${st.ticketMode === 'combo' ? 'active' : ''}" onclick="window.PaperTradingModule.setTicketMode('combo')">期权组合</button>
      </div>
    ` : '';

    if (m === 'us' && st.ticketMode === 'option') {
      const filtered = getFilteredChain();
      const oq = st.optQuote;
      const optLabel = oq
        ? `Bid $${Number(oq.bid || 0).toFixed(2)} / Ask $${Number(oq.ask || 0).toFixed(2)} · Δ ${Number(oq.delta || 0).toFixed(2)} · Θ ${Number(oq.theta || 0).toFixed(2)}`
        : '点击加载期权链并选择合约';
      const isBuy = st.optAction === 'BTO' || st.optAction === 'BTC';
      return `
        <form class="pt-ticket" onsubmit="window.PaperTradingModule.submitOrder(event)">
          ${modeTabs}
          <div class="pt-ticket-head">
            <h3>期权单腿下单</h3>
            <button type="button" class="pt-mini-btn" ${st.optChainLoading ? 'disabled' : ''} onclick="window.PaperTradingModule.loadOptionChain(document.getElementById('ptOptUndInput').value, false)">${st.optChainLoading ? '加载中' : '加载期权链'}</button>
          </div>
          <label>标的 Underlying
            <input id="ptOptUndInput" type="text" value="${esc(st.optUnderlying)}" placeholder="AAPL / NVDA / SPY" />
          </label>
          <div class="pt-opt-box">
            <div class="pt-ticket-meta">
              <label>到期日
                <select onchange="window.PaperTradingModule.onOptExpChange(this.value)">
                  <option value="ALL" ${st.optExpFilter === 'ALL' ? 'selected' : ''}>全部</option>
                  ${st.optExps.map((e) => `<option value="${esc(e)}" ${st.optExpFilter === e ? 'selected' : ''}>${esc(e)}</option>`).join('')}
                </select>
              </label>
              <label>类型
                <select onchange="window.PaperTradingModule.onOptTypeChange(this.value)">
                  <option value="ALL" ${st.optTypeFilter === 'ALL' ? 'selected' : ''}>ALL</option>
                  <option value="call" ${st.optTypeFilter === 'call' ? 'selected' : ''}>CALL</option>
                  <option value="put" ${st.optTypeFilter === 'put' ? 'selected' : ''}>PUT</option>
                </select>
              </label>
            </div>
            <label>选择合约
              <select onchange="window.PaperTradingModule.onOptContractChange(this.value)">
                ${(() => {
                  const list = filtered.slice(0, 180);
                  const selObj = st.optContract ? findChainContract(st.optContract) : null;
                  if (selObj && !list.some((x) => x.contract_symbol === selObj.contract_symbol)) list.unshift(selObj);
                  return list.map((c) => {
                    const lbl = `${String(c.option_type || '').toUpperCase()} $${Number(c.strike).toFixed(1)} · ${c.expiration} · $${Number(c.bid || 0).toFixed(2)}/$${Number(c.ask || 0).toFixed(2)} Δ${Number(c.delta || 0).toFixed(2)}`;
                    return `<option value="${esc(c.contract_symbol)}" ${c.contract_symbol === st.optContract ? 'selected' : ''}>${esc(lbl)}</option>`;
                  }).join('') || '<option value="">请先加载期权链</option>';
                })()}
              </select>
            </label>
          </div>
          <div class="pt-quote-bar"><span class="mono">${esc(optLabel)}</span></div>
          <div class="pt-seg four">
            ${[['BTO', 'BTO 买开', 'buy'], ['STC', 'STC 卖平', 'sell'], ['STO', 'STO 卖开', 'sell'], ['BTC', 'BTC 买平', 'buy']].map(([a, l, cls]) => `
              <button type="button" class="pt-seg-btn ${cls} ${st.optAction === a ? 'active' : ''}" onclick="window.PaperTradingModule.setOptAction('${a}')">${l}</button>
            `).join('')}
          </div>
          <div class="pt-seg small">
            <button type="button" class="pt-seg-btn ${st.orderType === 'market' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('market')">市价单 (Ask/Bid)</button>
            <button type="button" class="pt-seg-btn ${st.orderType === 'limit' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('limit')">限价单</button>
          </div>
          ${st.orderType === 'limit' ? `<label>限价 (每股权利金)<input id="ptLimitPriceInput" type="number" step="0.01" min="0.01" value="${esc(st.limitPrice)}" oninput="window.PaperTradingModule.onLimitPriceInput(this.value)" /></label>` : ''}
          <label>张数 (1张 = 100股)
            <input id="ptOptQtyInput" type="number" step="1" min="1" value="${esc(st.optQty)}" oninput="window.PaperTradingModule.onOptQtyInput(this.value)" />
          </label>
          <div id="ptFeePreview" class="pt-fee-preview"></div>
          <button type="submit" class="pt-submit-btn ${isBuy ? 'buy' : 'sell'}" ${st.busy ? 'disabled' : ''}>提交 ${esc(st.optAction)} ${esc(st.optQty)} 张</button>
        </form>
      `;
    }

    if (m === 'us' && st.ticketMode === 'combo') {
      const sameExp = st.optChain.filter((c) => !st.comboExp || c.expiration === st.comboExp);
      const wantType = st.comboTemplate === 'bear_put' ? 'put' : 'call';
      const legOpts = sameExp.filter((c) => String(c.option_type).toLowerCase() === wantType).sort((a, b) => Number(a.strike) - Number(b.strike));
      return `
        <form class="pt-ticket" onsubmit="window.PaperTradingModule.submitOrder(event)">
          ${modeTabs}
          <div class="pt-ticket-head">
            <h3>原子组合下单</h3>
            <button type="button" class="pt-mini-btn" ${st.optChainLoading ? 'disabled' : ''} onclick="window.PaperTradingModule.loadOptionChain(document.getElementById('ptOptUndInput').value, false)">加载链</button>
          </div>
          <label>标的 Underlying
            <input id="ptOptUndInput" type="text" value="${esc(st.optUnderlying)}" placeholder="AAPL" />
          </label>
          <label>策略模板
            <select onchange="window.PaperTradingModule.onComboTemplateChange(this.value)">
              <option value="bull_call" ${st.comboTemplate === 'bull_call' ? 'selected' : ''}>牛市看涨价差 (Bull Call Spread)</option>
              <option value="bear_put" ${st.comboTemplate === 'bear_put' ? 'selected' : ''}>熊市看跌价差 (Bear Put Spread)</option>
              <option value="covered_call" ${st.comboTemplate === 'covered_call' ? 'selected' : ''}>备兑看涨 (Covered Call)</option>
            </select>
          </label>
          <label>到期日
            <select onchange="window.PaperTradingModule.onComboExpChange(this.value)">
              ${st.optExps.map((e) => `<option value="${esc(e)}" ${st.comboExp === e ? 'selected' : ''}>${esc(e)}</option>`).join('') || '<option value="">请先加载期权链</option>'}
            </select>
          </label>
          ${st.comboTemplate === 'covered_call' ? `
            <div class="pt-quote-bar">Leg1 买入 100×份 <strong>${esc(st.optUnderlying)}</strong> 正股</div>
          ` : `
            <label>Leg1 (BTO 买腿)
              <select onchange="window.PaperTradingModule.onComboLegChange(1, this.value)">
                ${legOpts.map((c) => `<option value="${esc(c.contract_symbol)}" ${c.contract_symbol === st.comboLeg1 ? 'selected' : ''}>${esc(c.option_type.toUpperCase())} $${Number(c.strike).toFixed(1)} · $${Number(c.ask || 0).toFixed(2)}</option>`).join('')}
              </select>
            </label>
          `}
          <label>Leg2 (STO 卖腿)
            <select onchange="window.PaperTradingModule.onComboLegChange(2, this.value)">
              ${legOpts.map((c) => `<option value="${esc(c.contract_symbol)}" ${c.contract_symbol === st.comboLeg2 ? 'selected' : ''}>${esc(c.option_type.toUpperCase())} $${Number(c.strike).toFixed(1)} · $${Number(c.bid || 0).toFixed(2)}</option>`).join('')}
            </select>
          </label>
          <label>组合套数
            <input type="number" step="1" min="1" value="${esc(st.comboQty)}" oninput="window.PaperTradingModule.onComboQtyInput(this.value)" />
          </label>
          <div id="ptFeePreview" class="pt-fee-preview"></div>
          <button type="submit" class="pt-submit-btn buy" ${st.busy ? 'disabled' : ''}>提交原子组合单</button>
        </form>
      `;
    }

    const quoteText = st.quote
      ? `${fmtMoney(st.quote.mark_price, 2, cs)} · ${st.quote.bar_date} (${st.quote.source})`
      : '点击查价获取最新收盘价';
    const qtyStep = m === 'cn' ? '100' : (m === 'crypto' ? 'any' : '1');
    const qtyMin = m === 'cn' ? '100' : (m === 'crypto' ? '0.0001' : '1');
    const ruleHint = m === 'cn'
      ? 'A股规则：100股/手 · T+1 · 卖出印花税0.05% (ETF免)'
      : (m === 'crypto' ? '币圈规则：支持小数份额 · 24/7 T+0 · 0.10%费率' : '');
    const quickChips = m === 'cn'
      ? `<button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty(100)">1手</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty(200)">2手</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty(500)">5手</button>`
      : (m === 'crypto'
        ? `<button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty('0.01')">0.01</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty('0.05')">0.05</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSetQty('0.1')">0.1</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.1)">10%仓</button>`
        : `<button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.1)">10%仓</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.25)">25%仓</button><button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.5)">50%仓</button>`);

    return `
      <form class="pt-ticket" onsubmit="window.PaperTradingModule.submitOrder(event)">
        ${modeTabs}
        <div class="pt-ticket-head">
          <h3>下单面板</h3>
          <button type="button" class="pt-mini-btn" onclick="window.PaperTradingModule.fetchQuote(document.getElementById('ptSymbolInput').value)">查价</button>
        </div>
        ${ruleHint ? `<div class="pt-rule-pill">${esc(ruleHint)}</div>` : ''}
        <label>标的 Symbol
          <input id="ptSymbolInput" type="text" value="${esc(st.symbol)}" onchange="window.PaperTradingModule.onSymbolInputChange(this.value)" placeholder="${esc(MARKET_META[m].defSymbol)}" />
        </label>
        <div class="pt-quote-bar">参考市价：<span class="mono">${esc(quoteText)}</span></div>
        <div class="pt-seg">
          <button type="button" class="pt-seg-btn buy ${st.side === 'buy' ? 'active' : ''}" onclick="window.PaperTradingModule.setSide('buy')">${m === 'cn' ? '买入' : '买入 / 平空'}</button>
          <button type="button" class="pt-seg-btn sell ${st.side === 'sell' ? 'active' : ''}" onclick="window.PaperTradingModule.setSide('sell')">${m === 'cn' ? '卖出' : '卖出 / 做空'}</button>
        </div>
        <div class="pt-seg small">
          <button type="button" class="pt-seg-btn ${st.orderType === 'market' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('market')">市价单</button>
          <button type="button" class="pt-seg-btn ${st.orderType === 'limit' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('limit')">限价单</button>
        </div>
        ${st.orderType === 'limit' ? `<label>限价价格 (${esc(MARKET_META[m].currency)})<input id="ptLimitPriceInput" type="number" step="0.01" min="0.01" value="${esc(st.limitPrice)}" oninput="window.PaperTradingModule.onLimitPriceInput(this.value)" /></label>` : ''}
        <label>委托数量 (${m === 'cn' ? '股，100整数倍' : (m === 'crypto' ? '币/份，支持小数' : '股')})
          <input id="ptQtyInput" type="number" step="${qtyStep}" min="${qtyMin}" value="${esc(st.qty)}" oninput="window.PaperTradingModule.onQtyInput(this.value)" />
        </label>
        <div class="pt-quick-caps">
          ${quickChips}
          <button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickCloseSymbol(document.getElementById('ptSymbolInput').value.trim().toUpperCase())">平仓</button>
        </div>
        <div class="pt-ticket-meta">
          <label>策略标签<input type="text" maxlength="60" value="${esc(st.strategyId)}" onchange="window.PaperTradingModule.onStrategyChange(this.value)" /></label>
          <label>备注<input type="text" maxlength="160" value="${esc(st.note)}" onchange="window.PaperTradingModule.onNoteChange(this.value)" /></label>
        </div>
        <div id="ptFeePreview" class="pt-fee-preview"></div>
        <button type="submit" class="pt-submit-btn ${st.side}" ${st.busy ? 'disabled' : ''}>${st.side === 'buy' ? '提交买入' : '提交卖出'} ${esc(st.symbol)}</button>
      </form>
    `;
  }

  function renderPage() {
    const container = document.getElementById('tabPaper');
    if (!container) return;

    if (!isLoggedIn()) {
      container.innerHTML = `
        <div class="pt-gate-wrap">
          <div class="pt-header-row">
            <h2>
              <button type="button" class="btn btn-sm btn-outline" style="margin-right:10px;" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button>
              <i class="fas fa-wallet"></i> 多市场模拟盘交易引擎
            </h2>
          </div>
          <div class="pt-gate-card">
            <div class="pt-gate-icon"><i class="fas fa-wallet"></i></div>
            <h2>美股/期权 · A股 · 币圈 隔离模拟盘</h2>
            <p>登录后启用三套独立云端账户，支持美股期权单腿/组合单、A股 T+1 印花税与币圈 24/7 T+0 小数份额交易及跨市场收益对比。</p>
            <div class="pt-gate-btns">
              <button type="button" class="pt-btn ok" onclick="window.AuthModule && window.AuthModule.openModal('login')">立即登录</button>
              <button type="button" class="pt-btn ghost" onclick="window.AuthModule && window.AuthModule.openModal('register')">免费注册账户</button>
            </div>
          </div>
        </div>
      `;
      return;
    }

    const msgHtml = st.msg ? `<div class="pt-msg ${st.msgType}">${esc(st.msg)}</div>` : '';
    if (st.market === 'compare') {
      container.innerHTML = `
        <div class="pt-page">
          <div class="pt-header-row">
            <h2>
              <button type="button" class="btn btn-sm btn-outline" style="margin-right:10px;" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button>
              <i class="fas fa-wallet"></i> 模拟盘交易引擎
            </h2>
            <div class="pt-header-actions">
              <button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.fetchOverview()"><i class="fas fa-sync-alt"></i> 刷新对比</button>
            </div>
          </div>
          ${renderMarketTabs()}
          ${msgHtml}
          ${renderCompareView()}
        </div>
      `;
      return;
    }

    const m = activeMkt();
    const cs = curSym();
    const s = st.summary || {
      account_type: m === 'cn' ? 'cash' : 'margin', equity: 0, cash: 0, margin_loan: 0, buying_power: 0,
      margin_ratio: 100, margin_call: false, margin_call_deficit: 0,
      unrealized_pnl: 0, realized_pnl: 0, total_pnl: 0, total_pnl_pct: 0,
      total_fees_paid: 0, total_interest_paid: 0, pdt_day_trades_5d: 0,
      initial_margin_req: 0, maintenance_margin_req: 0,
      portfolio_greeks: { delta: 0, gamma: 0, theta: 0, vega: 0 },
    };
    const pg = s.portfolio_greeks || { delta: 0, gamma: 0, theta: 0, vega: 0 };
    const hasOpt = m === 'us' && (st.positions.some((p) => p.asset_class === 'option') || Math.abs(pg.delta) > 0 || Math.abs(pg.theta) > 0);
    const greeksBar = hasOpt ? `
      <div class="pt-greeks-bar">
        <span><strong>组合 Greeks (100x)</strong></span>
        <span class="mono">Delta <strong>${pg.delta >= 0 ? '+' : ''}${Number(pg.delta).toFixed(2)}</strong></span>
        <span class="mono">Gamma <strong>${Number(pg.gamma).toFixed(3)}</strong></span>
        <span class="mono">Theta/日 <strong>${pg.theta >= 0 ? '+' : ''}${fmtUsd(pg.theta, 2)}</strong></span>
        <span class="mono">Vega <strong>${Number(pg.vega).toFixed(2)}</strong></span>
      </div>
    ` : '';

    container.innerHTML = `
      <div class="pt-page">
        <div class="pt-header-row">
          <div>
            <h2>
              <button type="button" class="btn btn-sm btn-outline" style="margin-right:10px;" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button>
              <i class="fas fa-wallet"></i> ${esc(MARKET_META[m].label)}
              <span class="pt-acct-badge">${s.account_type === 'cash' ? 'CASH 现金' : 'MARGIN 保证金'}</span>
              ${s.margin_call ? `<span class="pt-acct-badge danger">MARGIN CALL 缺口 ${fmtMoney(s.margin_call_deficit, 2, cs)}</span>` : ''}
            </h2>
          </div>
          <div class="pt-header-actions">
            <button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.runMarkToMarket(false)" ${st.busy ? 'disabled' : ''}><i class="fas fa-sync-alt"></i> 盯市刷新</button>
            ${m !== 'cn' ? `<button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.runMarkToMarket(true)" ${st.busy ? 'disabled' : ''}><i class="fas fa-calculator"></i> 计息结算</button>` : ''}
            <button type="button" class="pt-btn ghost" onclick="window.AuthModule && window.AuthModule.openModal('keys')"><i class="fas fa-key"></i> API Key</button>
          </div>
        </div>

        ${renderMarketTabs()}

        <div class="pt-kpi-grid">
          <div class="pt-kpi"><div class="k-label">总权益 (${esc(MARKET_META[m].currency)})</div><div class="k-val mono">${fmtMoney(s.equity, 2, cs)}</div><div class="k-sub ${pnlCls(s.total_pnl)}">${fmtSignedMoney(s.total_pnl, cs)} (${fmtPct(s.total_pnl_pct)})</div></div>
          <div class="pt-kpi"><div class="k-label">可用现金 / 融资</div><div class="k-val mono">${fmtMoney(s.cash, 2, cs)}</div><div class="k-sub">${s.margin_loan > 0 ? `融资 ${fmtMoney(s.margin_loan, 2, cs)}` : '无融资负债'}</div></div>
          <div class="pt-kpi"><div class="k-label">购买力</div><div class="k-val mono">${fmtMoney(s.buying_power, 2, cs)}</div><div class="k-sub">保证金 ${fmtMoney(s.initial_margin_req, 2, cs)}</div></div>
          <div class="pt-kpi"><div class="k-label">保证金比率</div><div class="k-val mono">${Number(s.margin_ratio).toFixed(1)}%</div><div class="k-sub">维持线 ${fmtMoney(s.maintenance_margin_req, 2, cs)}</div></div>
          <div class="pt-kpi"><div class="k-label">已实现 / 浮动</div><div class="k-val mono ${pnlCls(s.realized_pnl)}">${fmtSignedMoney(s.realized_pnl, cs)}</div><div class="k-sub ${pnlCls(s.unrealized_pnl)}">浮动 ${fmtSignedMoney(s.unrealized_pnl, cs)}</div></div>
          <div class="pt-kpi"><div class="k-label">累计费息</div><div class="k-val mono">${fmtMoney(Number(s.total_fees_paid) + Number(s.total_interest_paid), 2, cs)}</div><div class="k-sub">${m === 'us' ? `T+0 ${s.pdt_day_trades_5d}/3` : (m === 'cn' ? 'T+1 结算' : '24/7 T+0')}</div></div>
        </div>

        ${greeksBar}
        ${msgHtml}

        <div class="pt-workspace">
          ${renderOrderTicket()}
          <div class="pt-main-panel">
            <div class="pt-subtabs">
              ${[
                ['positions', `当前持仓 (${st.positions.length})`],
                ['orders', `委托订单 (${st.orders.length})`],
                ['fills', `成交明细 (${st.fills.length})`],
                ['cash', '资金与净值'],
                ['config', '费率设置'],
                ['api', 'Python API'],
              ].map(([id, lbl]) => `<button type="button" class="pt-subtab ${st.subTab === id ? 'active' : ''}" onclick="window.PaperTradingModule.switchSubTab('${id}')">${lbl}</button>`).join('')}
            </div>
            <div class="pt-subtab-body">${renderSubTabBody()}</div>
          </div>
        </div>
      </div>
    `;
    renderTicketPreviewOnly();
  }

  function init() {
    if (root.AuthModule && typeof root.AuthModule.onAuthChange === 'function') {
      root.AuthModule.onAuthChange(() => {
        st.cfgDraft = null;
        if (!isLoggedIn()) {
          st.account = null; st.summary = null; st.positions = []; st.orders = [];
          st.fills = []; st.ledger = []; st.curve = []; st.overview = null;
          renderPage();
        } else {
          refreshAccount(true);
        }
      });
    }
    renderPage();
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
  }

  root.PaperTradingModule = {
    renderPage, ensureSymbolSynced, setActiveSymbol, openTradeTicket, openOptionTrade,
    switchMarket, setTicketMode, refreshAccount, fetchOverview, fetchQuote, loadOptionChain,
    switchSubTab, setSide, setOptAction, setOrderType, onSymbolInputChange, onQtyInput,
    onOptQtyInput, onLimitPriceInput, onStrategyChange, onNoteChange,
    onOptExpChange, onOptTypeChange, onOptContractChange,
    onComboTemplateChange, onComboExpChange, onComboLegChange, onComboQtyInput,
    quickSetQty, quickSizePct, quickCloseSymbol, submitOrder, cancelOrder,
    runMarkToMarket, submitCashAction, onPresetSelect, onCfgField, saveAccountConfig, copyApiSnippet,
  };
})(typeof window !== 'undefined' ? window : globalThis);
