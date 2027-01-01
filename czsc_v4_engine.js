/* ============================================================
 * CZSC V4 笔动力学（SNR/斜率/放量）+ MACD 面积/黄白线/回抽零轴背驰引擎
 * 严格复用 CzscV1Module 与 CzscV3Module 的几何、中枢与回测工具（零未来函数）
 * 导出：window.CzscV4Module / module.exports
 * ============================================================ */
(function (root) {
  'use strict';

  function getV1() {
    if (root.CzscV1Module) return root.CzscV1Module;
    if (typeof require === 'function') return require('./czsc_v1_engine.js');
    throw new Error('CzscV1Module must be loaded before CzscV4Module');
  }

  function getV3() {
    if (root.CzscV3Module) return root.CzscV3Module;
    if (typeof require === 'function') return require('./czsc_v3_engine.js');
    throw new Error('CzscV3Module must be loaded before CzscV4Module');
  }

  const V4_PRESETS = [
    {
      id: 'v4a_snr_pullback',
      label: 'V4a·强笔SNR回踩',
      short_tag: 'SNR',
      name: 'V4a 强笔 SNR 回踩 (V240526)',
      description: '前笔 SNR≥0.7 且在最近 7 笔中价差/量能/斜率居首时，次笔回踩力度在 10%~70% 之间形成趋势跟随买卖点。',
      source: 'cxt_bs_V240526',
    },
    {
      id: 'v4b_vol_bs2',
      label: 'V4b·放量笔二买',
      short_tag: '放量',
      name: 'V4b 放量笔二买卖 (V240613)',
      description: '最近 4 笔中当前笔累计成交量最大且向下不破前低（或向上不破前高），识别机构承接与放量滞涨。',
      source: 'cxt_decision_V240613',
    },
    {
      id: 'v4c_macd_area',
      label: 'V4c·MACD面积背驰',
      short_tag: '面积背',
      name: 'V4c MACD 面积背驰 (V230422)',
      description: '5/7/9 笔内中枢成立且中枢将 DIF 拉至零轴对侧，离开段 MACD 面积衰减至进入段 70% 以内且 DIF 不创新极值。',
      source: 'zdy_macd_bc_V230422',
    },
    {
      id: 'v4d_macd_dif_bc',
      label: 'V4d·中枢DIF背驰',
      short_tag: 'DIF背',
      name: 'V4d 中枢 DIF 黄白线背驰 (V230804)',
      description: '近 5 笔构成有效中枢，末笔刺入 7 笔区间边缘 25% 极值带但分型处 DIF 未创新极值，确认动能衰竭。',
      source: 'tas_macd_bc_V230804',
    },
    {
      id: 'v4e_dif_zero',
      label: 'V4e·DIF回抽零轴',
      short_tag: '回零轴',
      name: 'V4e DIF 远离后回抽零轴 (V240612)',
      description: '笔内 DIF 曾显著偏离零轴（超过 |均值|+1σ），末尾回到零轴 ±0.5σ 区间内形成波段拐点。',
      source: 'tas_dif_zero_V240612',
    },
  ];

  const V4_PRESET_MAP = {};
  V4_PRESETS.forEach(p => { V4_PRESET_MAP[p.id] = p; });

  function rawBarsOfFx(fx) {
    const out = [];
    for (let i = 0; i < fx.elements.length; i++) {
      const es = fx.elements[i].elements || [];
      for (let j = 0; j < es.length; j++) out.push(es[j]);
    }
    return out;
  }

  function rawBarsOfBi(bi) {
    const out = [];
    for (let i = 0; i < bi.bars.length; i++) {
      const es = bi.bars[i].elements || [];
      for (let j = 0; j < es.length; j++) out.push(es[j]);
    }
    return out;
  }

  function enrichBiV4(bi, v1) {
    bi.power_price = v1.round2(Math.abs(bi.fx_b.fx - bi.fx_a.fx));
    let pv = 0;
    for (let i = 1; i < bi.bars.length - 1; i++) pv += Number(bi.bars[i].volume || 0);
    bi.power_volume = pv;

    const raws = rawBarsOfBi(bi);
    if (raws.length) {
      const totalChange = Math.abs(Number(raws[raws.length - 1].close) - Number(raws[0].open));
      let diffAbs = 0;
      for (let i = 0; i < raws.length; i++) diffAbs += Math.abs(Number(raws[i].close) - Number(raws[i].open));
      bi.snr_full = diffAbs > 0 ? Math.round((totalChange / diffAbs) * 10000) / 10000 : 0.0;
    } else {
      bi.snr_full = 0.0;
    }

    const m = raws.length;
    if (m >= 2) {
      const xm = (m - 1) / 2.0;
      let sumY = 0;
      for (let k = 0; k < m; k++) sumY += Number(raws[k].close);
      const ym = sumY / m;
      let num = 0;
      let den = 0;
      for (let k = 0; k < m; k++) {
        const dx = k - xm;
        num += dx * (Number(raws[k].close) - ym);
        den += dx * dx;
      }
      bi.slope = den > 0 ? num / den : 0.0;
    } else {
      bi.slope = 0.0;
    }
    return bi;
  }

  function ema(arr, period) {
    const n = arr.length;
    if (!n) return [];
    const out = new Array(n);
    out[0] = Number(arr[0]);
    const k2 = period - 1;
    const den = period + 1;
    for (let i = 1; i < n; i++) {
      out[i] = (2.0 * Number(arr[i]) + out[i - 1] * k2) / den;
    }
    return out;
  }

  function computeMacd(bars, fast = 12, slow = 26, signal = 9) {
    const closes = (bars || []).map(b => Number(b.close));
    const emaF = ema(closes, fast);
    const emaS = ema(closes, slow);
    const dif = new Array(closes.length);
    for (let i = 0; i < closes.length; i++) dif[i] = emaF[i] - emaS[i];
    const dea = ema(dif, signal);
    const macd = new Array(closes.length);
    for (let i = 0; i < closes.length; i++) macd[i] = (dif[i] - dea[i]) * 2.0;
    return { dif, dea, macd };
  }

  function newBarFromRaw(bar, rawIdx, v1) {
    return {
      id: rawIdx,
      raw_idx: rawIdx,
      time: bar.time,
      date: v1.fmtDate(bar),
      open: Number(bar.open),
      close: Number(bar.close),
      high: Number(bar.high),
      low: Number(bar.low),
      volume: Number(bar.volume || 0),
      elements: [bar],
    };
  }

  function evalV4aSnrPullback(biList) {
    if (biList.length < 11) return null;
    const bis = biList.slice(-7);
    const b2 = bis[5];
    const b1 = bis[6];
    const maxPP = Math.max(...bis.map(b => b.power_price));
    const maxPV = Math.max(...bis.map(b => b.power_volume));
    const maxSL = Math.max(...bis.map(b => Math.abs(b.slope)));
    if (b2.snr_full < 0.7 || (b2.power_price < maxPP && b2.power_volume < maxPV && Math.abs(b2.slope) < maxSL)) {
      return null;
    }
    if (b2.direction === 'up' && b1.direction === 'down') {
      if (b1.power_price > 0.1 * b2.power_price && b1.power_price < 0.7 * b2.power_price) {
        return ['buy', `强笔回踩·SNR${b2.snr_full.toFixed(2)}`];
      }
    }
    if (b2.direction === 'down' && b1.direction === 'up') {
      if (b1.power_price > 0.2 * b2.power_price && b1.power_price < 0.7 * b2.power_price) {
        return ['sell', `强笔反抽·SNR${b2.snr_full.toFixed(2)}`];
      }
    }
    return null;
  }

  function evalV4bVolBs2(biList, barsUbi) {
    if (biList.length < 6 || barsUbi.length > 7) return null;
    const bis = biList.slice(-4);
    const last = bis[3];
    const maxVol = Math.max(...bis.map(b => b.power_volume));
    if (last.power_volume !== maxVol || last.power_volume <= 0) return null;
    if (last.direction === 'down' && last.low !== Math.min(...bis.map(b => b.low))) return ['buy', '放量不新低'];
    if (last.direction === 'up' && last.high !== Math.max(...bis.map(b => b.high))) return ['sell', '放量不新高'];
    return null;
  }

  function evalV4cMacdArea(biList, barsUbi, dif, macd, timeToIdx, v3, th = 70) {
    if (biList.length < 7 || barsUbi.length > 7) return null;
    const ns = [9, 7, 5];
    for (let ni = 0; ni < ns.length; ni++) {
      const n = ns[ni];
      if (biList.length < n) continue;
      const bis = biList.slice(-n);
      const zsBis = bis.slice(1, -1);
      if (!v3.zsIsValid(zsBis)) continue;
      const bi1 = bis[0];
      const bi2 = bis[n - 1];
      if (bi1.direction !== bi2.direction) continue;
      const b1Raws = rawBarsOfBi(bi1);
      const b2Raws = rawBarsOfBi(bi2);
      if (b1Raws.length < 3 || b2Raws.length < 3) continue;
      const bi1Macd = b1Raws.slice(1, -1).map(r => macd[timeToIdx.get(r.time)]);
      const bi2Macd = b2Raws.slice(1, -1).map(r => macd[timeToIdx.get(r.time)]);
      const bi1Dif = dif[timeToIdx.get(b1Raws[b1Raws.length - 2].time)];
      const bi2Dif = dif[timeToIdx.get(b2Raws[b2Raws.length - 2].time)];
      const zsFxbDifs = [];
      for (let i = 0; i < zsBis.length; i++) {
        const rs = rawBarsOfFx(zsBis[i].fx_b);
        for (let j = 0; j < rs.length; j++) zsFxbDifs.push(dif[timeToIdx.get(rs[j].time)]);
      }
      const minL = Math.min(...bis.map(b => b.low));
      const maxH = Math.max(...bis.map(b => b.high));

      if (bi1.direction === 'down') {
        let a1 = 0, a2 = 0;
        for (let i = 0; i < bi1Macd.length; i++) if (bi1Macd[i] < 0) a1 += -bi1Macd[i];
        for (let i = 0; i < bi2Macd.length; i++) if (bi2Macd[i] < 0) a2 += -bi2Macd[i];
        const difZero = Math.max(...zsFxbDifs);
        if (a1 > 0 && a2 <= a1 * th / 100.0 && bi1.high === maxH && bi2.low === minL && difZero > 0 && bi1Dif < bi2Dif && bi2Dif < 0) {
          return ['buy', `面积底背·${n}笔`];
        }
      } else {
        let a1 = 0, a2 = 0;
        for (let i = 0; i < bi1Macd.length; i++) if (bi1Macd[i] > 0) a1 += bi1Macd[i];
        for (let i = 0; i < bi2Macd.length; i++) if (bi2Macd[i] > 0) a2 += bi2Macd[i];
        const difZero = Math.min(...zsFxbDifs);
        if (a1 > 0 && a2 <= a1 * th / 100.0 && bi1.low === minL && bi2.high === maxH && difZero < 0 && bi1Dif > bi2Dif && bi2Dif > 0) {
          return ['sell', `面积顶背·${n}笔`];
        }
      }
    }
    return null;
  }

  function evalV4dMacdDifBc(biList, barsUbi, dif, timeToIdx, v3) {
    if (biList.length < 7 || barsUbi.length >= 7) return null;
    const bis = biList.slice(-7);
    const sub5 = bis.slice(-5);
    if (!v3.zsIsValid(sub5)) return null;
    const dd = Math.min(...bis.map(b => b.low));
    const gg = Math.max(...bis.map(b => b.high));
    const [b1, , b3, , b5] = sub5;
    if (b5.direction === 'up' && b5.high > gg - (gg - dd) / 4.0) {
      const b5Dif = Math.max(...rawBarsOfFx(b5.fx_b).map(r => dif[timeToIdx.get(r.time)]));
      const odDif = Math.max(...rawBarsOfFx(b1.fx_b).concat(rawBarsOfFx(b3.fx_b)).map(r => dif[timeToIdx.get(r.time)]));
      if (b5Dif > 0 && b5Dif < odDif) return ['sell', 'DIF顶背驰'];
    }
    if (b5.direction === 'down' && b5.low < dd + (gg - dd) / 4.0) {
      const b5Dif = Math.min(...rawBarsOfFx(b5.fx_b).map(r => dif[timeToIdx.get(r.time)]));
      const odDif = Math.min(...rawBarsOfFx(b1.fx_b).concat(rawBarsOfFx(b3.fx_b)).map(r => dif[timeToIdx.get(r.time)]));
      if (b5Dif < 0 && b5Dif > odDif) return ['buy', 'DIF底背驰'];
    }
    return null;
  }

  function evalV4eDifZero(barIdx, biList, barsUbi, dif, timeToIdx) {
    if (barIdx + 1 < 110 || barsUbi.length > 7 || !biList.length) return null;
    const bi = biList[biList.length - 1];
    const biRaws = rawBarsOfBi(bi);
    if (biRaws.length < 7) return null;
    const diffs = biRaws.map(r => dif[timeToIdx.get(r.time)]);
    let s = 0;
    for (let i = 0; i < diffs.length; i++) s += diffs[i];
    const meanD = s / diffs.length;
    let vs = 0;
    for (let i = 0; i < diffs.length; i++) vs += (diffs[i] - meanD) ** 2;
    const stdD = Math.sqrt(vs / diffs.length);
    const delta = stdD * 0.5;
    const absMeanD = Math.abs(meanD);
    const lastD = diffs[diffs.length - 1];
    if (bi.direction === 'down' && last_in_band(lastD, delta) && Math.max(...diffs) > absMeanD + stdD) {
      return ['buy', 'DIF回抽零轴买'];
    }
    if (bi.direction === 'up' && last_in_band(lastD, delta) && Math.min(...diffs) < -(absMeanD + stdD)) {
      return ['sell', 'DIF回抽零轴卖'];
    }
    return null;
  }

  function last_in_band(v, delta) { return v > -delta && v < delta; }

  function analyzeCzscV4(bars, methodId = 'v4b_vol_bs2') {
    if (!V4_PRESET_MAP[methodId]) throw new Error(`Unknown V4 method_id: ${methodId}`);
    const v1 = getV1();
    const v3 = getV3();
    const { dif, macd } = computeMacd(bars || []);
    const timeToIdx = new Map();
    for (let i = 0; i < (bars || []).length; i++) timeToIdx.set(bars[i].time, i);

    const enableInc = true;
    const minBiLen = 6;
    let barsUbi = [];
    const biList = [];
    const emittedKeys = new Set();
    const signalByKey = new Map();
    const signals = [];

    for (let i = 0; i < (bars || []).length; i++) {
      const bar = bars[i];
      if (barsUbi.length < 2) {
        barsUbi.push(newBarFromRaw(bar, i, v1));
      } else {
        const res = v1.removeInclude(barsUbi[barsUbi.length - 2], barsUbi[barsUbi.length - 1], bar, i, enableInc);
        if (res.hasInc) barsUbi[barsUbi.length - 1] = res.bar;
        else barsUbi.push(res.bar);
      }

      if (barsUbi.length >= 3) {
        if (!biList.length) {
          const fxs = v1.checkFxs(barsUbi);
          if (fxs.length) {
            let fxA = fxs[0];
            for (let k = 0; k < fxs.length; k++) {
              const fx = fxs[k];
              if (fx.mark !== fxA.mark) continue;
              if ((fxA.mark === 'D' && fx.low <= fxA.low) || (fxA.mark === 'G' && fx.high >= fxA.high)) fxA = fx;
            }
            const t0 = fxA.elements[0].time;
            barsUbi = barsUbi.filter(x => x.time >= t0);
            const r = v1.checkBi(barsUbi, minBiLen);
            if (r.bi) biList.push(enrichBiV4(r.bi, v1));
            barsUbi = r.barsB;
          }
        } else {
          const r = v1.checkBi(barsUbi, minBiLen);
          barsUbi = r.barsB;
          if (r.bi) biList.push(enrichBiV4(r.bi, v1));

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
        const peakIdx = lastBi.fx_b.raw_idx;
        if (!emittedKeys.has(sigKey) && i > peakIdx) {
          let hit = null;
          if (methodId === 'v4a_snr_pullback') hit = evalV4aSnrPullback(biList);
          else if (methodId === 'v4b_vol_bs2') hit = evalV4bVolBs2(biList, barsUbi);
          else if (methodId === 'v4c_macd_area') hit = evalV4cMacdArea(biList, barsUbi, dif, macd, timeToIdx, v3, 70);
          else if (methodId === 'v4d_macd_dif_bc') hit = evalV4dMacdDifBc(biList, barsUbi, dif, timeToIdx, v3);
          else hit = evalV4eDifZero(i, biList, barsUbi, dif, timeToIdx);

          if (hit) {
            const [sigDir, subTag] = hit;
            emittedKeys.add(sigKey);
            const sig = {
              confirm_idx: i,
              confirm_time: bar.time,
              confirm_date: v1.fmtDate(bar),
              confirm_close: v1.round2(Number(bar.close)),
              peak_idx: peakIdx,
              peak_time: lastBi.end_time,
              peak_date: lastBi.end_dt,
              peak_price: v1.round2(lastBi.end_v),
              lag_bars: i - peakIdx,
              direction: sigDir,
              sub_tag: subTag,
              fx_power: lastBi.fx_b.power_str,
              bi_len: lastBi.length,
              bi_snr: lastBi.snr_full,
              bi_slope: Math.round(lastBi.slope * 10000) / 10000,
              confirm_dif: Math.round(dif[i] * 10000) / 10000,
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
          ubi = { direction: 'up', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: v1.fmtDate(ext), end_v: ext.high };
        } else {
          let ext = rawUbi[0];
          rawUbi.forEach(x => { if (x.low < ext.low) ext = x; });
          ubi = { direction: 'down', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: v1.fmtDate(ext), end_v: ext.low };
        }
      }
    }

    const zss = v3.getZsSeq(bi_list_safe(biList), v1);
    const cleanBis = biList.map(b => ({
      start_dt: b.start_dt,
      end_dt: b.end_dt,
      start_time: b.start_time,
      end_time: b.end_time,
      direction: b.direction,
      start_v: v1.round2(b.start_v),
      end_v: v1.round2(b.end_v),
      high: v1.round2(b.high),
      low: v1.round2(b.low),
      length: b.length,
      snr: b.snr_full,
      slope: Math.round(b.slope * 10000) / 10000,
      power_price: b.power_price,
      fx_b_power: b.fx_b.power_str,
    }));

    const buys = signals.filter(s => s.direction === 'buy').length;
    const sells = signals.filter(s => s.direction === 'sell').length;
    const avgLag = signals.length ? v1.round2(signals.reduce((a, b) => a + b.lag_bars, 0) / signals.length) : 0;
    const brokenCnt = signals.filter(s => s.bi_broken_later).length;
    const breakRate = signals.length ? v1.round1((brokenCnt / signals.length) * 100) : 0;

    return {
      method_id: methodId,
      bis: cleanBis,
      ubi,
      zss,
      signals,
      summary: {
        biCount: cleanBis.length,
        zsCount: zss.length,
        buyCount: buys,
        sellCount: sells,
        avgLagBars: avgLag,
        biBreakRate: breakRate,
      },
    };
  }

  function bi_list_safe(arr) { return arr; }

  function getChartOverlayData(bars, methodId) {
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], zsBoxes: [], markers: [], result: null };
    const mid = methodId || runtime.activeMethodId;
    const res = analyzeCzscV4(bars, mid);
    const meta = V4_PRESET_MAP[mid] || V4_PRESETS[0];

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

    const zsBoxes = (res.zss || []).slice(-16).filter(z => z.end_time > z.start_time && z.zg > z.zd);

    const markers = res.signals.map(s => {
      const isBuy = s.direction === 'buy';
      return {
        time: Number(s.confirm_time),
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: isBuy ? '#00FFD1' : '#FF5E5E',
        shape: isBuy ? 'arrowUp' : 'arrowDown',
        text: `${isBuy ? 'B' : 'S'}·${meta.short_tag}`,
        size: 1,
      };
    });

    return { biPoints, ubiPoints, zsBoxes, markers, result: res };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    activeMethodId: 'v4b_vol_bs2',
    benchmark: null,
  };

  function getActiveLabel() {
    const p = V4_PRESET_MAP[runtime.activeMethodId];
    return p ? p.label : 'V4b·放量笔二买';
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v4');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v4_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        const v1 = getV1();
        if (tab && tab.style.display !== 'none' && v1.getActiveStage && v1.getActiveStage() === 'v4') {
          renderV4Page();
        }
      }
    } catch (_) {}
  }

  function selectMethod(methodId) {
    if (!V4_PRESET_MAP[methodId]) return;
    runtime.activeMethodId = methodId;
    const v1 = getV1();
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    }
    renderV4Page();
  }

  function buildMethodHeaderBar(sym) {
    const v1 = getV1();
    if (typeof v1.buildStageTabsHtml === 'function') v1.buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V4_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activeMethodId === p.id ? 'active' : ''}" onclick="window.CzscV4Module.selectMethod('${p.id}')" title="${v1.escapeHtml(p.description)}">${v1.escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${v1.buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildBenchmarkHtml(v1) {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.methods)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v4_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const allRows = [bm.v1b_baseline].filter(Boolean).concat(bm.methods);
    const rows = allRows.map(v => {
      const isV4 = v.id !== 'v1_new_6k';
      const isCur = isV4 && runtime.activeMethodId === v.id;
      const clickAttr = isV4
        ? `onclick="window.CzscV4Module.selectMethod('${v1.escapeHtml(v.id)}')"`
        : `onclick="window.CzscV1Module.selectStage('v1')"`;
      return `
        <tr class="ls-row-click ${isCur ? 'is-current' : ''}" ${clickAttr}>
          <td><b>${v1.escapeHtml(v.label || v.name)}</b></td>
          <td>${v.buy_count} / ${v.sell_count}</td>
          <td>${v.avg_lag_bars}K</td>
          <td class="${v.bi_break_rate > 25 ? 'down' : ''}">${v.bi_break_rate}%</td>
          <td class="${v.fwd5_edge >= 0 ? 'up' : 'down'}">${v.fwd5_up_rate}% <span class="ls-tiny">(${v1.pctStr(v.fwd5_edge, 1)})</span></td>
          <td class="${v.fwd10_edge >= 0 ? 'up' : 'down'}">${v.fwd10_up_rate}% <span class="ls-tiny">(${v1.pctStr(v.fwd10_edge, 1)})</span></td>
          <td>${v.win_rate}% <span class="ls-tiny">(${v.trades})</span></td>
          <td>${v.profit_factor}</td>
          <td class="${v.median_cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(v.median_cagr, 2)}</td>
          <td class="down">${v1.pctStr(v.median_mdd, 2)}</td>
          <td>${v.median_sharpe}</td>
        </tr>
      `;
    }).join('');

    const regimeRows = allRows.map(v => {
      const rg = v.regimes || {};
      const cell = key => {
        const x = rg[key] || {};
        const edge = Number(x.fwd5_edge || 0);
        return `<td class="${edge >= 0 ? 'up' : 'down'}">${x.fwd5_up_rate ?? 0}% <span class="ls-tiny">(${v1.pctStr(edge, 1)}, n=${x.n || 0})</span></td>`;
      };
      return `
        <tr>
          <td><b>${v1.escapeHtml(v.label || v.name)}</b></td>
          ${cell('bull')}
          ${cell('sideways')}
          ${cell('bear')}
        </tr>
      `;
    }).join('');

    const bt = base.by_trend_5d || {};
    return `
      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>全市场 ${bm.total_symbols} 标的 · V4 动力学与 MACD 背驰 vs V1b 基准</h3>
          <span class="ls-tiny">基准5日 <b>${base.fwd5_up_rate}%</b> · 10日 <b>${base.fwd10_up_rate}%</b> · 零未来函数</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>策略</th><th>买/卖</th><th>滞后</th><th>破位率</th><th>5日(超额)</th><th>10日(超额)</th><th>胜率(笔)</th><th>盈亏比</th><th>中位年化</th><th>中位回撤</th><th>夏普</th></tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>牛 / 震荡 / 熊三行情分拆（买入后5日上涨率与超额）</h3>
          <span class="ls-tiny">大盘基准：牛 ${bt.bull ?? '--'}% · 震荡 ${bt.sideways ?? '--'}% · 熊 ${bt.bear ?? '--'}%</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>策略</th><th>牛市 5日(超额)</th><th>震荡 5日(超额)</th><th>熊市 5日(超额)</th></tr>
            </thead>
            <tbody>${regimeRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderV4Page() {
    const v1 = getV1();
    const resPanel = document.getElementById('backtestResults');
    if (!resPanel) return;
    const sym = v1.getRuntimeSymbol();
    buildMethodHeaderBar(sym);

    const bars = v1.getRuntimeBars();
    if (!bars.length) {
      resPanel.innerHTML = `
        <div class="sr-empty">
          <div>${v1.isRuntimeLoading() ? `正在加载 ${v1.escapeHtml(sym)} 日线数据...` : `${v1.escapeHtml(sym)} 暂无可用日线数据。`}</div>
        </div>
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
    const direction = document.getElementById('bt-direction')?.value || 'long_only';
    const btCfg = { initialCapital: capital, commissionRate: commission, direction };

    const activeRes = analyzeCzscV4(workBars, runtime.activeMethodId);
    const activeBt = v1.runV1Backtest(workBars, activeRes.signals, btCfg);
    const activeMeta = V4_PRESET_MAP[runtime.activeMethodId] || V4_PRESETS[0];

    const v1bRes = v1.analyzeCzscV1(workBars, { enableInclude: true, minBiLen: 6, fxStrength: 'all' });
    const v1bBt = v1.runV1Backtest(workBars, v1bRes.signals, btCfg);

    const buildCmpRow = (label, r, bt, isCur, clickAttr) => `
      <tr class="ls-row-click ${isCur ? 'is-current' : ''}" ${clickAttr}>
        <td><b>${v1.escapeHtml(label)}</b></td>
        <td>${r.summary.buyCount} / ${r.summary.sellCount}</td>
        <td>${r.summary.avgLagBars}K</td>
        <td class="${r.summary.biBreakRate > 25 ? 'down' : ''}">${r.summary.biBreakRate}%</td>
        <td>${v1.round1(bt.winRate * 100)}% <span class="ls-tiny">(${bt.totalTrades})</span></td>
        <td class="${bt.cumReturn >= 0 ? 'up' : 'down'}">${v1.pctStr(bt.cumReturn * 100, 2)}</td>
        <td class="down">${v1.pctStr(bt.mdd * 100, 2)}</td>
        <td>${v1.round2(bt.sharpe)}</td>
        <td>${v1.round2(bt.profitFactor)}</td>
      </tr>
    `;

    const cmpRows = [
      buildCmpRow('V1b·基准6K', v1bRes, v1bBt, false, `onclick="window.CzscV1Module.selectStage('v1')"`),
    ].concat(V4_PRESETS.map(p => {
      const r = p.id === runtime.activeMethodId ? activeRes : analyzeCzscV4(workBars, p.id);
      const bt = p.id === runtime.activeMethodId ? activeBt : v1.runV1Backtest(workBars, r.signals, btCfg);
      return buildCmpRow(p.label, r, bt, runtime.activeMethodId === p.id, `onclick="window.CzscV4Module.selectMethod('${p.id}')"`);
    })).join('');

    const recentSigs = activeRes.signals.slice().reverse().slice(0, 18);
    const sigRows = recentSigs.length
      ? recentSigs.map(s => {
          const isBuy = s.direction === 'buy';
          return `
            <tr>
              <td><span class="ls-badge ${isBuy ? 'hit' : 'miss'}">${isBuy ? 'B·买入' : 'S·卖出'}</span></td>
              <td>${v1.escapeHtml(s.confirm_date)}</td>
              <td><span class="czsc-fx-tag strong">${v1.escapeHtml(s.sub_tag)}</span></td>
              <td class="ls-tiny">${s.bi_snr} / ${s.bi_slope}</td>
              <td class="ls-tiny">${s.confirm_dif}</td>
              <td>${s.confirm_close.toFixed(2)}</td>
              <td>${s.bi_broken_later ? '<span class="czsc-broken-tag">后续破位</span>' : '<span class="up">稳固</span>'}</td>
            </tr>
          `;
        }).join('')
      : '<tr><td colspan="7" class="ls-muted" style="text-align:center;">当前策略在该区间暂无动力学/背驰信号。</td></tr>';

    const ccy = v1.currencySymbol(sym);

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-wave-square"></i> 缠论 V4 动力学与背驰 · ${v1.escapeHtml(sym)} <span class="sr-period">${v1.fmtDate(workBars[0])} ~ ${v1.fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前策略：<b>${v1.escapeHtml(activeMeta.name)}</b> · ${v1.escapeHtml(activeMeta.description)}</div>
      </div>

      <div class="sr-grid">
        <div class="sr-card"><div class="sr-label">累计收益率</div><div class="sr-val ${activeBt.cumReturn >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cumReturn * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">年化 / 夏普</div><div class="sr-val ${activeBt.cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cagr * 100, 1)}</div><div class="ls-tiny">Sharpe ${v1.round2(activeBt.sharpe)}</div></div>
        <div class="sr-card"><div class="sr-label">最大回撤</div><div class="sr-val down">${v1.pctStr(activeBt.mdd * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">胜率 / 盈亏比</div><div class="sr-val">${v1.round1(activeBt.winRate * 100)}%</div><div class="ls-tiny">PF ${v1.round2(activeBt.profitFactor)} · ${activeBt.totalTrades} 笔</div></div>
        <div class="sr-card"><div class="sr-label">信号 / 滞后 / 破位</div><div class="sr-val">${activeRes.summary.buyCount}/${activeRes.summary.sellCount}</div><div class="ls-tiny">滞后 ${activeRes.summary.avgLagBars}K · 破位 ${activeRes.summary.biBreakRate}%</div></div>
      </div>

      <div class="sr-chart-section">
        <div class="sr-chart-header">
          <span class="sr-chart-title"><i class="fas fa-chart-area"></i> 累计资产净值曲线（${v1.escapeHtml(activeMeta.label)} · 零未来函数）</span>
          <span class="sr-capital-info">初始 ${ccy}${Math.round(activeBt.initialCapital).toLocaleString()} → 最终 ${ccy}${Math.round(activeBt.finalCapital).toLocaleString()}</span>
        </div>
        <div id="equityChartContainer" class="equity-chart-box"></div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>当前标的 ${v1.escapeHtml(sym)} · V4 五大策略 vs V1b 基准对照</h3>
          <span class="ls-tiny">点击任意行切换策略并同步主 K 线图</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>策略</th><th>买/卖</th><th>滞后</th><th>破位率</th><th>胜率(笔)</th><th>累计收益</th><th>最大回撤</th><th>夏普</th><th>盈亏比</th></tr>
            </thead>
            <tbody>${cmpRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期 V4 动力学与背驰信号（无未来函数 · 执行价=确认日收盘）</h3>
          <span class="ls-tiny">来源：${v1.escapeHtml(activeMeta.source)}</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>方向</th><th>确认日</th><th>类型</th><th>SNR / 斜率</th><th>DIF</th><th>确认价</th><th>结构稳固性</th></tr>
            </thead>
            <tbody>${sigRows}</tbody>
          </table>
        </div>
      </div>

      ${buildBenchmarkHtml(v1)}
    `;

    if (typeof root.renderEquityCurve === 'function' && activeBt.equity && activeBt.equity.length > 1) {
      root.renderEquityCurve(activeBt.equity, activeBt.initialCapital);
    }
  }

  const api = {
    V4_PRESETS,
    computeMacd,
    analyzeCzscV4,
    getChartOverlayData,
    initBenchmark,
    selectMethod,
    renderV4Page,
    getActiveMethodId: () => runtime.activeMethodId,
    getActiveLabel,
  };

  root.CzscV4Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
