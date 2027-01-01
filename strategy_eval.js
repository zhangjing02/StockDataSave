/* ============================================================
 * 历史预测复盘统计 · 多策略预测能力 · 不同行情表现矩阵
 * Exact parity with run_lower_shadow_scan.py multi-strategy engine.
 * Exported on window.StrategyEvalModule and module.exports (Node tests).
 * ============================================================ */
(function (root) {
  'use strict';

  const STRATEGIES = [
    {
      id: 'ls_calibrated',
      name: '长下影·个股校准',
      short_name: '长下影校准',
      description: '按个股 ATR 波动率寻优的长下影线超跌承接策略。',
    },
    {
      id: 'ls_volume',
      name: '长下影+放量承接',
      short_name: '长下影+放量',
      description: '长下影校准信号基础上叠加 5 日量比 ≥ 1.3。',
    },
    {
      id: 'ls_below_ma20',
      name: '长下影+MA20下方',
      short_name: '长下影+均线下',
      description: '长下影校准信号基础上要求收盘价低于 MA20。',
    },
    {
      id: 'boll_oversold',
      name: '布林下轨超跌反弹',
      short_name: 'BOLL超跌',
      description: '收盘触及 BOLL(20,2) 下轨下方且收阳、前5日跌幅 ≤ -3%。',
    },
    {
      id: 'rsi_reversal',
      name: 'RSI(14)超卖拐头',
      short_name: 'RSI拐头',
      description: '前一日 Wilder RSI(14) < 30 且当日 RSI 向上拐头。',
    },
    {
      id: 'macd_golden',
      name: 'MACD金叉启动',
      short_name: 'MACD金叉',
      description: 'DIF(12,26) 上穿 DEA(9) 形成金叉。',
    },
    {
      id: 'czsc_bottom_fx',
      name: '缠论底分型确认',
      short_name: '底分型确认',
      description: '三K线底分型确认收阳且前5日跌幅 ≤ -2%（无未来函数）。',
    },
  ];

  const TREND_LABELS = { bull: '上升趋势', sideways: '震荡行情', bear: '下跌趋势' };
  const VOL_LABELS = { high_vol: '高波动', normal_vol: '常态波动', low_vol: '低波动' };
  const POS_LABELS = { low_pos: '低位区', mid_pos: '中位区', high_pos: '高位区' };

  const DIM_META = {
    trend: {
      label: '趋势行情',
      keys: ['bull', 'sideways', 'bear'],
      labels: TREND_LABELS,
    },
    vol: {
      label: '波动率环境',
      keys: ['high_vol', 'normal_vol', 'low_vol'],
      labels: VOL_LABELS,
    },
    pos: {
      label: '价格位置',
      keys: ['low_pos', 'mid_pos', 'high_pos'],
      labels: POS_LABELS,
    },
  };

  function jsRound(v, digits = 0) {
    if (!Number.isFinite(v)) return 0;
    const f = Math.pow(10, digits);
    const r = Math.floor(v * f + 0.5) / f;
    return digits > 0 ? r : Math.trunc(r);
  }

  function round1(v) { return jsRound(v, 1); }
  function round2(v) { return jsRound(v, 2); }

  function mean(arr) {
    if (!arr || !arr.length) return 0;
    return arr.reduce((a, b) => a + b, 0) / arr.length;
  }

  function median(arr) {
    if (!arr || !arr.length) return 0;
    const s = arr.slice().sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 === 1 ? s[m] : (s[m - 1] + s[m]) / 2;
  }

  function pctStr(v, digits = 1, signed = true) {
    if (v == null || !Number.isFinite(Number(v))) return '--';
    const num = Number(v);
    const prefix = signed && num > 0 ? '+' : '';
    return `${prefix}${num.toFixed(digits)}%`;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtDateFromTime(t) {
    if (!t && t !== 0) return '--';
    if (typeof t === 'string') return t.slice(0, 10);
    const d = new Date(t * 1000);
    if (isNaN(d.getTime())) return '--';
    return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
  }

  // ── Pure Calculations (Exact Parity with Python) ──────────

  function classifyRegimes(bars) {
    const n = bars.length;
    if (!n) return [];

    const closes = bars.map(b => b.close);
    const highs = bars.map(b => b.high);
    const lows = bars.map(b => b.low);

    const trPct = new Array(n).fill(0);
    const atr20 = new Array(n).fill(0);
    let trSum = 0;
    for (let i = 1; i < n; i++) {
      const prevC = closes[i - 1];
      if (prevC > 0) {
        const tr = Math.max(highs[i] - lows[i], Math.abs(highs[i] - prevC), Math.abs(lows[i] - prevC));
        trPct[i] = (tr / prevC) * 100;
      }
      trSum += trPct[i];
      if (i > 20) trSum -= trPct[i - 20];
      const cnt = Math.min(i, 20);
      atr20[i] = cnt > 0 ? trSum / cnt : 0;
    }

    const out = [];
    let sum20 = 0;
    let sum60 = 0;
    for (let i = 0; i < n; i++) {
      const c = closes[i];
      sum20 += c;
      if (i >= 20) sum20 -= closes[i - 20];
      const ma20 = sum20 / Math.min(i + 1, 20);

      sum60 += c;
      if (i >= 60) sum60 -= closes[i - 60];
      const ma60 = sum60 / Math.min(i + 1, 60);

      let trend = 'sideways';
      if (i >= 59) {
        if (c >= ma60 && ma20 > ma60) trend = 'bull';
        else if (c < ma60 && ma20 < ma60) trend = 'bear';
      } else {
        if (c > ma20 * 1.02) trend = 'bull';
        else if (c < ma20 * 0.98) trend = 'bear';
      }

      let vol = 'normal_vol';
      if (i >= 20) {
        const histStart = Math.max(20, i - 250);
        const histSlice = atr20.slice(histStart, i + 1);
        const refAtr = histSlice.length ? median(histSlice) : atr20[i];
        if (refAtr > 0 && atr20[i] > refAtr * 1.2) vol = 'high_vol';
        else if (refAtr > 0 && atr20[i] < refAtr * 0.8) vol = 'low_vol';
      }

      const posStart = Math.max(0, i - 119);
      const winC = closes.slice(posStart, i + 1);
      let rankCnt = 0;
      for (let k = 0; k < winC.length; k++) {
        if (winC[k] <= c) rankCnt++;
      }
      const pctRank = winC.length ? (rankCnt / winC.length) * 100 : 50;
      const pos = pctRank <= 33.3 ? 'low_pos' : pctRank >= 66.7 ? 'high_pos' : 'mid_pos';

      out.push({ trend, vol, pos });
    }
    return out;
  }

  function computeWilderRsi(closes, period = 14) {
    const n = closes.length;
    const out = new Array(n).fill(null);
    if (n <= period) return out;
    let gains = 0;
    let losses = 0;
    for (let i = 1; i <= period; i++) {
      const diff = closes[i] - closes[i - 1];
      if (diff >= 0) gains += diff;
      else losses -= diff;
    }
    let avgGain = gains / period;
    let avgLoss = losses / period;
    out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    for (let i = period + 1; i < n; i++) {
      const diff = closes[i] - closes[i - 1];
      const gain = diff >= 0 ? diff : 0;
      const loss = diff < 0 ? -diff : 0;
      avgGain = (avgGain * (period - 1) + gain) / period;
      avgLoss = (avgLoss * (period - 1) + loss) / period;
      out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    }
    return out;
  }

  function computeMacd(closes) {
    const n = closes.length;
    const dif = new Array(n).fill(null);
    const dea = new Array(n).fill(null);
    if (n < 34) return { dif, dea };
    const k12 = 2 / 13;
    const k26 = 2 / 27;
    const k9 = 2 / 10;
    let ema12 = closes[0];
    let ema26 = closes[0];
    let deaVal = 0;
    for (let i = 0; i < n; i++) {
      if (i > 0) {
        ema12 = (closes[i] - ema12) * k12 + ema12;
        ema26 = (closes[i] - ema26) * k26 + ema26;
      }
      if (i >= 25) {
        const d = ema12 - ema26;
        dif[i] = d;
        if (i === 25) deaVal = d;
        else deaVal = (d - deaVal) * k9 + deaVal;
        if (i >= 33) dea[i] = deaVal;
      }
    }
    return { dif, dea };
  }

  function buildAttribution(outcome, trend, fwdRet, maxGain, brokeLow, stopAdj, daysLeft = 0) {
    const trendLabel = TREND_LABELS[trend] || trend;
    if (outcome === 'pending') {
      return `验证进行中，距到期还剩 ${daysLeft} 个交易日`;
    }
    const fr = fwdRet || 0;
    const mg = maxGain || 0;
    const sr = stopAdj || 0;
    if (outcome === 'hit') {
      if (brokeLow) return `盘中曾破低点但随后收复，4日收涨 ${pctStr(fr, 2)}（最高 ${pctStr(mg, 2)}）`;
      return `守住信号日低点，4日收涨 ${pctStr(fr, 2)} 且盘中冲高 ${pctStr(mg, 2)}`;
    }
    if (outcome === 'partial') {
      if (fr <= 0) return `盘中冲高 ${pctStr(mg, 2)} 达标但收盘回落至 ${pctStr(fr, 2)}`;
      return `4日温和收涨 ${pctStr(fr, 2)} 但未达盘中目标涨幅（最高 ${pctStr(mg, 2)}）`;
    }
    if (brokeLow) {
      return `窗口内跌破信号日低点，${trendLabel}承接失败（收 ${pctStr(fr, 2)}，止损参考 ${pctStr(sr, 2)}）`;
    }
    return `未破低但反弹乏力，4日收 ${pctStr(fr, 2)}（最高 ${pctStr(mg, 2)}）`;
  }

  function packBaseline(b) {
    const cnt = b.n || 0;
    return {
      n: cnt,
      upRate: cnt ? round1((b.up / cnt) * 100) : 0,
      maxGainRate: cnt ? round1((b.gain / cnt) * 100) : 0,
      avgReturn: cnt ? round2(b.sumRet / cnt) : 0,
    };
  }

  function summarizeRecords(recs, baseUpRate, tickerYears = 0) {
    const verified = recs.filter(r => r.outcome !== 'pending');
    const pending = recs.length - verified.length;
    const n = verified.length;
    if (n === 0) {
      return {
        n: 0, pending, hit: 0, partial: 0, miss: 0,
        upRate: 0, hitRate: 0, partialRate: 0, missRate: 0, maxGainRate: 0,
        avgReturn: 0, medianReturn: 0, stopAdjAvgReturn: 0, expectancy: 0, ci95: 0,
        edgeUpRate: 0, signalsPerTickerPerYear: 0,
      };
    }

    const hit = verified.filter(r => r.outcome === 'hit').length;
    const partial = verified.filter(r => r.outcome === 'partial').length;
    const miss = verified.filter(r => r.outcome === 'miss').length;
    const up = verified.filter(r => (r.fwd_return_pct || 0) > 0).length;
    const gain = verified.filter(r => (r.max_gain_pct || 0) > Number(r.target_max_gain || 2)).length;

    const rets = verified.map(r => Number(r.fwd_return_pct || 0));
    const stopRets = verified.map(r => Number(r.stop_adj_return_pct || 0));
    const winners = rets.filter(x => x > 0);
    const losers = rets.filter(x => x <= 0);
    const winProb = winners.length / n;
    const avgWin = winners.length ? mean(winners) : 0;
    const avgLoss = losers.length ? Math.abs(mean(losers)) : 0;
    const expectancy = winProb * avgWin - (1 - winProb) * avgLoss;
    const pUp = up / n;
    const ci95 = 1.96 * Math.sqrt((pUp * (1 - pUp)) / n) * 100;
    const upRate = round1(pUp * 100);

    return {
      n, pending, hit, partial, miss,
      upRate,
      hitRate: round1((hit / n) * 100),
      partialRate: round1((partial / n) * 100),
      missRate: round1((miss / n) * 100),
      maxGainRate: round1((gain / n) * 100),
      avgReturn: round2(mean(rets)),
      medianReturn: round2(median(rets)),
      stopAdjAvgReturn: round2(mean(stopRets)),
      expectancy: round2(expectancy),
      ci95: round1(ci95),
      edgeUpRate: round1(upRate - baseUpRate),
      signalsPerTickerPerYear: tickerYears > 0 ? round1(n / tickerYears) : 0,
    };
  }

  function evaluateAllStrategiesForSymbol(bars, symbol, lsParams, manualPredictions) {
    const p = {
      shadowRatioMin: 40,
      shadowLenMin: 1.5,
      dropLookback: 5,
      dropMaxPct: -5.0,
      verifyDays: 4,
      targetMaxGain: 2.0,
      ...(lsParams || {}),
    };
    const hDays = Math.max(1, Math.trunc(jsRound(Number(p.verifyDays) || 4, 0)));
    const lookback = Math.max(1, Math.trunc(jsRound(Number(p.dropLookback) || 5, 0)));
    const targetGain = Number(p.targetMaxGain) || 2.0;
    const ratioMin = Number(p.shadowRatioMin);
    const lenMin = Number(p.shadowLenMin);
    const dropMax = Number(p.dropMaxPct);

    const n = (bars || []).length;
    const startIdx = Math.max(lookback + 1, 20);
    const emptyBase = () => ({ n: 0, up: 0, gain: 0, sumRet: 0 });
    const baseAll = emptyBase();
    const baseReg = {
      trend: { bull: emptyBase(), sideways: emptyBase(), bear: emptyBase() },
      vol: { high_vol: emptyBase(), normal_vol: emptyBase(), low_vol: emptyBase() },
      pos: { low_pos: emptyBase(), mid_pos: emptyBase(), high_pos: emptyBase() },
    };

    const stratMap = {};
    const stratNameMap = {};
    STRATEGIES.forEach(sd => {
      stratMap[sd.id] = [];
      stratNameMap[sd.id] = sd.name;
    });

    const allPreds = [];
    if (n <= startIdx) {
      return {
        symbol,
        total_symbols: 1,
        total_predictions: 0,
        baseline: { ...packBaseline(baseAll), by_regime: {} },
        strategies: STRATEGIES.map(sd => ({ ...sd, overall: summarizeRecords([], 0), by_regime: {}, best_trend_regime: null })),
        recent_predictions: [],
      };
    }

    const closes = bars.map(b => b.close);
    const opens = bars.map(b => b.open);
    const highs = bars.map(b => b.high);
    const lows = bars.map(b => b.low);
    const vols = bars.map(b => b.volume || 0);

    const regimes = classifyRegimes(bars);
    const rsi14 = computeWilderRsi(closes, 14);
    const { dif, dea } = computeMacd(closes);

    for (let i = startIdx; i < n; i++) {
      const b = bars[i];
      const reg = regimes[i];
      const prevC = closes[i - 1];
      const baseCLb = closes[i - 1 - lookback];
      const baseC5 = closes[i - 6];
      if (!prevC || prevC <= 0 || !baseCLb || baseCLb <= 0 || !baseC5 || baseC5 <= 0) continue;

      const hasFwd = i + hDays < n;
      let fwdR = null;
      let gainR = null;
      let stopR = null;
      let brokeLow = false;
      let outcome = 'pending';
      const daysLeft = Math.max(0, (i + hDays) - (n - 1));

      if (hasFwd) {
        const rawFwd = ((closes[i + hDays] / closes[i]) - 1) * 100;
        let maxH = closes[i];
        let minL = Infinity;
        for (let k = i + 1; k <= i + hDays; k++) {
          if (highs[k] > maxH) maxH = highs[k];
          if (lows[k] < minL) minL = lows[k];
        }
        const rawGain = ((maxH / closes[i]) - 1) * 100;

        baseAll.n++;
        if (rawFwd > 0) baseAll.up++;
        if (rawGain > targetGain) baseAll.gain++;
        baseAll.sumRet += rawFwd;

        ['trend', 'vol', 'pos'].forEach(dim => {
          const slot = baseReg[dim][reg[dim]];
          slot.n++;
          if (rawFwd > 0) slot.up++;
          if (rawGain > targetGain) slot.gain++;
          slot.sumRet += rawFwd;
        });

        fwdR = round2(rawFwd);
        gainR = round2(rawGain);
        brokeLow = minL < lows[i];
        stopR = brokeLow ? round2(((lows[i] / closes[i]) - 1) * 100) : fwdR;
        const isUp = fwdR > 0;
        const isGain = gainR > targetGain;
        if (isUp && isGain) outcome = 'hit';
        else if (isUp || isGain) outcome = 'partial';
        else outcome = 'miss';
      }

      const rng = highs[i] - lows[i];
      const lowerLen = Math.max(0, Math.min(opens[i], closes[i]) - lows[i]);
      const sr = rng > 0 ? (lowerLen / rng) * 100 : 0;
      const slPct = (lowerLen / prevC) * 100;
      const priorDropLb = ((prevC / baseCLb) - 1) * 100;
      const priorDrop5 = ((prevC / baseC5) - 1) * 100;
      let volSum5 = 0;
      for (let k = i - 5; k < i; k++) volSum5 += vols[k];
      const avgVol5 = volSum5 / 5;
      const volRatio5 = avgVol5 > 0 ? vols[i] / avgVol5 : 1;

      let cSum = 0;
      for (let k = i - 19; k <= i; k++) cSum += closes[k];
      const ma20 = cSum / 20;
      let varSum = 0;
      for (let k = i - 19; k <= i; k++) {
        const diff = closes[k] - ma20;
        varSum += diff * diff;
      }
      const bollLower = ma20 - 2 * Math.sqrt(varSum / 20);

      const fired = [];
      if (sr >= ratioMin && slPct >= lenMin && priorDropLb <= dropMax) {
        fired.push('ls_calibrated');
        if (volRatio5 >= 1.3) fired.push('ls_volume');
        if (closes[i] < ma20) fired.push('ls_below_ma20');
      }
      if (closes[i] <= bollLower && closes[i] > opens[i] && priorDrop5 <= -3.0) {
        fired.push('boll_oversold');
      }
      if (rsi14[i - 1] != null && rsi14[i] != null && rsi14[i - 1] < 30 && rsi14[i] > rsi14[i - 1]) {
        fired.push('rsi_reversal');
      }
      if (i >= 34 && dif[i - 1] != null && dea[i - 1] != null && dif[i] != null && dea[i] != null) {
        if (dif[i - 1] <= dea[i - 1] && dif[i] > dea[i]) fired.push('macd_golden');
      }
      if (
        lows[i - 1] < lows[i - 2] &&
        lows[i - 1] < lows[i] &&
        highs[i - 1] < highs[i - 2] &&
        highs[i - 1] < highs[i] &&
        closes[i] > opens[i] &&
        priorDrop5 <= -2.0
      ) {
        fired.push('czsc_bottom_fx');
      }

      if (!fired.length) continue;
      const dateStr = fmtDateFromTime(b.date || b.time);
      const attr = buildAttribution(outcome, reg.trend, fwdR, gainR, brokeLow, stopR, daysLeft);

      fired.forEach(sid => {
        const rec = {
          id: `${symbol}:${sid}:${dateStr}`,
          symbol,
          strategy_id: sid,
          strategy_name: stratNameMap[sid],
          signal_date: dateStr,
          signal_close: round2(b.close),
          signal_low: round2(b.low),
          target_max_gain: targetGain,
          trend: reg.trend,
          vol: reg.vol,
          pos: reg.pos,
          fwd_return_pct: fwdR,
          max_gain_pct: gainR,
          stop_adj_return_pct: stopR,
          broke_low: brokeLow,
          outcome,
          days_left: daysLeft,
          attribution: attr,
        };
        stratMap[sid].push(rec);
        allPreds.push(rec);
      });
    }

    // Append user manual predictions in single-symbol mode (if any)
    if (Array.isArray(manualPredictions) && manualPredictions.length > 0 && root.LowerShadowModule && typeof root.LowerShadowModule.verifyPrediction === 'function') {
      manualPredictions.forEach((pr, idx) => {
        const ev = root.LowerShadowModule.verifyPrediction(pr, bars);
        const rec = {
          id: `${symbol}:manual:${idx}:${pr.createdAt || ''}`,
          symbol,
          strategy_id: 'manual',
          strategy_name: '个人手动预测',
          signal_date: pr.createdAt || '--',
          signal_close: Number(pr.refClose || 0),
          signal_low: Number(pr.refClose || 0),
          target_max_gain: targetGain,
          trend: 'sideways',
          vol: 'normal_vol',
          pos: 'mid_pos',
          fwd_return_pct: ev.retPct != null ? ev.retPct : null,
          max_gain_pct: null,
          stop_adj_return_pct: ev.retPct != null ? ev.retPct : null,
          broke_low: false,
          outcome: ev.status === 'hit' ? 'hit' : ev.status === 'miss' ? 'miss' : 'pending',
          days_left: 0,
          attribution: `${pr.title || '手动预测'} · ${ev.note || ''}`,
        };
        allPreds.push(rec);
      });
    }

    const packedBase = packBaseline(baseAll);
    const packedBaseReg = {};
    ['trend', 'vol', 'pos'].forEach(dim => {
      packedBaseReg[dim] = {};
      DIM_META[dim].keys.forEach(rk => {
        packedBaseReg[dim][rk] = packBaseline(baseReg[dim][rk]);
      });
    });

    const barsPerYear = symbol && symbol.includes('-') ? 365 : 252;
    const tickerYears = Math.max(0.2, (n - 20) / barsPerYear);

    const strategiesOut = STRATEGIES.map(sd => {
      const recs = stratMap[sd.id];
      const overall = summarizeRecords(recs, packedBase.upRate, tickerYears);
      const byRegime = {};
      ['trend', 'vol', 'pos'].forEach(dim => {
        byRegime[dim] = {};
        DIM_META[dim].keys.forEach(rk => {
          const sub = recs.filter(r => r[dim] === rk);
          const bUp = packedBaseReg[dim][rk].upRate;
          const s = summarizeRecords(sub, bUp, 0);
          byRegime[dim][rk] = {
            n: s.n, hit: s.hit, partial: s.partial, miss: s.miss,
            upRate: s.upRate, hitRate: s.hitRate,
            avgReturn: s.avgReturn, expectancy: s.expectancy, edgeUpRate: s.edgeUpRate,
          };
        });
      });
      const validTrends = DIM_META.trend.keys
        .map(k => [k, byRegime.trend[k].edgeUpRate, byRegime.trend[k].n])
        .filter(x => x[2] >= 5);
      validTrends.sort((a, b) => b[1] - a[1]);
      return {
        ...sd,
        overall,
        by_regime: byRegime,
        best_trend_regime: validTrends.length ? validTrends[0][0] : null,
      };
    });

    allPreds.sort((a, b) => {
      if (a.signal_date !== b.signal_date) return a.signal_date < b.signal_date ? 1 : -1;
      return a.strategy_id < b.strategy_id ? -1 : 1;
    });

    return {
      symbol,
      scan_date: fmtDateFromTime(bars[n - 1].date || bars[n - 1].time),
      total_symbols: 1,
      total_predictions: allPreds.length,
      baseline: { ...packedBase, by_regime: packedBaseReg },
      strategies: strategiesOut,
      recent_predictions: allPreds,
    };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    symbol: 'AAPL',
    dailyBars: [],
    cacheDaily: {},
    loading: false,
    remoteReport: null,
    scope: 'symbol',        // 'symbol' | 'all75'
    regimeDim: 'trend',     // 'trend' | 'vol' | 'pos'
    filterStrategy: 'all',
    filterOutcome: 'all',   // 'all' | 'hit' | 'partial' | 'miss' | 'pending'
    filterRegime: 'all',
    filterSymbol: '',
    sortBy: 'date',         // 'date' | 'gain' | 'loss'
    visibleLimit: 50,
  };

  function buildSymbolSelectHtml(activeSym, id = 'seSymbolSelect') {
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
    return `<select id="${id}" class="ls-sym-select" onchange="if(typeof onSelectSymbol==='function') onSelectSymbol(this.value);" title="快速切换当前复盘标的">${opts}</select>`;
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    runtime.symbol = sym;
    const cached = runtime.cacheDaily[sym] || [];
    runtime.dailyBars = cached;
    runtime.loading = !cached.length;
    const tab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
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
    if (!runtime.dailyBars.length && typeof root.fetchPriceData === 'function') {
      runtime.loading = true;
      renderPage();
      try {
        const d = await root.fetchPriceData(target, '1d');
        if (runtime.symbol !== target) return;
        runtime.loading = false;
        if (Array.isArray(d) && d.length > 0) {
          runtime.cacheDaily[target] = d;
          runtime.dailyBars = d;
        }
      } catch (_) {
        if (runtime.symbol !== target) return;
        runtime.loading = false;
      }
      const tab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
      if (tab && tab.style.display !== 'none') {
        renderPage();
      }
    }
  }

  async function initRemoteReport() {
    if (typeof fetch !== 'function') return;
    const cfg = root.APP_CONFIG || {};
    const rawBase = cfg.RAW_BASE || '.';
    const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);

    let data = null;
    if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
      const apiData = await root.QuantApi.getJson('/api/v1/strategy/eval/report');
      if (apiData && Array.isArray(apiData.strategies)) {
        data = apiData;
      }
    }
    if (!data) {
      try {
        const r1 = await fetch(wrapUrl(`${rawBase}/data/strategy_eval_report.json`));
        if (r1.ok) data = await r1.json();
      } catch (_) {}
    }
    if (!data) {
      try {
        const r2 = await fetch(wrapUrl('./strategy_eval_report.json'));
        if (r2.ok) data = await r2.json();
      } catch (_) {}
    }
    if (data && Array.isArray(data.strategies)) {
      runtime.remoteReport = data;
      const tab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
      if (tab && tab.style.display !== 'none') {
        renderPage();
      }
    }
  }

  async function onSymbolDataLoaded(symbol, tf, data) {
    const activeSym = root.currentSymbol || symbol;
    if (symbol && activeSym && symbol !== activeSym) return;
    runtime.symbol = symbol;
    runtime.loading = false;
    if (tf === '1d' && Array.isArray(data) && data.length > 0) {
      runtime.cacheDaily[symbol] = data;
      runtime.dailyBars = data;
    } else if (runtime.cacheDaily[symbol] && runtime.cacheDaily[symbol].length > 0) {
      runtime.dailyBars = runtime.cacheDaily[symbol];
    } else if (Array.isArray(data) && data.length > 0 && typeof root.fetchPriceData === 'function') {
      try {
        const d = await root.fetchPriceData(symbol, '1d');
        if ((root.currentSymbol || symbol) !== symbol) return;
        if (Array.isArray(d) && d.length > 0) {
          runtime.cacheDaily[symbol] = d;
          runtime.dailyBars = d;
        } else {
          runtime.dailyBars = [];
        }
      } catch (_) {
        runtime.dailyBars = [];
      }
    } else {
      runtime.dailyBars = [];
    }
    const tab = typeof document !== 'undefined' ? document.getElementById('tabEval') : null;
    if (tab && tab.style.display !== 'none') {
      renderPage();
    }
  }

  function outcomeBadge(outcome) {
    if (outcome === 'hit') return '<span class="ls-badge hit">✓ 已命中</span>';
    if (outcome === 'partial') return '<span class="ls-badge partial">◐ 部分命中</span>';
    if (outcome === 'miss') return '<span class="ls-badge miss">✗ 失败未中</span>';
    return '<span class="ls-badge pending">⏳ 待验证</span>';
  }

  function renderDistBar(hit, partial, miss) {
    const total = hit + partial + miss;
    if (total <= 0) return '<span class="ls-tiny">--</span>';
    const hp = (hit / total) * 100;
    const pp = (partial / total) * 100;
    const mp = (miss / total) * 100;
    return `
      <div class="se-dist-wrap">
        <div class="se-dist-bar" title="命中 ${hit} / 部分 ${partial} / 失败 ${miss}">
          <span class="seg hit" style="width:${hp.toFixed(1)}%"></span>
          <span class="seg partial" style="width:${pp.toFixed(1)}%"></span>
          <span class="seg miss" style="width:${mp.toFixed(1)}%"></span>
        </div>
        <span class="ls-tiny">${hit} / ${partial} / ${miss}</span>
      </div>
    `;
  }

  function getActiveReport() {
    if (runtime.scope === 'all75' && runtime.remoteReport) {
      return runtime.remoteReport;
    }
    const sym = runtime.symbol || root.currentSymbol || 'AAPL';
    const lsParams = (root.LowerShadowModule && typeof root.LowerShadowModule.getParams === 'function')
      ? root.LowerShadowModule.getParams(sym)
      : null;
    const manual = (root.LowerShadowModule && typeof root.LowerShadowModule.getNotes === 'function')
      ? (root.LowerShadowModule.getNotes(sym)?.predictions || [])
      : [];
    return evaluateAllStrategiesForSymbol(runtime.dailyBars || [], sym, lsParams, manual);
  }

  function renderPage() {
    const rootEl = document.getElementById('tabEval');
    if (!rootEl) return;

    const sym = runtime.symbol || root.currentSymbol || 'AAPL';
    if (runtime.scope === 'symbol' && (!runtime.dailyBars || !runtime.dailyBars.length) && !runtime.remoteReport) {
      rootEl.innerHTML = `<div class="ls-section-card"><h3>预测复盘统计</h3><p class="ls-muted">正在加载 ${escapeHtml(sym)} 历史日线数据...</p></div>`;
      return;
    }

    const report = getActiveReport();
    const isAll = runtime.scope === 'all75' && report === runtime.remoteReport;
    const base = report.baseline || { n: 0, upRate: 0, maxGainRate: 0, avgReturn: 0, by_regime: {} };
    const strategies = report.strategies || [];
    const preds = report.recent_predictions || [];

    // Aggregate KPI across all strategies (settled)
    let totN = 0, totHit = 0, totPart = 0, totMiss = 0, totUpWeighted = 0, totRetWeighted = 0, totStopWeighted = 0;
    strategies.forEach(s => {
      const ov = s.overall || {};
      const n = ov.n || 0;
      totN += n;
      totHit += ov.hit || 0;
      totPart += ov.partial || 0;
      totMiss += ov.miss || 0;
      totUpWeighted += (ov.upRate || 0) * n;
      totRetWeighted += (ov.avgReturn || 0) * n;
      totStopWeighted += (ov.stopAdjAvgReturn || 0) * n;
    });
    const avgUp = totN ? round1(totUpWeighted / totN) : 0;
    const avgRet = totN ? round2(totRetWeighted / totN) : 0;
    const avgStop = totN ? round2(totStopWeighted / totN) : 0;
    const avgEdge = round1(avgUp - (base.upRate || 0));

    // Section A: Strategy comparison rows
    const stratRows = strategies.map(s => {
      const ov = s.overall || {};
      const selected = runtime.filterStrategy === s.id;
      const bestLabel = s.best_trend_regime ? TREND_LABELS[s.best_trend_regime] : '样本偏少';
      return `
        <tr class="ls-row-click ${selected ? 'is-current' : ''}" onclick="window.StrategyEvalModule.toggleStrategyFilter('${escapeHtml(s.id)}')" title="${escapeHtml(s.description)}">
          <td>
            <div class="se-strat-name">${escapeHtml(s.name)}</div>
            <div class="ls-tiny">${escapeHtml(s.short_name)}</div>
          </td>
          <td><b>${ov.n || 0}</b>${ov.pending ? `<div class="ls-tiny">+${ov.pending} 待验</div>` : ''}</td>
          <td>${renderDistBar(ov.hit || 0, ov.partial || 0, ov.miss || 0)}</td>
          <td class="${(ov.edgeUpRate || 0) >= 0 ? 'up' : 'down'}">
            <b>${ov.upRate ?? 0}%</b>
            <div class="ls-tiny">基准${base.upRate}% (${pctStr(ov.edgeUpRate || 0)})</div>
          </td>
          <td>${ov.hitRate ?? 0}%</td>
          <td class="${(ov.avgReturn || 0) >= 0 ? 'up' : 'down'}">${pctStr(ov.avgReturn || 0, 2)}</td>
          <td class="${(ov.stopAdjAvgReturn || 0) >= 0 ? 'up' : 'down'}">${pctStr(ov.stopAdjAvgReturn || 0, 2)}</td>
          <td class="${(ov.expectancy || 0) >= 0 ? 'up' : 'down'}"><b>${pctStr(ov.expectancy || 0, 2)}</b></td>
          <td><span class="se-regime-tag ${s.best_trend_regime || ''}">${bestLabel}</span></td>
        </tr>
      `;
    }).join('');

    // Section B: Regime Matrix
    const dim = runtime.regimeDim || 'trend';
    const meta = DIM_META[dim] || DIM_META.trend;
    const baseRegMap = (base.by_regime && base.by_regime[dim]) || {};
    const regimeHeader = meta.keys.map(k => `<th>${meta.labels[k]}</th>`).join('');
    const baselineRow = `
      <tr class="se-baseline-row">
        <td><b>无条件基准（随机买入4日）</b></td>
        ${meta.keys.map(k => {
          const b = baseRegMap[k] || { n: 0, upRate: 0, avgReturn: 0 };
          return `<td><div><b>${b.upRate}%</b> 上涨</div><div class="ls-tiny">均值 ${pctStr(b.avgReturn, 2)} · n=${b.n}</div></td>`;
        }).join('')}
      </tr>
    `;
    const matrixRows = strategies.map(s => {
      const regMap = (s.by_regime && s.by_regime[dim]) || {};
      const selected = runtime.filterStrategy === s.id;
      return `
        <tr class="ls-row-click ${selected ? 'is-current' : ''}" onclick="window.StrategyEvalModule.toggleStrategyFilter('${escapeHtml(s.id)}')">
          <td><b>${escapeHtml(s.short_name)}</b></td>
          ${meta.keys.map(k => {
            const c = regMap[k] || { n: 0, hit: 0, partial: 0, miss: 0, upRate: 0, avgReturn: 0, edgeUpRate: 0 };
            if (!c.n) return '<td class="se-cell-empty"><span class="ls-tiny">无样本</span></td>';
            const cls = c.edgeUpRate >= 3 && c.n >= (isAll ? 15 : 5) ? 'se-cell-good' : (c.edgeUpRate < 0 ? 'se-cell-weak' : '');
            return `
              <td class="${cls}">
                <div><b>${c.upRate}%</b> <span class="ls-tiny">(${pctStr(c.edgeUpRate)})</span></div>
                <div class="ls-tiny">均${pctStr(c.avgReturn, 2)} · ✓${c.hit}/✗${c.miss} (n=${c.n})</div>
              </td>
            `;
          }).join('')}
        </tr>
      `;
    }).join('');

    // Auto takeaway per regime
    const takeaways = meta.keys.map(k => {
      const minN = isAll ? 15 : 5;
      const cands = strategies
        .map(s => ({ name: s.short_name, c: (s.by_regime && s.by_regime[dim] && s.by_regime[dim][k]) || { n: 0, edgeUpRate: -999, upRate: 0 } }))
        .filter(x => x.c.n >= minN)
        .sort((a, b) => b.c.edgeUpRate - a.c.edgeUpRate);
      if (!cands.length) return `<span><b>${meta.labels[k]}</b>：样本不足（n&lt;${minN}）</span>`;
      const top = cands[0];
      return `<span><b>${meta.labels[k]}</b> 最优：<b>${escapeHtml(top.name)}</b>（${top.c.upRate}%，超额 ${pctStr(top.c.edgeUpRate)}，n=${top.c.n}）</span>`;
    }).join(' · ');

    // Section C: Filtered Historical Prediction Ledger
    const fSym = (runtime.filterSymbol || '').trim().toUpperCase();
    const filtered = preds.filter(r => {
      if (runtime.filterStrategy !== 'all' && r.strategy_id !== runtime.filterStrategy) return false;
      if (runtime.filterOutcome !== 'all' && r.outcome !== runtime.filterOutcome) return false;
      if (runtime.filterRegime !== 'all' && r.trend !== runtime.filterRegime && r.vol !== runtime.filterRegime && r.pos !== runtime.filterRegime) return false;
      if (isAll && fSym && !String(r.symbol || '').toUpperCase().includes(fSym)) return false;
      return true;
    });

    if (runtime.sortBy === 'gain') {
      filtered.sort((a, b) => (b.fwd_return_pct ?? -999) - (a.fwd_return_pct ?? -999));
    } else if (runtime.sortBy === 'loss') {
      filtered.sort((a, b) => (a.fwd_return_pct ?? 999) - (b.fwd_return_pct ?? 999));
    } else {
      filtered.sort((a, b) => (a.signal_date < b.signal_date ? 1 : a.signal_date > b.signal_date ? -1 : 0));
    }

    const fVerified = filtered.filter(r => r.outcome !== 'pending');
    const fHit = fVerified.filter(r => r.outcome === 'hit').length;
    const fPart = fVerified.filter(r => r.outcome === 'partial').length;
    const fMiss = fVerified.filter(r => r.outcome === 'miss').length;
    const fPend = filtered.length - fVerified.length;
    const fUpCnt = fVerified.filter(r => (r.fwd_return_pct || 0) > 0).length;
    const fUpRate = fVerified.length ? round1((fUpCnt / fVerified.length) * 100) : 0;

    const shown = filtered.slice(0, runtime.visibleLimit);
    const predRows = shown.length
      ? shown.map((r, idx) => {
          const clickAttr = isAll
            ? `class="ls-row-click" onclick="window.StrategyEvalModule.jumpToSymbol('${escapeHtml(r.symbol)}')"`
            : '';
          const regPills = `
            <span class="se-regime-tag ${r.trend}">${TREND_LABELS[r.trend] || r.trend}</span>
            <span class="se-regime-tag ${r.vol}">${VOL_LABELS[r.vol] || r.vol}</span>
            <span class="se-regime-tag ${r.pos}">${POS_LABELS[r.pos] || r.pos}</span>
          `;
          return `
            <tr ${clickAttr}>
              <td class="ls-tiny">#${filtered.length - idx}</td>
              ${isAll ? `<td><b>${escapeHtml(r.symbol)}</b></td>` : ''}
              <td><span class="se-strat-pill">${escapeHtml(r.strategy_name)}</span></td>
              <td>${escapeHtml(r.signal_date)}</td>
              <td class="se-regime-cell">${regPills}</td>
              <td class="ls-tiny">${Number(r.signal_close || 0).toFixed(2)}<br>低 ${Number(r.signal_low || 0).toFixed(2)}</td>
              <td class="${r.fwd_return_pct == null ? '' : (r.fwd_return_pct >= 0 ? 'up' : 'down')}"><b>${r.fwd_return_pct == null ? '--' : pctStr(r.fwd_return_pct, 2)}</b></td>
              <td class="${r.max_gain_pct == null ? '' : (r.max_gain_pct >= 2 ? 'up' : '')}">${r.max_gain_pct == null ? '--' : pctStr(r.max_gain_pct, 2)}</td>
              <td>${r.outcome === 'pending' ? '--' : (r.broke_low ? `<span class="down">破低(${pctStr(r.stop_adj_return_pct, 1)})</span>` : '守住')}</td>
              <td>${outcomeBadge(r.outcome)}</td>
              <td class="se-attr-cell">${escapeHtml(r.attribution || '')}</td>
            </tr>
          `;
        }).join('')
      : `<tr><td colspan="${isAll ? 11 : 10}" class="ls-muted" style="text-align:center;">当前筛选条件下无匹配记录。</td></tr>`;

    const hasMore = filtered.length > shown.length;
    const stratOpts = [
      `<option value="all" ${runtime.filterStrategy === 'all' ? 'selected' : ''}>全部策略</option>`,
      ...STRATEGIES.map(s => `<option value="${s.id}" ${runtime.filterStrategy === s.id ? 'selected' : ''}>${escapeHtml(s.name)}</option>`),
      ...(!isAll ? [`<option value="manual" ${runtime.filterStrategy === 'manual' ? 'selected' : ''}>个人手动预测</option>`] : []),
    ].join('');

    rootEl.innerHTML = `
      <div class="ls-header-bar">
        <div>
          <h2>
            <button type="button" class="btn btn-sm btn-outline" onclick="switchMainTab('chart')"><i class="fas fa-arrow-left"></i> 返回图表</button>
            历史预测统计 · ${isAll ? `全市场 ${report.total_symbols || 77} 标的汇总` : `${escapeHtml(sym)} ${buildSymbolSelectHtml(sym, 'seSymbolSelect')}`}
          </h2>
          <div class="ls-tiny">统一验证窗口：信号发出后 <b>4 个交易日</b>（无未来函数）· 数据截至 <b>${escapeHtml(report.scan_date || '--')}</b> · 口径：命中 = 收涨且盘中冲高超目标涨幅；部分 = 只满足其一。</div>
        </div>
        <div class="ls-header-btns">
          <div class="se-scope-tabs">
            <button type="button" class="ls-mini-tab ${!isAll ? 'active' : ''}" onclick="window.StrategyEvalModule.setScope('symbol')">当前标的 (${escapeHtml(sym)})</button>
            <button type="button" class="ls-mini-tab ${isAll ? 'active' : ''}" onclick="window.StrategyEvalModule.setScope('all75')" ${runtime.remoteReport ? '' : 'disabled'}>全市场 ${runtime.remoteReport ? (runtime.remoteReport.total_symbols || 77) : 77} 标的汇总</button>
          </div>
          <button type="button" class="btn btn-sm btn-outline" onclick="switchMainTab('lowerShadow')">前往长下影调参</button>
        </div>
      </div>

      <!-- KPI Summary -->
      <div class="ls-kpi-row">
        <div class="ls-kpi">
          <div class="ls-kpi-label">已结算历史预测</div>
          <div class="ls-kpi-val">${totN.toLocaleString()} 条</div>
          <div class="ls-kpi-sub">${isAll ? `覆盖 ${report.total_symbols} 只标的 · 7 套策略` : '当前标的完整历史 · 7 套策略'}</div>
        </div>
        <div class="ls-kpi">
          <div class="ls-kpi-label">命中 / 部分 / 失败</div>
          <div class="ls-kpi-val" style="font-size:16px;"><span class="up">${totHit}</span> / <span style="color:#fca311;">${totPart}</span> / <span style="color:#c4b5fd;">${totMiss}</span></div>
          <div class="ls-kpi-sub">命中率 ${totN ? round1((totHit / totN) * 100) : 0}% · 失败率 ${totN ? round1((totMiss / totN) * 100) : 0}%</div>
        </div>
        <div class="ls-kpi">
          <div class="ls-kpi-label">综合 4 日上涨率</div>
          <div class="ls-kpi-val ${avgEdge >= 0 ? 'up' : 'down'}">${avgUp}%</div>
          <div class="ls-kpi-sub">基准 ${base.upRate}% · 超额 ${pctStr(avgEdge)}</div>
        </div>
        <div class="ls-kpi">
          <div class="ls-kpi-label">平均 4 日收益 / 止损后</div>
          <div class="ls-kpi-val ${avgRet >= 0 ? 'up' : 'down'}">${pctStr(avgRet, 2)}</div>
          <div class="ls-kpi-sub">破低止损参考 ${pctStr(avgStop, 2)}</div>
        </div>
      </div>

      <!-- Section A: Multi-Strategy Capability Comparison -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>多策略预测能力横向对比（点击行可筛选下方矩阵与台账）</h3>
          ${runtime.filterStrategy !== 'all' ? `<button type="button" class="ls-mini-tab active" onclick="window.StrategyEvalModule.setStrategyFilter('all')">清除策略筛选 ×</button>` : '<span class="ls-tiny">绿=命中 · 黄=部分 · 紫=失败</span>'}
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>策略名称</th><th>触发次数</th><th>命中 / 部分 / 失败分布</th><th>4日上涨率(vs基准)</th><th>完全命中率</th><th>平均收益</th><th>止损后均值</th><th>单次期望</th><th>最佳趋势行情</th></tr>
            </thead>
            <tbody>${stratRows}</tbody>
          </table>
        </div>
      </section>

      <!-- Section B: Market Regime Performance Matrix -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>不同行情下的预测表现矩阵</h3>
          <div class="ls-radar-tabs">
            <button type="button" class="ls-mini-tab ${dim === 'trend' ? 'active' : ''}" onclick="window.StrategyEvalModule.setRegimeDim('trend')">趋势行情</button>
            <button type="button" class="ls-mini-tab ${dim === 'vol' ? 'active' : ''}" onclick="window.StrategyEvalModule.setRegimeDim('vol')">波动率环境</button>
            <button type="button" class="ls-mini-tab ${dim === 'pos' ? 'active' : ''}" onclick="window.StrategyEvalModule.setRegimeDim('pos')">价格位置</button>
          </div>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table se-matrix">
            <thead><tr><th>策略 \\ ${meta.label}</th>${regimeHeader}</tr></thead>
            <tbody>${baselineRow}${matrixRows}</tbody>
          </table>
        </div>
        <div class="se-takeaway-box">${takeaways}</div>
      </section>

      ${(!isAll && root.SectorComparisonModule && typeof root.SectorComparisonModule.renderStrategySectorCardHtml === 'function')
        ? root.SectorComparisonModule.renderStrategySectorCardHtml(sym, runtime.dailyBars || [], null)
        : ''}

      <!-- Section C: Historical Prediction Hit/Miss Ledger -->
      <section class="ls-section-card">
        <div class="ls-card-head">
          <h3>历史预测逐条复盘列表（命中 / 失败台账）</h3>
          <span class="ls-tiny">当前筛选共 <b>${filtered.length}</b> 条（命中 <span class="up">${fHit}</span> / 部分 <span style="color:#fca311;">${fPart}</span> / 失败 <span style="color:#c4b5fd;">${fMiss}</span> / 待验 ${fPend}，上涨率 <b>${fUpRate}%</b>）${isAll ? ' · 全市场仅展示最近 600 条' : ''}</span>
        </div>
        <div class="se-filter-bar">
          <div class="ls-radar-tabs">
            <button type="button" class="ls-mini-tab ${runtime.filterOutcome === 'all' ? 'active' : ''}" onclick="window.StrategyEvalModule.setOutcomeFilter('all')">全部</button>
            <button type="button" class="ls-mini-tab ${runtime.filterOutcome === 'hit' ? 'active' : ''}" onclick="window.StrategyEvalModule.setOutcomeFilter('hit')">✓ 仅看命中</button>
            <button type="button" class="ls-mini-tab ${runtime.filterOutcome === 'partial' ? 'active' : ''}" onclick="window.StrategyEvalModule.setOutcomeFilter('partial')">◐ 部分命中</button>
            <button type="button" class="ls-mini-tab ${runtime.filterOutcome === 'miss' ? 'active' : ''}" onclick="window.StrategyEvalModule.setOutcomeFilter('miss')">✗ 仅看失败</button>
            <button type="button" class="ls-mini-tab ${runtime.filterOutcome === 'pending' ? 'active' : ''}" onclick="window.StrategyEvalModule.setOutcomeFilter('pending')">⏳ 待验证</button>
          </div>
          <div class="se-selects">
            <select onchange="window.StrategyEvalModule.setStrategyFilter(this.value)">${stratOpts}</select>
            <select onchange="window.StrategyEvalModule.setRegimeFilter(this.value)">
              <option value="all" ${runtime.filterRegime === 'all' ? 'selected' : ''}>全部行情</option>
              <option value="bull" ${runtime.filterRegime === 'bull' ? 'selected' : ''}>上升趋势</option>
              <option value="sideways" ${runtime.filterRegime === 'sideways' ? 'selected' : ''}>震荡行情</option>
              <option value="bear" ${runtime.filterRegime === 'bear' ? 'selected' : ''}>下跌趋势</option>
              <option value="high_vol" ${runtime.filterRegime === 'high_vol' ? 'selected' : ''}>高波动</option>
              <option value="low_pos" ${runtime.filterRegime === 'low_pos' ? 'selected' : ''}>低位区</option>
              <option value="high_pos" ${runtime.filterRegime === 'high_pos' ? 'selected' : ''}>高位区</option>
            </select>
            ${isAll ? `<input id="seSymbolFilter" type="text" placeholder="筛选代码..." value="${escapeHtml(runtime.filterSymbol)}" oninput="window.StrategyEvalModule.setSymbolFilter(this.value)">` : ''}
            <select onchange="window.StrategyEvalModule.setSortBy(this.value)">
              <option value="date" ${runtime.sortBy === 'date' ? 'selected' : ''}>最新日期</option>
              <option value="gain" ${runtime.sortBy === 'gain' ? 'selected' : ''}>收益最高</option>
              <option value="loss" ${runtime.sortBy === 'loss' ? 'selected' : ''}>亏损最大(查败因)</option>
            </select>
          </div>
        </div>
        <div class="ls-table-wrap se-ledger-scroll">
          <table class="ls-table">
            <thead>
              <tr>
                <th>#</th>
                ${isAll ? '<th>标的</th>' : ''}
                <th>策略</th>
                <th>信号日</th>
                <th>当时行情</th>
                <th>信号价/低点</th>
                <th>4日收益</th>
                <th>盘中最高</th>
                <th>低点防守</th>
                <th>结果</th>
                <th>复盘归因</th>
              </tr>
            </thead>
            <tbody>${predRows}</tbody>
          </table>
        </div>
        ${hasMore ? `<div class="se-load-more"><button type="button" class="btn btn-sm btn-outline" onclick="window.StrategyEvalModule.loadMore()">加载更多（剩余 ${filtered.length - shown.length} 条）</button></div>` : ''}
      </section>
    `;
  }

  function setScope(scope) {
    runtime.scope = scope === 'all75' ? 'all75' : 'symbol';
    runtime.visibleLimit = 50;
    renderPage();
  }
  function setRegimeDim(dim) {
    runtime.regimeDim = dim;
    renderPage();
  }
  function toggleStrategyFilter(sid) {
    runtime.filterStrategy = runtime.filterStrategy === sid ? 'all' : sid;
    runtime.visibleLimit = 50;
    renderPage();
  }
  function setStrategyFilter(sid) {
    runtime.filterStrategy = sid;
    runtime.visibleLimit = 50;
    renderPage();
  }
  function setOutcomeFilter(out) {
    runtime.filterOutcome = out;
    runtime.visibleLimit = 50;
    renderPage();
  }
  function setRegimeFilter(reg) {
    runtime.filterRegime = reg;
    runtime.visibleLimit = 50;
    renderPage();
  }
  function setSymbolFilter(val) {
    runtime.filterSymbol = val || '';
    runtime.visibleLimit = 50;
    renderPage();
    if (typeof document !== 'undefined') {
      const inp = document.getElementById('seSymbolFilter');
      if (inp) {
        inp.focus();
        const len = inp.value.length;
        try { inp.setSelectionRange(len, len); } catch (_) {}
      }
    }
  }
  function setSortBy(s) {
    runtime.sortBy = s;
    renderPage();
  }
  function loadMore() {
    runtime.visibleLimit += 80;
    renderPage();
  }
  function jumpToSymbol(sym) {
    runtime.scope = 'symbol';
    runtime.filterSymbol = '';
    runtime.visibleLimit = 50;
    if (typeof root.onSelectSymbol === 'function') {
      root.onSelectSymbol(sym);
    }
    const page = document.getElementById('tabEval');
    if (page) page.scrollTop = 0;
  }

  const api = {
    STRATEGIES,
    classifyRegimes,
    evaluateAllStrategiesForSymbol,
    initRemoteReport,
    onSymbolDataLoaded,
    setActiveSymbol,
    ensureSymbolSynced,
    renderPage,
    setScope,
    setRegimeDim,
    toggleStrategyFilter,
    setStrategyFilter,
    setOutcomeFilter,
    setRegimeFilter,
    setSymbolFilter,
    setSortBy,
    loadMore,
    jumpToSymbol,
  };

  root.StrategyEvalModule = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
