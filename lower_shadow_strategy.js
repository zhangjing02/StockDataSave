/* ============================================================
 * 长下影线形态（超跌承接）· 筹码双向解读 · 去伪求真 · 跟踪空间
 * Ported & enhanced from muse.ai 个股跟踪空间 (恒生电子 600570)
 * Pure calculation APIs are also exported for Node unit tests.
 * ============================================================ */
(function (root) {
  'use strict';

  const STORAGE_PARAMS_KEY = 'czsc_ls_params_v1';
  const STORAGE_NOTES_KEY = 'czsc_ls_notes_v1';

  const DEFAULT_PARAMS = {
    shadowRatioMin: 40,   // 下影线占全天振幅最低比例 (%)
    shadowLenMin: 1.5,    // 下影线绝对长度最低阈值 (相对昨收 %)
    dropLookback: 5,      // 此前 N 日跌幅回溯窗口
    dropMaxPct: -5.0,     // 此前 N 日累计跌幅上限 (%)
    verifyDays: 4,        // 触发后向前验证天数 H
    targetMaxGain: 2.0,   // 窗口内盘中最高涨幅目标 (%)
    useVolFilter: false,  // 可选：启用 5 日量比过滤
    volRatioMin: 1.3,     // 5 日量比阈值
    useMa20Filter: false, // 可选：仅在收盘低于 MA20 时触发
    useLowStop: true,     // 跟踪信号日最低价作为承接失败参考线
    source: 'default',
  };

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function round1(v) {
    return Math.round(v * 10) / 10;
  }

  function round2(v) {
    return Math.round(v * 100) / 100;
  }

  function median(arr) {
    if (!arr || !arr.length) return 0;
    const s = arr.slice().sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 === 1 ? s[m] : (s[m - 1] + s[m]) / 2;
  }

  function mean(arr) {
    if (!arr || !arr.length) return 0;
    return arr.reduce((a, b) => a + b, 0) / arr.length;
  }

  function pctStr(v, digits = 1, signed = true) {
    if (!Number.isFinite(v)) return '--';
    const prefix = signed && v > 0 ? '+' : '';
    return `${prefix}${v.toFixed(digits)}%`;
  }

  function fmtDateFromTime(t) {
    if (!t && t !== 0) return '--';
    if (typeof t === 'string') return t.slice(0, 10);
    const d = new Date(t * 1000);
    if (isNaN(d.getTime())) return '--';
    const y = d.getUTCFullYear();
    const m = String(d.getUTCMonth() + 1).padStart(2, '0');
    const day = String(d.getUTCDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function safeStorageGet(key, fallback) {
    try {
      if (typeof localStorage === 'undefined') return fallback;
      const raw = localStorage.getItem(key);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' ? parsed : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function safeStorageSet(key, val) {
    try {
      if (typeof localStorage === 'undefined') return;
      localStorage.setItem(key, JSON.stringify(val));
    } catch (_) {}
  }

  // ── Pure Calculations ──────────────────────────────────────

  function computeAtrPct(bars, period = 20) {
    if (!bars || bars.length < period + 1) return 2.5;
    const trPcts = [];
    const start = Math.max(1, bars.length - period);
    for (let i = start; i < bars.length; i++) {
      const b = bars[i];
      const prevClose = bars[i - 1].close;
      if (!prevClose || prevClose <= 0) continue;
      const tr = Math.max(
        b.high - b.low,
        Math.abs(b.high - prevClose),
        Math.abs(b.low - prevClose)
      );
      trPcts.push((tr / prevClose) * 100);
    }
    return trPcts.length ? round2(mean(trPcts)) : 2.5;
  }

  function suggestParamsByAtr(bars) {
    const atrPct = computeAtrPct(bars, 20);
    return {
      ...DEFAULT_PARAMS,
      shadowRatioMin: 40,
      shadowLenMin: clamp(round1(atrPct * 0.6), 0.8, 6.0),
      dropMaxPct: -clamp(round1(atrPct * 1.8), 2.5, 18.0),
      targetMaxGain: clamp(round1(atrPct * 0.8), 1.0, 8.0),
      source: 'atr-tuned',
      atrPct,
    };
  }

  function computeRollingChipStats(bars, chipHistory) {
    const n = bars.length;
    const stats = new Array(n).fill(null);
    if (n === 0) return stats;

    // Lightweight 251-bar turnover-decay chip estimator matching muse.ai "页面口径":
    // 4% sliding band peak + average cost + profit ratio + 90% cost concentration.
    const binMap = new Map();
    const minP = Math.min(...bars.map(b => b.low));
    const maxP = Math.max(...bars.map(b => b.high));
    const step = Math.max((maxP - minP) / 120, minP * 0.002, 0.01);

    const hasExternal = Array.isArray(chipHistory) && chipHistory.length === n;
    for (let i = 0; i < n; i++) {
      const b = bars[i];
      let levels = null;

      if (hasExternal && chipHistory[i] && Array.isArray(chipHistory[i].levels) && chipHistory[i].levels.length > 0) {
        levels = chipHistory[i].levels;
      } else {
        // Compute internal decaying distribution (251-bar window decay)
        const vol = Number.isFinite(b.volume) && b.volume > 0 ? b.volume : 1;
        // Rolling relative turnover capped for stability
        let avgVol = vol;
        if (i >= 5) {
          let sv = 0;
          const cnt = Math.min(i, 60);
          for (let k = i - cnt; k < i; k++) sv += (bars[k].volume || 0);
          if (sv > 0) avgVol = sv / cnt;
        }
        const estTurnover = clamp(0.015 * (vol / Math.max(avgVol, 1e-9)), 0.004, 0.12);
        const decay = 1 - estTurnover;
        for (const [p, v] of binMap.entries()) {
          const nv = v * decay;
          if (nv < 1e-6) binMap.delete(p);
          else binMap.set(p, nv);
        }
        const lo = b.low;
        const hi = Math.max(b.high, b.low + step * 0.1);
        const mid = (lo + hi + b.close) / 3;
        const countBins = Math.max(1, Math.min(20, Math.ceil((hi - lo) / step)));
        const stepInBar = (hi - lo) / countBins;
        let wSum = 0;
        const tri = [];
        for (let j = 0; j < countBins; j++) {
          const price = lo + (j + 0.5) * stepInBar;
          const dist = Math.abs(price - mid) / Math.max((hi - lo) / 2, step * 0.1);
          const w = Math.max(0.1, 1 - dist * 0.7);
          const bucket = Math.round(price / step) * step;
          tri.push([bucket, w]);
          wSum += w;
        }
        for (const [bucket, w] of tri) {
          binMap.set(bucket, (binMap.get(bucket) || 0) + (vol * w) / Math.max(wSum, 1e-9));
        }
        levels = Array.from(binMap.entries()).map(([price, volume]) => ({ price, volume }));
      }

      if (!levels.length) continue;
      levels.sort((a, b2) => a.price - b2.price);
      let totalVol = 0;
      let weightedSum = 0;
      let profitVol = 0;
      for (const lv of levels) {
        totalVol += lv.volume;
        weightedSum += lv.price * lv.volume;
        if (lv.price <= b.close) profitVol += lv.volume;
      }
      if (totalVol <= 0) continue;

      const avgCost = weightedSum / totalVol;
      const profitRatio = (profitVol / totalVol) * 100;
      const closeVsAvgCostPct = avgCost > 0 ? ((b.close / avgCost) - 1) * 100 : 0;

      // 90% cost concentration: (P95 - P5) / (P95 + P5) * 100
      let cum = 0;
      let p5 = levels[0].price;
      let p95 = levels[levels.length - 1].price;
      let found5 = false;
      for (const lv of levels) {
        cum += lv.volume;
        const frac = cum / totalVol;
        if (!found5 && frac >= 0.05) { p5 = lv.price; found5 = true; }
        if (frac >= 0.95) { p95 = lv.price; break; }
      }
      const conc90 = (p95 + p5) > 0 ? ((p95 - p5) / (p95 + p5)) * 100 : 0;

      // 4% sliding band peak ("页面口径主峰")
      const bandWidth = Math.max(b.close * 0.04, step);
      let bestVol = 0;
      let bestCenter = b.close;
      let right = 0;
      let winVol = 0;
      for (let left = 0; left < levels.length; left++) {
        while (right < levels.length && levels[right].price <= levels[left].price + bandWidth) {
          winVol += levels[right].volume;
          right++;
        }
        if (winVol > bestVol) {
          bestVol = winVol;
          bestCenter = (levels[left].price + levels[Math.max(left, right - 1)].price) / 2;
        }
        winVol -= levels[left].volume;
      }
      const peakRatio = (bestVol / totalVol) * 100;
      const peakVsClosePct = b.close > 0 ? ((bestCenter / b.close) - 1) * 100 : 0;

      stats[i] = {
        avgCost: round2(avgCost),
        profitRatio: round1(profitRatio),
        closeVsAvgCostPct: round1(closeVsAvgCostPct),
        conc90: round1(conc90),
        peakPrice: round2(bestCenter),
        peakRatio: round1(peakRatio),
        peakVsClosePct: round1(peakVsClosePct),
      };
    }
    return stats;
  }

  function summarizeTriggers(list, targetMaxGain) {
    const verified = list.filter(t => t.outcome !== 'pending');
    const n = verified.length;
    if (n === 0) {
      return {
        n: 0,
        upRate: 0,
        maxGainRate: 0,
        hitRate: 0,
        partialRate: 0,
        missRate: 0,
        avgReturn: 0,
        medianReturn: 0,
        stopAdjAvgReturn: 0,
        expectancy: 0,
        ci95: 0,
        lowSample: true,
        targetMaxGain,
      };
    }
    const upCount = verified.filter(t => t.fwdReturnPct > 0).length;
    const gainCount = verified.filter(t => t.maxGainPct > targetMaxGain).length;
    const hitCount = verified.filter(t => t.outcome === 'hit').length;
    const partialCount = verified.filter(t => t.outcome === 'partial').length;
    const missCount = verified.filter(t => t.outcome === 'miss').length;

    const rets = verified.map(t => t.fwdReturnPct);
    const stopRets = verified.map(t => t.stopAdjReturnPct);
    const winners = rets.filter(r => r > 0);
    const losers = rets.filter(r => r <= 0);
    const winProb = winners.length / n;
    const avgWin = winners.length ? mean(winners) : 0;
    const avgLoss = losers.length ? Math.abs(mean(losers)) : 0;
    const expectancy = winProb * avgWin - (1 - winProb) * avgLoss;
    const pUp = upCount / n;
    const ci95 = 1.96 * Math.sqrt((pUp * (1 - pUp)) / n) * 100;

    return {
      n,
      upRate: round1(pUp * 100),
      maxGainRate: round1((gainCount / n) * 100),
      hitRate: round1((hitCount / n) * 100),
      partialRate: round1((partialCount / n) * 100),
      missRate: round1((missCount / n) * 100),
      avgReturn: round2(mean(rets)),
      medianReturn: round2(median(rets)),
      stopAdjAvgReturn: round2(mean(stopRets)),
      expectancy: round2(expectancy),
      ci95: round1(ci95),
      lowSample: n < 30,
      targetMaxGain,
    };
  }

  function evaluateLowerShadow(bars, rawParams, chipHistory) {
    const p = { ...DEFAULT_PARAMS, ...(rawParams || {}) };
    const lookback = Math.max(1, Math.round(Number(p.dropLookback) || 5));
    const H = Math.max(1, Math.round(Number(p.verifyDays) || 4));
    const startIdx = Math.max(lookback + 1, 20);
    const chips = computeRollingChipStats(bars || [], chipHistory);

    const triggers = [];
    let baseCount = 0;
    let baseUp = 0;
    let baseGain = 0;
    const baseRets = [];
    let latestDiag = null;

    if (!bars || bars.length <= startIdx) {
      return {
        params: p,
        triggers: [],
        stats: summarizeTriggers([], p.targetMaxGain),
        oosStats: summarizeTriggers([], p.targetMaxGain),
        baseline: { n: 0, upRate: 0, maxGainRate: 0, avgReturn: 0 },
        chipGroups: [],
        profitSplit: null,
        latestDiag: null,
        chipStats: chips,
        atrPct: computeAtrPct(bars || [], 20),
      };
    }

    const oosSplitIdx = Math.floor(bars.length * 0.7);

    for (let i = startIdx; i < bars.length; i++) {
      const b = bars[i];
      const prevClose = bars[i - 1].close;
      const baseClose = bars[i - 1 - lookback].close;
      if (!prevClose || prevClose <= 0 || !baseClose || baseClose <= 0) continue;

      const range = b.high - b.low;
      const lowerLen = Math.max(0, Math.min(b.open, b.close) - b.low);
      const upperLen = Math.max(0, b.high - Math.max(b.open, b.close));
      const shadowRatio = range > 0 ? (lowerLen / range) * 100 : 0;
      const upperRatio = range > 0 ? (upperLen / range) * 100 : 0;
      const shadowLenPct = (lowerLen / prevClose) * 100;
      const priorDropPct = ((prevClose / baseClose) - 1) * 100;

      let volSum5 = 0;
      for (let k = i - 5; k < i; k++) volSum5 += bars[k].volume || 0;
      const avgVol5 = volSum5 / 5;
      const volRatio5 = avgVol5 > 0 ? (b.volume || 0) / avgVol5 : 1;

      let closeSum20 = 0;
      for (let k = i - 19; k <= i; k++) closeSum20 += bars[k].close;
      const ma20 = closeSum20 / 20;
      const belowMa20 = b.close < ma20;

      const condRatio = shadowRatio >= p.shadowRatioMin;
      const condLen = shadowLenPct >= p.shadowLenMin;
      const condDrop = priorDropPct <= p.dropMaxPct;
      const condVol = volRatio5 >= p.volRatioMin;
      const condMa20 = belowMa20;

      const triggered =
        condRatio &&
        condLen &&
        condDrop &&
        (!p.useVolFilter || condVol) &&
        (!p.useMa20Filter || condMa20);

      // Unconditional baseline on all bars that have H forward bars
      if (i + H < bars.length) {
        const bFwd = ((bars[i + H].close / b.close) - 1) * 100;
        let bMaxH = b.close;
        for (let k = i + 1; k <= i + H; k++) {
          if (bars[k].high > bMaxH) bMaxH = bars[k].high;
        }
        const bMaxGain = ((bMaxH / b.close) - 1) * 100;
        baseCount++;
        if (bFwd > 0) baseUp++;
        if (bMaxGain > p.targetMaxGain) baseGain++;
        baseRets.push(bFwd);
      }

      if (i === bars.length - 1) {
        latestDiag = {
          date: fmtDateFromTime(b.time),
          close: b.close,
          open: b.open,
          high: b.high,
          low: b.low,
          shadowRatio: round1(shadowRatio),
          upperRatio: round1(upperRatio),
          shadowLenPct: round2(shadowLenPct),
          priorDropPct: round1(priorDropPct),
          volRatio5: round2(volRatio5),
          ma20: round2(ma20),
          belowMa20,
          condRatio,
          condLen,
          condDrop,
          condVol,
          condMa20,
          triggered,
          chips: chips[i],
        };
      }

      if (!triggered) continue;

      let outcome = 'pending';
      let fwdReturnPct = null;
      let maxGainPct = null;
      let stopAdjReturnPct = null;
      let brokeLowNextDay = false;
      let brokeLowInWindow = false;

      if (i + H < bars.length) {
        fwdReturnPct = round2(((bars[i + H].close / b.close) - 1) * 100);
        let maxH = b.close;
        let minL = Infinity;
        for (let k = i + 1; k <= i + H; k++) {
          if (bars[k].high > maxH) maxH = bars[k].high;
          if (bars[k].low < minL) minL = bars[k].low;
        }
        maxGainPct = round2(((maxH / b.close) - 1) * 100);
        brokeLowNextDay = bars[i + 1].low < b.low;
        brokeLowInWindow = minL < b.low;
        stopAdjReturnPct = brokeLowInWindow
          ? round2(((b.low / b.close) - 1) * 100)
          : fwdReturnPct;

        const isUp = fwdReturnPct > 0;
        const isGain = maxGainPct > p.targetMaxGain;
        if (isUp && isGain) outcome = 'hit';
        else if (isUp || isGain) outcome = 'partial';
        else outcome = 'miss';
      }

      triggers.push({
        index: i,
        time: b.time,
        date: fmtDateFromTime(b.time),
        close: round2(b.close),
        low: round2(b.low),
        shadowRatio: round1(shadowRatio),
        shadowLenPct: round2(shadowLenPct),
        priorDropPct: round1(priorDropPct),
        volRatio5: round2(volRatio5),
        belowMa20,
        fwdReturnPct,
        maxGainPct,
        stopAdjReturnPct,
        brokeLowNextDay,
        brokeLowInWindow,
        outcome,
        isOos: i >= oosSplitIdx,
        chips: chips[i],
      });
    }

    const stats = summarizeTriggers(triggers, p.targetMaxGain);
    const oosStats = summarizeTriggers(triggers.filter(t => t.isOos), p.targetMaxGain);

    // Strategy x Chips cross-analysis on verified triggers
    const verified = triggers.filter(t => t.outcome !== 'pending' && t.chips);
    const chipGroups = ['hit', 'partial', 'miss'].map(kind => {
      const grp = verified.filter(t => t.outcome === kind);
      return {
        outcome: kind,
        count: grp.length,
        avgProfitRatio: grp.length ? round1(mean(grp.map(t => t.chips.profitRatio))) : null,
        avgCloseVsCost: grp.length ? round1(mean(grp.map(t => t.chips.closeVsAvgCostPct))) : null,
        avgPeakVsClose: grp.length ? round1(mean(grp.map(t => t.chips.peakVsClosePct))) : null,
        avgPeakRatio: grp.length ? round1(mean(grp.map(t => t.chips.peakRatio))) : null,
        avgVolRatio: grp.length ? round2(mean(grp.map(t => t.volRatio5))) : null,
      };
    });

    let profitSplit = null;
    if (verified.length >= 4) {
      const medProfit = round1(median(verified.map(t => t.chips.profitRatio)));
      const low = verified.filter(t => t.chips.profitRatio <= medProfit);
      const high = verified.filter(t => t.chips.profitRatio > medProfit);
      profitSplit = {
        cutoff: medProfit,
        low: summarizeTriggers(low, p.targetMaxGain),
        high: summarizeTriggers(high, p.targetMaxGain),
      };
    }

    const baseline = {
      n: baseCount,
      upRate: baseCount ? round1((baseUp / baseCount) * 100) : 0,
      maxGainRate: baseCount ? round1((baseGain / baseCount) * 100) : 0,
      avgReturn: baseCount ? round2(mean(baseRets)) : 0,
    };

    return {
      params: p,
      triggers,
      stats,
      oosStats,
      baseline,
      chipGroups,
      profitSplit,
      latestDiag,
      chipStats: chips,
      atrPct: computeAtrPct(bars, 20),
    };
  }

  function runSensitivityScan(bars, rawParams) {
    const p = { ...DEFAULT_PARAMS, ...(rawParams || {}) };
    const ratioOffsets = [-10, 0, 10];
    const dropOffsets = [-2, 0, 2];
    const rows = [];
    for (const dOff of dropOffsets) {
      const dropVal = Math.min(-0.5, round1(p.dropMaxPct + dOff));
      const cells = [];
      for (const rOff of ratioOffsets) {
        const ratioVal = clamp(Math.round(p.shadowRatioMin + rOff), 15, 85);
        const testParams = { ...p, shadowRatioMin: ratioVal, dropMaxPct: dropVal };
        const res = evaluateLowerShadow(bars, testParams);
        cells.push({
          shadowRatioMin: ratioVal,
          dropMaxPct: dropVal,
          isCenter: rOff === 0 && dOff === 0,
          n: res.stats.n,
          upRate: res.stats.upRate,
          avgReturn: res.stats.avgReturn,
          expectancy: res.stats.expectancy,
        });
      }
      rows.push({ dropMaxPct: dropVal, cells });
    }
    return { ratioVals: ratioOffsets.map(o => clamp(Math.round(p.shadowRatioMin + o), 15, 85)), rows };
  }

  function computeAntiFakeScore(bars, chipHistory) {
    if (!bars || bars.length < 30) {
      return {
        total: 0,
        level: '样本不足',
        factors: [],
        series: [],
        meta: {},
      };
    }

    const chips = computeRollingChipStats(bars, chipHistory);
    const n = bars.length;

    function scoreAt(endIdx) {
      const win20Start = Math.max(5, endIdx - 19);
      const win120Start = Math.max(1, endIdx - 119);
      const curClose = bars[endIdx].close;

      // Factor 1: 高位放量滞涨 (0-25)
      const closes120 = [];
      for (let i = win120Start; i <= endIdx; i++) closes120.push(bars[i].close);
      const rankCount = closes120.filter(c => c <= curClose).length;
      const pct120 = closes120.length ? (rankCount / closes120.length) * 100 : 50;

      let stallDays = 0;
      let upperShadowDays = 0;
      const amihud20 = [];
      for (let i = win20Start; i <= endIdx; i++) {
        const b = bars[i];
        const prevC = bars[i - 1].close || b.close;
        const retAbs = Math.abs((b.close / prevC) - 1) * 100;
        let vs = 0;
        for (let k = i - 5; k < i; k++) vs += bars[k].volume || 0;
        const vr = vs > 0 ? (b.volume || 0) / (vs / 5) : 1;
        const rng = b.high - b.low;
        const upperRatio = rng > 0 ? ((b.high - Math.max(b.open, b.close)) / rng) * 100 : 0;

        if (vr >= 1.5 && retAbs <= 1.0) stallDays++;
        if (upperRatio >= 40 && vr >= 1.3) upperShadowDays++;

        const dollarVol = Math.max(b.close * (b.volume || 0), 1);
        amihud20.push((retAbs / dollarVol) * 1e9);
      }
      const f1 = Math.round(clamp((pct120 >= 75 ? stallDays * 6 : stallDays * 2.5) + (pct120 >= 90 ? 5 : 0), 0, 25));

      // Factor 2: 放量长上影 (0-25)
      const f2 = Math.round(clamp(upperShadowDays * 6, 0, 25));

      // Factor 3: 成交量对敲 / Amihud 量价冲击比 (0-25)
      const amihud120 = [];
      for (let i = win120Start; i <= endIdx; i++) {
        const b = bars[i];
        const prevC = bars[i - 1].close || b.close;
        const retAbs = Math.abs((b.close / prevC) - 1) * 100;
        const dollarVol = Math.max(b.close * (b.volume || 0), 1);
        amihud120.push((retAbs / dollarVol) * 1e9);
      }
      const amMean20 = mean(amihud20);
      const amMed120 = Math.max(median(amihud120), 1e-9);
      const amRatio = amMean20 / amMed120;
      const f3 = amRatio < 0.55 ? 20 : amRatio < 0.75 ? 10 : 0;

      // Factor 4: 筹码由集中变发散 (0-25)
      const curChip = chips[endIdx];
      const prevChipIdx = Math.max(0, endIdx - 10);
      const prevChip = chips[prevChipIdx];
      let concDelta = 0;
      let peakShiftPct = 0;
      if (curChip && prevChip) {
        concDelta = round1(curChip.conc90 - prevChip.conc90);
        peakShiftPct = prevChip.peakPrice > 0 ? round1(((curChip.peakPrice / prevChip.peakPrice) - 1) * 100) : 0;
      }
      const f4 = concDelta > 4 ? 22 : concDelta > 2 ? 12 : concDelta > 0.5 ? 5 : 0;

      const total = clamp(f1 + f2 + f3 + f4, 0, 100);
      return {
        date: fmtDateFromTime(bars[endIdx].time),
        total,
        f1, f2, f3, f4,
        pct120: Math.round(pct120),
        stallDays,
        upperShadowDays,
        amMean20: round2(amMean20),
        amMed120: round2(amMed120),
        amRatio: round2(amRatio),
        concDelta,
        conc90Now: curChip ? curChip.conc90 : 0,
        conc90Prev: prevChip ? prevChip.conc90 : 0,
        peakShiftPct,
      };
    }

    const latest = scoreAt(n - 1);
    const series = [];
    for (let idx = Math.max(20, n - 10); idx < n; idx++) {
      const s = scoreAt(idx);
      series.push({ date: s.date, total: s.total });
    }

    const level = latest.total >= 70 ? '高' : latest.total >= 50 ? '偏高' : latest.total >= 30 ? '观察' : '低';
    return {
      total: latest.total,
      level,
      series,
      factors: [
        {
          name: '高位放量滞涨',
          score: latest.f1,
          max: 25,
          detail: `现价处近120日收盘 ${latest.pct120} 分位；近20日放量滞涨（量比≥1.5且涨跌≤1%）${latest.stallDays} 天`,
        },
        {
          name: '放量长上影',
          score: latest.f2,
          max: 25,
          detail: `近20日放量长上影（上影占比≥40%且量比≥1.3）${latest.upperShadowDays} 天，冲高被卖压打回`,
        },
        {
          name: 'Amihud 量价冲击异常',
          score: latest.f3,
          max: 25,
          detail: `近20日冲击均值 ${latest.amMean20} vs 近120日中位 ${latest.amMed120}（${latest.amRatio} 倍；偏低警惕刷量不动价）`,
        },
        {
          name: '筹码由集中变发散',
          score: latest.f4,
          max: 25,
          detail: `90% 成本集中度 ${latest.conc90Prev}% → ${latest.conc90Now}%（${pctStr(latest.concDelta)}，主峰迁移 ${pctStr(latest.peakShiftPct)}）`,
        },
      ],
      meta: latest,
    };
  }

  function verifyPrediction(pred, bars) {
    if (!pred || !bars || !bars.length) return { status: 'pending', note: '等待行情数据' };
    const latestDate = fmtDateFromTime(bars[bars.length - 1].time);
    if (!pred.targetDate || pred.targetDate > latestDate) {
      return { status: 'pending', note: `待 ${pred.targetDate} 收盘后自动复盘` };
    }
    const targetBar = bars.find(b => fmtDateFromTime(b.time) >= pred.targetDate) || bars[bars.length - 1];
    const refClose = Number(pred.refClose);
    if (!refClose || refClose <= 0) return { status: 'pending', note: '缺少基准价' };
    const retPct = round2(((targetBar.close / refClose) - 1) * 100);
    let hit = false;
    if (pred.direction === 'up') hit = retPct > 0;
    else if (pred.direction === 'down') hit = retPct < 0;
    else hit = retPct >= Number(pred.minPct) && retPct <= Number(pred.maxPct);
    return {
      status: hit ? 'hit' : 'miss',
      retPct,
      verifyDate: fmtDateFromTime(targetBar.time),
      verifyClose: round2(targetBar.close),
      note: `复盘：${fmtDateFromTime(targetBar.time)} 收盘 ${targetBar.close.toFixed(2)}（较发出日 ${pctStr(retPct, 2)}）`,
    };
  }

  // ── Browser Runtime Controller ─────────────────────────────

  const runtime = {
    symbol: 'AAPL',
    dailyBars: [],
    chipHistory: [],
    lastEval: null,
    lastAntiFake: null,
    showSensitivity: false,
    loading: false,
    cacheDaily: {}, // sym -> bars[]
    paramsBySymbol: safeStorageGet(STORAGE_PARAMS_KEY, {}),
    notesBySymbol: safeStorageGet(STORAGE_NOTES_KEY, {}),
    calibratedCatalog: null,
    dailyAlerts: null,
    remoteLoaded: false,
    radarTab: 'today',
    catalogFilter: 'all',
    catalogSort: 'edge',
  };

  function buildSymbolSelectHtml(activeSym, id = 'lsSymbolSelect') {
    const cfg = root.APP_CONFIG || {};
    const names = cfg.names || {};
    const groups = [
      ['美股', cfg.stocks || []],
      ['A股', cfg.cn_stocks || []],
      ['ETF', cfg.etfs || []],
      ['加密', cfg.crypto || []],
    ];
    const opts = groups
      .filter(([, list]) => list.length > 0)
      .map(([label, list]) => {
        const items = list.map(s => {
          const nm = names[s] ? `${s} · ${names[s]}` : s;
          return `<option value="${escapeHtml(s)}" ${s === activeSym ? 'selected' : ''}>${escapeHtml(nm)}</option>`;
        }).join('');
        return `<optgroup label="${label}">${items}</optgroup>`;
      }).join('');
    return `<select id="${id}" class="ls-sym-select" onchange="if(typeof onSelectSymbol==='function') onSelectSymbol(this.value);" title="快速切换当前研究标的">${opts}</select>`;
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    runtime.symbol = sym;
    const cached = runtime.cacheDaily[sym] || [];
    runtime.dailyBars = cached;
    runtime.chipHistory = [];
    runtime.showSensitivity = false;
    runtime.loading = !cached.length;
    if (cached.length > 0) {
      const p = getParams(sym);
      runtime.lastEval = evaluateLowerShadow(cached, p, []);
      runtime.lastAntiFake = computeAntiFakeScore(cached, []);
    } else {
      runtime.lastEval = null;
      runtime.lastAntiFake = null;
    }
    updateQuickStrip();
    const tab = typeof document !== 'undefined' ? document.getElementById('tabLowerShadow') : null;
    if (tab && tab.style.display !== 'none') {
      renderPage();
    }
  }

  async function ensureSymbolSynced(sym) {
    const target = sym || root.currentSymbol || runtime.symbol || 'AAPL';
    if (runtime.symbol !== target) {
      setActiveSymbol(target);
    } else {
      renderPage();
    }
    if (!runtime.dailyBars.length) {
      runtime.loading = true;
      renderPage();
      const daily = await ensureDailyBars(target, '1d', []);
      if (runtime.symbol !== target) return;
      runtime.loading = false;
      runtime.dailyBars = daily;
      if (daily.length > 0) {
        const p = getParams(target);
        runtime.lastEval = evaluateLowerShadow(daily, p, []);
        runtime.lastAntiFake = computeAntiFakeScore(daily, []);
      } else {
        runtime.lastEval = null;
        runtime.lastAntiFake = null;
      }
      updateQuickStrip();
      const tab = typeof document !== 'undefined' ? document.getElementById('tabLowerShadow') : null;
      if (tab && tab.style.display !== 'none') {
        renderPage();
      }
    }
  }

  function getCalibratedEntry(sym) {
    if (!runtime.calibratedCatalog || !runtime.calibratedCatalog.symbols) return null;
    return runtime.calibratedCatalog.symbols[sym] || null;
  }

  function getParams(sym) {
    if (runtime.paramsBySymbol && runtime.paramsBySymbol[sym]) {
      return { ...DEFAULT_PARAMS, ...runtime.paramsBySymbol[sym] };
    }
    const cal = getCalibratedEntry(sym);
    if (cal && cal.params && typeof cal.params === 'object') {
      return { ...DEFAULT_PARAMS, ...cal.params, source: 'calibrated' };
    }
    return { ...DEFAULT_PARAMS };
  }

  function getSymbolAlertState(sym) {
    const alerts = runtime.dailyAlerts;
    if (!alerts) return null;
    if (Array.isArray(alerts.triggered_today) && alerts.triggered_today.some(r => r.symbol === sym)) {
      return 'triggered';
    }
    if (Array.isArray(alerts.active_pending) && alerts.active_pending.some(r => r.symbol === sym)) {
      return 'pending';
    }
    return null;
  }

  function updateBellBadge() {
    if (typeof document === 'undefined') return;
    const badge = document.getElementById('lsBellBadge');
    const btn = document.getElementById('lsBellBtn');
    if (!badge) return;
    const alerts = runtime.dailyAlerts;
    const trigCnt = alerts && Array.isArray(alerts.triggered_today) ? alerts.triggered_today.length : 0;
    const pendCnt = alerts && Array.isArray(alerts.active_pending) ? alerts.active_pending.length : 0;
    const total = trigCnt + pendCnt;
    if (total > 0) {
      badge.style.display = 'inline-block';
      badge.textContent = String(total);
      badge.classList.toggle('pending-only', trigCnt === 0 && pendCnt > 0);
      if (btn) btn.title = `今日触发 ${trigCnt} 只 · 验证中预测 ${pendCnt} 条（点击查看）`;
    } else {
      badge.style.display = 'none';
      if (btn) btn.title = '查看每日长下影入场雷达与自动复盘';
    }
  }

  async function initRemoteData() {
    if (typeof fetch !== 'function') return;
    const cfg = root.APP_CONFIG || {};
    const rawBase = cfg.RAW_BASE || '.';
    const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);

    let catalog = null;
    let alerts = null;
    if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
      const apiCat = await root.QuantApi.getJson('/api/v1/strategy/lower-shadow/catalog');
      if (apiCat) {
        if (apiCat.params && apiCat.params.symbols) catalog = apiCat.params;
        if (apiCat.alerts && Array.isArray(apiCat.alerts.records)) alerts = apiCat.alerts;
      }
    }

    const paramsPromise = catalog
      ? Promise.resolve(catalog)
      : fetch(wrapUrl('./lower_shadow_params.json')).then(r => (r.ok ? r.json() : null)).catch(() => null);
    const alertsPromise = alerts
      ? Promise.resolve(alerts)
      : fetch(wrapUrl(`${rawBase}/data/lower_shadow_alerts.json`)).then(r => (r.ok ? r.json() : null)).catch(() => null);

    [catalog, alerts] = await Promise.all([paramsPromise, alertsPromise]);
    if (catalog && catalog.symbols) runtime.calibratedCatalog = catalog;
    if (alerts && Array.isArray(alerts.records)) runtime.dailyAlerts = alerts;
    runtime.remoteLoaded = true;

    updateBellBadge();
    if (typeof root.renderWatchlist === 'function') {
      try { root.renderWatchlist(); } catch (_) {}
    }

    if (runtime.dailyBars && runtime.dailyBars.length > 0) {
      const p = getParams(runtime.symbol);
      runtime.lastEval = evaluateLowerShadow(runtime.dailyBars, p, runtime.chipHistory);
      runtime.lastAntiFake = computeAntiFakeScore(runtime.dailyBars, runtime.chipHistory);
      updateQuickStrip();
      if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();
    }

    const tab = typeof document !== 'undefined' ? document.getElementById('tabLowerShadow') : null;
    if (tab && tab.style.display !== 'none') {
      renderPage();
    }
  }

  function saveParams(sym, nextParams) {
    runtime.paramsBySymbol[sym] = { ...DEFAULT_PARAMS, ...nextParams };
    safeStorageSet(STORAGE_PARAMS_KEY, runtime.paramsBySymbol);
  }

  function getNotes(sym) {
    if (!runtime.notesBySymbol[sym]) {
      runtime.notesBySymbol[sym] = {
        thesis: '',
        gates: ['', '', ''],
        predictions: [],
        timeline: [],
      };
    }
    return runtime.notesBySymbol[sym];
  }

  function saveNotes() {
    safeStorageSet(STORAGE_NOTES_KEY, runtime.notesBySymbol);
  }

  async function ensureDailyBars(symbol, incomingTf, incomingData) {
    if (incomingTf === '1d' && Array.isArray(incomingData) && incomingData.length > 0) {
      runtime.cacheDaily[symbol] = incomingData;
      return incomingData;
    }
    if (runtime.cacheDaily[symbol] && runtime.cacheDaily[symbol].length > 0) {
      return runtime.cacheDaily[symbol];
    }
    if (typeof root.fetchPriceData === 'function') {
      try {
        const d = await root.fetchPriceData(symbol, '1d');
        if (Array.isArray(d) && d.length > 0) {
          runtime.cacheDaily[symbol] = d;
          return d;
        }
      } catch (_) {}
    }
    return [];
  }

  async function onSymbolDataLoaded(symbol, tf, data, chipHistory) {
    const activeSym = root.currentSymbol || symbol;
    if (symbol && activeSym && symbol !== activeSym) return;
    runtime.symbol = symbol;
    runtime.loading = false;
    const hasIncoming = Array.isArray(data) && data.length > 0;
    const daily = hasIncoming ? await ensureDailyBars(symbol, tf, data) : (runtime.cacheDaily[symbol] || []);
    if ((root.currentSymbol || symbol) !== symbol) return;
    runtime.dailyBars = daily;
    runtime.chipHistory = tf === '1d' ? (chipHistory || []) : [];
    runtime.showSensitivity = false;

    if (daily.length > 0) {
      const p = getParams(symbol);
      runtime.lastEval = evaluateLowerShadow(daily, p, runtime.chipHistory);
      runtime.lastAntiFake = computeAntiFakeScore(daily, runtime.chipHistory);
    } else {
      runtime.lastEval = null;
      runtime.lastAntiFake = null;
    }

    updateQuickStrip();
    if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();

    const tab = document.getElementById('tabLowerShadow');
    if (tab && tab.style.display !== 'none') {
      renderPage();
    }
  }

  function getChartMarkers() {
    if (!runtime.lastEval || !runtime.lastEval.triggers.length) return [];
    const tf = root.currentTF || '1d';
    if (tf === '1m' || tf === '5d') return [];
    return runtime.lastEval.triggers.map(t => {
      let color = '#38bdf8';
      let label = '下影?';
      if (t.outcome === 'hit') { color = '#00F5D4'; label = '下影✓'; }
      else if (t.outcome === 'partial') { color = '#fca311'; label = '下影◐'; }
      else if (t.outcome === 'miss') { color = '#a78bfa'; label = '下影✗'; }
      return {
        time: t.time,
        position: 'belowBar',
        color,
        shape: 'arrowUp',
        text: label,
        size: 1,
      };
    });
  }

  function updateQuickStrip() {
    const strip = document.getElementById('lsQuickStrip');
    if (!strip) return;
    const toggle = document.getElementById('toggleLowerShadowBtn');
    if (toggle && !toggle.checked) {
      strip.style.display = 'none';
      return;
    }
    const ev = runtime.lastEval;
    if (!ev || !ev.latestDiag) {
      strip.style.display = 'none';
      return;
    }
    const d = ev.latestDiag;
    const p = ev.params;
    const pill = (ok, text, isRef = false) =>
      `<span class="ls-pill ${ok ? (isRef ? 'ref-ok' : 'ok') : 'no'}">${ok ? '✓' : '×'} ${escapeHtml(text)}</span>`;

    strip.style.display = 'flex';
    strip.innerHTML = `
      <span class="ls-strip-status ${d.triggered ? 'triggered' : ''}">
        ${d.triggered ? '⚡ 触发长下影承接' : '未触发长下影（超跌承接）'} · ${escapeHtml(d.date)}
      </span>
      <div class="ls-strip-pills">
        ${pill(d.condRatio, `下影占比 ${d.shadowRatio}% ≥${p.shadowRatioMin}%`)}
        ${pill(d.condLen, `下影长度 ${d.shadowLenPct}% ≥${p.shadowLenMin}%`)}
        ${pill(d.condDrop, `前${p.dropLookback}日 ${pctStr(d.priorDropPct)} ≤${p.dropMaxPct}%`)}
        <span class="ls-ref-label">参考:</span>
        ${pill(d.condVol, `5日量比 ${d.volRatio5} ≥${p.volRatioMin}`, true)}
        ${pill(d.condMa20, '收盘在MA20下方', true)}
      </div>
      <button type="button" class="ls-open-btn" onclick="switchMainTab('lowerShadow')">策略面板</button>
    `;
  }

  function buildSparklineSvg(series) {
    if (!series || series.length < 2) {
      return '<div class="ls-empty-inline">历史分值不足</div>';
    }
    const w = 320;
    const h = 64;
    const pad = 8;
    const xs = series.map((_, i) => pad + (i / (series.length - 1)) * (w - pad * 2));
    const ys = series.map(s => h - pad - (clamp(s.total, 0, 100) / 100) * (h - pad * 2));
    const linePts = xs.map((x, i) => `${x.toFixed(1)},${ys[i].toFixed(1)}`).join(' ');
    const y50 = (h - pad - 0.5 * (h - pad * 2)).toFixed(1);
    const dots = xs.map((x, i) => `<circle cx="${x.toFixed(1)}" cy="${ys[i].toFixed(1)}" r="2.6" fill="#38bdf8"><title>${series[i].date}: ${series[i].total}</title></circle>`).join('');
    return `
      <svg viewBox="0 0 ${w} ${h}" class="ls-sparkline" preserveAspectRatio="none">
        <line x1="${pad}" y1="${y50}" x2="${w - pad}" y2="${y50}" stroke="#ff6b6b" stroke-dasharray="4 3" stroke-width="1" />
        <text x="${w - pad - 2}" y="${Number(y50) - 3}" fill="#ff8f8f" font-size="9" text-anchor="end">50 阈值</text>
        <polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${linePts}" />
        ${dots}
      </svg>
    `;
  }

  function outcomeBadge(outcome) {
    if (outcome === 'hit') return '<span class="ls-badge hit">✓ 已命中</span>';
    if (outcome === 'partial') return '<span class="ls-badge partial">◐ 部分命中</span>';
    if (outcome === 'miss') return '<span class="ls-badge miss">✗ 完全未命中</span>';
    return '<span class="ls-badge pending">待验证</span>';
  }

  function tierBadge(tier) {
    const t = tier || '观察(ATR基准)';
    let cls = 'watch';
    if (t === '强优势') cls = 'strong';
    else if (t === '中等优势') cls = 'medium';
    else if (t === '样本不足') cls = 'insufficient';
    return `<span class="ls-tier-badge ${cls}">${escapeHtml(t)}</span>`;
  }

  function buildDailyRadarSection() {
    const alerts = runtime.dailyAlerts;
    if (!alerts) {
      return `
        <section id="lsDailyRadarSection" class="ls-section-card">
          <div class="ls-card-head">
            <h3>每日入场雷达 & 自动预测验证账本</h3>
            <span class="ls-tiny">每日盘后自动扫描 75 只标的并结算到期预测</span>
          </div>
          <div class="ls-empty-inline">暂未加载到 <code>data/lower_shadow_alerts.json</code>（请等待每日扫描任务同步至 data-sync）。</div>
        </section>
      `;
    }

    const today = Array.isArray(alerts.triggered_today) ? alerts.triggered_today : [];
    const pending = Array.isArray(alerts.active_pending) ? alerts.active_pending : [];
    const settled = Array.isArray(alerts.recently_settled) ? alerts.recently_settled : [];
    const ls = alerts.live_stats || { settled_total: 0, hit: 0, partial: 0, miss: 0, up_rate: 0, avg_return: 0 };

    const activeTab = runtime.radarTab || 'today';
    let tableHtml = '';

    if (activeTab === 'today') {
      const rows = today.length
        ? today.map(r => `
            <tr class="ls-row-click" onclick="window.LowerShadowModule.selectTickerFromPanel('${escapeHtml(r.symbol)}')">
              <td><b>${escapeHtml(r.symbol)}</b></td>
              <td>${escapeHtml(r.signal_date)}</td>
              <td>${Number(r.signal_close).toFixed(2)}</td>
              <td class="down">${Number(r.signal_low).toFixed(2)}</td>
              <td>${Number(r.shadow_ratio).toFixed(1)}%</td>
              <td class="down">${pctStr(Number(r.prior_drop_pct))}</td>
              <td>${Number(r.hist_up_rate).toFixed(1)}% <span class="ls-tiny">(基准${Number(r.baseline_up_rate).toFixed(1)}%)</span></td>
              <td>${Number(r.oos_up_rate).toFixed(1)}%</td>
              <td>${tierBadge(r.confidence_tier)}</td>
            </tr>
          `).join('')
        : '<tr><td colspan="9" class="ls-muted" style="text-align:center;">最新交易日无新增触发标的，可切换“验证中预测”或“近期已复盘”查看。</td></tr>';
      tableHtml = `
        <table class="ls-table">
          <thead><tr><th>标的</th><th>信号日</th><th>收盘价</th><th>止损参考(低点)</th><th>下影占比</th><th>此前跌幅</th><th>历史4日上涨率</th><th>样本外胜率</th><th>置信度</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    } else if (activeTab === 'pending') {
      const rows = pending.length
        ? pending.map(r => `
            <tr class="ls-row-click" onclick="window.LowerShadowModule.selectTickerFromPanel('${escapeHtml(r.symbol)}')">
              <td><b>${escapeHtml(r.symbol)}</b></td>
              <td>${escapeHtml(r.signal_date)}</td>
              <td>${r.days_elapsed || 0}/${r.verify_days || 4} 日</td>
              <td>${Number(r.signal_close).toFixed(2)} → ${Number(r.latest_close || r.signal_close).toFixed(2)}</td>
              <td class="${(r.current_return_pct || 0) >= 0 ? 'up' : 'down'}">${pctStr(Number(r.current_return_pct || 0), 2)}</td>
              <td class="${(r.max_gain_so_far_pct || 0) >= (r.target_max_gain || 2) ? 'up' : ''}">${pctStr(Number(r.max_gain_so_far_pct || 0), 2)}</td>
              <td>${r.broke_low_so_far ? '<span class="down">已破低</span>' : '守住'}</td>
              <td>${Number(r.hist_up_rate || 0).toFixed(1)}%</td>
              <td>${tierBadge(r.confidence_tier)}</td>
            </tr>
          `).join('')
        : '<tr><td colspan="9" class="ls-muted" style="text-align:center;">当前无待验证预测。</td></tr>';
      tableHtml = `
        <table class="ls-table">
          <thead><tr><th>标的</th><th>信号日</th><th>验证进度</th><th>基准 → 现价</th><th>当前收益</th><th>最高浮盈</th><th>低点防守</th><th>历史胜率</th><th>置信度</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    } else {
      const rows = settled.length
        ? settled.map(r => `
            <tr class="ls-row-click" onclick="window.LowerShadowModule.selectTickerFromPanel('${escapeHtml(r.symbol)}')">
              <td><b>${escapeHtml(r.symbol)}</b></td>
              <td>${escapeHtml(r.signal_date)}</td>
              <td>${escapeHtml(r.settled_date || '--')}</td>
              <td class="${(r.fwd_return_pct || 0) >= 0 ? 'up' : 'down'}">${pctStr(Number(r.fwd_return_pct || 0), 2)}</td>
              <td class="${(r.max_gain_pct || 0) >= (r.target_max_gain || 2) ? 'up' : ''}">${pctStr(Number(r.max_gain_pct || 0), 2)}</td>
              <td>${r.broke_low_in_window ? `<span class="down">破低(${pctStr(Number(r.stop_adj_return_pct || 0), 1)})</span>` : '守住'}</td>
              <td>${outcomeBadge(r.status)}</td>
            </tr>
          `).join('')
        : '<tr><td colspan="7" class="ls-muted" style="text-align:center;">暂无已复盘记录。</td></tr>';
      tableHtml = `
        <table class="ls-table">
          <thead><tr><th>标的</th><th>信号日</th><th>结算日</th><th>4日收益</th><th>盘中最大涨幅</th><th>低点防守</th><th>结果</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    }

    return `
      <section id="lsDailyRadarSection" class="ls-section-card">
        <div class="ls-card-head">
          <h3>每日入场雷达 & 自动预测验证账本</h3>
          <div class="ls-radar-tabs">
            <button type="button" class="ls-mini-tab ${activeTab === 'today' ? 'active' : ''}" onclick="window.LowerShadowModule.setRadarTab('today')">今日入场 (${today.length})</button>
            <button type="button" class="ls-mini-tab ${activeTab === 'pending' ? 'active' : ''}" onclick="window.LowerShadowModule.setRadarTab('pending')">验证中 (${pending.length})</button>
            <button type="button" class="ls-mini-tab ${activeTab === 'settled' ? 'active' : ''}" onclick="window.LowerShadowModule.setRadarTab('settled')">近期已复盘 (${settled.length})</button>
            <button type="button" class="ls-mini-tab" onclick="switchMainTab('eval')">预测统计与多策略对比 →</button>
          </div>
        </div>
        <div class="ls-kpi-row">
          <div class="ls-kpi">
            <div class="ls-kpi-label">最新扫描日期</div>
            <div class="ls-kpi-val" style="font-size:16px;">${escapeHtml(alerts.scan_date || '--')}</div>
            <div class="ls-kpi-sub">已扫描 ${alerts.total_scanned || 0} 只标的</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">今日入场触发</div>
            <div class="ls-kpi-val ${today.length > 0 ? 'up' : ''}">${today.length} 只</div>
            <div class="ls-kpi-sub">侧栏 ⚡ 与铃铛自动提醒</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">验证中预测</div>
            <div class="ls-kpi-val">${pending.length} 条</div>
            <div class="ls-kpi-sub">到期日收盘后自动结算</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">累计自动复盘胜率</div>
            <div class="ls-kpi-val ${ls.up_rate >= 50 ? 'up' : 'down'}">${ls.up_rate}%</div>
            <div class="ls-kpi-sub">共 ${ls.settled_total} 条 · 均值 ${pctStr(Number(ls.avg_return || 0), 2)}</div>
          </div>
        </div>
        <div class="ls-table-wrap">${tableHtml}</div>
      </section>
    `;
  }

  function buildCatalogSection(currentSym) {
    const cat = runtime.calibratedCatalog;
    if (!cat || !cat.symbols) {
      return `
        <section id="lsCatalogSection" class="ls-section-card">
          <div class="ls-card-head"><h3>75 标的个股调参胜率总榜</h3></div>
          <div class="ls-empty-inline">暂未加载到 <code>lower_shadow_params.json</code>。</div>
        </section>
      `;
    }

    const summary = cat.summary || {};
    const tierCnt = summary.tier_counts || {};
    const allEntries = Object.values(cat.symbols);
    const filterKey = runtime.catalogFilter || 'all';
    const sortKey = runtime.catalogSort || 'edge';

    const filtered = allEntries.filter(item => {
      if (filterKey === 'all') return true;
      if (filterKey === 'strong') return item.confidence_tier === '强优势';
      if (filterKey === 'medium') return item.confidence_tier === '中等优势';
      if (filterKey === 'watch') return item.confidence_tier === '观察(ATR基准)' || item.confidence_tier === '样本不足';
      return item.category === filterKey;
    });

    filtered.sort((a, b) => {
      if (sortKey === 'upRate') return (b.stats?.upRate || 0) - (a.stats?.upRate || 0);
      if (sortKey === 'expectancy') return (b.stats?.expectancy || 0) - (a.stats?.expectancy || 0);
      if (sortKey === 'freq') return (b.signals_per_year || 0) - (a.signals_per_year || 0);
      if (sortKey === 'symbol') return a.symbol.localeCompare(b.symbol);
      return (b.edge_up_rate || 0) - (a.edge_up_rate || 0);
    });

    const filterBtns = [
      ['all', `全部 (${allEntries.length})`],
      ['strong', `强优势 (${tierCnt['强优势'] || 0})`],
      ['medium', `中等优势 (${tierCnt['中等优势'] || 0})`],
      ['watch', `观察/样本不足 (${(tierCnt['观察(ATR基准)'] || 0) + (tierCnt['样本不足'] || 0)})`],
      ['stocks', '美股'],
      ['cn_stocks', 'A股'],
      ['etfs', 'ETF'],
      ['crypto', '加密'],
    ].map(([k, label]) =>
      `<button type="button" class="ls-mini-tab ${filterKey === k ? 'active' : ''}" onclick="window.LowerShadowModule.setCatalogFilter('${k}')">${label}</button>`
    ).join('');

    const rows = filtered.map(item => {
      const p = item.params || {};
      const st = item.stats || {};
      const base = item.baseline || {};
      const oos = item.oos_stats || {};
      const alertState = getSymbolAlertState(item.symbol);
      const alertTxt = alertState === 'triggered'
        ? '<span class="ls-badge hit">⚡ 今日触发</span>'
        : alertState === 'pending'
          ? '<span class="ls-badge partial">⏳ 验证中</span>'
          : '<span class="ls-tiny">--</span>';
      return `
        <tr class="ls-row-click ${item.symbol === currentSym ? 'is-current' : ''}" onclick="window.LowerShadowModule.selectTickerFromPanel('${escapeHtml(item.symbol)}')">
          <td><b>${escapeHtml(item.symbol)}</b></td>
          <td>${tierBadge(item.confidence_tier)}</td>
          <td class="ls-tiny">≥${p.shadowRatioMin}% / ≥${p.shadowLenMin}% / ≤${p.dropMaxPct}%</td>
          <td>${st.n || 0} <span class="ls-tiny">(${item.signals_per_year || 0}/年)</span></td>
          <td class="${(item.edge_up_rate || 0) >= 0 ? 'up' : 'down'}">${st.upRate ?? 0}% <span class="ls-tiny">(基准${base.upRate ?? 0}%, ${pctStr(item.edge_up_rate || 0)})</span></td>
          <td class="${(oos.upRate || 0) >= (item.oos_baseline?.upRate || 0) ? 'up' : 'down'}">${oos.n ? `${oos.upRate}%` : '--'} <span class="ls-tiny">(n=${oos.n || 0})</span></td>
          <td class="${(st.expectancy || 0) >= 0 ? 'up' : 'down'}">${pctStr(st.expectancy || 0, 2)}</td>
          <td>${alertTxt}</td>
        </tr>
      `;
    }).join('');

    return `
      <section id="lsCatalogSection" class="ls-section-card">
        <div class="ls-card-head">
          <h3>${allEntries.length} 标的个股调参胜率总榜（胜率 × 频次均衡）</h3>
          <span class="ls-tiny">中位频次 <b>${summary.median_signals_per_year ?? '--'} 次/年</b> · 中位4日上涨 <b>${summary.median_up_rate ?? '--'}%</b> vs 基准 <b>${summary.median_baseline_up_rate ?? '--'}%</b> · 中位样本外 <b>${summary.median_oos_up_rate ?? '--'}%</b> · 中位期望 <b>${pctStr(summary.median_expectancy || 0, 2)}</b></span>
        </div>
        <div class="ls-catalog-controls">
          <div class="ls-catalog-filters">${filterBtns}</div>
          <label class="ls-catalog-sort">排序
            <select onchange="window.LowerShadowModule.setCatalogSort(this.value)">
              <option value="edge" ${sortKey === 'edge' ? 'selected' : ''}>超额胜率</option>
              <option value="upRate" ${sortKey === 'upRate' ? 'selected' : ''}>4日上涨率</option>
              <option value="expectancy" ${sortKey === 'expectancy' ? 'selected' : ''}>单次期望</option>
              <option value="freq" ${sortKey === 'freq' ? 'selected' : ''}>年均频次</option>
              <option value="symbol" ${sortKey === 'symbol' ? 'selected' : ''}>代码</option>
            </select>
          </label>
        </div>
        <div class="ls-table-wrap ls-catalog-scroll">
          <table class="ls-table">
            <thead>
              <tr><th>标的</th><th>置信度</th><th>最优参数(占比/长度/跌幅)</th><th>触发(频次)</th><th>4日上涨 vs 基准</th><th>样本外(后30%)</th><th>单次期望</th><th>当前状态</th></tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
        <p class="ls-note-text">点击任意行即可切换到该标的并自动加载其校准参数。样本量 n &lt; 30 或“观察(ATR基准)”标的请结合筹码与去伪评分综合判断。</p>
      </section>
    `;
  }

  function renderPage() {
    const rootEl = document.getElementById('tabLowerShadow');
    if (!rootEl) return;
    const sym = runtime.symbol || root.currentSymbol || 'AAPL';
    const bars = runtime.dailyBars || [];

    if (!bars.length) {
      const calEntry = getCalibratedEntry(sym);
      const statusMsg = runtime.loading
        ? `正在加载 <b>${escapeHtml(sym)}</b> 日线数据...`
        : `<b>${escapeHtml(sym)}</b> 暂未获取到云端日线数据（如刚新增 A股标的，请等待 GitHub Actions 同步至 <code>data-sync</code> 分支后再刷新）。`;
      const calHint = calEntry
        ? `<div class="ls-tiny" style="margin-top:8px;">已加载离线寻优参数：下影占比 ≥${calEntry.params.shadowRatioMin}% / 长度 ≥${calEntry.params.shadowLenMin}% / 前5日 ≤${calEntry.params.dropMaxPct}% · 历史4日上涨 <b>${calEntry.stats.upRate}%</b> (基准 ${calEntry.baseline.upRate}%) · 评级 ${tierBadge(calEntry.confidence_tier)}</div>`
        : '';
      rootEl.innerHTML = `
        <div class="ls-header-bar">
          <div>
            <h2>
              <button type="button" class="btn btn-sm btn-outline" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button>
              长下影线形态（超跌承接）· ${escapeHtml(sym)}
              ${buildSymbolSelectHtml(sym, 'lsSymbolSelect')}
            </h2>
          </div>
        </div>
        ${buildDailyRadarSection()}
        <div class="ls-section-card">
          <h3>数据状态 · ${escapeHtml(sym)}</h3>
          <p class="ls-muted">${statusMsg}</p>
          ${calHint}
        </div>
        ${buildCatalogSection(sym)}
      `;
      return;
    }

    const p = getParams(sym);
    const ev = evaluateLowerShadow(bars, p, runtime.chipHistory);
    const af = computeAntiFakeScore(bars, runtime.chipHistory);
    runtime.lastEval = ev;
    runtime.lastAntiFake = af;

    const st = ev.stats;
    const oos = ev.oosStats;
    const base = ev.baseline;
    const d = ev.latestDiag;
    const notes = getNotes(sym);

    const recentTriggers = ev.triggers.slice().reverse().slice(0, 15);
    const trigRows = recentTriggers.length
      ? recentTriggers.map(t => `
          <tr>
            <td>${escapeHtml(t.date)}</td>
            <td>${t.shadowRatio.toFixed(1)}%</td>
            <td class="down">${pctStr(t.priorDropPct)}</td>
            <td>${t.volRatio5.toFixed(2)}</td>
            <td>${t.close.toFixed(2)}</td>
            <td class="${t.fwdReturnPct == null ? '' : (t.fwdReturnPct >= 0 ? 'up' : 'down')}">${t.fwdReturnPct == null ? '--' : pctStr(t.fwdReturnPct, 2)}</td>
            <td class="${t.maxGainPct == null ? '' : (t.maxGainPct >= p.targetMaxGain ? 'up' : '')}">${t.maxGainPct == null ? '--' : pctStr(t.maxGainPct, 2)}</td>
            <td>${t.outcome === 'pending' ? '--' : (t.brokeLowInWindow ? `<span class="down">破低(${pctStr(t.stopAdjReturnPct, 1)})</span>` : '守住')}</td>
            <td>${outcomeBadge(t.outcome)}</td>
          </tr>
        `).join('')
      : '<tr><td colspan="9" class="ls-muted" style="text-align:center;">当前参数下未发现触发记录，可尝试放宽阈值或点击“按波动率自动校准”。</td></tr>';

    const chipRows = ev.chipGroups.map(g => `
      <tr>
        <td>${outcomeBadge(g.outcome)}</td>
        <td>${g.count}</td>
        <td>${g.avgProfitRatio == null ? '--' : g.avgProfitRatio + '%'}</td>
        <td>${g.avgCloseVsCost == null ? '--' : pctStr(g.avgCloseVsCost)}</td>
        <td>${g.avgPeakVsClose == null ? '--' : (g.avgPeakVsClose >= 0 ? `上方 ${g.avgPeakVsClose}%` : `下方 ${Math.abs(g.avgPeakVsClose)}%`)}</td>
        <td>${g.avgPeakRatio == null ? '--' : g.avgPeakRatio + '%'}</td>
        <td>${g.avgVolRatio == null ? '--' : g.avgVolRatio}</td>
      </tr>
    `).join('');

    let sensHtml = '';
    if (runtime.showSensitivity) {
      const scan = runSensitivityScan(bars, p);
      sensHtml = `
        <div class="ls-heatmap-wrap">
          <div class="ls-sub-title">3×3 参数敏感性体检（纵轴：此前跌幅，横轴：下影占比）</div>
          <table class="ls-table ls-heatmap">
            <thead>
              <tr>
                <th>跌幅 \\ 下影</th>
                ${scan.ratioVals.map(v => `<th>≥${v}%</th>`).join('')}
              </tr>
            </thead>
            <tbody>
              ${scan.rows.map(r => `
                <tr>
                  <th>≤${r.dropMaxPct}%</th>
                  ${r.cells.map(c => {
                    const cls = c.isCenter ? 'center-cell' : (c.upRate >= base.upRate + 3 && c.n >= 5 ? 'edge-good' : (c.upRate < base.upRate ? 'edge-weak' : ''));
                    return `<td class="${cls}"><div><b>${c.upRate}%</b> 涨</div><div class="ls-tiny">n=${c.n} · 均${pctStr(c.avgReturn, 1)}</div></td>`;
                  }).join('')}
                </tr>
              `).join('')}
            </tbody>
          </table>
          <p class="ls-note-text">若当前格（高亮框）明显高于四周邻格，通常是过拟合孤峰；若周围一片都高于基准上涨率（${base.upRate}%），才说明策略有真实稳健性。</p>
        </div>
      `;
    }

    const predEvaluated = (notes.predictions || []).map(pr => ({ ...pr, eval: verifyPrediction(pr, bars) }));
    const predVerified = predEvaluated.filter(pr => pr.eval.status !== 'pending');
    const predHits = predVerified.filter(pr => pr.eval.status === 'hit').length;
    const predHitRate = predVerified.length ? round1((predHits / predVerified.length) * 100) : 0;

    const predHtml = predEvaluated.length
      ? predEvaluated.map((pr, idx) => `
          <div class="ls-pred-card">
            <div class="ls-pred-head">
              <div><span class="ls-pred-id">P${predEvaluated.length - idx}</span> <strong>${escapeHtml(pr.title)}</strong></div>
              <div class="ls-pred-actions">
                ${outcomeBadge(pr.eval.status)}
                <button type="button" class="ls-del-btn" onclick="window.LowerShadowModule.deletePrediction(${idx})">×</button>
              </div>
            </div>
            <div class="ls-tiny">发出 ${escapeHtml(pr.createdAt)} · 基准价 ${pr.refClose} · 目标日 ${escapeHtml(pr.targetDate)} · 概率 ${pr.prob}% · ${pr.direction === 'up' ? '看涨(>0%)' : pr.direction === 'down' ? '看跌(<0%)' : `区间 ${pr.minPct}%~${pr.maxPct}%`}</div>
            <div class="ls-tiny">${escapeHtml(pr.eval.note)}</div>
          </div>
        `).join('')
      : '<div class="ls-empty-inline">暂未登记预测。添加后系统会在到期收盘时自动对账复盘。</div>';

    const timelineHtml = (notes.timeline || []).length
      ? notes.timeline.map((nt, idx) => `
          <div class="ls-note-row">
            <span class="ls-note-tag">${escapeHtml(nt.tag)}</span>
            <span class="ls-note-date">${escapeHtml(nt.date)}</span>
            <span class="ls-note-body">${escapeHtml(nt.text)}</span>
            <button type="button" class="ls-del-btn" onclick="window.LowerShadowModule.deleteNote(${idx})">×</button>
          </div>
        `).join('')
      : '<div class="ls-empty-inline">暂无跟踪记录，可随时登记异动、财报、订单或策略复盘。</div>';

    const secUrl = `https://www.sec.gov/edgar/searchedgar/companysearch`;
    const yfUrl = `https://finance.yahoo.com/quote/${encodeURIComponent(sym)}/holders/`;
    const insiderUrl = `https://finance.yahoo.com/quote/${encodeURIComponent(sym)}/insider-transactions/`;

    const isCrypto = sym.includes('-');
    const isCN = sym.toUpperCase().endsWith('.SS') || sym.toUpperCase().endsWith('.SZ');
    const cnCode = sym.slice(0, 6);
    const cnPrefix = sym.toUpperCase().endsWith('.SS') ? 'sh' : 'sz';
    const calEntry = getCalibratedEntry(sym);
    const sourceLabel = p.source === 'calibrated'
      ? '个股寻优校准'
      : p.source === 'atr-tuned'
        ? 'ATR 自动校准'
        : p.source === 'custom'
          ? '手动微调'
          : '恒生电子基准默认';
    const afColor = af.total >= 70 ? 'miss' : af.total >= 50 ? 'partial' : 'hit';
    const calMetaHtml = calEntry
      ? ` · 评级 ${tierBadge(calEntry.confidence_tier)} · 频次 <b>${calEntry.signals_per_year} 次/年</b>`
      : '';

    rootEl.innerHTML = `
      <div class="ls-header-bar">
        <div>
          <h2><button type="button" class="btn btn-sm btn-outline" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button> 长下影线形态（超跌承接）· ${escapeHtml(sym)} ${buildSymbolSelectHtml(sym, 'lsSymbolSelect')}</h2>
          <div class="ls-tiny">数据范围：${fmtDateFromTime(bars[0].time)} ~ ${fmtDateFromTime(bars[bars.length - 1].time)}（共 ${bars.length} 根日K）· 当前参数来源：<b>${sourceLabel}</b> · 近20日 ATR：<b>${ev.atrPct}%</b>${calMetaHtml}</div>
        </div>
        <div class="ls-header-btns">
          <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.autoTune()">按波动率自动校准</button>
          <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.toggleSensitivity()">${runtime.showSensitivity ? '收起敏感性体检' : '敏感性体检'}</button>
          <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.resetCurrentParams()">恢复该股最优参数</button>
          <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.applyHengshengDefault()">恢复恒生默认</button>
        </div>
      </div>

      ${buildDailyRadarSection()}

      <!-- 1. Per-stock Parameters -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>一股一参 · 独立微调面板（自动按标的保存）</h3>
          <span class="ls-badge ${d && d.triggered ? 'hit' : 'pending'}">${d && d.triggered ? '最新日K已触发' : '最新日K未触发'}</span>
        </div>
        <div class="ls-param-grid">
          <label>下影占比 ≥ (%)<input id="ls-p-ratio" type="number" step="1" min="10" max="90" value="${p.shadowRatioMin}"></label>
          <label>下影长度 ≥ (%)<input id="ls-p-len" type="number" step="0.1" min="0.2" max="15" value="${p.shadowLenMin}"></label>
          <label>此前回溯 (日)<input id="ls-p-lookback" type="number" step="1" min="2" max="30" value="${p.dropLookback}"></label>
          <label>此前累计跌幅 ≤ (%)<input id="ls-p-drop" type="number" step="0.5" max="-0.5" min="-40" value="${p.dropMaxPct}"></label>
          <label>验证窗口 H (日)<input id="ls-p-verify" type="number" step="1" min="1" max="30" value="${p.verifyDays}"></label>
          <label>盘中目标涨幅 > (%)<input id="ls-p-target" type="number" step="0.2" min="0.5" max="30" value="${p.targetMaxGain}"></label>
          <label>5日量比参考阈值<input id="ls-p-vol" type="number" step="0.1" min="0.5" max="5" value="${p.volRatioMin}"></label>
          <div class="ls-param-checks">
            <label class="ls-check"><input id="ls-p-use-vol" type="checkbox" ${p.useVolFilter ? 'checked' : ''}> 启用放量过滤</label>
            <label class="ls-check"><input id="ls-p-use-ma20" type="checkbox" ${p.useMa20Filter ? 'checked' : ''}> 仅收盘在MA20下方</label>
            <label class="ls-check"><input id="ls-p-use-stop" type="checkbox" ${p.useLowStop ? 'checked' : ''}> 破信号日低点计止损</label>
          </div>
          <div class="ls-param-apply">
            <button type="button" class="btn btn-sm btn-primary" onclick="window.LowerShadowModule.applyParamsFromForm()">应用并重算</button>
          </div>
        </div>
      </section>

      <!-- 2. Backtest KPIs & Baseline Comparison -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>回测统计 · 样本外验证 · 止损期望</h3>
          <span class="ls-tiny">核心经验：单看长下影没有预测力，超额收益来自“超跌背景 + 长下影承接”；选参看期望值而非单看命中率。</span>
        </div>
        <div class="ls-kpi-row">
          <div class="ls-kpi">
            <div class="ls-kpi-label">已验证触发次数</div>
            <div class="ls-kpi-val">${st.n} 次</div>
            <div class="ls-kpi-sub">${st.lowSample ? '⚠ 样本<30，仅供参考' : '样本量充足'}</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">${p.verifyDays}日收盘上涨</div>
            <div class="ls-kpi-val ${st.upRate >= base.upRate ? 'up' : 'down'}">${st.upRate}%</div>
            <div class="ls-kpi-sub">基准 ${base.upRate}% · ±${st.ci95}%</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">${p.verifyDays}日盘中 >${p.targetMaxGain}%</div>
            <div class="ls-kpi-val ${st.maxGainRate >= base.maxGainRate ? 'up' : ''}">${st.maxGainRate}%</div>
            <div class="ls-kpi-sub">基准 ${base.maxGainRate}%</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">样本外 (后30%) 上涨</div>
            <div class="ls-kpi-val ${oos.upRate >= base.upRate ? 'up' : 'down'}">${oos.upRate}%</div>
            <div class="ls-kpi-sub">n=${oos.n} · 基准 ${base.upRate}%</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">均值 / 中位 / 期望</div>
            <div class="ls-kpi-val ${st.avgReturn >= 0 ? 'up' : 'down'}">${pctStr(st.avgReturn, 2)}</div>
            <div class="ls-kpi-sub">中位 ${pctStr(st.medianReturn, 2)} · 期望 ${pctStr(st.expectancy, 2)}</div>
          </div>
          <div class="ls-kpi">
            <div class="ls-kpi-label">破低止损后均值</div>
            <div class="ls-kpi-val ${st.stopAdjAvgReturn >= 0 ? 'up' : 'down'}">${pctStr(st.stopAdjAvgReturn, 2)}</div>
            <div class="ls-kpi-sub">${p.useLowStop ? '按触及信号日低点退出' : '未启用'}</div>
          </div>
        </div>
        ${sensHtml}
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>信号日</th><th>下影占比</th><th>此前${p.dropLookback}日</th><th>量比(5日)</th><th>收盘价</th><th>${p.verifyDays}日收益</th><th>盘中最大涨幅</th><th>低点防守</th><th>结果</th></tr>
            </thead>
            <tbody>${trigRows}</tbody>
          </table>
        </div>
      </section>

      ${(root.SectorComparisonModule && typeof root.SectorComparisonModule.renderStrategySectorCardHtml === 'function')
        ? root.SectorComparisonModule.renderStrategySectorCardHtml(sym, bars, ev.triggers)
        : ''}

      <!-- 3. Strategy x Chips Cross-Analysis -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>策略 × 筹码双向解读（251日换手衰减 + 4% 滑动主峰）</h3>
          <span class="ls-tiny">口径：命中 = 收盘上涨且盘中最大涨幅 > ${p.targetMaxGain}%；部分命中 = 只满足其一。</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>结果分组</th><th>次数</th><th>平均获利盘</th><th>收盘 vs 平均成本</th><th>主峰相对收盘</th><th>主峰占比</th><th>平均量比(5日)</th></tr>
            </thead>
            <tbody>${chipRows}</tbody>
          </table>
        </div>
        ${ev.profitSplit ? `
          <div class="ls-split-row">
            <div class="ls-split-box">
              <strong>获利盘 ≤ ${ev.profitSplit.cutoff}%（低）</strong>
              <span>n=${ev.profitSplit.low.n} · 上涨 ${ev.profitSplit.low.upRate}% · 最大涨幅>${p.targetMaxGain}% ${ev.profitSplit.low.maxGainRate}% · 完全命中 ${ev.profitSplit.low.hitRate}%</span>
            </div>
            <div class="ls-split-box">
              <strong>获利盘 > ${ev.profitSplit.cutoff}%（高）</strong>
              <span>n=${ev.profitSplit.high.n} · 上涨 ${ev.profitSplit.high.upRate}% · 最大涨幅>${p.targetMaxGain}% ${ev.profitSplit.high.maxGainRate}% · 完全命中 ${ev.profitSplit.high.hitRate}%</span>
            </div>
          </div>
        ` : ''}
        <p class="ls-note-text">提示：筹码为模型估算，不是真实账户持仓；若分样本 n &lt; 30 波动较大，先作为叠加观察维度，不要直接据此硬改触发规则。</p>
      </section>

      <!-- 4. Anti-Fake Cross Validation -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>去伪求真 · 出货嫌疑与硬数据交叉验证</h3>
          <span class="ls-badge ${afColor}">综合评分 ${af.total} / 100 · ${af.level}</span>
        </div>
        <div class="ls-antifake-top">
          <div class="ls-spark-wrap">
            <div class="ls-tiny">近 10 日嫌疑评分趋势（30 观察 / 50 偏高 / 70 高）</div>
            ${buildSparklineSvg(af.series)}
          </div>
          <div class="ls-af-rules">
            <div><strong>去伪原则：</strong>不轻信单日资金流入与盘口大单墙（可撤单 spoofing，不采集不计分）。用持续性、Amihud 量价冲击比与筹码迁移做交叉验证，再对照下方不可造假的硬数据。</div>
            <div class="ls-hard-links">
              ${isCrypto
                ? '<span class="ls-tiny">加密货币：重点核对链上大额转入交易所、永续资金费率与成交量真伪。</span>'
                : isCN
                  ? `<a href="https://quote.eastmoney.com/${cnPrefix}${cnCode}.html" target="_blank" rel="noopener">东方财富个股行情/资金流</a>
                     <a href="http://www.cninfo.com.cn/new/fulltextSearch?keyWord=${encodeURIComponent(cnCode)}" target="_blank" rel="noopener">巨潮资讯官方公告/财报</a>
                     <a href="https://xueqiu.com/S/${cnPrefix.toUpperCase()}${cnCode}" target="_blank" rel="noopener">雪球个股讨论与研报</a>`
                  : `<a href="${secUrl}" target="_blank" rel="noopener">SEC EDGAR 官方财报/10-K/8-K</a>
                     <a href="${yfUrl}" target="_blank" rel="noopener">机构与股东持股</a>
                     <a href="${insiderUrl}" target="_blank" rel="noopener">内部人买卖记录</a>`}
            </div>
          </div>
        </div>
        <div class="ls-antifake-grid">
          ${af.factors.map(f => `
            <div class="ls-af-item">
              <div class="ls-af-head"><span>${escapeHtml(f.name)}</span><b>${f.score} / ${f.max}</b></div>
              <div class="ls-af-bar"><div class="ls-af-fill" style="width:${(f.score / f.max) * 100}%"></div></div>
              <div class="ls-tiny">${escapeHtml(f.detail)}</div>
            </div>
          `).join('')}
        </div>
      </section>

      <!-- 5. Per-Stock Narrative, Predictions & Timeline -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>跟踪档案 · 叙事主线、三道阀门与预测复盘</h3>
          <div class="ls-header-btns">
            <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.exportWorkspace()">导出备份 JSON</button>
            <button type="button" class="btn btn-sm btn-outline" onclick="document.getElementById('lsImportInput').click()">导入恢复</button>
            <input type="file" id="lsImportInput" accept=".json" style="display:none" onchange="window.LowerShadowModule.importWorkspace(event)">
          </div>
        </div>
        <div class="ls-ws-grid">
          <div class="ls-ws-block">
            <div class="ls-sub-title">叙事主线与预期传导三道阀门</div>
            <textarea id="ls-thesis" rows="2" placeholder="例如：政策/行业预期 → 订单/需求验证 → 收入与现金流兑现">${escapeHtml(notes.thesis)}</textarea>
            <div class="ls-gates">
              <input id="ls-gate-0" type="text" placeholder="阀门① 行业/政策/预期催化" value="${escapeHtml(notes.gates[0] || '')}">
              <input id="ls-gate-1" type="text" placeholder="阀门② 订单/产能/关键先行指标" value="${escapeHtml(notes.gates[1] || '')}">
              <input id="ls-gate-2" type="text" placeholder="阀门③ 财报营收/利润/自由现金流" value="${escapeHtml(notes.gates[2] || '')}">
            </div>
            <button type="button" class="btn btn-sm btn-primary" onclick="window.LowerShadowModule.saveNarrative()">保存叙事与阀门</button>
          </div>

          <div class="ls-ws-block">
            <div class="ls-sub-title">预测线（已复盘 ${predVerified.length} 条 · 命中率 ${predHitRate}%）</div>
            <div class="ls-pred-form">
              <input id="ls-pr-title" type="text" placeholder="预测内容，如：未来5日不跌破信号日低点">
              <div class="ls-pred-row">
                <input id="ls-pr-date" type="date" value="${fmtDateFromTime(bars[bars.length - 1].time + 7 * 86400)}">
                <select id="ls-pr-dir">
                  <option value="up">看涨 (>0%)</option>
                  <option value="down">看跌 (<0%)</option>
                  <option value="range">区间 (%)</option>
                </select>
                <input id="ls-pr-prob" type="number" min="1" max="99" value="60" title="主观概率 %">
                <input id="ls-pr-min" type="number" step="0.5" value="-2" placeholder="下界%" title="区间下界%">
                <input id="ls-pr-max" type="number" step="0.5" value="4" placeholder="上界%" title="区间上界%">
                <button type="button" class="btn btn-sm btn-primary" onclick="window.LowerShadowModule.addPrediction()">登记</button>
              </div>
            </div>
            <div class="ls-pred-list">${predHtml}</div>
          </div>
        </div>

        <div class="ls-ws-block" style="margin-top:14px;">
          <div class="ls-sub-title">跟踪时间线笔记</div>
          <div class="ls-note-form">
            <select id="ls-nt-tag">
              <option value="盘面异动">盘面异动</option>
              <option value="策略复盘">策略复盘</option>
              <option value="业绩订单">业绩订单</option>
              <option value="消息政策">消息政策</option>
            </select>
            <input id="ls-nt-text" type="text" placeholder="记录今天的新证据或逻辑变化（留空不编造）...">
            <button type="button" class="btn btn-sm btn-outline" onclick="window.LowerShadowModule.addNote()">添加记录</button>
          </div>
          <div class="ls-timeline">${timelineHtml}</div>
        </div>
      </section>

      ${buildCatalogSection(sym)}
    `;
  }

  function applyParamsFromForm() {
    const sym = runtime.symbol;
    const next = {
      shadowRatioMin: clamp(parseFloat(document.getElementById('ls-p-ratio')?.value) || 40, 10, 90),
      shadowLenMin: clamp(parseFloat(document.getElementById('ls-p-len')?.value) || 1.5, 0.2, 15),
      dropLookback: clamp(parseInt(document.getElementById('ls-p-lookback')?.value, 10) || 5, 2, 30),
      dropMaxPct: Math.min(-0.5, parseFloat(document.getElementById('ls-p-drop')?.value) || -5),
      verifyDays: clamp(parseInt(document.getElementById('ls-p-verify')?.value, 10) || 4, 1, 30),
      targetMaxGain: clamp(parseFloat(document.getElementById('ls-p-target')?.value) || 2, 0.5, 30),
      volRatioMin: clamp(parseFloat(document.getElementById('ls-p-vol')?.value) || 1.3, 0.5, 5),
      useVolFilter: !!document.getElementById('ls-p-use-vol')?.checked,
      useMa20Filter: !!document.getElementById('ls-p-use-ma20')?.checked,
      useLowStop: !!document.getElementById('ls-p-use-stop')?.checked,
      source: 'custom',
    };
    saveParams(sym, next);
    renderPage();
    updateQuickStrip();
    if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();
  }

  function autoTune() {
    const sym = runtime.symbol;
    if (!runtime.dailyBars.length) return;
    const suggested = suggestParamsByAtr(runtime.dailyBars);
    saveParams(sym, suggested);
    renderPage();
    updateQuickStrip();
    if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();
  }

  function resetCurrentParams() {
    delete runtime.paramsBySymbol[runtime.symbol];
    safeStorageSet(STORAGE_PARAMS_KEY, runtime.paramsBySymbol);
    renderPage();
    updateQuickStrip();
    if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();
  }

  function applyHengshengDefault() {
    saveParams(runtime.symbol, { ...DEFAULT_PARAMS, source: 'default' });
    renderPage();
    updateQuickStrip();
    if (typeof root.syncChartMarkers === 'function') root.syncChartMarkers();
  }

  function setRadarTab(tab) {
    runtime.radarTab = tab;
    renderPage();
  }

  function setCatalogFilter(filterKey) {
    runtime.catalogFilter = filterKey;
    renderPage();
  }

  function setCatalogSort(sortKey) {
    runtime.catalogSort = sortKey;
    renderPage();
  }

  function selectTickerFromPanel(sym) {
    if (typeof root.onSelectSymbol === 'function') {
      root.onSelectSymbol(sym);
    }
    const page = document.getElementById('tabLowerShadow');
    if (page) page.scrollTop = 0;
  }

  function toggleSensitivity() {
    runtime.showSensitivity = !runtime.showSensitivity;
    renderPage();
  }

  function saveNarrative() {
    const n = getNotes(runtime.symbol);
    n.thesis = document.getElementById('ls-thesis')?.value || '';
    n.gates = [
      document.getElementById('ls-gate-0')?.value || '',
      document.getElementById('ls-gate-1')?.value || '',
      document.getElementById('ls-gate-2')?.value || '',
    ];
    saveNotes();
    renderPage();
  }

  function addPrediction() {
    const title = (document.getElementById('ls-pr-title')?.value || '').trim();
    const targetDate = document.getElementById('ls-pr-date')?.value || '';
    if (!title || !targetDate) return;
    const bars = runtime.dailyBars;
    const refClose = bars.length ? round2(bars[bars.length - 1].close) : 0;
    const n = getNotes(runtime.symbol);
    n.predictions.unshift({
      title,
      targetDate,
      direction: document.getElementById('ls-pr-dir')?.value || 'up',
      prob: clamp(parseInt(document.getElementById('ls-pr-prob')?.value, 10) || 60, 1, 99),
      minPct: parseFloat(document.getElementById('ls-pr-min')?.value) || -2,
      maxPct: parseFloat(document.getElementById('ls-pr-max')?.value) || 4,
      createdAt: fmtDateFromTime(bars.length ? bars[bars.length - 1].time : Date.now() / 1000),
      refClose,
    });
    saveNotes();
    renderPage();
  }

  function deletePrediction(idx) {
    const n = getNotes(runtime.symbol);
    n.predictions.splice(idx, 1);
    saveNotes();
    renderPage();
  }

  function addNote() {
    const text = (document.getElementById('ls-nt-text')?.value || '').trim();
    if (!text) return;
    const n = getNotes(runtime.symbol);
    const bars = runtime.dailyBars;
    n.timeline.unshift({
      tag: document.getElementById('ls-nt-tag')?.value || '盘面异动',
      date: fmtDateFromTime(bars.length ? bars[bars.length - 1].time : Date.now() / 1000),
      text,
    });
    saveNotes();
    renderPage();
  }

  function deleteNote(idx) {
    const n = getNotes(runtime.symbol);
    n.timeline.splice(idx, 1);
    saveNotes();
    renderPage();
  }

  function exportWorkspace() {
    const payload = {
      exportedAt: new Date().toISOString(),
      paramsBySymbol: runtime.paramsBySymbol,
      notesBySymbol: runtime.notesBySymbol,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `stock-lower-shadow-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function importWorkspace(event) {
    const file = event && event.target && event.target.files ? event.target.files[0] : null;
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result || '{}'));
        if (parsed.paramsBySymbol && typeof parsed.paramsBySymbol === 'object') {
          runtime.paramsBySymbol = { ...runtime.paramsBySymbol, ...parsed.paramsBySymbol };
          safeStorageSet(STORAGE_PARAMS_KEY, runtime.paramsBySymbol);
        }
        if (parsed.notesBySymbol && typeof parsed.notesBySymbol === 'object') {
          runtime.notesBySymbol = { ...runtime.notesBySymbol, ...parsed.notesBySymbol };
          safeStorageSet(STORAGE_NOTES_KEY, runtime.notesBySymbol);
        }
        renderPage();
        updateQuickStrip();
      } catch (err) {
        console.error('[LowerShadow] Import error:', err);
      }
    };
    reader.readAsText(file);
  }

  const api = {
    DEFAULT_PARAMS,
    computeAtrPct,
    suggestParamsByAtr,
    computeRollingChipStats,
    evaluateLowerShadow,
    runSensitivityScan,
    computeAntiFakeScore,
    verifyPrediction,
    onSymbolDataLoaded,
    setActiveSymbol,
    ensureSymbolSynced,
    getChartMarkers,
    updateQuickStrip,
    renderPage,
    applyParamsFromForm,
    autoTune,
    resetCurrentParams,
    applyHengshengDefault,
    setRadarTab,
    setCatalogFilter,
    setCatalogSort,
    selectTickerFromPanel,
    initRemoteData,
    getSymbolAlertState,
    toggleSensitivity,
    saveNarrative,
    addPrediction,
    deletePrediction,
    addNote,
    deleteNote,
    exportWorkspace,
    importWorkspace,
    getParams,
    getNotes,
  };

  root.LowerShadowModule = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
