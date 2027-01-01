/* ============================================================
 * 行业板块实时对比模块 (K线图叠加 + 策略分析相对强弱图表)
 * Pure math helpers exported on window.SectorComparisonModule
 * and module.exports for Node unit tests.
 * ============================================================ */
(function (root) {
  'use strict';

  const runtime = {
    sectorMap: null,
    mode: 'sector',       // 'sector' | 'broad'
    lookback: 120,        // 60 | 120 | 252 | 756 | 0 (all)
    overlayEnabled: true,
    benchCache: {},       // `${sym}_${tf}` -> bars[]
    benchFailed: {},      // `${sym}_${tf}` -> true
    chart: null,
    overlaySeries: null,
    symbol: 'AAPL',
    tf: '1d',
    stockBars: [],
    benchBars: [],
    activeBenchSym: null,
    activeBenchName: '',
    activeSector: '',
    rebased: null,
    relSummary: null,
    hoverSubscribedChart: null,
    rangeSubscribedChart: null,
    rangeDebounceTimer: null,
    lastAnchorTime: null,
    pointByTime: new Map(),
  };

  function pctStr(v, digits = 2, signed = true) {
    if (v == null || !Number.isFinite(Number(v))) return '--';
    const n = Number(v);
    const prefix = signed && n > 0 ? '+' : '';
    return `${prefix}${n.toFixed(digits)}%`;
  }

  function round1(v) {
    return Number.isFinite(v) ? Math.round(v * 10) / 10 : 0;
  }

  function round2(v) {
    return Number.isFinite(v) ? Math.round(v * 100) / 100 : 0;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function dateKeyFromBar(b) {
    if (!b) return '';
    if (typeof b.date === 'string' && b.date.length >= 10) return b.date.slice(0, 10);
    if (typeof b.time === 'string') return b.time.slice(0, 10);
    const d = new Date(Number(b.time) * 1000);
    if (isNaN(d.getTime())) return '';
    return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
  }

  function isIntradayTf(tf) {
    return tf === '1m' || tf === '5d' || tf === '5m';
  }

  // ── Pure Alignment & Math Functions ────────────────────────

  function alignByDate(stockBars, benchBars, intraday = false) {
    if (!Array.isArray(stockBars) || !Array.isArray(benchBars) || !stockBars.length || !benchBars.length) {
      return [];
    }
    if (intraday) {
      const aligned = [];
      let j = 0;
      for (let i = 0; i < stockBars.length; i++) {
        const st = Number(stockBars[i].time);
        while (j + 1 < benchBars.length && Number(benchBars[j + 1].time) <= st) j++;
        const bt = Number(benchBars[j].time);
        if (Math.abs(st - bt) <= 300) {
          const sc = Number(stockBars[i].close);
          const bc = Number(benchBars[j].close);
          if (sc > 0 && bc > 0) {
            aligned.push({ time: st, date: dateKeyFromBar(stockBars[i]), stockClose: sc, benchClose: bc });
          }
        }
      }
      return aligned;
    }

    const bMap = new Map();
    for (let j = 0; j < benchBars.length; j++) {
      const dk = dateKeyFromBar(benchBars[j]);
      const bc = Number(benchBars[j].close);
      if (dk && bc > 0) bMap.set(dk, { close: bc, time: benchBars[j].time });
    }
    const aligned = [];
    for (let i = 0; i < stockBars.length; i++) {
      const dk = dateKeyFromBar(stockBars[i]);
      const sc = Number(stockBars[i].close);
      const hit = bMap.get(dk);
      if (hit && sc > 0) {
        aligned.push({
          time: stockBars[i].time,
          date: dk,
          stockClose: sc,
          benchClose: hit.close,
        });
      }
    }
    return aligned;
  }

  function calcTrailingReturn(aligned, barsBack) {
    if (!aligned || aligned.length < 2) return { stock: null, bench: null, alpha: null };
    const end = aligned.length - 1;
    const start = Math.max(0, end - barsBack);
    if (start === end) return { stock: null, bench: null, alpha: null };
    const sRet = ((aligned[end].stockClose / aligned[start].stockClose) - 1) * 100;
    const bRet = ((aligned[end].benchClose / aligned[start].benchClose) - 1) * 100;
    return {
      stock: round2(sRet),
      bench: round2(bRet),
      alpha: round2(sRet - bRet),
    };
  }

  function calcCorrBeta(aligned, windowLen = 60) {
    if (!aligned || aligned.length < 10) return { corr: null, beta: null };
    const start = Math.max(1, aligned.length - windowLen);
    const sRets = [];
    const bRets = [];
    for (let i = start; i < aligned.length; i++) {
      const sr = (aligned[i].stockClose / aligned[i - 1].stockClose) - 1;
      const br = (aligned[i].benchClose / aligned[i - 1].benchClose) - 1;
      if (Number.isFinite(sr) && Number.isFinite(br)) {
        sRets.push(sr);
        bRets.push(br);
      }
    }
    const n = sRets.length;
    if (n < 5) return { corr: null, beta: null };
    const meanS = sRets.reduce((a, b) => a + b, 0) / n;
    const meanB = bRets.reduce((a, b) => a + b, 0) / n;
    let cov = 0, varS = 0, varB = 0;
    for (let i = 0; i < n; i++) {
      const ds = sRets[i] - meanS;
      const db = bRets[i] - meanB;
      cov += ds * db;
      varS += ds * ds;
      varB += db * db;
    }
    const corr = (varS > 0 && varB > 0) ? round2(cov / Math.sqrt(varS * varB)) : null;
    const beta = varB > 0 ? round2(cov / varB) : null;
    return { corr, beta };
  }

  function computeRelativeSeries(stockBars, benchBars, lookbackBars = 120, intraday = false) {
    const aligned = alignByDate(stockBars, benchBars, intraday);
    if (aligned.length < 2) {
      return {
        alignedCount: aligned.length,
        series: [],
        ret20: { stock: null, bench: null, alpha: null },
        ret60: { stock: null, bench: null, alpha: null },
        ret250: { stock: null, bench: null, alpha: null },
        corr60: null,
        beta60: null,
        rsPctRank60: null,
        windowStockPct: 0,
        windowBenchPct: 0,
        windowAlphaPct: 0,
        startDate: '',
        endDate: '',
      };
    }

    const ret20 = calcTrailingReturn(aligned, 20);
    const ret60 = calcTrailingReturn(aligned, 60);
    const ret250 = calcTrailingReturn(aligned, 250);
    const { corr, beta } = calcCorrBeta(aligned, 60);

    // Relative strength ratio percentile rank over trailing 60 aligned bars
    const rsStart = Math.max(0, aligned.length - 60);
    const ratios = [];
    for (let i = rsStart; i < aligned.length; i++) {
      ratios.push(aligned[i].stockClose / aligned[i].benchClose);
    }
    const curRatio = ratios[ratios.length - 1];
    const rankCnt = ratios.filter(r => r <= curRatio).length;
    const rsPctRank60 = ratios.length ? Math.round((rankCnt / ratios.length) * 100) : null;

    const sliceStart = lookbackBars > 0 ? Math.max(0, aligned.length - lookbackBars) : 0;
    const win = aligned.slice(sliceStart);
    const s0 = win[0].stockClose;
    const b0 = win[0].benchClose;
    const series = win.map(pt => {
      const sp = ((pt.stockClose / s0) - 1) * 100;
      const bp = ((pt.benchClose / b0) - 1) * 100;
      return {
        time: pt.time,
        date: pt.date,
        stockPct: round2(sp),
        benchPct: round2(bp),
        alphaPct: round2(sp - bp),
        stockClose: pt.stockClose,
        benchClose: pt.benchClose,
      };
    });
    const last = series[series.length - 1];

    return {
      alignedCount: aligned.length,
      series,
      ret20,
      ret60,
      ret250,
      corr60: corr,
      beta60: beta,
      rsPctRank60,
      windowStockPct: last.stockPct,
      windowBenchPct: last.benchPct,
      windowAlphaPct: last.alphaPct,
      startDate: win[0].date,
      endDate: last.date,
    };
  }

  function computeRebasedOverlay(stockBars, benchBars, anchorTime, intraday = false) {
    const aligned = alignByDate(stockBars, benchBars, intraday);
    if (aligned.length < 2) return null;

    let anchorIdx = 0;
    if (anchorTime != null && Number.isFinite(Number(anchorTime))) {
      const at = Number(anchorTime);
      const found = aligned.findIndex(pt => Number(pt.time) >= at);
      anchorIdx = found >= 0 ? found : 0;
    }
    const anchor = aligned[anchorIdx];
    const s0 = anchor.stockClose;
    const b0 = anchor.benchClose;
    if (!(s0 > 0) || !(b0 > 0)) return null;

    const points = aligned.map(pt => {
      const value = s0 * (pt.benchClose / b0);
      const stockPct = ((pt.stockClose / s0) - 1) * 100;
      const benchPct = ((pt.benchClose / b0) - 1) * 100;
      return {
        time: pt.time,
        date: pt.date,
        value: round2(value),
        stockPct: round2(stockPct),
        benchPct: round2(benchPct),
        alphaPct: round2(stockPct - benchPct),
      };
    });

    return {
      anchorDate: anchor.date,
      anchorTime: anchor.time,
      anchorStockClose: s0,
      points,
    };
  }

  function computeTriggerSectorSplit(triggers, stockBars, benchBars) {
    if (!Array.isArray(triggers) || !triggers.length) return null;
    const aligned = alignByDate(stockBars, benchBars, false);
    if (aligned.length < 10) return null;

    const idxByDate = new Map();
    aligned.forEach((pt, idx) => idxByDate.set(pt.date, idx));

    const lagGroup = [];
    const leadGroup = [];
    triggers.forEach(t => {
      if (!t || t.outcome === 'pending') return;
      const idx = idxByDate.get(t.date);
      if (idx == null || idx < 5) return;
      const s5 = ((aligned[idx].stockClose / aligned[idx - 5].stockClose) - 1) * 100;
      const b5 = ((aligned[idx].benchClose / aligned[idx - 5].benchClose) - 1) * 100;
      const rel5 = s5 - b5;
      if (rel5 < 0) lagGroup.push(t);
      else leadGroup.push(t);
    });

    function pack(list) {
      const n = list.length;
      if (!n) return { n: 0, upRate: 0, hitRate: 0, avgReturn: 0 };
      const up = list.filter(t => (t.fwdReturnPct || 0) > 0).length;
      const hit = list.filter(t => t.outcome === 'hit').length;
      const avg = list.reduce((a, b) => a + Number(b.fwdReturnPct || 0), 0) / n;
      return {
        n,
        upRate: round1((up / n) * 100),
        hitRate: round1((hit / n) * 100),
        avgReturn: round2(avg),
      };
    }

    return {
      lag: pack(lagGroup),
      lead: pack(leadGroup),
    };
  }

  // ── Remote Map & Benchmark Loader ──────────────────────────

  function getSymbolMeta(sym) {
    const syms = (runtime.sectorMap && runtime.sectorMap.symbols) || {};
    if (syms[sym]) return syms[sym];
    if (sym && sym.endsWith('.SS')) {
      return { sector: 'A股', benchmark: '000300.SS', benchmarkName: '沪深300', broad: '000300.SS', broadName: '沪深300', fallback: '000300.SS', fallbackName: '沪深300' };
    }
    if (sym && sym.includes('-')) {
      return { sector: '加密货币', benchmark: 'BTC-USD', benchmarkName: '比特币大盘', broad: 'QQQ', broadName: '纳指100ETF', fallback: 'BTC-USD', fallbackName: '比特币大盘' };
    }
    return { sector: '美股', benchmark: 'QQQ', benchmarkName: '纳指100ETF', broad: 'SPY', broadName: '标普500ETF', fallback: 'SPY', fallbackName: '标普500ETF' };
  }

  async function initSectorMap() {
    if (runtime.sectorMap || typeof fetch !== 'function') return runtime.sectorMap;
    try {
      if (root.QuantApi && typeof root.QuantApi.getWatchlistCached === 'function') {
        const wl = await root.QuantApi.getWatchlistCached();
        if (wl && wl.sector_map && wl.sector_map.symbols) {
          runtime.sectorMap = wl.sector_map;
          return runtime.sectorMap;
        }
      }
    } catch (_) {}
    try {
      const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
      const res = await fetch(wrapUrl('./sector_map.json'));
      if (res.ok) {
        runtime.sectorMap = await res.json();
      }
    } catch (_) {}
    return runtime.sectorMap;
  }

  async function fetchBenchBarsWithFallback(sym, tf) {
    const fetchTf = tf === '5d' ? '1m' : tf;
    const key = `${sym}_${fetchTf}`;
    if (runtime.benchCache[key]) return runtime.benchCache[key];
    if (runtime.benchFailed[key]) return [];
    if (typeof root.fetchPriceData !== 'function') return [];

    // Prefer already-loaded symbol data if requesting self (rare)
    try {
      const rows = await root.fetchPriceData(sym, fetchTf);
      if (Array.isArray(rows) && rows.length > 0) {
        runtime.benchCache[key] = rows;
        return rows;
      }
    } catch (_) {}
    runtime.benchFailed[key] = true;
    return [];
  }

  async function resolveBenchmarkForSymbol(symbol, tf) {
    await initSectorMap();
    const meta = getSymbolMeta(symbol);
    const candidates = [];
    if (runtime.mode === 'broad') {
      candidates.push({ sym: meta.broad, name: meta.broadName, isFallback: false });
      if (meta.fallback && meta.fallback !== meta.broad) {
        candidates.push({ sym: meta.fallback, name: meta.fallbackName, isFallback: true });
      }
    } else {
      candidates.push({ sym: meta.benchmark, name: meta.benchmarkName, isFallback: false });
      if (meta.fallback && meta.fallback !== meta.benchmark) {
        candidates.push({ sym: meta.fallback, name: meta.fallbackName, isFallback: true });
      }
      if (meta.broad && meta.broad !== meta.benchmark && meta.broad !== meta.fallback) {
        candidates.push({ sym: meta.broad, name: meta.broadName, isFallback: true });
      }
    }

    for (const c of candidates) {
      if (!c.sym || c.sym === symbol) continue;
      const bars = await fetchBenchBarsWithFallback(c.sym, tf);
      if (bars && bars.length > 1) {
        return {
          sector: meta.sector,
          benchSym: c.sym,
          benchName: c.name,
          isFallback: c.isFallback,
          bars,
        };
      }
    }
    return { sector: meta.sector, benchSym: null, benchName: '', isFallback: false, bars: [] };
  }

  // ── Live K-Line Overlay Controller ─────────────────────────

  function clearOverlaySeries() {
    if (runtime.chart && runtime.overlaySeries) {
      try { runtime.chart.removeSeries(runtime.overlaySeries); } catch (_) {}
    }
    runtime.overlaySeries = null;
    runtime.rebased = null;
    runtime.pointByTime = new Map();
    runtime.lastAnchorTime = null;
  }

  function renderLiveStrip(point) {
    if (typeof document === 'undefined') return;
    const strip = document.getElementById('sectorLiveStrip');
    if (!strip) return;
    if (!runtime.overlayEnabled || !runtime.activeBenchSym || !runtime.rebased) {
      strip.style.display = 'none';
      return;
    }

    const pt = point || runtime.rebased.points[runtime.rebased.points.length - 1];
    if (!pt) {
      strip.style.display = 'none';
      return;
    }
    const rel = runtime.relSummary || {};
    const alphaCls = pt.alphaPct >= 0 ? 'up' : 'down';
    const a20 = rel.ret20 && rel.ret20.alpha != null ? pctStr(rel.ret20.alpha, 1) : '--';
    const a20Cls = rel.ret20 && rel.ret20.alpha >= 0 ? 'up' : 'down';
    const corrTxt = rel.corr60 != null ? rel.corr60.toFixed(2) : '--';
    const betaTxt = rel.beta60 != null ? rel.beta60.toFixed(2) : '--';
    const fallbackTag = runtime.activeIsFallback ? '<span class="sc-fallback-tag">回退基准</span>' : '';

    strip.style.display = 'flex';
    strip.innerHTML = `
      <span class="sc-strip-sector">${escapeHtml(runtime.activeSector)}</span>
      <span class="sc-strip-bench">对比: <b>${escapeHtml(runtime.activeBenchName)} (${escapeHtml(runtime.activeBenchSym)})</b>${fallbackTag}</span>
      <span class="sc-strip-item">锚点 ${escapeHtml(runtime.rebased.anchorDate)} → ${escapeHtml(pt.date)}</span>
      <span class="sc-strip-item">个股 <b class="${pt.stockPct >= 0 ? 'up' : 'down'}">${pctStr(pt.stockPct, 2)}</b></span>
      <span class="sc-strip-item">板块 <b style="color:#fca311;">${pctStr(pt.benchPct, 2)}</b></span>
      <span class="sc-strip-item">超额 Alpha <b class="${alphaCls}">${pctStr(pt.alphaPct, 2)}</b></span>
      <span class="sc-strip-item sc-hide-narrow">20日超额 <b class="${a20Cls}">${a20}</b> · 相关 ${corrTxt} · Beta ${betaTxt}</span>
      <div class="sc-mode-btns">
        <button type="button" class="sc-mode-btn ${runtime.mode === 'sector' ? 'active' : ''}" onclick="window.SectorComparisonModule.setMode('sector')">行业板块</button>
        <button type="button" class="sc-mode-btn ${runtime.mode === 'broad' ? 'active' : ''}" onclick="window.SectorComparisonModule.setMode('broad')">大盘基准</button>
      </div>
    `;
  }

  function applyRebaseAtAnchor(anchorTime, force = false) {
    if (!runtime.chart || !runtime.overlayEnabled || !runtime.stockBars.length || !runtime.benchBars.length) {
      return;
    }
    const intraday = isIntradayTf(runtime.tf);
    const rebased = computeRebasedOverlay(runtime.stockBars, runtime.benchBars, anchorTime, intraday);
    if (!rebased || !rebased.points.length) {
      clearOverlaySeries();
      renderLiveStrip(null);
      return;
    }
    if (!force && runtime.lastAnchorTime === rebased.anchorTime && runtime.overlaySeries) {
      return;
    }

    runtime.rebased = rebased;
    runtime.lastAnchorTime = rebased.anchorTime;
    runtime.pointByTime = new Map();
    rebased.points.forEach(p => runtime.pointByTime.set(Number(p.time), p));

    if (!runtime.overlaySeries) {
      runtime.overlaySeries = runtime.chart.addLineSeries({
        color: '#fca311',
        lineWidth: 2,
        lineStyle: 2, // dashed
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: true,
        title: `板块:${runtime.activeBenchSym}`,
      });
    } else {
      runtime.overlaySeries.applyOptions({ title: `板块:${runtime.activeBenchSym}` });
    }

    const lineData = rebased.points.map(p => ({ time: p.time, value: p.value }));
    try {
      runtime.overlaySeries.setData(lineData);
    } catch (_) {}

    renderLiveStrip(null);
  }

  function bindChartListeners(chart) {
    if (!chart) return;
    if (runtime.hoverSubscribedChart !== chart && typeof chart.subscribeCrosshairMove === 'function') {
      chart.subscribeCrosshairMove(param => {
        if (!runtime.overlayEnabled || !runtime.rebased) return;
        if (!param || param.time == null) {
          renderLiveStrip(null);
          return;
        }
        const t = typeof param.time === 'number' ? param.time : Number(param.time);
        const hit = runtime.pointByTime.get(t);
        if (hit) renderLiveStrip(hit);
      });
      runtime.hoverSubscribedChart = chart;
    }

    if (runtime.rangeSubscribedChart !== chart && chart.timeScale && typeof chart.timeScale().subscribeVisibleTimeRangeChange === 'function') {
      chart.timeScale().subscribeVisibleTimeRangeChange(range => {
        if (!runtime.overlayEnabled || !runtime.benchBars.length) return;
        if (runtime.rangeDebounceTimer) clearTimeout(runtime.rangeDebounceTimer);
        runtime.rangeDebounceTimer = setTimeout(() => {
          const fromTime = range && range.from != null ? Number(range.from) : null;
          applyRebaseAtAnchor(fromTime, false);
        }, 120);
      });
      runtime.rangeSubscribedChart = chart;
    }
  }

  async function onSymbolDataLoaded(chart, symbol, tf, stockBars) {
    runtime.chart = chart;
    runtime.symbol = symbol;
    runtime.tf = tf || '1d';
    runtime.stockBars = Array.isArray(stockBars) ? stockBars : [];
    bindChartListeners(chart);

    const toggleEl = typeof document !== 'undefined' ? document.getElementById('toggleSectorOverlayBtn') : null;
    if (toggleEl) runtime.overlayEnabled = !!toggleEl.checked;

    const resolved = await resolveBenchmarkForSymbol(symbol, runtime.tf);
    runtime.activeSector = resolved.sector;
    runtime.activeBenchSym = resolved.benchSym;
    runtime.activeBenchName = resolved.benchName;
    runtime.activeIsFallback = resolved.isFallback;
    runtime.benchBars = resolved.bars;

    if (!resolved.bars.length) {
      clearOverlaySeries();
      runtime.relSummary = null;
      renderLiveStrip(null);
      return;
    }

    const intraday = isIntradayTf(runtime.tf);
    runtime.relSummary = computeRelativeSeries(runtime.stockBars, runtime.benchBars, runtime.lookback, intraday);

    if (runtime.overlayEnabled) {
      let anchorTime = null;
      try {
        const vr = chart && chart.timeScale ? chart.timeScale().getVisibleRange() : null;
        if (vr && vr.from != null) anchorTime = Number(vr.from);
      } catch (_) {}
      applyRebaseAtAnchor(anchorTime, true);
    } else {
      clearOverlaySeries();
      renderLiveStrip(null);
    }

    // Refresh strategy tabs if open
    const lsTab = typeof document !== 'undefined' ? document.getElementById('tabLowerShadow') : null;
    if (lsTab && lsTab.style.display !== 'none' && root.LowerShadowModule) {
      root.LowerShadowModule.renderPage();
    }
    const evTab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
    if (evTab && evTab.style.display !== 'none' && root.StrategyEvalModule) {
      root.StrategyEvalModule.renderPage();
    }
  }

  function setOverlayEnabled(enabled) {
    runtime.overlayEnabled = !!enabled;
    if (!runtime.overlayEnabled) {
      clearOverlaySeries();
      renderLiveStrip(null);
    } else if (runtime.chart && runtime.stockBars.length && runtime.benchBars.length) {
      let anchorTime = null;
      try {
        const vr = runtime.chart.timeScale().getVisibleRange();
        if (vr && vr.from != null) anchorTime = Number(vr.from);
      } catch (_) {}
      applyRebaseAtAnchor(anchorTime, true);
    }
  }

  async function setMode(nextMode) {
    runtime.mode = nextMode === 'broad' ? 'broad' : 'sector';
    if (runtime.chart && runtime.symbol && runtime.stockBars.length) {
      await onSymbolDataLoaded(runtime.chart, runtime.symbol, runtime.tf, runtime.stockBars);
    }
  }

  function setLookback(bars) {
    runtime.lookback = Number(bars) || 0;
    const lsTab = typeof document !== 'undefined' ? document.getElementById('tabLowerShadow') : null;
    if (lsTab && lsTab.style.display !== 'none' && root.LowerShadowModule) {
      root.LowerShadowModule.renderPage();
    }
    const evTab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
    if (evTab && evTab.style.display !== 'none' && root.StrategyEvalModule) {
      root.StrategyEvalModule.renderPage();
    }
  }

  // ── Strategy Panel SVG Dual-Line + Alpha Ribbon Chart ──────

  function buildDualLineSvg(rel, symbol, benchSym, triggers) {
    const series = rel.series || [];
    if (series.length < 2) {
      return '<div class="ls-empty-inline">对齐历史不足，无法绘制行业对比图。</div>';
    }
    const w = 760;
    const h = 215;
    const padL = 50;
    const padR = 58;
    const padT = 18;
    const padB = 26;
    const iw = w - padL - padR;
    const ih = h - padT - padB;

    let minY = 0;
    let maxY = 0;
    series.forEach(p => {
      if (p.stockPct < minY) minY = p.stockPct;
      if (p.benchPct < minY) minY = p.benchPct;
      if (p.stockPct > maxY) maxY = p.stockPct;
      if (p.benchPct > maxY) maxY = p.benchPct;
    });
    const span = Math.max(maxY - minY, 4);
    minY -= span * 0.1;
    maxY += span * 0.1;
    const denomY = Math.max(maxY - minY, 1);

    const xAt = i => padL + (i / (series.length - 1)) * iw;
    const yAt = v => padT + ((maxY - v) / denomY) * ih;

    const sPts = series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.stockPct).toFixed(1)}`).join(' ');
    const bPts = series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.benchPct).toFixed(1)}`).join(' ');
    const areaPts = [
      ...series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.stockPct).toFixed(1)}`),
      ...series.slice().reverse().map((p, i) => `${xAt(series.length - 1 - i).toFixed(1)},${yAt(p.benchPct).toFixed(1)}`),
    ].join(' ');

    const y0 = yAt(0);
    const last = series[series.length - 1];
    const fillColor = last.alphaPct >= 0 ? 'rgba(0, 245, 212, 0.11)' : 'rgba(255, 107, 107, 0.11)';

    // Y grid ticks (5 ticks)
    const gridLines = [];
    for (let t = 0; t <= 4; t++) {
      const val = minY + (denomY * t) / 4;
      const y = yAt(val).toFixed(1);
      gridLines.push(`<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="rgba(255,255,255,0.06)" stroke-width="1"/>`);
      gridLines.push(`<text x="${padL - 6}" y="${Number(y) + 3}" fill="#94a3b8" font-size="10" text-anchor="end">${val >= 0 ? '+' : ''}${val.toFixed(0)}%</text>`);
    }

    // Trigger dots on stock curve
    let dotsHtml = '';
    if (Array.isArray(triggers) && triggers.length) {
      const idxMap = new Map();
      series.forEach((p, i) => idxMap.set(p.date, i));
      triggers.forEach(tr => {
        const idx = idxMap.get(tr.date);
        if (idx == null) return;
        const cx = xAt(idx).toFixed(1);
        const cy = yAt(series[idx].stockPct).toFixed(1);
        const col = tr.outcome === 'hit' ? '#00F5D4' : tr.outcome === 'partial' ? '#fca311' : tr.outcome === 'miss' ? '#a78bfa' : '#38bdf8';
        dotsHtml += `<circle cx="${cx}" cy="${cy}" r="3.4" fill="${col}" stroke="#0d1117" stroke-width="1"><title>${escapeHtml(tr.date)} 下影触发 · ${tr.outcome}</title></circle>`;
      });
    }

    const lastS = yAt(last.stockPct);
    const lastB = yAt(last.benchPct);
    const endSX = w - padR + 5;
    const endSY = Math.abs(lastS - lastB) < 12 ? lastS - 6 : lastS + 3;
    const endBY = Math.abs(lastS - lastB) < 12 ? lastB + 8 : lastB + 3;

    return `
      <svg viewBox="0 0 ${w} ${h}" class="sc-svg-chart" preserveAspectRatio="xMidYMid meet">
        ${gridLines.join('')}
        <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${w - padR}" y2="${y0.toFixed(1)}" stroke="rgba(255,255,255,0.22)" stroke-dasharray="3 3" stroke-width="1"/>
        <polygon points="${areaPts}" fill="${fillColor}"/>
        <polyline fill="none" stroke="#fca311" stroke-width="1.8" stroke-dasharray="5 3" points="${bPts}"/>
        <polyline fill="none" stroke="#00F5D4" stroke-width="2.2" points="${sPts}"/>
        ${dotsHtml}
        <text x="${endSX}" y="${endSY.toFixed(1)}" fill="#00F5D4" font-size="10" font-weight="700">${pctStr(last.stockPct, 1)}</text>
        <text x="${endSX}" y="${endBY.toFixed(1)}" fill="#fca311" font-size="10" font-weight="700">${pctStr(last.benchPct, 1)}</text>
        <text x="${padL}" y="${h - 7}" fill="#94a3b8" font-size="10">${escapeHtml(rel.startDate)}</text>
        <text x="${(padL + (w - padR)) / 2}" y="${h - 7}" fill="#94a3b8" font-size="10" text-anchor="middle">${escapeHtml(symbol)} vs ${escapeHtml(benchSym)}（累计涨跌幅%）</text>
        <text x="${w - padR}" y="${h - 7}" fill="#94a3b8" font-size="10" text-anchor="end">${escapeHtml(rel.endDate)}</text>
      </svg>
    `;
  }

  function renderStrategySectorCardHtml(symbol, stockBars, triggers) {
    const meta = getSymbolMeta(symbol);
    const benchSym = runtime.mode === 'broad' ? meta.broad : meta.benchmark;
    const benchName = runtime.mode === 'broad' ? meta.broadName : meta.benchmarkName;

    // Resolve cached bars (daily preferred)
    let useSym = benchSym;
    let useName = benchName;
    let benchBars = runtime.benchCache[`${useSym}_1d`] || [];
    if (!benchBars.length && meta.fallback && runtime.benchCache[`${meta.fallback}_1d`]) {
      useSym = meta.fallback;
      useName = meta.fallbackName;
      benchBars = runtime.benchCache[`${useSym}_1d`];
    }
    if (!benchBars.length && meta.broad && runtime.benchCache[`${meta.broad}_1d`]) {
      useSym = meta.broad;
      useName = meta.broadName;
      benchBars = runtime.benchCache[`${useSym}_1d`];
    }
    if (!benchBars.length && runtime.symbol === symbol && runtime.benchBars.length) {
      useSym = runtime.activeBenchSym || benchSym;
      useName = runtime.activeBenchName || benchName;
      benchBars = runtime.benchBars;
    }

    if (!benchBars.length || !Array.isArray(stockBars) || stockBars.length < 2) {
      // Kick off async prefetch for daily benchmark so card populates automatically
      if (typeof root.fetchPriceData === 'function' && !runtime.benchFailed[`${benchSym}_1d`]) {
        fetchBenchBarsWithFallback(benchSym, '1d').then(rows => {
          if (rows && rows.length) {
            const lsTab = document.getElementById('tabLowerShadow');
            if (lsTab && lsTab.style.display !== 'none' && root.LowerShadowModule) root.LowerShadowModule.renderPage();
            const evTab = document.getElementById('tabEval');
            if (evTab && evTab.style.display !== 'none' && root.StrategyEvalModule) root.StrategyEvalModule.renderPage();
          }
        });
      }
      return `
        <section class="ls-section-card sc-card">
          <div class="ls-card-head">
            <h3>行业板块相对表现对比 · ${escapeHtml(meta.sector)}</h3>
            <span class="ls-tiny">目标基准：${escapeHtml(benchName)} (${escapeHtml(benchSym)})</span>
          </div>
          <div class="ls-empty-inline">正在加载基准 ${escapeHtml(benchSym)} 日线数据...（如新添加板块ETF尚未同步，请等待 GitHub Actions 拉取完成）</div>
        </section>
      `;
    }

    const rel = computeRelativeSeries(stockBars, benchBars, runtime.lookback, false);
    const lbBtns = [
      [60, '近60日'],
      [120, '近120日'],
      [252, '近1年'],
      [756, '近3年'],
      [0, '全部'],
    ].map(([val, label]) =>
      `<button type="button" class="ls-mini-tab ${runtime.lookback === val ? 'active' : ''}" onclick="window.SectorComparisonModule.setLookback(${val})">${label}</button>`
    ).join('');

    const split = Array.isArray(triggers) ? computeTriggerSectorSplit(triggers, stockBars, benchBars) : null;
    const splitHtml = split ? `
      <div class="ls-split-row sc-alpha-split">
        <div class="ls-split-box">
          <strong>跑输板块触发（个股相对超跌，前5日 Alpha &lt; 0）</strong>
          <span>n=${split.lag.n} · 4日上涨 <b>${split.lag.upRate}%</b> · 完全命中 ${split.lag.hitRate}% · 均值 <b class="${split.lag.avgReturn >= 0 ? 'up' : 'down'}">${pctStr(split.lag.avgReturn, 2)}</b></span>
        </div>
        <div class="ls-split-box">
          <strong>跑赢板块触发（强势回踩承接，前5日 Alpha ≥ 0）</strong>
          <span>n=${split.lead.n} · 4日上涨 <b>${split.lead.upRate}%</b> · 完全命中 ${split.lead.hitRate}% · 均值 <b class="${split.lead.avgReturn >= 0 ? 'up' : 'down'}">${pctStr(split.lead.avgReturn, 2)}</b></span>
        </div>
      </div>
    ` : '';

    return `
      <section class="ls-section-card sc-card">
        <div class="ls-card-head">
          <h3>行业板块相对表现对比 · <span class="se-regime-tag bull">${escapeHtml(meta.sector)}</span> vs ${escapeHtml(useName)} (${escapeHtml(useSym)})</h3>
          <div class="ls-radar-tabs">
            <button type="button" class="ls-mini-tab ${runtime.mode === 'sector' ? 'active' : ''}" onclick="window.SectorComparisonModule.setMode('sector')">行业板块</button>
            <button type="button" class="ls-mini-tab ${runtime.mode === 'broad' ? 'active' : ''}" onclick="window.SectorComparisonModule.setMode('broad')">大盘基准</button>
            ${lbBtns}
          </div>
        </div>
        <div class="ls-kpi-row sc-kpi-row">
          <div class="ls-kpi">
            <div class="ls-kpi-label">窗口超额 Alpha</div>
            <div class="ls-kpi-val ${rel.windowAlphaPct >= 0 ? 'up' : 'down'}">${pctStr(rel.windowAlphaPct, 2)}</div>
            <div class="ls-kpi-sub">个股 ${pctStr(rel.windowStockPct, 1)} vs 板块 ${pctStr(rel.windowBenchPct, 1)}</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">近 20 日超额</div>
            <div class="ls-kpi-val ${(rel.ret20.alpha || 0) >= 0 ? 'up' : 'down'}">${pctStr(rel.ret20.alpha, 2)}</div>
            <div class="ls-kpi-sub">个股 ${pctStr(rel.ret20.stock, 1)} vs ${pctStr(rel.ret20.bench, 1)}</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">近 60 日超额</div>
            <div class="ls-kpi-val ${(rel.ret60.alpha || 0) >= 0 ? 'up' : 'down'}">${pctStr(rel.ret60.alpha, 2)}</div>
            <div class="ls-kpi-sub">个股 ${pctStr(rel.ret60.stock, 1)} vs ${pctStr(rel.ret60.bench, 1)}</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">60日相关性 / Beta</div>
            <div class="ls-kpi-val" style="font-size:17px;">${rel.corr60 != null ? rel.corr60.toFixed(2) : '--'} / ${rel.beta60 != null ? rel.beta60.toFixed(2) : '--'}</div>
            <div class="ls-kpi-sub">相关性越高说明同涨同跌越强</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">相对强度 RS 分位</div>
            <div class="ls-kpi-val">${rel.rsPctRank60 != null ? rel.rsPctRank60 + '%' : '--'}</div>
            <div class="ls-kpi-sub">近 60 日个股/板块比值位置</div>
          </div>
        </div>
        <div class="sc-svg-wrap">
          <div class="sc-legend">
            <span><i class="sc-dot stock"></i> ${escapeHtml(symbol)} 累计涨幅</span>
            <span><i class="sc-dot bench"></i> ${escapeHtml(useName)} (${escapeHtml(useSym)})</span>
            <span><i class="sc-dot alpha"></i> 阴影区 = 相对超额 Alpha</span>
            ${Array.isArray(triggers) && triggers.length ? '<span class="ls-tiny">圆点 = 长下影信号（绿命中 / 黄部分 / 紫未中）</span>' : ''}
          </div>
          ${buildDualLineSvg(rel, symbol, useSym, triggers)}
        </div>
        ${splitHtml}
      </section>
    `;
  }

  const api = {
    alignByDate,
    computeRelativeSeries,
    computeRebasedOverlay,
    computeTriggerSectorSplit,
    getSymbolMeta,
    initSectorMap,
    onSymbolDataLoaded,
    setOverlayEnabled,
    setMode,
    setLookback,
    renderStrategySectorCardHtml,
  };

  root.SectorComparisonModule = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
