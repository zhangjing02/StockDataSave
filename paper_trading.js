// ============================================================
//  Phase 2: Paper Trading Engine, Fee/Margin UI & Order API Guide
// ============================================================
(function (root) {
  'use strict';

  const st = {
    subTab: 'positions', // 'positions' | 'orders' | 'fills' | 'cash' | 'config' | 'api'
    symbol: 'AAPL',
    side: 'buy',
    orderType: 'market',
    qty: '10',
    limitPrice: '',
    strategyId: 'manual',
    note: '',
    quote: null,
    account: null,
    summary: null,
    positions: [],
    orders: [],
    fills: [],
    ledger: [],
    curve: [],
    presets: null,
    regT: null,
    busy: false,
    msg: '',
    msgType: 'info', // 'info' | 'ok' | 'error'
    cashAmount: '250000',
    cashNote: '',
    cfgDraft: null,
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtUsd(v, digits) {
    const n = Number(v || 0);
    const d = digits == null ? 2 : digits;
    const sign = n < 0 ? '-' : '';
    return `${sign}$${Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })}`;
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

  function setMsg(text, type) {
    st.msg = text || '';
    st.msgType = type || 'info';
  }

  function isLoggedIn() {
    return Boolean(root.AuthModule && typeof root.AuthModule.isLoggedIn === 'function' && root.AuthModule.isLoggedIn());
  }

  function defaultFeeCfg() {
    if (st.account && st.account.fee_config) return st.account.fee_config;
    return {
      commission_per_share: 0.0035,
      min_commission: 0.35,
      max_commission_pct: 0.01,
      sec_fee_rate: 0.0000206,
      finra_taf_per_share: 0.000195,
      finra_taf_cap: 9.79,
      slippage_bps: 1.0,
      margin_interest_apr: 0.0683,
      short_borrow_apr: 0.015,
    };
  }

  function estimateLocalPreview() {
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
    let comm = 0;
    if (Number(cfg.commission_per_share || 0) > 0 || Number(cfg.min_commission || 0) > 0) {
      const raw = Math.max(qty * Number(cfg.commission_per_share || 0), Number(cfg.min_commission || 0));
      const maxPct = Number(cfg.max_commission_pct || 0);
      comm = maxPct > 0 ? Math.min(raw, notional * maxPct) : raw;
    }
    const sec = st.side === 'sell' ? notional * Number(cfg.sec_fee_rate || 0) : 0;
    let taf = st.side === 'sell' ? qty * Number(cfg.finra_taf_per_share || 0) : 0;
    if (st.side === 'sell' && Number(cfg.finra_taf_cap || 0) > 0) taf = Math.min(taf, Number(cfg.finra_taf_cap));
    const totalFee = comm + sec + taf;
    const acctType = (st.account && st.account.account_type) || 'margin';
    const marginReq = acctType === 'cash' ? notional : notional * 0.5;
    return { execPx, notional, slip, comm, sec, taf, totalFee, marginReq };
  }

  async function ensurePresets() {
    if (st.presets || !root.QuantApi) return;
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/paper/fee-presets', undefined, { noAuth: true });
    if (res.ok && res.data) {
      st.presets = res.data.presets || {};
      st.regT = res.data.reg_t || {};
    }
  }

  async function fetchQuote(sym) {
    if (!root.QuantApi || !isLoggedIn() || !sym) return;
    const res = await root.QuantApi.requestDetailed('GET', `/api/v1/paper/quote?symbol=${encodeURIComponent(sym)}`);
    if (res.ok && res.data) {
      st.quote = res.data;
      if (!st.limitPrice) st.limitPrice = Number(res.data.mark_price).toFixed(2);
    } else {
      st.quote = null;
    }
    renderPage();
  }

  async function refreshAccount(loadHistory) {
    if (!root.QuantApi || !isLoggedIn()) {
      renderPage();
      return;
    }
    await ensurePresets();
    const res = await root.QuantApi.requestDetailed('GET', '/api/v1/paper/account');
    if (res.ok && res.data) {
      st.account = res.data.account;
      st.summary = res.data.summary;
      st.positions = res.data.positions || [];
      if (!st.cfgDraft && st.account) {
        syncCfgDraftFromAccount();
      }
    }
    if (loadHistory !== false) {
      const [ordRes, fillRes, ledRes, eqRes] = await Promise.all([
        root.QuantApi.requestDetailed('GET', '/api/v1/paper/orders?limit=100'),
        root.QuantApi.requestDetailed('GET', '/api/v1/paper/fills?limit=100'),
        root.QuantApi.requestDetailed('GET', '/api/v1/paper/ledger?limit=100'),
        root.QuantApi.requestDetailed('GET', '/api/v1/paper/equity-curve?limit=365'),
      ]);
      if (ordRes.ok && ordRes.data) st.orders = ordRes.data.orders || [];
      if (fillRes.ok && fillRes.data) st.fills = fillRes.data.fills || [];
      if (ledRes.ok && ledRes.data) st.ledger = ledRes.data.ledger || [];
      if (eqRes.ok && eqRes.data) st.curve = eqRes.data.curve || [];
    }
    await fetchQuote(st.symbol);
  }

  function syncCfgDraftFromAccount() {
    if (!st.account) return;
    st.cfgDraft = {
      account_type: st.account.account_type || 'margin',
      fee_preset: st.account.fee_preset || 'ibkr_tiered',
      pdt_enforced: Boolean(st.account.pdt_enforced),
      fee_config: Object.assign({}, st.account.fee_config || defaultFeeCfg()),
    };
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    const up = String(sym).trim().toUpperCase();
    if (up === st.symbol) return;
    st.symbol = up;
    st.quote = null;
    st.limitPrice = '';
  }

  function ensureSymbolSynced(sym) {
    if (sym) setActiveSymbol(sym);
    if (isLoggedIn()) {
      refreshAccount(true);
    } else {
      renderPage();
    }
  }

  function openTradeTicket(sym, side, strategyId) {
    if (sym) setActiveSymbol(sym);
    if (side === 'buy' || side === 'sell') st.side = side;
    if (strategyId) st.strategyId = String(strategyId).trim().slice(0, 60);
    if (isLoggedIn()) {
      refreshAccount(true);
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
    renderTicketPreviewOnly();
    const buyBtn = document.getElementById('ptSideBuy');
    const sellBtn = document.getElementById('ptSideSell');
    const subBtn = document.getElementById('ptSubmitBtn');
    if (buyBtn) buyBtn.classList.toggle('active', st.side === 'buy');
    if (sellBtn) sellBtn.classList.toggle('active', st.side === 'sell');
    if (subBtn) {
      subBtn.classList.toggle('buy', st.side === 'buy');
      subBtn.classList.toggle('sell', st.side === 'sell');
      subBtn.textContent = st.side === 'buy' ? `提交买入 ${st.symbol}` : `提交卖出 ${st.symbol}`;
    }
  }

  function setOrderType(ot) {
    st.orderType = ot === 'limit' ? 'limit' : 'market';
    renderPage();
  }

  function onSymbolInputChange(val) {
    st.symbol = String(val || '').trim().toUpperCase();
  }

  function onQtyInput(val) {
    st.qty = val;
    renderTicketPreviewOnly();
  }

  function onLimitPriceInput(val) {
    st.limitPrice = val;
    renderTicketPreviewOnly();
  }

  function onStrategyChange(val) {
    st.strategyId = val;
  }

  function onNoteChange(val) {
    st.note = val;
  }

  function quickSizePct(pct) {
    const bp = Number((st.summary && st.summary.buying_power) || 0);
    const px = st.orderType === 'limit' && Number(st.limitPrice) > 0
      ? Number(st.limitPrice)
      : Number((st.quote && st.quote.mark_price) || 0);
    if (bp <= 0 || px <= 0) return;
    const shares = Math.max(1, Math.floor((bp * pct) / px));
    st.qty = String(shares);
    const el = document.getElementById('ptQtyInput');
    if (el) el.value = st.qty;
    renderTicketPreviewOnly();
  }

  function quickCloseSymbol(sym) {
    const pos = st.positions.find((p) => p.symbol === sym);
    if (!pos) return;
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
    const p = estimateLocalPreview();
    if (!p) {
      box.innerHTML = '<div class="pt-prev-empty">输入股数并获取行情后实时预估费用与保证金</div>';
      return;
    }
    box.innerHTML = `
      <div class="pt-prev-row"><span>预估成交价</span><strong class="mono">${fmtUsd(p.execPx, 4)}</strong></div>
      <div class="pt-prev-row"><span>成交金额 (Notional)</span><strong class="mono">${fmtUsd(p.notional)}</strong></div>
      <div class="pt-prev-row"><span>滑点损耗 (内含于成交价)</span><span class="mono">${fmtUsd(p.slip)}</span></div>
      <div class="pt-prev-row"><span>券商佣金</span><span class="mono">${fmtUsd(p.comm)}</span></div>
      <div class="pt-prev-row"><span>SEC 监管费 / FINRA TAF</span><span class="mono">${fmtUsd(p.sec, 4)} / ${fmtUsd(p.taf, 4)}</span></div>
      <div class="pt-prev-row total"><span>现金手续费合计</span><strong class="mono">${fmtUsd(p.totalFee)}</strong></div>
      <div class="pt-prev-row"><span>预计占用保证金</span><span class="mono">${fmtUsd(p.marginReq)}</span></div>
    `;
  }

  async function submitOrder(ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    const symEl = document.getElementById('ptSymbolInput');
    const sym = (symEl ? symEl.value : st.symbol).trim().toUpperCase();
    st.symbol = sym;
    const qty = Number(st.qty);
    if (!sym || !(qty > 0)) {
      setMsg('请输入有效的标的代码和大于 0 的股数', 'error');
      renderPage();
      return;
    }
    const payload = {
      symbol: sym,
      side: st.side,
      order_type: st.orderType,
      qty,
      strategy_id: (st.strategyId || 'manual').trim(),
      note: (st.note || '').trim(),
      client_order_id: `ui_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
    };
    if (st.orderType === 'limit') {
      const lp = Number(st.limitPrice);
      if (!(lp > 0)) {
        setMsg('限价单必须输入大于 0 的限价价格', 'error');
        renderPage();
        return;
      }
      payload.limit_price = lp;
    }
    st.busy = true;
    setMsg('', 'info');
    renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/orders', payload);
    st.busy = false;
    if (!res.ok) {
      setMsg(res.error || '下单失败', 'error');
      renderPage();
      return;
    }
    const ord = res.data.order || {};
    const fill = res.data.fill;
    if (ord.status === 'filled' && fill) {
      setMsg(`成交成功：${ord.side.toUpperCase()} ${ord.filled_qty} ${ord.symbol} @ ${fmtUsd(fill.exec_price, 4)}，现金费 ${fmtUsd(fill.total_fee)}`, 'ok');
    } else if (ord.status === 'open') {
      setMsg(`已挂单：限价 ${ord.side.toUpperCase()} ${ord.qty} ${ord.symbol} @ ${fmtUsd(ord.limit_price)}`, 'info');
    } else if (ord.status === 'rejected') {
      setMsg(`订单被拒：${ord.reject_reason || '风控限制'}`, 'error');
    }
    await refreshAccount(true);
  }

  async function cancelOrder(orderId) {
    if (!root.QuantApi || !isLoggedIn()) return;
    const res = await root.QuantApi.requestDetailed('DELETE', `/api/v1/paper/orders/${orderId}`);
    if (!res.ok) {
      setMsg(res.error || '撤单失败', 'error');
      renderPage();
      return;
    }
    setMsg(`已撤销挂单 #${orderId}`, 'ok');
    await refreshAccount(true);
  }

  async function runMarkToMarket(accrueInterest) {
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    st.busy = true;
    renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/mark-to-market', { accrue_interest: Boolean(accrueInterest) });
    st.busy = false;
    if (!res.ok) {
      setMsg(res.error || '盯市结算失败', 'error');
      renderPage();
      return;
    }
    setMsg(`盯市刷新完成：触发限价单 ${res.data.filled_limit_orders || 0} 笔，计提利息 ${fmtUsd(res.data.interest_charged || 0)}`, 'ok');
    await refreshAccount(true);
  }

  async function submitCashAction(action) {
    if (!root.QuantApi || !isLoggedIn() || st.busy) return;
    const amtEl = document.getElementById('ptCashAmount');
    const noteEl = document.getElementById('ptCashNote');
    const amount = Number(amtEl ? amtEl.value : st.cashAmount);
    const note = noteEl ? noteEl.value.trim() : st.cashNote;
    st.cashAmount = amtEl ? amtEl.value : st.cashAmount;
    st.cashNote = note;
    if (!(amount > 0)) {
      setMsg('请输入大于 0 的金额', 'error');
      renderPage();
      return;
    }
    st.busy = true;
    renderPage();
    const res = await root.QuantApi.requestDetailed('POST', '/api/v1/paper/account/cash', { action, amount, note });
    st.busy = false;
    if (!res.ok) {
      setMsg(res.error || '资金操作失败', 'error');
      renderPage();
      return;
    }
    const labelMap = { deposit: '已追加资金', withdraw: '已提取资金', reset: '已重置模拟盘资金至' };
    setMsg(`${labelMap[action] || '操作完成'} ${fmtUsd(amount)}`, 'ok');
    await refreshAccount(true);
  }

  function onPresetSelect(presetId) {
    if (!st.cfgDraft) syncCfgDraftFromAccount();
    st.cfgDraft.fee_preset = presetId;
    if (st.presets && st.presets[presetId]) {
      const p = st.presets[presetId];
      st.cfgDraft.fee_config = {
        commission_per_share: Number(p.commission_per_share),
        min_commission: Number(p.min_commission),
        max_commission_pct: Number(p.max_commission_pct),
        sec_fee_rate: Number(p.sec_fee_rate),
        finra_taf_per_share: Number(p.finra_taf_per_share),
        finra_taf_cap: Number(p.finra_taf_cap),
        slippage_bps: Number(p.slippage_bps),
        margin_interest_apr: Number(p.margin_interest_apr),
        short_borrow_apr: Number(p.short_borrow_apr),
      };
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
    st.busy = true;
    renderPage();
    const res = await root.QuantApi.requestDetailed('PATCH', '/api/v1/paper/account/config', st.cfgDraft);
    st.busy = false;
    if (!res.ok) {
      setMsg(res.error || '保存费率与保证金设置失败', 'error');
      renderPage();
      return;
    }
    st.account = res.data.account;
    st.summary = res.data.summary;
    st.positions = res.data.positions || [];
    syncCfgDraftFromAccount();
    setMsg('账户类型与券商费率设置已保存至云端', 'ok');
    renderPage();
  }

  function copyApiSnippet() {
    const pre = document.getElementById('ptApiSnippet');
    if (!pre || !navigator || !navigator.clipboard) return;
    navigator.clipboard.writeText(pre.textContent || '').then(() => {
      setMsg('已复制 Python 下单代码', 'ok');
      renderPage();
    }).catch(() => {});
  }

  function renderEquitySvg() {
    const pts = st.curve || [];
    if (pts.length < 1) return '<div class="pt-empty">暂无净值快照</div>';
    const w = 680;
    const h = 190;
    const padL = 62;
    const padR = 16;
    const padT = 18;
    const padB = 28;
    const vals = pts.map((p) => Number(p.equity || 0));
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    if (Math.abs(maxV - minV) < 1) {
      minV -= Math.max(100, minV * 0.01);
      maxV += Math.max(100, maxV * 0.01);
    }
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const xOf = (i) => pts.length === 1 ? padL + iw / 2 : padL + (i / (pts.length - 1)) * iw;
    const yOf = (v) => padT + ih - ((v - minV) / (maxV - minV)) * ih;
    const lineD = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(Number(p.equity)).toFixed(1)}`).join(' ');
    const areaD = `${lineD} L${xOf(pts.length - 1).toFixed(1)},${(padT + ih).toFixed(1)} L${xOf(0).toFixed(1)},${(padT + ih).toFixed(1)} Z`;
    const firstDt = pts[0].snap_date || '';
    const lastDt = pts[pts.length - 1].snap_date || '';
    return `
      <svg viewBox="0 0 ${w} ${h}" class="pt-equity-svg" preserveAspectRatio="xMidYMid meet">
        <defs>
          <linearGradient id="ptEqGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="rgba(0,245,212,0.32)" />
            <stop offset="100%" stop-color="rgba(0,245,212,0.02)" />
          </linearGradient>
        </defs>
        <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="3,3" />
        <line x1="${padL}" y1="${padT + ih}" x2="${w - padR}" y2="${padT + ih}" stroke="rgba(255,255,255,0.12)" />
        <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtUsd(maxV, 0))}</text>
        <text x="${padL - 8}" y="${padT + ih}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(fmtUsd(minV, 0))}</text>
        <text x="${padL}" y="${h - 8}" fill="#94a3b8" font-size="10">${esc(firstDt)}</text>
        <text x="${w - padR}" y="${h - 8}" text-anchor="end" fill="#94a3b8" font-size="10">${esc(lastDt)}</text>
        <path d="${areaD}" fill="url(#ptEqGrad)" />
        <path d="${lineD}" fill="none" stroke="#00f5d4" stroke-width="2.2" />
        <circle cx="${xOf(pts.length - 1).toFixed(1)}" cy="${yOf(vals[vals.length - 1]).toFixed(1)}" r="4" fill="#00f5d4" />
      </svg>
    `;
  }

  function renderSubTabBody() {
    if (st.subTab === 'positions') {
      if (!st.positions.length) return '<div class="pt-empty">当前无持仓。使用左侧下单面板买入或做空任意美股/ETF/A股标的。</div>';
      return `
        <div class="pt-table-wrap">
          <table class="pt-table">
            <thead>
              <tr><th>标的</th><th>方向</th><th>股数</th><th>均价</th><th>最新价</th><th>市值</th><th>未实现盈亏</th><th>已实现盈亏</th><th>操作</th></tr>
            </thead>
            <tbody>
              ${st.positions.map((p) => `
                <tr>
                  <td class="mono"><strong>${esc(p.symbol)}</strong></td>
                  <td><span class="pt-pill ${p.side}">${p.side === 'long' ? '多头' : '空头'}</span></td>
                  <td class="mono">${Math.abs(Number(p.qty)).toLocaleString('en-US')}</td>
                  <td class="mono">${fmtUsd(p.avg_cost, 4)}</td>
                  <td class="mono">${fmtUsd(p.mark_price, 4)}</td>
                  <td class="mono">${fmtUsd(p.market_value)}</td>
                  <td class="mono ${pnlCls(p.unrealized_pnl)}">${fmtSignedUsd(p.unrealized_pnl)} (${fmtPct(p.unrealized_pnl_pct)})</td>
                  <td class="mono ${pnlCls(p.realized_pnl)}">${fmtSignedUsd(p.realized_pnl)}</td>
                  <td><button type="button" class="pt-mini-btn danger" onclick="window.PaperTradingModule.quickCloseSymbol('${esc(p.symbol)}')">一键平仓</button></td>
                </tr>
              `).join('')}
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
              <tr><th>#</th><th>标的</th><th>方向</th><th>类型</th><th>数量/成交</th><th>价格</th><th>状态</th><th>策略标签</th><th>时间</th><th>操作</th></tr>
            </thead>
            <tbody>
              ${st.orders.map((o) => `
                <tr>
                  <td class="mono">${o.id}</td>
                  <td class="mono"><strong>${esc(o.symbol)}</strong></td>
                  <td><span class="pt-pill ${o.side}">${o.side === 'buy' ? 'BUY' : 'SELL'}</span></td>
                  <td>${o.order_type === 'limit' ? '限价' : '市价'}</td>
                  <td class="mono">${o.qty} / ${o.filled_qty || 0}</td>
                  <td class="mono">${o.avg_fill_price ? fmtUsd(o.avg_fill_price, 4) : (o.limit_price ? fmtUsd(o.limit_price, 2) : '市价')}</td>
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
              <tr><th>标的</th><th>方向</th><th>数量</th><th>成交价</th><th>金额</th><th>佣金</th><th>SEC/TAF</th><th>滑点</th><th>已实现净盈亏</th><th>PDT</th><th>时间</th></tr>
            </thead>
            <tbody>
              ${st.fills.map((f) => `
                <tr>
                  <td class="mono"><strong>${esc(f.symbol)}</strong></td>
                  <td><span class="pt-pill ${f.side}">${f.side === 'buy' ? 'BUY' : 'SELL'}</span></td>
                  <td class="mono">${f.qty}</td>
                  <td class="mono">${fmtUsd(f.exec_price, 4)}</td>
                  <td class="mono">${fmtUsd(f.notional)}</td>
                  <td class="mono">${fmtUsd(f.commission)}</td>
                  <td class="mono">${fmtUsd(Number(f.sec_fee) + Number(f.finra_taf), 4)}</td>
                  <td class="mono">${fmtUsd(f.slippage_cost)}</td>
                  <td class="mono ${pnlCls(f.realized_pnl_net)}">${fmtSignedUsd(f.realized_pnl_net)}</td>
                  <td>${f.is_day_trade ? '<span class="pt-pill warn">T+0</span>' : '-'}</td>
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
            <label>金额 (USD)
              <input id="ptCashAmount" type="number" min="1" max="1000000000" step="1000" value="${esc(st.cashAmount)}" />
            </label>
            <label>备注
              <input id="ptCashNote" type="text" maxlength="160" placeholder="例如：策略二期资金初始化" value="${esc(st.cashNote)}" />
            </label>
          </div>
          <div class="pt-cash-btns">
            <button type="button" class="pt-btn ok" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('deposit')">追加充值</button>
            <button type="button" class="pt-btn ghost" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('withdraw')">提取资金</button>
            <button type="button" class="pt-btn warn" ${st.busy ? 'disabled' : ''} onclick="window.PaperTradingModule.submitCashAction('reset')">重置账户为此本金</button>
          </div>
          <div class="pt-quick-caps">
            ${[10000, 50000, 100000, 250000, 1000000].map((v) => `<button type="button" class="pt-chip" onclick="document.getElementById('ptCashAmount').value='${v}'">$${v.toLocaleString('en-US')}</button>`).join('')}
          </div>
        </div>
        <div class="pt-card-sub"><h4>净值曲线 (Equity Curve)</h4>${renderEquitySvg()}</div>
        <div class="pt-card-sub">
          <h4>资金流水 (Cash Ledger)</h4>
          <div class="pt-table-wrap">
            <table class="pt-table">
              <thead><tr><th>类型</th><th>变动金额</th><th>变动后现金</th><th>备注</th><th>时间</th></tr></thead>
              <tbody>
                ${st.ledger.map((l) => `
                  <tr>
                    <td><span class="pt-pill neutral">${esc(l.entry_type)}</span></td>
                    <td class="mono ${pnlCls(l.amount)}">${fmtSignedUsd(l.amount)}</td>
                    <td class="mono">${fmtUsd(l.balance_after)}</td>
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
      const d = st.cfgDraft || { account_type: 'margin', fee_preset: 'ibkr_tiered', pdt_enforced: false, fee_config: defaultFeeCfg() };
      const fc = d.fee_config || defaultFeeCfg();
      const presetEntries = st.presets ? Object.values(st.presets) : [];
      return `
        <form class="pt-cfg-form" onsubmit="window.PaperTradingModule.saveAccountConfig(event)">
          <div class="pt-cfg-grid">
            <label>账户类型
              <select onchange="window.PaperTradingModule.onCfgField('account_type', this.value)">
                <option value="margin" ${d.account_type === 'margin' ? 'selected' : ''}>保证金账户 (Reg T Margin · 50%/25% 多, 150%/30% 空)</option>
                <option value="cash" ${d.account_type === 'cash' ? 'selected' : ''}>现金账户 (Cash · 禁止融券做空与融资)</option>
              </select>
            </label>
            <label>券商费率模板
              <select onchange="window.PaperTradingModule.onPresetSelect(this.value)">
                ${presetEntries.map((p) => `<option value="${esc(p.id)}" ${d.fee_preset === p.id ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}
              </select>
            </label>
          </div>
          <div class="pt-cfg-grid cols-3">
            <label>每股佣金 (USD)<input type="number" step="0.0001" min="0" value="${fc.commission_per_share}" onchange="window.PaperTradingModule.onCfgField('commission_per_share', this.value)" /></label>
            <label>单笔最低佣金 (USD)<input type="number" step="0.01" min="0" value="${fc.min_commission}" onchange="window.PaperTradingModule.onCfgField('min_commission', this.value)" /></label>
            <label>佣金上限比例 (0.01=1%)<input type="number" step="0.001" min="0" max="0.1" value="${fc.max_commission_pct}" onchange="window.PaperTradingModule.onCfgField('max_commission_pct', this.value)" /></label>
            <label>SEC Section 31 卖费率<input type="number" step="0.0000001" min="0" value="${fc.sec_fee_rate}" onchange="window.PaperTradingModule.onCfgField('sec_fee_rate', this.value)" /></label>
            <label>FINRA TAF 卖每股<input type="number" step="0.000001" min="0" value="${fc.finra_taf_per_share}" onchange="window.PaperTradingModule.onCfgField('finra_taf_per_share', this.value)" /></label>
            <label>FINRA TAF 单笔封顶<input type="number" step="0.01" min="0" value="${fc.finra_taf_cap}" onchange="window.PaperTradingModule.onCfgField('finra_taf_cap', this.value)" /></label>
            <label>市价滑点 (bps, 1=0.01%)<input type="number" step="0.5" min="0" max="500" value="${fc.slippage_bps}" onchange="window.PaperTradingModule.onCfgField('slippage_bps', this.value)" /></label>
            <label>融资年化利率 (0.0683=6.83%)<input type="number" step="0.0001" min="0" max="1" value="${fc.margin_interest_apr}" onchange="window.PaperTradingModule.onCfgField('margin_interest_apr', this.value)" /></label>
            <label>融券年化费率 (0.015=1.5%)<input type="number" step="0.0001" min="0" max="1" value="${fc.short_borrow_apr}" onchange="window.PaperTradingModule.onCfgField('short_borrow_apr', this.value)" /></label>
          </div>
          <label class="pt-check-row">
            <input type="checkbox" ${d.pdt_enforced ? 'checked' : ''} onchange="window.PaperTradingModule.onCfgField('pdt_enforced', this.checked)" />
            <span>启用美股 PDT 规则限制（权益低于 $25,000 时，5 个交易日内禁止第 4 次日内回转）</span>
          </label>
          <div class="pt-rule-box">
            <strong>对齐美股交易所/券商默认规则：</strong>
            多头初始保证金 50%、维持保证金 25%；空头初始 150%（自有 50%）、维持 30%（股价低于 $5 按每股 $2.50 或市值取高）；
            SEC Section 31 为卖出成交额 $20.60/$1,000,000；FINRA TAF 为卖出每股 $0.000195（单笔封顶 $9.79）。
          </div>
          <button type="submit" class="pt-btn ok" ${st.busy ? 'disabled' : ''}>保存设置到云端</button>
        </form>
      `;
    }

    const apiBase = (root.QuantApi && root.QuantApi.baseUrl) ? root.QuantApi.baseUrl : window.location.origin;
    const snippet = `import requests, uuid

API_BASE = "${apiBase}"
API_KEY = "sds_live_替换为你在账户中心生成的密钥"
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

# 1) 查看模拟盘账户资金与持仓
print(requests.get(f"{API_BASE}/api/v1/paper/account", headers=HEADERS).json())

# 2) 程序化市价下单 (带 client_order_id 防止网络重试重复成交)
order = {
    "symbol": "${st.symbol}",
    "side": "buy",
    "order_type": "market",
    "qty": 5,
    "strategy_id": "my_alpha_v1",
    "client_order_id": str(uuid.uuid4()),
}
res = requests.post(f"{API_BASE}/api/v1/paper/orders", json=order, headers=HEADERS)
print(res.json())`;

    return `
      <div class="pt-api-guide">
        <div class="pt-api-head">
          <div>
            <h4>Python 程序化模拟盘下单 API</h4>
            <p class="muted">支持 Bearer <code>sds_live_...</code> 或 <code>X-API-Key</code> 请求头，所有订单自动经过费率、Reg T 保证金与幂等性校验。</p>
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

  function renderPage() {
    const container = document.getElementById('tabPaper');
    if (!container) return;

    if (!isLoggedIn()) {
      container.innerHTML = `
        <div class="pt-gate-card">
          <div class="pt-gate-icon"><i class="fas fa-wallet"></i></div>
          <h2>美股模拟盘交易与量化下单 API</h2>
          <p>登录后即可拥有独立的 Neon Postgres 云端模拟盘账户，支持自定义本金、券商费率模板（IBKR Tiered / Fixed / 零佣金 / 自定义）、Reg T 与 FINRA 4210 保证金核算、FIFO 盈亏以及 Python REST 下单接口。</p>
          <div class="pt-gate-btns">
            <button type="button" class="pt-btn ok" onclick="window.AuthModule && window.AuthModule.openModal('login')">立即登录</button>
            <button type="button" class="pt-btn ghost" onclick="window.AuthModule && window.AuthModule.openModal('register')">免费注册账户</button>
          </div>
        </div>
      `;
      return;
    }

    const s = st.summary || {
      account_type: 'margin', equity: 0, cash: 0, margin_loan: 0, buying_power: 0,
      margin_ratio: 100, margin_call: false, margin_call_deficit: 0,
      unrealized_pnl: 0, realized_pnl: 0, total_pnl: 0, total_pnl_pct: 0,
      total_fees_paid: 0, total_interest_paid: 0, pdt_day_trades_5d: 0,
      initial_margin_req: 0, maintenance_margin_req: 0,
    };
    const msgHtml = st.msg ? `<div class="pt-msg ${st.msgType}">${esc(st.msg)}</div>` : '';
    const quoteText = st.quote
      ? `${fmtUsd(st.quote.mark_price, 2)} · ${st.quote.bar_date} (${st.quote.source})`
      : '点击刷新获取最新日线价格';
    const subBtnLabel = st.side === 'buy' ? `提交买入 ${st.symbol}` : `提交卖出 ${st.symbol}`;

    container.innerHTML = `
      <div class="pt-page">
        <div class="pt-header-row">
          <div>
            <h2>
              <button type="button" class="btn btn-sm btn-outline" style="margin-right:10px;" onclick="switchMainTab('chart')">
                <i class="fas fa-arrow-left"></i> 返回图表
              </button>
              <i class="fas fa-wallet"></i> 模拟盘交易引擎
              <span class="pt-acct-badge">${s.account_type === 'cash' ? 'CASH 现金账户' : 'MARGIN Reg T 保证金'}</span>
              ${s.margin_call ? `<span class="pt-acct-badge danger">MARGIN CALL 缺口 ${fmtUsd(s.margin_call_deficit)}</span>` : ''}
            </h2>
          </div>
          <div class="pt-header-actions">
            <button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.runMarkToMarket(false)" ${st.busy ? 'disabled' : ''}>
              <i class="fas fa-sync-alt"></i> 盯市刷新
            </button>
            <button type="button" class="pt-btn ghost" onclick="window.PaperTradingModule.runMarkToMarket(true)" ${st.busy ? 'disabled' : ''} title="按融资/融券年化利率计提当日利息并检查限价单">
              <i class="fas fa-calculator"></i> 计息结算
            </button>
            <button type="button" class="pt-btn ghost" onclick="window.AuthModule && window.AuthModule.openModal('keys')">
              <i class="fas fa-key"></i> API Key
            </button>
          </div>
        </div>

        <div class="pt-kpi-grid">
          <div class="pt-kpi"><div class="k-label">总权益 (Equity)</div><div class="k-val mono">${fmtUsd(s.equity)}</div><div class="k-sub ${pnlCls(s.total_pnl)}">${fmtSignedUsd(s.total_pnl)} (${fmtPct(s.total_pnl_pct)})</div></div>
          <div class="pt-kpi"><div class="k-label">可用现金 / 融资负债</div><div class="k-val mono">${fmtUsd(s.cash)}</div><div class="k-sub">${s.margin_loan > 0 ? `融资 ${fmtUsd(s.margin_loan)}` : '无融资负债'}</div></div>
          <div class="pt-kpi"><div class="k-label">Reg T 购买力</div><div class="k-val mono">${fmtUsd(s.buying_power)}</div><div class="k-sub">初始保证金 ${fmtUsd(s.initial_margin_req)}</div></div>
          <div class="pt-kpi"><div class="k-label">保证金比率</div><div class="k-val mono">${Number(s.margin_ratio).toFixed(1)}%</div><div class="k-sub">维持线 ${fmtUsd(s.maintenance_margin_req)}</div></div>
          <div class="pt-kpi"><div class="k-label">已实现 / 未实现盈亏</div><div class="k-val mono ${pnlCls(s.realized_pnl)}">${fmtSignedUsd(s.realized_pnl)}</div><div class="k-sub ${pnlCls(s.unrealized_pnl)}">浮动 ${fmtSignedUsd(s.unrealized_pnl)}</div></div>
          <div class="pt-kpi"><div class="k-label">累计费息 / 5日 PDT</div><div class="k-val mono">${fmtUsd(Number(s.total_fees_paid) + Number(s.total_interest_paid))}</div><div class="k-sub">费 ${fmtUsd(s.total_fees_paid)} · T+0 ${s.pdt_day_trades_5d}/3</div></div>
        </div>

        ${msgHtml}

        <div class="pt-workspace">
          <form class="pt-ticket" onsubmit="window.PaperTradingModule.submitOrder(event)">
            <div class="pt-ticket-head">
              <h3>下单面板</h3>
              <button type="button" class="pt-mini-btn" onclick="window.PaperTradingModule.fetchQuote(document.getElementById('ptSymbolInput').value)">查价</button>
            </div>
            <label>标的 Symbol
              <input id="ptSymbolInput" type="text" value="${esc(st.symbol)}" onchange="window.PaperTradingModule.onSymbolInputChange(this.value)" placeholder="AAPL / NVDA / SPY" />
            </label>
            <div class="pt-quote-bar">参考市价：<span class="mono">${esc(quoteText)}</span></div>

            <div class="pt-seg">
              <button type="button" id="ptSideBuy" class="pt-seg-btn buy ${st.side === 'buy' ? 'active' : ''}" onclick="window.PaperTradingModule.setSide('buy')">买入 / 平空</button>
              <button type="button" id="ptSideSell" class="pt-seg-btn sell ${st.side === 'sell' ? 'active' : ''}" onclick="window.PaperTradingModule.setSide('sell')">卖出 / 做空</button>
            </div>

            <div class="pt-seg small">
              <button type="button" class="pt-seg-btn ${st.orderType === 'market' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('market')">市价单 (Market)</button>
              <button type="button" class="pt-seg-btn ${st.orderType === 'limit' ? 'active' : ''}" onclick="window.PaperTradingModule.setOrderType('limit')">限价单 (Limit)</button>
            </div>

            ${st.orderType === 'limit' ? `
              <label>限价价格 (USD)
                <input id="ptLimitPriceInput" type="number" step="0.01" min="0.01" value="${esc(st.limitPrice)}" oninput="window.PaperTradingModule.onLimitPriceInput(this.value)" />
              </label>
            ` : ''}

            <label>委托股数 (Qty)
              <input id="ptQtyInput" type="number" step="1" min="1" value="${esc(st.qty)}" oninput="window.PaperTradingModule.onQtyInput(this.value)" />
            </label>
            <div class="pt-quick-caps">
              <button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.1)">10% 仓</button>
              <button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.25)">25% 仓</button>
              <button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickSizePct(0.5)">50% 仓</button>
              <button type="button" class="pt-chip" onclick="window.PaperTradingModule.quickCloseSymbol(document.getElementById('ptSymbolInput').value.trim().toUpperCase())">平仓</button>
            </div>

            <div class="pt-ticket-meta">
              <label>策略标签
                <input type="text" maxlength="60" value="${esc(st.strategyId)}" onchange="window.PaperTradingModule.onStrategyChange(this.value)" placeholder="manual" />
              </label>
              <label>备注
                <input type="text" maxlength="160" value="${esc(st.note)}" onchange="window.PaperTradingModule.onNoteChange(this.value)" placeholder="可选" />
              </label>
            </div>

            <div id="ptFeePreview" class="pt-fee-preview"></div>
            <button type="submit" id="ptSubmitBtn" class="pt-submit-btn ${st.side}" ${st.busy ? 'disabled' : ''}>${esc(subBtnLabel)}</button>
          </form>

          <div class="pt-main-panel">
            <div class="pt-subtabs">
              ${[
                ['positions', `当前持仓 (${st.positions.length})`],
                ['orders', `委托订单 (${st.orders.length})`],
                ['fills', `成交明细 (${st.fills.length})`],
                ['cash', '资金与净值'],
                ['config', '费率与保证金'],
                ['api', 'Python API 指南'],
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
          st.account = null;
          st.summary = null;
          st.positions = [];
          st.orders = [];
          st.fills = [];
          st.ledger = [];
          st.curve = [];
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
    renderPage,
    ensureSymbolSynced,
    setActiveSymbol,
    openTradeTicket,
    refreshAccount,
    fetchQuote,
    switchSubTab,
    setSide,
    setOrderType,
    onSymbolInputChange,
    onQtyInput,
    onLimitPriceInput,
    onStrategyChange,
    onNoteChange,
    quickSizePct,
    quickCloseSymbol,
    submitOrder,
    cancelOrder,
    runMarkToMarket,
    submitCashAction,
    onPresetSelect,
    onCfgField,
    saveAccountConfig,
    copyApiSnippet,
  };
})(typeof window !== 'undefined' ? window : globalThis);
