/* ============================================================
 * CZSC V6 Signal → Event → Position 积木式组合 + pos.py 缠论风控引擎
 * 零重复代码，直接复用 V1~V5 引擎，并支持实时勾选装配入场与风控模块
 * 导出：window.CzscV6Module / module.exports
 * ============================================================ */
(function (root) {
  'use strict';

  function getMod(globalName, file) {
    if (root[globalName]) return root[globalName];
    if (typeof require === 'function') return require(file);
    throw new Error(`${globalName} must be loaded before CzscV6Module`);
  }

  const SOURCE_META = [
    { id: 'v5a_zs_resonance', label: 'V5a·共振' },
    { id: 'v5b_wk_trend_d_bs', label: 'V5b·周顺' },
    { id: 'v5c_wk_zs_break', label: 'V5c·跨三' },
    { id: 'v3a_bs1', label: 'V3a·一买' },
    { id: 'v4d_macd_dif_bc', label: 'V4d·DIF背' },
    { id: 'v2e_fast_break', label: 'V2e·快突' },
  ];

  const EXIT_REASON_KEYS = ['信号离场', '分型止损', 'ATR止损', '保本止盈', '时间止损'];

  const BASE_ENTRY = ['v5b_wk_trend_d_bs', 'v5c_wk_zs_break', 'v3a_bs1'];
  const BASE_EXIT = ['v5b_wk_trend_d_bs', 'v3a_bs1'];

  const V6_PRESETS = [
    {
      id: 'v6a_fx_stop',
      label: 'V6a·分型止损',
      name: 'V6a 多级别共振 + 分型止损 (V230414)',
      description: '多级别共振入场，记录入场前最近 2 个已确认底分型最低点，收盘跌破即触发缠论结构止损。',
      config: {
        entry_any: [...BASE_ENTRY], entry_not: [], exit_any: [...BASE_EXIT],
        use_fx_stop: true, fx_stop_n: 2,
        use_atr_stop: false, atr_stop_n: 3,
        use_trailing_lock: false, lock_n: 5, lock_h: 600, lock_t: 40,
        use_time_stop: false, time_n: 10, time_m: 100,
      },
    },
    {
      id: 'v6b_atr_stop',
      label: 'V6b·ATR止损',
      name: 'V6b 多级别共振 + ATR 止损 (V240717)',
      description: '累计有 ≥3 根 K 线最低价跌破（入场价 - 0.67×ATR20）时止损，过滤单日毛刺扫损。',
      config: {
        entry_any: [...BASE_ENTRY], entry_not: [], exit_any: [...BASE_EXIT],
        use_fx_stop: false, fx_stop_n: 2,
        use_atr_stop: true, atr_stop_n: 3,
        use_trailing_lock: false, lock_n: 5, lock_h: 600, lock_t: 40,
        use_time_stop: false, time_n: 10, time_m: 100,
      },
    },
    {
      id: 'v6c_trailing_lock',
      label: 'V6c·保本止盈',
      name: 'V6c 多级别共振 + 保本回撤单 (V240428)',
      description: '持仓 ≥5 日且峰值浮盈超 6% 后，若回撤至峰值收益的 40% 以下立即锁定利润。',
      config: {
        entry_any: [...BASE_ENTRY], entry_not: [], exit_any: [...BASE_EXIT],
        use_fx_stop: false, fx_stop_n: 2,
        use_atr_stop: false, atr_stop_n: 3,
        use_trailing_lock: true, lock_n: 5, lock_h: 600, lock_t: 40,
        use_time_stop: false, time_n: 10, time_m: 100,
      },
    },
    {
      id: 'v6d_time_stop',
      label: 'V6d·时间止损',
      name: 'V6d 多级别共振 + 时间趋势止损 (V230414)',
      description: '开仓 10 个交易日后仍未脱离成本区（收益 <1%）则退出等待，提高资金周转率。',
      config: {
        entry_any: [...BASE_ENTRY], entry_not: [], exit_any: [...BASE_EXIT],
        use_fx_stop: false, fx_stop_n: 2,
        use_atr_stop: false, atr_stop_n: 3,
        use_trailing_lock: false, lock_n: 5, lock_h: 600, lock_t: 40,
        use_time_stop: true, time_n: 10, time_m: 100,
      },
    },
    {
      id: 'v6e_full_czsc',
      label: 'V6e·缠论完全体',
      name: 'V6e 缠论完全体（多源共振 + 一票否决 + 三重风控）',
      description: '融合 V5 共振/周顺/跨三 + V3a 一买 + V4d DIF背驰，叠加 V2e/V5c 卖出否决与分型/ATR/保本三重风控。',
      config: {
        entry_any: ['v5a_zs_resonance', 'v5b_wk_trend_d_bs', 'v5c_wk_zs_break', 'v3a_bs1', 'v4d_macd_dif_bc'],
        entry_not: ['v2e_fast_break', 'v5c_wk_zs_break'],
        exit_any: ['v5b_wk_trend_d_bs', 'v3a_bs1', 'v4d_macd_dif_bc'],
        use_fx_stop: true, fx_stop_n: 2,
        use_atr_stop: true, atr_stop_n: 3,
        use_trailing_lock: true, lock_n: 5, lock_h: 600, lock_t: 40,
        use_time_stop: false, time_n: 10, time_m: 100,
      },
    },
  ];

  const V6_PRESET_MAP = {};
  V6_PRESETS.forEach(p => { V6_PRESET_MAP[p.id] = p; });

  function cloneConfig(c) {
    return {
      ...c,
      entry_any: (c.entry_any || []).slice(),
      entry_not: (c.entry_not || []).slice(),
      exit_any: (c.exit_any || []).slice(),
    };
  }

  function computeAtr20(bars, period = 20) {
    const n = (bars || []).length;
    if (!n) return [];
    const tr = new Array(n);
    tr[0] = Number(bars[0].high) - Number(bars[0].low);
    for (let i = 1; i < n; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const pc = Number(bars[i - 1].close);
      tr[i] = Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc));
    }
    const out = new Array(n);
    let running = 0;
    for (let i = 0; i < n; i++) {
      running += tr[i];
      if (i >= period) running -= tr[i - period];
      out[i] = running / Math.min(i + 1, period);
    }
    return out;
  }

  function precomputeSources(bars) {
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    const v2 = getMod('CzscV2Module', './czsc_v2_engine.js');
    const v3 = getMod('CzscV3Module', './czsc_v3_engine.js');
    const v4 = getMod('CzscV4Module', './czsc_v4_engine.js');
    const v5 = getMod('CzscV5Module', './czsc_v5_engine.js');

    const v1b = v1.analyzeCzscV1(bars, { enableInclude: true, minBiLen: 6, fxStrength: 'all' });
    const srcResults = {
      v5a_zs_resonance: v5.analyzeCzscV5(bars, 'v5a_zs_resonance'),
      v5b_wk_trend_d_bs: v5.analyzeCzscV5(bars, 'v5b_wk_trend_d_bs'),
      v5c_wk_zs_break: v5.analyzeCzscV5(bars, 'v5c_wk_zs_break'),
      v3a_bs1: v3.analyzeCzscV3(bars, 'v3a_bs1'),
      v4d_macd_dif_bc: v4.analyzeCzscV4(bars, 'v4d_macd_dif_bc'),
      v2e_fast_break: v2.analyzeCzscV2(bars, 'v2e_fast_break'),
    };
    const buySets = {};
    const sellSets = {};
    Object.keys(srcResults).forEach(k => {
      buySets[k] = new Set();
      sellSets[k] = new Set();
      (srcResults[k].signals || []).forEach(s => {
        if (s.direction === 'buy') buySets[k].add(s.confirm_idx);
        else sellSets[k].add(s.confirm_idx);
      });
    });

    const dLowsByIdx = {};
    (v1b.signals || []).forEach(s => {
      if (s.direction === 'buy') {
        if (!dLowsByIdx[s.confirm_idx]) dLowsByIdx[s.confirm_idx] = [];
        dLowsByIdx[s.confirm_idx].push(Number(s.peak_price));
      }
    });

    const refV5 = srcResults.v5b_wk_trend_d_bs;
    return {
      bis: refV5.bis,
      ubi: refV5.ubi,
      wk_zss: refV5.wk_zss,
      buySets,
      sellSets,
      dLowsByIdx,
      atr20: computeAtr20(bars, 20),
    };
  }

  function simulateCzscV6(bars, cfg, pre, initialCapital = 100000, commission = 0.001) {
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    const cache = pre || precomputeSources(bars);
    const { buySets, sellSets, dLowsByIdx, atr20 } = cache;

    const entryAny = cfg.entry_any || [];
    const entryNot = cfg.entry_not || [];
    const exitAny = cfg.exit_any || [];
    const useFx = !!cfg.use_fx_stop;
    const fxN = Math.max(1, Math.trunc(Number(cfg.fx_stop_n) || 2));
    const useAtr = !!cfg.use_atr_stop;
    const atrN = Math.max(1, Math.trunc(Number(cfg.atr_stop_n) || 3));
    const useLock = !!cfg.use_trailing_lock;
    const lockN = Number(cfg.lock_n ?? 5);
    const lockH = Number(cfg.lock_h ?? 600);
    const lockT = Number(cfg.lock_t ?? 40);
    const useTime = !!cfg.use_time_stop;
    const timeN = Number(cfg.time_n ?? 10);
    const timeM = Number(cfg.time_m ?? 100);

    let cash = initialCapital;
    let shares = 0;
    let pos = 0;
    let entryIdx = -1;
    let entryPrice = 0;
    let entryCash = 0;
    let entryFee = 0;
    let entryAtr = 0;
    let entryReason = '';
    let atrBreach = 0;
    let peakClose = 0;
    let fxStopPrice = null;
    const confirmedDLows = [];

    const equity = [];
    const trades = [];
    const signals = [];
    const exitCounts = {};
    EXIT_REASON_KEYS.forEach(k => { exitCounts[k] = 0; });

    for (let i = 0; i < (bars || []).length; i++) {
      const bar = bars[i];
      if (dLowsByIdx[i]) {
        for (let j = 0; j < dLowsByIdx[i].length; j++) confirmedDLows.push(dLowsByIdx[i][j]);
      }

      const price = Number(bar.close);
      const lowP = Number(bar.low);
      const dt = v1.fmtDate(bar);

      if (pos === 0) {
        const matched = entryAny.filter(src => buySets[src] && buySets[src].has(i));
        const vetoHit = entryNot.some(src => sellSets[src] && sellSets[src].has(i));
        if (matched.length && !vetoHit) {
          entryFee = cash * commission;
          entryCash = cash - entryFee;
          shares = entryCash / price;
          cash = 0;
          pos = 1;
          entryIdx = i;
          entryPrice = price;
          entryAtr = atr20[i];
          atrBreach = 0;
          peakClose = price;
          entryReason = matched.map(s => s.split('_')[0].toUpperCase()).join('+');
          fxStopPrice = (useFx && confirmedDLows.length) ? Math.min(...confirmedDLows.slice(-fxN)) : null;
          signals.push({
            confirm_idx: i, confirm_time: bar.time, confirm_date: dt,
            confirm_close: v1.round2(price), direction: 'buy', sub_tag: entryReason, bi_broken_later: false,
          });
        }
      } else if (pos === 1 && i > entryIdx) {
        const holdBars = i - entryIdx;
        if (price > peakClose) peakClose = price;
        if (lowP < entryPrice - 0.67 * entryAtr) atrBreach += 1;

        let exitReason = null;
        if (useFx && fxStopPrice !== null && price < fxStopPrice) exitReason = '分型止损';
        else if (useAtr && atrBreach >= atrN) exitReason = 'ATR止损';
        else if (useLock && holdBars >= lockN) {
          const y1Bp = (peakClose - entryPrice) / entryPrice * 10000.0;
          const y2Bp = (price - entryPrice) / entryPrice * 10000.0;
          if (y1Bp > lockH && y2Bp < y1Bp * lockT / 100.0) exitReason = '保本止盈';
        }
        if (exitReason === null && useTime && holdBars >= timeN) {
          const zdfBp = (price - entryPrice) / entryPrice * 10000.0;
          if (zdfBp < timeM) exitReason = '时间止损';
        }
        if (exitReason === null && exitAny.some(src => sellSets[src] && sellSets[src].has(i))) {
          exitReason = '信号离场';
        }

        if (exitReason !== null) {
          const rev = shares * price;
          const fee = rev * commission;
          cash = rev - fee;
          const profit = shares * (price - entryPrice) - (entryFee + fee);
          const retPct = entryCash > 0 ? (profit / entryCash * 100.0) : 0;
          shares = 0;
          pos = 0;
          exitCounts[exitReason] = (exitCounts[exitReason] || 0) + 1;
          trades.push({
            entry_idx: entryIdx, exit_idx: i,
            entry_date: v1.fmtDate(bars[entryIdx]), exit_date: dt,
            entry_price: v1.round2(entryPrice), exit_price: v1.round2(price),
            hold_bars: holdBars,
            profit: v1.round2(profit), ret_pct: v1.round2(retPct),
            entry_reason: entryReason, exit_reason: exitReason,
          });
          signals.push({
            confirm_idx: i, confirm_time: bar.time, confirm_date: dt,
            confirm_close: v1.round2(price), direction: 'sell', sub_tag: exitReason, bi_broken_later: false,
          });
        }
      }

      equity.push({ time: bar.time, value: cash + shares * price });
    }

    const finalCap = equity.length ? equity[equity.length - 1].value : initialCapital;
    const cumRet = (finalCap / initialCapital - 1.0) * 100.0;
    const days = bars.length >= 2 ? Math.max(1.0, (Number(bars[bars.length - 1].time) - Number(bars[0].time)) / 86400.0) : 1.0;
    const years = days / 365.25;
    const cagr = years > 0 ? (Math.pow(Math.max(finalCap, 1e-9) / initialCapital, 1.0 / years) - 1.0) * 100.0 : 0;

    let peak = equity.length ? equity[0].value : initialCapital;
    let mdd = 0;
    for (let i = 0; i < equity.length; i++) {
      const val = equity[i].value;
      if (val > peak) peak = val;
      const dd = peak > 0 ? (val - peak) / peak : 0;
      if (dd < mdd) mdd = dd;
    }

    const rets = [];
    for (let i = 1; i < equity.length; i++) {
      if (equity[i - 1].value > 0) rets.push((equity[i].value - equity[i - 1].value) / equity[i - 1].value);
    }
    const mr = rets.length ? rets.reduce((a, b) => a + b, 0) / rets.length : 0;
    const sr = rets.length ? Math.sqrt(rets.reduce((s, r) => s + (r - mr) ** 2, 0) / rets.length) : 0;
    const sharpe = sr > 0 ? (mr / sr) * Math.sqrt(252.0) : 0;

    const winners = trades.filter(t => t.profit > 0);
    const losers = trades.filter(t => t.profit <= 0);
    const grossP = winners.reduce((s, t) => s + t.profit, 0);
    const grossL = Math.abs(losers.reduce((s, t) => s + t.profit, 0));
    const pf = grossL > 0 ? v1.round2(grossP / grossL) : (grossP > 0 ? 99.0 : 0.0);

    return {
      bis: cache.bis,
      ubi: cache.ubi,
      wk_zss: cache.wk_zss,
      signals,
      trades,
      equity,
      exit_counts: exitCounts,
      stats: {
        initial_capital: initialCapital,
        final_capital: v1.round2(finalCap),
        cum_ret: v1.round2(cumRet),
        cagr: v1.round2(cagr),
        mdd: v1.round2(mdd * 100.0),
        sharpe: v1.round2(sharpe),
        win_rate: trades.length ? v1.round1((winners.length / trades.length) * 100.0) : 0,
        profit_factor: pf,
        total_trades: trades.length,
      },
    };
  }

  function exitMarkerLabel(reason) {
    if (reason === '分型止损') return 'S·分型损';
    if (reason === 'ATR止损') return 'S·ATR损';
    if (reason === '保本止盈') return 'S·保本';
    if (reason === '时间止损') return 'S·时间损';
    return 'S·信号';
  }

  function getChartOverlayData(bars) {
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], wkZsBoxes: [], markers: [], result: null };
    const sim = simulateCzscV6(bars, runtime.activeConfig);
    const biPtsMap = new Map();
    (sim.bis || []).forEach(b => {
      if (b.start_time != null && Number.isFinite(b.start_v)) biPtsMap.set(Number(b.start_time), b.start_v);
      if (b.end_time != null && Number.isFinite(b.end_v)) biPtsMap.set(Number(b.end_time), b.end_v);
    });
    const biPoints = Array.from(biPtsMap.entries()).sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value }));
    const ubiPoints = [];
    if (sim.ubi && sim.ubi.start_time != null && sim.ubi.end_time != null && sim.ubi.end_time > sim.ubi.start_time) {
      ubiPoints.push({ time: Number(sim.ubi.start_time), value: Number(sim.ubi.start_v) });
      ubiPoints.push({ time: Number(sim.ubi.end_time), value: Number(sim.ubi.end_v) });
    }
    const wkZsBoxes = (sim.wk_zss || []).slice(-10).filter(z => z.end_time > z.start_time && z.zg > z.zd);
    const markers = sim.signals.map(s => {
      const isBuy = s.direction === 'buy';
      return {
        time: Number(s.confirm_time),
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: isBuy ? '#00FFD1' : '#FF5E5E',
        shape: isBuy ? 'arrowUp' : 'arrowDown',
        text: isBuy ? 'B·入场' : exitMarkerLabel(s.sub_tag),
        size: 1,
      };
    });
    return { biPoints, ubiPoints, wkZsBoxes, markers, result: sim };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    activePresetId: 'v6e_full_czsc',
    activeConfig: cloneConfig(V6_PRESET_MAP.v6e_full_czsc.config),
    benchmark: null,
  };

  function getActiveLabel() {
    const p = V6_PRESET_MAP[runtime.activePresetId];
    return p ? p.label : 'V6·自定义积木';
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v6');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v6_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
        if (tab && tab.style.display !== 'none' && v1.getActiveStage && v1.getActiveStage() === 'v6') {
          renderV6Page();
        }
      }
    } catch (_) {}
  }

  function selectPreset(presetId) {
    const preset = V6_PRESET_MAP[presetId];
    if (!preset) return;
    runtime.activePresetId = presetId;
    runtime.activeConfig = cloneConfig(preset.config);
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    renderV6Page();
  }

  function toggleBlock(kind, key, checked) {
    if (kind === 'entry_any') {
      const set = new Set(runtime.activeConfig.entry_any || []);
      if (checked) set.add(key); else set.delete(key);
      runtime.activeConfig.entry_any = Array.from(set);
    } else if (kind === 'risk') {
      runtime.activeConfig[key] = !!checked;
    }
    runtime.activePresetId = 'custom';
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    renderV6Page();
  }

  function buildHeaderBar(sym) {
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    if (typeof v1.buildStageTabsHtml === 'function') v1.buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V6_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activePresetId === p.id ? 'active' : ''}" onclick="window.CzscV6Module.selectPreset('${p.id}')" title="${v1.escapeHtml(p.description)}">${v1.escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${v1.buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildComposerHtml(v1) {
    const cfg = runtime.activeConfig;
    const entryChecks = SOURCE_META.filter(s => s.id !== 'v2e_fast_break').map(s => {
      const on = (cfg.entry_any || []).includes(s.id);
      return `<label class="czsc-v6-pill ${on ? 'on' : ''}"><input type="checkbox" ${on ? 'checked' : ''} onchange="window.CzscV6Module.toggleBlock('entry_any','${s.id}',this.checked)"><span>${v1.escapeHtml(s.label)}</span></label>`;
    }).join('');
    const riskDefs = [
      ['use_fx_stop', '分型止损'],
      ['use_atr_stop', 'ATR止损'],
      ['use_trailing_lock', '保本回撤止盈'],
      ['use_time_stop', '时间止损(10日)'],
    ];
    const riskChecks = riskDefs.map(([k, lbl]) => {
      const on = !!cfg[k];
      return `<label class="czsc-v6-pill risk ${on ? 'on' : ''}"><input type="checkbox" ${on ? 'checked' : ''} onchange="window.CzscV6Module.toggleBlock('risk','${k}',this.checked)"><span>${v1.escapeHtml(lbl)}</span></label>`;
    }).join('');

    return `
      <div class="ls-section-card czsc-v6-composer">
        <div class="czsc-v6-row">
          <span class="czsc-v6-lbl">入场积木 (ANY)</span>
          <div class="czsc-v6-pills">${entryChecks}</div>
        </div>
        <div class="czsc-v6-row">
          <span class="czsc-v6-lbl">风控模块 (pos.py)</span>
          <div class="czsc-v6-pills">${riskChecks}</div>
        </div>
      </div>
    `;
  }

  function buildBenchmarkHtml(v1) {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.methods)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v6_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const v6Rows = bm.methods.map(m => {
      const ec = m.exit_counts || {};
      const isCur = runtime.activePresetId === m.id;
      return `
        <tr class="ls-row-click ${isCur ? 'is-current' : ''}" onclick="window.CzscV6Module.selectPreset('${v1.escapeHtml(m.id)}')">
          <td><b>${v1.escapeHtml(m.label)}</b></td>
          <td>${m.trades}</td>
          <td>${m.win_rate}%</td>
          <td>${m.profit_factor}</td>
          <td class="${m.fwd5_edge >= 0 ? 'up' : 'down'}">${v1.pctStr(m.fwd5_edge, 1)}</td>
          <td class="${m.median_cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(m.median_cagr, 2)}</td>
          <td class="down">${v1.pctStr(m.median_mdd, 2)}</td>
          <td>${m.median_sharpe}</td>
          <td class="ls-tiny">信${ec['信号离场'] || 0}/分${ec['分型止损'] || 0}/A${ec['ATR止损'] || 0}/保${ec['保本止盈'] || 0}/时${ec['时间止损'] || 0}</td>
        </tr>
      `;
    }).join('');

    const hofRows = (bm.hall_of_fame || []).map(h => `
      <tr>
        <td><span class="czsc-fx-tag strong">${v1.escapeHtml(h.stage)}</span></td>
        <td><b>${v1.escapeHtml(h.label)}</b></td>
        <td class="${h.fwd5_edge >= 0 ? 'up' : 'down'}">${v1.pctStr(h.fwd5_edge, 1)}</td>
        <td class="${h.fwd10_edge >= 0 ? 'up' : 'down'}">${v1.pctStr(h.fwd10_edge, 1)}</td>
        <td>${h.trades}</td>
        <td>${h.win_rate}%</td>
        <td>${h.profit_factor}</td>
        <td class="${h.median_cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(h.median_cagr, 2)}</td>
        <td class="down">${v1.pctStr(h.median_mdd, 2)}</td>
        <td>${h.median_sharpe}</td>
      </tr>
    `).join('');

    return `
      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>全市场 ${bm.total_symbols} 标的 · V6 五大风控组合对比</h3>
          <span class="ls-tiny">基准5日 <b>${base.fwd5_up_rate}%</b> · 10日 <b>${base.fwd10_up_rate}%</b> · 零未来函数</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>组合</th><th>交易笔数</th><th>胜率</th><th>盈亏比</th><th>5日超额</th><th>中位年化</th><th>中位回撤</th><th>夏普</th><th>离场分布</th></tr>
            </thead>
            <tbody>${v6Rows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>CZSC V1 ~ V6 全阶段演变总榜（76 标的 · 零未来函数）</h3>
          <span class="ls-tiny">涵盖几何、笔结束、中枢买卖点、动力学背驰、多级别共振与积木风控</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>阶段</th><th>策略</th><th>5日超额</th><th>10日超额</th><th>交易数</th><th>胜率</th><th>盈亏比</th><th>中位年化</th><th>中位回撤</th><th>夏普</th></tr>
            </thead>
            <tbody>${hofRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderV6Page() {
    const v1 = getMod('CzscV1Module', './czsc_v1_engine.js');
    const resPanel = document.getElementById('backtestResults');
    if (!resPanel) return;
    const sym = v1.getRuntimeSymbol();
    buildHeaderBar(sym);

    const bars = v1.getRuntimeBars();
    if (!bars.length) {
      resPanel.innerHTML = `
        <div class="sr-empty"><div>${v1.isRuntimeLoading() ? `正在加载 ${v1.escapeHtml(sym)} 日线数据...` : `${v1.escapeHtml(sym)} 暂无可用日线数据。`}</div></div>
        ${buildBenchmarkHtml(v1)}
      `;
      return;
    }

    const startVal = document.getElementById('bt-start-date')?.value || '';
    const endVal = document.getElementById('bt-end-date')?.value || '';
    const startTs = startVal ? Math.floor(new Date(startVal).getTime() / 1000) : 0;
    const endTs = endVal ? Math.floor(new Date(endVal).getTime() / 1000) + 86400 : Infinity;
    const filtered = bars.filter(b => Number(b.time) >= startTs && Number(b.time) <= endTs);
    const workBars = filtered.length >= 20 ? filtered : bars;

    const capital = parseFloat(document.getElementById('bt-capital')?.value || 100000);
    const commission = parseFloat(document.getElementById('bt-commission')?.value || 0.1) / 100;

    const pre = precomputeSources(workBars);
    const sim = simulateCzscV6(workBars, runtime.activeConfig, pre, capital, commission);
    const st = sim.stats;
    const ec = sim.exit_counts;
    const ccy = v1.currencySymbol(sym);

    const curDesc = V6_PRESET_MAP[runtime.activePresetId]?.description || '自定义积木装配组合（即时按无未来函数重算）。';

    const cmpRows = V6_PRESETS.map(p => {
      const r = p.id === runtime.activePresetId ? sim : simulateCzscV6(workBars, p.config, pre, capital, commission);
      const isCur = runtime.activePresetId === p.id;
      return `
        <tr class="ls-row-click ${isCur ? 'is-current' : ''}" onclick="window.CzscV6Module.selectPreset('${p.id}')">
          <td><b>${v1.escapeHtml(p.label)}</b></td>
          <td>${r.stats.total_trades}</td>
          <td>${r.stats.win_rate}%</td>
          <td>${r.stats.profit_factor}</td>
          <td class="${r.stats.cum_ret >= 0 ? 'up' : 'down'}">${v1.pctStr(r.stats.cum_ret, 2)}</td>
          <td class="down">${v1.pctStr(r.stats.mdd, 2)}</td>
          <td>${r.stats.sharpe}</td>
        </tr>
      `;
    }).join('');

    const recentTrades = sim.trades.slice().reverse().slice(0, 15);
    const tradeRows = recentTrades.length
      ? recentTrades.map(t => `
          <tr>
            <td>${v1.escapeHtml(t.entry_date)}</td>
            <td>${v1.escapeHtml(t.exit_date)}</td>
            <td class="ls-tiny">${t.hold_bars}K</td>
            <td class="ls-tiny">${v1.escapeHtml(t.entry_reason)}</td>
            <td><span class="czsc-fx-tag ${t.exit_reason === '保本止盈' ? 'strong' : (t.exit_reason === '信号离场' ? 'medium' : 'weak')}">${v1.escapeHtml(t.exit_reason)}</span></td>
            <td class="${t.ret_pct >= 0 ? 'up' : 'down'}">${v1.pctStr(t.ret_pct, 2)}</td>
          </tr>
        `).join('')
      : '<tr><td colspan="6" class="ls-muted" style="text-align:center;">当前组合在该区间暂无已平仓交易。</td></tr>';

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-cubes"></i> 缠论 V6 积木装配与风控 · ${v1.escapeHtml(sym)} <span class="sr-period">${v1.fmtDate(workBars[0])} ~ ${v1.fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前组合：<b>${v1.escapeHtml(getActiveLabel())}</b> · ${v1.escapeHtml(curDesc)}</div>
      </div>

      ${buildComposerHtml(v1)}

      <div class="sr-grid">
        <div class="sr-card"><div class="sr-label">累计收益率</div><div class="sr-val ${st.cum_ret >= 0 ? 'up' : 'down'}">${v1.pctStr(st.cum_ret, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">年化 / 夏普</div><div class="sr-val ${st.cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(st.cagr, 1)}</div><div class="ls-tiny">Sharpe ${st.sharpe}</div></div>
        <div class="sr-card"><div class="sr-label">最大回撤</div><div class="sr-val down">${v1.pctStr(st.mdd, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">胜率 / 盈亏比</div><div class="sr-val">${st.win_rate}%</div><div class="ls-tiny">PF ${st.profit_factor} · ${st.total_trades} 笔</div></div>
        <div class="sr-card"><div class="sr-label">风控离场统计</div><div class="sr-val" style="font-size:13px;">信${ec['信号离场']} · 损${(ec['分型止损'] || 0) + (ec['ATR止损'] || 0)}</div><div class="ls-tiny">保本${ec['保本止盈']} · 时间${ec['时间止损']}</div></div>
      </div>

      <div class="sr-chart-section">
        <div class="sr-chart-header">
          <span class="sr-chart-title"><i class="fas fa-chart-area"></i> 累计资产净值曲线（${v1.escapeHtml(getActiveLabel())} · 零未来函数）</span>
          <span class="sr-capital-info">初始 ${ccy}${Math.round(st.initial_capital).toLocaleString()} → 最终 ${ccy}${Math.round(st.final_capital).toLocaleString()}</span>
        </div>
        <div id="equityChartContainer" class="equity-chart-box"></div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>当前标的 ${v1.escapeHtml(sym)} · V6 五大风控组合对照</h3>
          <span class="ls-tiny">点击任意行切换组合并同步主 K 线图</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>组合</th><th>交易笔数</th><th>胜率</th><th>盈亏比</th><th>累计收益</th><th>最大回撤</th><th>夏普</th></tr>
            </thead>
            <tbody>${cmpRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期交易与风控离场明细（${recentTrades.length} / ${sim.trades.length} 笔）</h3>
          <span class="ls-tiny">按入场触发源与 pos.py 离场优先级记录</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>入场日</th><th>离场日</th><th>持有</th><th>入场积木</th><th>离场原因</th><th>单笔收益</th></tr>
            </thead>
            <tbody>${tradeRows}</tbody>
          </table>
        </div>
      </div>

      ${buildBenchmarkHtml(v1)}
    `;

    if (typeof root.renderEquityCurve === 'function' && sim.equity && sim.equity.length > 1) {
      root.renderEquityCurve(sim.equity, st.initial_capital);
    }
  }

  const api = {
    V6_PRESETS,
    computeAtr20,
    simulateCzscV6,
    getChartOverlayData,
    initBenchmark,
    selectPreset,
    toggleBlock,
    renderV6Page,
    getActivePresetId: () => runtime.activePresetId,
    getActiveLabel,
  };

  root.CzscV6Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
