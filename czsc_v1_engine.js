/* ============================================================
 * CZSC V1 几何底座引擎（无未来函数，严格对齐 czsc/py/analyze.py）
 * 支持：包含处理开关、老笔(7K)/新笔(6K)/灵敏笔(5K)、分型强弱过滤
 * 导出：window.CzscV1Module / module.exports (Node 单测与双端一致校验)
 * ============================================================ */
(function (root) {
  'use strict';

  const V1_PRESETS = [
    {
      id: 'v1_old_7k',
      label: 'V1a·老笔7K',
      name: 'V1a 经典老笔 (7K)',
      description: '开启K线包含处理，笔最小长度7根无包含K线（抗噪更强但确认更慢）。',
      config: { enableInclude: true, minBiLen: 7, fxStrength: 'all' },
    },
    {
      id: 'v1_new_6k',
      label: 'V1b·新笔6K',
      name: 'V1b 标准新笔 (6K)',
      description: '开启K线包含处理，笔最小长度6根无包含K线（CZSC默认标准新笔）。',
      config: { enableInclude: true, minBiLen: 6, fxStrength: 'all' },
    },
    {
      id: 'v1_strong_fx',
      label: 'V1c·强分型',
      name: 'V1c 强分型新笔 (6K)',
      description: '标准新笔6K基础上仅保留“中/强”分型确认信号（底分型k3收盘高于k2高点）。',
      config: { enableInclude: true, minBiLen: 6, fxStrength: 'medium_or_strong' },
    },
    {
      id: 'v1_raw_no_inc',
      label: 'V1d·无包含',
      name: 'V1d 无包含对照 (6K)',
      description: '关闭包含关系处理的消融对照组，检验“去包含”是否降低笔破坏与假信号。',
      config: { enableInclude: false, minBiLen: 6, fxStrength: 'all' },
    },
  ];

  function jsRound(v, digits = 0) {
    if (!Number.isFinite(v)) return 0;
    const f = Math.pow(10, digits);
    const r = Math.floor(v * f + 0.5) / f;
    return digits > 0 ? r : Math.trunc(r);
  }
  function round1(v) { return jsRound(v, 1); }
  function round2(v) { return jsRound(v, 2); }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtDate(b) {
    if (!b) return '--';
    if (typeof b.date === 'string' && b.date.length >= 10) return b.date.slice(0, 10);
    const t = b.time;
    if (typeof t === 'string') return t.slice(0, 10);
    const d = new Date(Number(t) * 1000);
    if (isNaN(d.getTime())) return '--';
    return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
  }

  function currencySymbol(sym) {
    return /\.(SS|SZ)$/i.test(String(sym || '')) ? '¥' : '$';
  }

  function pctStr(v, digits = 2, signed = true) {
    if (v == null || !Number.isFinite(Number(v))) return '--';
    const n = Number(v);
    const p = signed && n > 0 ? '+' : '';
    return `${p}${n.toFixed(digits)}%`;
  }

  // ── Pure Causal CZSC V1 Algorithm (Parity with Python) ─────

  function newBarFromRaw(bar, rawIdx) {
    const dt = fmtDate(bar);
    return {
      id: rawIdx,
      raw_idx: rawIdx,
      time: bar.time,
      date: dt,
      open: Number(bar.open),
      close: Number(bar.close),
      high: Number(bar.high),
      low: Number(bar.low),
      volume: Number(bar.volume || 0),
      elements: [bar],
    };
  }

  function removeInclude(k1, k2, k3, rawIdx, enableInclude = true) {
    if (!enableInclude) {
      return { hasInc: false, bar: newBarFromRaw(k3, rawIdx) };
    }
    let direction;
    if (k1.high < k2.high) direction = 'up';
    else if (k1.high > k2.high) direction = 'down';
    else return { hasInc: false, bar: newBarFromRaw(k3, rawIdx) };

    const isInc = (k2.high <= k3.high && k2.low >= k3.low) || (k2.high >= k3.high && k2.low <= k3.low);
    if (!isInc) return { hasInc: false, bar: newBarFromRaw(k3, rawIdx) };

    let high, low, dtTime, dtDate, chosenIdx;
    if (direction === 'up') {
      high = Math.max(k2.high, k3.high);
      low = Math.max(k2.low, k3.low);
      if (k2.high > k3.high) {
        dtTime = k2.time; dtDate = k2.date; chosenIdx = k2.raw_idx;
      } else {
        dtTime = k3.time; dtDate = fmtDate(k3); chosenIdx = rawIdx;
      }
    } else {
      high = Math.min(k2.high, k3.high);
      low = Math.min(k2.low, k3.low);
      if (k2.low < k3.low) {
        dtTime = k2.time; dtDate = k2.date; chosenIdx = k2.raw_idx;
      } else {
        dtTime = k3.time; dtDate = fmtDate(k3); chosenIdx = rawIdx;
      }
    }

    const open_ = k3.open > k3.close ? high : low;
    const close_ = k3.open > k3.close ? low : high;
    const vol = Number(k2.volume || 0) + Number(k3.volume || 0);
    const elems = k2.elements.slice(0, 100).filter(x => x.time !== k3.time).concat([k3]);

    return {
      hasInc: true,
      bar: {
        id: k2.id,
        raw_idx: chosenIdx,
        time: dtTime,
        date: dtDate,
        open: open_,
        close: close_,
        high,
        low,
        volume: vol,
        elements: elems,
      },
    };
  }

  function checkFx(k1, k2, k3) {
    let mark = null;
    let fxPrice = null;
    if (k1.high < k2.high && k2.high > k3.high && k1.low < k2.low && k2.low > k3.low) {
      mark = 'G'; fxPrice = k2.high;
    } else if (k1.low > k2.low && k2.low < k3.low && k1.high > k2.high && k2.high < k3.high) {
      mark = 'D'; fxPrice = k2.low;
    }
    if (!mark) return null;

    let powerStr = '弱';
    if (mark === 'D') {
      if (k3.close > k1.high) powerStr = '强';
      else if (k3.close > k2.high) powerStr = '中';
    } else {
      if (k3.close < k1.low) powerStr = '强';
      else if (k3.close < k2.low) powerStr = '中';
    }
    const zd = Math.max(k1.low, k2.low, k3.low);
    const zg = Math.min(k1.high, k2.high, k3.high);

    return {
      time: k2.time,
      date: k2.date,
      raw_idx: k2.raw_idx,
      mark,
      high: k2.high,
      low: k2.low,
      fx: fxPrice,
      power_str: powerStr,
      has_zs: zg >= zd,
      elements: [k1, k2, k3],
    };
  }

  function checkFxs(bars) {
    const fxs = [];
    for (let i = 1; i < bars.length - 1; i++) {
      const fx = checkFx(bars[i - 1], bars[i], bars[i + 1]);
      if (fx) {
        if (fxs.length >= 2 && fx.mark === fxs[fxs.length - 1].mark) continue;
        fxs.push(fx);
      }
    }
    return fxs;
  }

  function computeBiSnr(barsA) {
    const raws = [];
    for (let i = 1; i < barsA.length - 1; i++) {
      const es = barsA[i].elements || [];
      for (let j = 0; j < es.length; j++) raws.push(es[j]);
    }
    if (!raws.length) return 0;
    const totalChange = Math.abs(Number(raws[raws.length - 1].close) - Number(raws[0].open));
    let diffAbs = 0;
    for (let i = 0; i < raws.length; i++) diffAbs += Math.abs(Number(raws[i].close) - Number(raws[i].open));
    return diffAbs > 0 ? Math.round((totalChange / diffAbs) * 10000) / 10000 : 0;
  }

  function checkBi(bars, minBiLen = 6) {
    const fxs = checkFxs(bars);
    if (fxs.length < 2) return { bi: null, barsB: bars };

    const fxA = fxs[0];
    let direction;
    let fxB = null;
    if (fxA.mark === 'D') {
      direction = 'up';
      let bestHigh = -Infinity;
      for (let i = 0; i < fxs.length; i++) {
        const x = fxs[i];
        if (x.mark === 'G' && x.time > fxA.time && x.fx > fxA.fx && x.high > bestHigh) {
          bestHigh = x.high;
          fxB = x;
        }
      }
    } else {
      direction = 'down';
      let bestLow = Infinity;
      for (let i = 0; i < fxs.length; i++) {
        const x = fxs[i];
        if (x.mark === 'D' && x.time > fxA.time && x.fx < fxA.fx && x.low < bestLow) {
          bestLow = x.low;
          fxB = x;
        }
      }
    }
    if (!fxB) return { bi: null, barsB: bars };

    const startT = fxA.elements[0].time;
    const endT = fxB.elements[2].time;
    const barsA = bars.filter(x => x.time >= startT && x.time <= endT);
    const barsB = bars.filter(x => x.time >= fxB.elements[0].time);

    const abInc = (fxA.high > fxB.high && fxA.low < fxB.low) || (fxA.high < fxB.high && fxA.low > fxB.low);
    if (!abInc && barsA.length >= minBiLen) {
      return {
        bi: {
          fx_a: fxA,
          fx_b: fxB,
          direction,
          start_time: fxA.time,
          end_time: fxB.time,
          start_dt: fxA.date,
          end_dt: fxB.date,
          start_v: fxA.fx,
          end_v: fxB.fx,
          high: Math.max(fxA.high, fxB.high),
          low: Math.min(fxA.low, fxB.low),
          length: barsA.length,
          snr: computeBiSnr(barsA),
          bars: barsA,
        },
        barsB,
      };
    }
    return { bi: null, barsB: bars };
  }

  function fxPassesFilter(powerStr, fxStrength) {
    if (fxStrength === 'strong_only') return powerStr === '强';
    if (fxStrength === 'medium_or_strong') return powerStr === '中' || powerStr === '强';
    return true;
  }

  function analyzeCzscV1(bars, rawConfig) {
    const cfg = {
      enableInclude: true,
      minBiLen: 6,
      fxStrength: 'all',
      ...(rawConfig || {}),
    };
    const enableInc = !!cfg.enableInclude;
    const minBiLen = Math.max(4, Math.trunc(Number(cfg.minBiLen) || 6));
    const fxStrength = String(cfg.fxStrength || 'all');

    let barsUbi = [];
    const biList = [];
    const emittedKeys = new Set();
    const signalByKey = new Map();
    const signals = [];

    for (let i = 0; i < (bars || []).length; i++) {
      const bar = bars[i];
      if (barsUbi.length < 2) {
        barsUbi.push(newBarFromRaw(bar, i));
      } else {
        const res = removeInclude(barsUbi[barsUbi.length - 2], barsUbi[barsUbi.length - 1], bar, i, enableInc);
        if (res.hasInc) barsUbi[barsUbi.length - 1] = res.bar;
        else barsUbi.push(res.bar);
      }

      if (barsUbi.length >= 3) {
        if (!biList.length) {
          const fxs = checkFxs(barsUbi);
          if (fxs.length) {
            let fxA = fxs[0];
            for (let k = 0; k < fxs.length; k++) {
              const fx = fxs[k];
              if (fx.mark !== fxA.mark) continue;
              if ((fxA.mark === 'D' && fx.low <= fxA.low) || (fxA.mark === 'G' && fx.high >= fxA.high)) {
                fxA = fx;
              }
            }
            const t0 = fxA.elements[0].time;
            barsUbi = barsUbi.filter(x => x.time >= t0);
            const r = checkBi(barsUbi, minBiLen);
            if (r.bi) biList.push(r.bi);
            barsUbi = r.barsB;
          }
        } else {
          const r = checkBi(barsUbi, minBiLen);
          barsUbi = r.barsB;
          if (r.bi) biList.push(r.bi);

          const lastBi = biList[biList.length - 1];
          const tail = barsUbi[barsUbi.length - 1];
          if ((lastBi.direction === 'up' && tail.high > lastBi.high) || (lastBi.direction === 'down' && tail.low < lastBi.low)) {
            const brokenKey = `${lastBi.end_time}:${lastBi.direction}`;
            if (signalByKey.has(brokenKey)) signalByKey.get(brokenKey).bi_broken_later = true;
            const anchorT = lastBi.bars[lastBi.bars.length - 2].time;
            barsUbi = lastBi.bars.slice(0, -2).concat(barsUbi.filter(x => x.time >= anchorT));
            biList.pop();
          }
        }
      }

      if (biList.length) {
        const lastBi = biList[biList.length - 1];
        const sigKey = `${lastBi.end_time}:${lastBi.direction}`;
        if (!emittedKeys.has(sigKey)) {
          emittedKeys.add(sigKey);
          const fxPower = lastBi.fx_b.power_str;
          if (fxPassesFilter(fxPower, fxStrength)) {
            const isBuy = lastBi.direction === 'down';
            const sig = {
              confirm_idx: i,
              confirm_time: bar.time,
              confirm_date: fmtDate(bar),
              confirm_close: round2(Number(bar.close)),
              peak_idx: lastBi.fx_b.raw_idx,
              peak_time: lastBi.end_time,
              peak_date: lastBi.end_dt,
              peak_price: round2(lastBi.end_v),
              lag_bars: i - lastBi.fx_b.raw_idx,
              direction: isBuy ? 'buy' : 'sell',
              fx_power: fxPower,
              fx_has_zs: !!lastBi.fx_b.has_zs,
              bi_len: lastBi.length,
              bi_snr: lastBi.snr,
              bi_broken_later: false,
            };
            signals.push(sig);
            signalByKey.set(sigKey, sig);
          }
        }
      }
    }

    let ubi = null;
    if (biList.length && barsUbi.length) {
      const lastBi = biList[biList.length - 1];
      const rawUbi = [];
      barsUbi.forEach(nb => (nb.elements || []).forEach(e => rawUbi.push(e)));
      if (rawUbi.length) {
        if (lastBi.direction === 'down') {
          let ext = rawUbi[0];
          rawUbi.forEach(x => { if (x.high > ext.high) ext = x; });
          ubi = { direction: 'up', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: fmtDate(ext), end_v: ext.high };
        } else {
          let ext = rawUbi[0];
          rawUbi.forEach(x => { if (x.low < ext.low) ext = x; });
          ubi = { direction: 'down', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: fmtDate(ext), end_v: ext.low };
        }
      }
    }

    const cleanBis = biList.map(b => ({
      start_dt: b.start_dt,
      end_dt: b.end_dt,
      start_time: b.start_time,
      end_time: b.end_time,
      direction: b.direction,
      start_v: round2(b.start_v),
      end_v: round2(b.end_v),
      high: round2(b.high),
      low: round2(b.low),
      length: b.length,
      snr: b.snr,
      fx_b_power: b.fx_b.power_str,
    }));

    const buys = signals.filter(s => s.direction === 'buy').length;
    const sells = signals.filter(s => s.direction === 'sell').length;
    const avgLag = signals.length ? round2(signals.reduce((a, b) => a + b.lag_bars, 0) / signals.length) : 0;
    const brokenCnt = signals.filter(s => s.bi_broken_later).length;
    const breakRate = signals.length ? round1((brokenCnt / signals.length) * 100) : 0;

    return {
      config: { enableInclude: enableInc, minBiLen, fxStrength },
      bis: cleanBis,
      ubi,
      signals,
      summary: {
        biCount: cleanBis.length,
        buyCount: buys,
        sellCount: sells,
        avgLagBars: avgLag,
        biBreakRate: breakRate,
      },
    };
  }

  function runV1Backtest(bars, signals, btConfig) {
    const {
      initialCapital = 100000,
      commissionRate = 0.001,
      direction = 'long_only',
    } = btConfig || {};
    if (!bars || bars.length < 2) return { error: '数据不足，无法回测' };

    const sigMap = new Map();
    (signals || []).forEach(s => {
      sigMap.set(Number(s.confirm_time), s.direction === 'buy' ? 1 : -1);
    });

    const applyDir = pos => {
      if (direction === 'long_only') return pos > 0 ? 1 : 0;
      if (direction === 'short_only') return pos < 0 ? -1 : 0;
      return pos;
    };

    let cash = initialCapital;
    let shares = 0;
    let pos = 0;
    const trades = [];
    const equity = [];

    for (let i = 0; i < bars.length; i++) {
      const b = bars[i];
      const price = Number(b.close);
      const raw = sigMap.get(Number(b.time));
      const target = raw !== undefined ? applyDir(raw) : pos;

      if (target !== pos) {
        if (pos !== 0) {
          const rev = shares * price;
          const fee = Math.abs(rev) * commissionRate;
          cash += rev - fee;
          const t = trades[trades.length - 1];
          if (t && t.status === 'open') {
            t.exitTime = b.time;
            t.exitPrice = price;
            t.profit = t.type === 'long'
              ? shares * (price - t.entryPrice) - (t.entryFee + fee)
              : Math.abs(shares) * (t.entryPrice - price) - (t.entryFee + fee);
            t.profitPct = t.entryCash > 0 ? t.profit / t.entryCash : 0;
            t.status = 'closed';
          }
        }
        if (target !== 0) {
          const fee = cash * commissionRate;
          const avail = cash - fee;
          shares = target > 0 ? avail / price : -(avail / price);
          cash -= shares * price;
          trades.push({
            type: target > 0 ? 'long' : 'short',
            entryTime: b.time,
            entryPrice: price,
            entryFee: fee,
            entryCash: avail,
            status: 'open',
          });
        } else {
          shares = 0;
        }
        pos = target;
      }
      equity.push({ time: b.time, value: cash + shares * price });
    }

    const closed = trades.filter(t => t.status === 'closed');
    const finalCap = equity[equity.length - 1].value;
    const cumReturn = finalCap / initialCapital - 1;
    const days = Math.max(1, (Number(bars[bars.length - 1].time) - Number(bars[0].time)) / 86400);
    const years = days / 365.25;
    const cagr = years > 0 && finalCap > 0 ? Math.pow(finalCap / initialCapital, 1 / years) - 1 : 0;

    let peak = equity[0].value, mdd = 0, mddStartIdx = 0, mddEndIdx = 0, tempPeak = 0;
    for (let i = 0; i < equity.length; i++) {
      if (equity[i].value > peak) { peak = equity[i].value; tempPeak = i; }
      const dd = peak > 0 ? (equity[i].value - peak) / peak : 0;
      if (dd < mdd) { mdd = dd; mddStartIdx = tempPeak; mddEndIdx = i; }
    }

    const dailyRets = [];
    for (let i = 1; i < equity.length; i++) {
      if (equity[i - 1].value > 0) dailyRets.push((equity[i].value - equity[i - 1].value) / equity[i - 1].value);
    }
    const meanR = dailyRets.length ? dailyRets.reduce((a, b) => a + b, 0) / dailyRets.length : 0;
    const stdR = dailyRets.length ? Math.sqrt(dailyRets.reduce((s, r) => s + (r - meanR) ** 2, 0) / dailyRets.length) : 0;
    const sharpe = stdR > 0 ? (meanR / stdR) * Math.sqrt(252) : 0;

    const wins = closed.filter(t => t.profit > 0);
    const losses = closed.filter(t => t.profit <= 0);
    const winRate = closed.length ? wins.length / closed.length : 0;
    const grossP = wins.reduce((s, t) => s + t.profit, 0);
    const grossL = Math.abs(losses.reduce((s, t) => s + t.profit, 0));
    const profitFactor = grossL > 0 ? grossP / grossL : (grossP > 0 ? 99 : 0);

    return {
      cumReturn,
      cagr,
      mdd,
      mddStartDate: equity[mddStartIdx].time,
      mddEndDate: equity[mddEndIdx].time,
      sharpe,
      winRate,
      profitFactor,
      totalTrades: closed.length,
      initialCapital,
      finalCapital: finalCap,
      trades: closed,
      equity,
    };
  }

  function getChartOverlayData(bars, rawConfig) {
    if (runtime.activeStage === 'v6' && root.CzscV6Module && typeof root.CzscV6Module.getChartOverlayData === 'function') {
      return root.CzscV6Module.getChartOverlayData(bars);
    }
    if (runtime.activeStage === 'v5' && root.CzscV5Module && typeof root.CzscV5Module.getChartOverlayData === 'function') {
      return root.CzscV5Module.getChartOverlayData(bars);
    }
    if (runtime.activeStage === 'v4' && root.CzscV4Module && typeof root.CzscV4Module.getChartOverlayData === 'function') {
      return root.CzscV4Module.getChartOverlayData(bars);
    }
    if (runtime.activeStage === 'v3' && root.CzscV3Module && typeof root.CzscV3Module.getChartOverlayData === 'function') {
      return root.CzscV3Module.getChartOverlayData(bars);
    }
    if (runtime.activeStage === 'v2' && root.CzscV2Module && typeof root.CzscV2Module.getChartOverlayData === 'function') {
      return root.CzscV2Module.getChartOverlayData(bars);
    }
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], markers: [], result: null };
    const cfg = rawConfig || runtime.activeConfig;
    const res = analyzeCzscV1(bars, cfg);

    const biPtsMap = new Map();
    res.bis.forEach(b => {
      if (b.start_time != null && Number.isFinite(b.start_v)) biPtsMap.set(Number(b.start_time), b.start_v);
      if (b.end_time != null && Number.isFinite(b.end_v)) biPtsMap.set(Number(b.end_time), b.end_v);
    });
    const biPoints = Array.from(biPtsMap.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([time, value]) => ({ time, value }));

    const ubiPoints = [];
    if (res.ubi && res.ubi.start_time != null && res.ubi.end_time != null && res.ubi.end_time > res.ubi.start_time) {
      ubiPoints.push({ time: Number(res.ubi.start_time), value: Number(res.ubi.start_v) });
      ubiPoints.push({ time: Number(res.ubi.end_time), value: Number(res.ubi.end_v) });
    }

    const markers = res.signals.map(s => {
      const isBuy = s.direction === 'buy';
      return {
        time: Number(s.confirm_time),
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: isBuy ? '#00FFD1' : '#FF5E5E',
        shape: isBuy ? 'arrowUp' : 'arrowDown',
        text: `${isBuy ? 'B' : 'S'}(${s.fx_power})`,
        size: 1,
      };
    });

    return { biPoints, ubiPoints, markers, result: res };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    symbol: 'AAPL',
    bars: [],
    cacheDaily: {},
    benchmark: null,
    activeStage: 'v1',
    activePresetId: 'v1_new_6k',
    activeConfig: { enableInclude: true, minBiLen: 6, fxStrength: 'all' },
    loading: false,
  };

  function getActiveLabel() {
    if (runtime.activeStage === 'v6' && root.CzscV6Module && typeof root.CzscV6Module.getActiveLabel === 'function') {
      return root.CzscV6Module.getActiveLabel();
    }
    if (runtime.activeStage === 'v5' && root.CzscV5Module && typeof root.CzscV5Module.getActiveLabel === 'function') {
      return root.CzscV5Module.getActiveLabel();
    }
    if (runtime.activeStage === 'v4' && root.CzscV4Module && typeof root.CzscV4Module.getActiveLabel === 'function') {
      return root.CzscV4Module.getActiveLabel();
    }
    if (runtime.activeStage === 'v3' && root.CzscV3Module && typeof root.CzscV3Module.getActiveLabel === 'function') {
      return root.CzscV3Module.getActiveLabel();
    }
    if (runtime.activeStage === 'v2' && root.CzscV2Module && typeof root.CzscV2Module.getActiveLabel === 'function') {
      return root.CzscV2Module.getActiveLabel();
    }
    const p = V1_PRESETS.find(x => x.id === runtime.activePresetId);
    if (p) return p.label;
    return `${runtime.activeConfig.enableInclude ? '含处理' : '无包含'}·${runtime.activeConfig.minBiLen}K`;
  }

  function updateSidebarVerBadge() {
    if (typeof document === 'undefined') return;
    const el = document.getElementById('chanlunVerBadge');
    if (el) el.textContent = getActiveLabel();
  }

  function buildSymbolSelectHtml(activeSym) {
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
    return `<select id="czscSymbolSelect" class="ls-sym-select" onchange="if(typeof onSelectSymbol==='function') onSelectSymbol(this.value);" title="切换缠论研究标的">${opts}</select>`;
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v1');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v1_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        if (tab && tab.style.display !== 'none') renderPage();
      }
    } catch (_) {}
    updateSidebarVerBadge();
  }

  function setActiveSymbol(sym) {
    if (!sym) return;
    runtime.symbol = sym;
    runtime.bars = runtime.cacheDaily[sym] || [];
    runtime.loading = !runtime.bars.length;
    const tab = typeof document !== 'undefined' ? document.getElementById('tabStrategy') : null;
    if (tab && tab.style.display !== 'none') renderPage();
  }

  async function ensureSymbolSynced(sym) {
    const target = sym || root.currentSymbol || runtime.symbol || 'AAPL';
    if (runtime.symbol !== target) setActiveSymbol(target);
    else renderPage();

    if (!runtime.bars.length && typeof root.fetchPriceData === 'function') {
      runtime.loading = true;
      renderPage();
      try {
        const d = await root.fetchPriceData(target, '1d');
        if (runtime.symbol !== target) return;
        runtime.loading = false;
        if (Array.isArray(d) && d.length > 0) {
          runtime.cacheDaily[target] = d;
          runtime.bars = d;
        }
      } catch (_) {
        if (runtime.symbol !== target) return;
        runtime.loading = false;
      }
      const tab = typeof document !== 'undefined' ? document.getElementById('tabStrategy') : null;
      if (tab && tab.style.display !== 'none') renderPage();
    }
  }

  async function onSymbolDataLoaded(sym, tf, data) {
    const activeSym = root.currentSymbol || sym;
    if (sym && activeSym && sym !== activeSym) return;
    runtime.symbol = sym;
    runtime.loading = false;
    if (tf === '1d' && Array.isArray(data) && data.length > 0) {
      runtime.cacheDaily[sym] = data;
      runtime.bars = data;
    } else if (runtime.cacheDaily[sym] && runtime.cacheDaily[sym].length > 0) {
      runtime.bars = runtime.cacheDaily[sym];
    } else if (!Array.isArray(data) || !data.length) {
      runtime.bars = [];
    }
    const tab = typeof document !== 'undefined' ? document.getElementById('tabStrategy') : null;
    if (tab && tab.style.display !== 'none') renderPage();
  }

  function syncFormFromConfig() {
    if (typeof document === 'undefined') return;
    const inc = document.getElementById('s-inclusion');
    const bt = document.getElementById('s-bi-type');
    const fx = document.getElementById('s-fx-power');
    if (inc) inc.value = runtime.activeConfig.enableInclude ? '1' : '0';
    if (bt) {
      bt.value = runtime.activeConfig.minBiLen >= 7 ? 'old' : (runtime.activeConfig.minBiLen <= 5 ? 'loose' : 'new');
    }
    if (fx) fx.value = runtime.activeConfig.fxStrength || 'all';
    updateSidebarVerBadge();
  }

  function readConfigFromForm() {
    const inc = document.getElementById('s-inclusion');
    const bt = document.getElementById('s-bi-type');
    const fx = document.getElementById('s-fx-power');
    const minBiLen = bt && bt.value === 'old' ? 7 : (bt && bt.value === 'loose' ? 5 : 6);
    const enableInclude = inc ? inc.value === '1' : true;
    const fxStrength = fx ? fx.value : 'all';

    // Match preset id if exact
    const matched = V1_PRESETS.find(p =>
      p.config.enableInclude === enableInclude &&
      p.config.minBiLen === minBiLen &&
      p.config.fxStrength === fxStrength
    );
    runtime.activePresetId = matched ? matched.id : 'custom';
    runtime.activeConfig = { enableInclude, minBiLen, fxStrength };
    updateSidebarVerBadge();
    return runtime.activeConfig;
  }

  function selectPreset(presetId) {
    const preset = V1_PRESETS.find(p => p.id === presetId);
    if (!preset) return;
    runtime.activePresetId = preset.id;
    runtime.activeConfig = { ...preset.config };
    syncFormFromConfig();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(runtime.symbol, root.currentTF || '1d');
    }
    renderPage();
  }

  function runFromForm() {
    readConfigFromForm();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(runtime.symbol, root.currentTF || '1d');
    }
    renderPage();
  }

  function syncStageParamVisibility() {
    if (typeof document === 'undefined') return;
    const hideV1 = runtime.activeStage !== 'v1';
    document.querySelectorAll('.czsc-v1-param').forEach(el => {
      el.classList.toggle('czsc-v1-hidden', hideV1);
    });
  }

  function selectStage(stage) {
    if (!['v1', 'v2', 'v3', 'v4', 'v5', 'v6'].includes(stage)) return;
    runtime.activeStage = stage;
    syncStageParamVisibility();
    updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(runtime.symbol, root.currentTF || '1d');
    }
    renderPage();
  }

  function buildStageTabsHtml() {
    const el = document.getElementById('czscStageTabs');
    if (!el) return;
    el.innerHTML = `
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v1' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v1')">V1 几何</button>
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v2' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v2')">V2 笔结束</button>
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v3' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v3')">V3 中枢买卖</button>
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v4' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v4')">V4 动力学</button>
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v5' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v5')">V5 多级别</button>
      <button type="button" class="czsc-stage-tab ${runtime.activeStage === 'v6' ? 'active' : ''}" onclick="window.CzscV1Module.selectStage('v6')">V6 积木风控</button>
    `;
    syncStageParamVisibility();
  }

  function buildHeaderBar(sym) {
    buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V1_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activePresetId === p.id ? 'active' : ''}" onclick="window.CzscV1Module.selectPreset('${p.id}')" title="${escapeHtml(p.description)}">${escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildBenchmarkHtml() {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.versions)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v1_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const rows = bm.versions.map(v => `
      <tr class="ls-row-click ${runtime.activePresetId === v.id ? 'is-current' : ''}" onclick="window.CzscV1Module.selectPreset('${escapeHtml(v.id)}')">
        <td><b>${escapeHtml(v.name)}</b></td>
        <td>${v.buy_count} / ${v.sell_count}</td>
        <td>${v.avg_lag_bars}K</td>
        <td class="${v.bi_break_rate > 15 ? 'down' : ''}">${v.bi_break_rate}%</td>
        <td class="${v.fwd5_edge >= 0 ? 'up' : 'down'}">${v.fwd5_up_rate}% <span class="ls-tiny">(${pctStr(v.fwd5_edge, 1)})</span></td>
        <td class="${v.fwd10_edge >= 0 ? 'up' : 'down'}">${v.fwd10_up_rate}% <span class="ls-tiny">(${pctStr(v.fwd10_edge, 1)})</span></td>
        <td>${v.win_rate}% <span class="ls-tiny">(n=${v.trades})</span></td>
        <td>${v.profit_factor}</td>
        <td class="${v.median_cagr >= 0 ? 'up' : 'down'}">${pctStr(v.median_cagr, 2)}</td>
        <td class="down">${pctStr(v.median_mdd, 2)}</td>
        <td>${v.median_sharpe}</td>
      </tr>
    `).join('');

    return `
      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>全市场 ${bm.total_symbols} 标的 · V1 四个理论版本对比（零未来函数）</h3>
          <span class="ls-tiny">基准5日上涨 <b>${base.fwd5_up_rate}%</b> · 基准10日上涨 <b>${base.fwd10_up_rate}%</b> · 手续费 0.1% · 点击行切换版本</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>版本</th><th>买/卖</th><th>滞后</th><th>破位率</th><th>5日(超额)</th><th>10日(超额)</th><th>胜率(笔)</th><th>盈亏比</th><th>中位年化</th><th>中位回撤</th><th>夏普</th></tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderPage() {
    if (runtime.activeStage === 'v6' && root.CzscV6Module && typeof root.CzscV6Module.renderV6Page === 'function') {
      root.CzscV6Module.renderV6Page();
      return;
    }
    if (runtime.activeStage === 'v5' && root.CzscV5Module && typeof root.CzscV5Module.renderV5Page === 'function') {
      root.CzscV5Module.renderV5Page();
      return;
    }
    if (runtime.activeStage === 'v4' && root.CzscV4Module && typeof root.CzscV4Module.renderV4Page === 'function') {
      root.CzscV4Module.renderV4Page();
      return;
    }
    if (runtime.activeStage === 'v3' && root.CzscV3Module && typeof root.CzscV3Module.renderV3Page === 'function') {
      root.CzscV3Module.renderV3Page();
      return;
    }
    if (runtime.activeStage === 'v2' && root.CzscV2Module && typeof root.CzscV2Module.renderV2Page === 'function') {
      root.CzscV2Module.renderV2Page();
      return;
    }
    const resPanel = document.getElementById('backtestResults');
    if (!resPanel) return;
    const sym = runtime.symbol || root.currentSymbol || 'AAPL';
    buildHeaderBar(sym);

    const bars = runtime.bars || [];
    if (!bars.length) {
      resPanel.innerHTML = `
        <div class="sr-empty">
          <div>${runtime.loading ? `正在加载 ${escapeHtml(sym)} 日线数据...` : `${escapeHtml(sym)} 暂无可用日线数据（请等待 data-sync 同步）。`}</div>
        </div>
        ${buildBenchmarkHtml()}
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
    const direction = document.getElementById('bt-direction')?.value || 'long_only';
    const btCfg = { initialCapital: capital, commissionRate: commission, direction };

    const activeRes = analyzeCzscV1(workBars, runtime.activeConfig);
    const activeBt = runV1Backtest(workBars, activeRes.signals, btCfg);

    const cmpRows = V1_PRESETS.map(p => {
      const r = analyzeCzscV1(workBars, p.config);
      const bt = runV1Backtest(workBars, r.signals, btCfg);
      const isCur = runtime.activePresetId === p.id;
      return `
        <tr class="ls-row-click ${isCur ? 'is-current' : ''}" onclick="window.CzscV1Module.selectPreset('${p.id}')">
          <td><b>${escapeHtml(p.label)}</b></td>
          <td>${r.summary.biCount}</td>
          <td>${r.summary.buyCount} / ${r.summary.sellCount}</td>
          <td>${r.summary.avgLagBars}K</td>
          <td class="${r.summary.biBreakRate > 15 ? 'down' : ''}">${r.summary.biBreakRate}%</td>
          <td>${round1(bt.winRate * 100)}% <span class="ls-tiny">(${bt.totalTrades})</span></td>
          <td class="${bt.cumReturn >= 0 ? 'up' : 'down'}">${pctStr(bt.cumReturn * 100, 2)}</td>
          <td class="down">${pctStr(bt.mdd * 100, 2)}</td>
          <td>${round2(bt.sharpe)}</td>
          <td>${round2(bt.profitFactor)}</td>
        </tr>
      `;
    }).join('');

    const recentSigs = activeRes.signals.slice().reverse().slice(0, 18);
    const sigRows = recentSigs.length
      ? recentSigs.map(s => {
          const isBuy = s.direction === 'buy';
          const fxCls = s.fx_power === '强' ? 'strong' : (s.fx_power === '中' ? 'medium' : 'weak');
          return `
            <tr>
              <td><span class="ls-badge ${isBuy ? 'hit' : 'miss'}">${isBuy ? 'B·买入' : 'S·卖出'}</span></td>
              <td>${escapeHtml(s.confirm_date)}</td>
              <td class="ls-tiny">${escapeHtml(s.peak_date)}</td>
              <td>+${s.lag_bars}K</td>
              <td><span class="czsc-fx-tag ${fxCls}">${escapeHtml(s.fx_power)}</span></td>
              <td class="ls-tiny">${s.bi_len}K / ${s.bi_snr}</td>
              <td>${s.confirm_close.toFixed(2)}</td>
              <td>${s.bi_broken_later ? '<span class="czsc-broken-tag">后续破位</span>' : '<span class="up">稳固</span>'}</td>
            </tr>
          `;
        }).join('')
      : '<tr><td colspan="8" class="ls-muted" style="text-align:center;">当前参数下无成笔确认信号。</td></tr>';

    const curDesc = V1_PRESETS.find(p => p.id === runtime.activePresetId)?.description || '自定义参数组合（已按无未来函数收盘确认计算）。';
    const ccy = currencySymbol(sym);

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-microchip"></i> 缠论 V1 几何验证 · ${escapeHtml(sym)} <span class="sr-period">${fmtDate(workBars[0])} ~ ${fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前版本：<b>${escapeHtml(getActiveLabel())}</b> · ${escapeHtml(curDesc)}</div>
      </div>

      <div class="sr-grid">
        <div class="sr-card"><div class="sr-label">累计收益率</div><div class="sr-val ${activeBt.cumReturn >= 0 ? 'up' : 'down'}">${pctStr(activeBt.cumReturn * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">年化 / 夏普</div><div class="sr-val ${activeBt.cagr >= 0 ? 'up' : 'down'}">${pctStr(activeBt.cagr * 100, 1)}</div><div class="ls-tiny">Sharpe ${round2(activeBt.sharpe)}</div></div>
        <div class="sr-card"><div class="sr-label">最大回撤</div><div class="sr-val down">${pctStr(activeBt.mdd * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">胜率 / 盈亏比</div><div class="sr-val">${round1(activeBt.winRate * 100)}%</div><div class="ls-tiny">PF ${round2(activeBt.profitFactor)} · ${activeBt.totalTrades} 笔</div></div>
        <div class="sr-card"><div class="sr-label">笔数 / 确认滞后</div><div class="sr-val">${activeRes.summary.biCount} 笔</div><div class="ls-tiny">平均滞后 ${activeRes.summary.avgLagBars}K · 破位率 ${activeRes.summary.biBreakRate}%</div></div>
      </div>

      <div class="sr-chart-section">
        <div class="sr-chart-header">
          <span class="sr-chart-title"><i class="fas fa-chart-area"></i> 累计资产净值曲线（${escapeHtml(getActiveLabel())} · 零未来函数）</span>
          <span class="sr-capital-info">初始 ${ccy}${Math.round(activeBt.initialCapital).toLocaleString()} → 最终 ${ccy}${Math.round(activeBt.finalCapital).toLocaleString()}</span>
        </div>
        <div id="equityChartContainer" class="equity-chart-box"></div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>当前标的 ${escapeHtml(sym)} · V1 四版本横向对照</h3>
          <span class="ls-tiny">点击任意行切换该版本并同步主 K 线图</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>版本</th><th>笔数</th><th>买 / 卖</th><th>滞后</th><th>笔破坏率</th><th>胜率</th><th>累计收益</th><th>最大回撤</th><th>夏普</th><th>盈亏比</th></tr>
            </thead>
            <tbody>${cmpRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期成笔确认信号（无未来函数 · 执行价=确认日收盘）</h3>
          <span class="ls-tiny">“后续破位”= 确认成笔后又被行情击穿极值重绘</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>方向</th><th>确认日</th><th>极值日</th><th>滞后</th><th>分型强弱</th><th>笔长 / SNR</th><th>确认价</th><th>结构稳固性</th></tr>
            </thead>
            <tbody>${sigRows}</tbody>
          </table>
        </div>
      </div>

      ${buildBenchmarkHtml()}
    `;

    if (typeof root.renderEquityCurve === 'function' && activeBt.equity && activeBt.equity.length > 1) {
      root.renderEquityCurve(activeBt.equity, activeBt.initialCapital);
    }
  }

  const api = {
    V1_PRESETS,
    removeInclude,
    checkFx,
    checkFxs,
    checkBi,
    analyzeCzscV1,
    runV1Backtest,
    getChartOverlayData,
    initBenchmark,
    setActiveSymbol,
    ensureSymbolSynced,
    onSymbolDataLoaded,
    selectPreset,
    runFromForm,
    renderPage,
    escapeHtml,
    fmtDate,
    pctStr,
    round1,
    round2,
    currencySymbol,
    buildSymbolSelectHtml,
    selectStage,
    buildStageTabsHtml,
    updateSidebarVerBadge,
    getActiveStage: () => runtime.activeStage,
    getActiveConfig: () => ({ ...runtime.activeConfig }),
    getActiveLabel,
    getRuntimeBars: () => runtime.bars || [],
    getRuntimeSymbol: () => runtime.symbol || root.currentSymbol || 'AAPL',
    isRuntimeLoading: () => !!runtime.loading,
  };

  root.CzscV1Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
