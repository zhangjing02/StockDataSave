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
    chainExp: 'ALL',
    chainType: 'all',
    chainMinOi: 0,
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
        loadFlowOnly(),
      );
      runtime.lastOverviewTs = now;
    }
    await Promise.all(tasks);

    // Ensure current symbol exists in overview if overview loaded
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
    const [sumRes, chainRes, pitRes, panelRes] = await Promise.all([
      apiGet(`/api/v1/options/summary?symbol=${encodeURIComponent(sym)}`),
      apiGet(`/api/v1/options/chain?symbol=${encodeURIComponent(sym)}&limit=1500`),
      apiGet(`/api/v1/fundamentals/pit?symbol=${encodeURIComponent(sym)}`),
      apiGet(`/api/v1/features/panel?symbol=${encodeURIComponent(sym)}&start=2025-01-01&limit=10`),
    ]);
    if (seq !== runtime.detailReqSeq) return;
    runtime.optSummary = sumRes ? sumRes.latest : ((runtime.optOverview && runtime.optOverview.symbols) ? runtime.optOverview.symbols[sym] : null);
    runtime.optChain = chainRes || null;
    runtime.pitData = pitRes || null;
    if (panelRes && panelRes.meta) runtime.panelMeta = panelRes.meta;
  }

  async function selectOptionSymbol(sym) {
    if (!sym) return;
    const target = sym.toUpperCase();
    runtime.symbol = target;
    runtime.lastUsSymbol = target;
    runtime.nonOptionNotice = '';
    runtime.chainExp = 'ALL';
    if (typeof root.onSelectSymbol === 'function' && String(root.currentSymbol || '').toUpperCase() !== target) {
      runtime.lastLoadedSym = '';
      root.onSelectSymbol(target);
      return;
    }
    await refreshSymbolView(target);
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

  function renderStrikeChartSvg(chain, summary) {
    const contracts = (chain && Array.isArray(chain.contracts)) ? chain.contracts : [];
    const spot = summary && Number(summary.spot) > 0 ? Number(summary.spot) : 0;
    if (!contracts.length || !spot) {
      return '<div class="om-empty">暂无足够的期权持仓数据用于绘制行权价结构图</div>';
    }
    const lowK = spot * 0.75;
    const highK = spot * 1.25;
    const buckets = new Map();
    contracts.forEach((c) => {
      if (runtime.chainExp !== 'ALL' && c.expiration !== runtime.chainExp) return;
      const k = Number(c.strike);
      if (k < lowK || k > highK) return;
      const oi = Number(c.open_interest || 0);
      if (oi <= 0) return;
      if (!buckets.has(k)) buckets.set(k, { strike: k, callOi: 0, putOi: 0 });
      const b = buckets.get(k);
      if (c.option_type === 'call') b.callOi += oi;
      else b.putOi += oi;
    });
    const list = Array.from(buckets.values()).sort((a, b) => a.strike - b.strike);
    if (!list.length) {
      return '<div class="om-empty">Spot ±25% 区间内暂无有效 OI 分布</div>';
    }
    const maxOi = Math.max(...list.map((d) => Math.max(d.callOi, d.putOi)), 1);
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

    let barsSvg = '';
    list.forEach((d) => {
      const x = xOf(d.strike);
      const ch = (d.callOi / maxOi) * plotH;
      const ph = (d.putOi / maxOi) * plotH;
      barsSvg += `<rect x="${(x - barW).toFixed(1)}" y="${(padT + plotH - ch).toFixed(1)}" width="${barW.toFixed(1)}" height="${ch.toFixed(1)}" fill="rgba(0,245,212,0.78)" rx="1"><title>Strike ${d.strike} · Call OI ${fmtInt(d.callOi)}</title></rect>`;
      barsSvg += `<rect x="${x.toFixed(1)}" y="${(padT + plotH - ph).toFixed(1)}" width="${barW.toFixed(1)}" height="${ph.toFixed(1)}" fill="rgba(255,94,94,0.78)" rx="1"><title>Strike ${d.strike} · Put OI ${fmtInt(d.putOi)}</title></rect>`;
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
      markers.push(`<line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${padT + plotH}" stroke="#f59e0b" stroke-width="1.4" stroke-dasharray="2,2" /><text x="${mxText.toFixed(1)}" y="${myText}" fill="#fbbf24" font-size="9.5" text-anchor="${mAnchor}">MP ${mp}</text>`);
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
        <text x="${padL - 6}" y="${padT + 8}" fill="rgba(255,255,255,0.5)" font-size="9.5" text-anchor="end">${fmtInt(maxOi)}</text>
        <text x="${padL - 6}" y="${padT + plotH}" fill="rgba(255,255,255,0.45)" font-size="9.5" text-anchor="end">0</text>
        ${barsSvg}
        ${markers.join('')}
        ${xTicks}
      </svg>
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

    const filtered = contracts
      .filter((r) => {
        if (runtime.chainExp !== 'ALL' && r.expiration !== runtime.chainExp) return false;
        if (runtime.chainType !== 'all' && r.option_type !== runtime.chainType) return false;
        if (runtime.chainMinOi > 0 && Number(r.open_interest || 0) < runtime.chainMinOi) return false;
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
          <div class="om-chart-box">
            <div class="om-chart-legend">
              <span class="leg call">Call OI</span>
              <span class="leg put">Put OI</span>
              <span class="leg spot">现价 Spot</span>
              <span class="leg mp">Max Pain</span>
              <span class="leg note">展示 Spot ±25% 行权价分布</span>
            </div>
            ${renderStrikeChartSvg(ch, s)}
          </div>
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
                <option value="call" ${runtime.chainType === 'call' ? 'selected' : ''}>Call</option>
                <option value="put" ${runtime.chainType === 'put' ? 'selected' : ''}>Put</option>
              </select>
            </label>
            <label>最小 OI
              <input class="om-input" type="number" min="0" step="100" value="${runtime.chainMinOi}" onchange="window.OptionsMonitorModule.setChainMinOi(this.value)" />
            </label>
            <span class="om-muted">显示前 ${filtered.length} 条活跃合约</span>
          </div>
          <div class="om-table-wrap">
            <table class="om-table">
              <thead><tr><th>合约</th><th>到期</th><th>方向</th><th>行权价</th><th>买/卖</th><th>成交</th><th>OI</th><th>ΔOI</th><th>IV%</th><th>Delta</th><th>Gamma</th><th>Vol/OI</th></tr></thead>
              <tbody>
                ${filtered.map((r) => `
                  <tr>
                    <td class="mono">${esc(r.contract_symbol)}</td>
                    <td>${esc(r.expiration)}</td>
                    <td><span class="om-cp ${r.option_type === 'call' ? 'call' : 'put'}">${esc(String(r.option_type || '').toUpperCase())}</span></td>
                    <td>${fmtNum(r.strike, 2)}</td>
                    <td>${fmtNum(r.bid, 2)} / ${fmtNum(r.ask, 2)}</td>
                    <td>${fmtInt(r.volume)}</td>
                    <td>${fmtInt(r.open_interest)}</td>
                    <td class="${Number(r.delta_oi) > 0 ? 'pos' : (Number(r.delta_oi) < 0 ? 'neg' : '')}">${r.delta_oi == null ? '--' : (Number(r.delta_oi) > 0 ? '+' : '') + fmtInt(r.delta_oi)}</td>
                    <td>${r.iv != null ? `${(Number(r.iv) * 100).toFixed(1)}%` : '--'}</td>
                    <td>${fmtNum(r.delta, 3)}</td>
                    <td>${fmtNum(r.gamma, 4)}</td>
                    <td>${fmtNum(r.vol_oi_ratio, 2)}</td>
                  </tr>
                `).join('') || '<tr><td colspan="12" class="om-empty">筛选条件下无匹配合约</td></tr>'}
              </tbody>
            </table>
          </div>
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
    toggleFlowDirectional,
    setFlowType,
    setChainExp,
    setChainType,
    setChainMinOi,
    exportPanelCsv,
  };
})(typeof window !== 'undefined' ? window : globalThis);
