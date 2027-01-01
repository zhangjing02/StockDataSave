/* ============================================================
 * CZSC V3 中枢 (ZS) + 3/5/7/9笔完全分类 + 一/二/三类买卖点引擎（零未来函数）
 * 严格复用 CzscV1Module 的几何基础与回测器，并输出主图 zsBoxes 供实时绘制
 * 导出：window.CzscV3Module / module.exports
 * ============================================================ */
(function (root) {
  'use strict';

  function getV1() {
    if (root.CzscV1Module) return root.CzscV1Module;
    if (typeof require === 'function') return require('./czsc_v1_engine.js');
    throw new Error('CzscV1Module must be loaded before CzscV3Module');
  }

  const V3_PRESETS = [
    {
      id: 'v3a_bs1',
      label: 'V3a·中枢一买卖',
      short_tag: '一买',
      name: 'V3a 中枢一买卖 (V221126)',
      description: '在 5~21 笔奇数序列中定位创新低/新高且价差力度与成交量/笔长背驰的一类买卖点。',
      source: 'cxt_first_buy_V221126 + cxt_first_sell_V221126',
    },
    {
      id: 'v3b_bs2',
      label: 'V3b·并列二买卖',
      short_tag: '二买',
      name: 'V3b 中枢并列二买卖 (V240524)',
      description: '最近 9 笔内寻找与当下完成分型区间重合 ≥2 次的并列二买/二卖（最小笔长 7K）。',
      source: 'cxt_second_bs_V240524',
    },
    {
      id: 'v3c_bs3',
      label: 'V3c·中枢三买卖',
      short_tag: '三买',
      name: 'V3c 中枢三买卖 (V230318/V230228)',
      description: '123 构成中枢后 4 离开、5 回抽不破上/下沿且 SMA34 同向新高/新低，辅以多笔突破三买。',
      source: 'cxt_third_bs_V230318 + cxt_third_buy_V230228',
    },
    {
      id: 'v3d_multi_bi',
      label: 'V3d·五七九笔形态',
      short_tag: '多笔',
      name: 'V3d 五/七/九笔完全分类 (V230619~21)',
      description: '按 9→7→5 笔优先级识别 aAb、aAbBc、ABC、类趋势背驰、颈线突破与类二/三类买卖点。',
      source: 'cxt_five_bi + cxt_seven_bi + cxt_nine_bi',
    },
    {
      id: 'v3e_three_bi',
      label: 'V3e·三笔完全分类',
      short_tag: '三笔',
      name: 'V3e 三笔 12 种完全分类 (V230618)',
      description: '对最近三笔做严格 12 分类，在盘背、奔走型与不重合三类结构上触发买卖信号。',
      source: 'cxt_three_bi_V230618',
    },
  ];

  const V3_PRESET_MAP = {};
  V3_PRESETS.forEach(p => { V3_PRESET_MAP[p.id] = p; });

  function avg(arr) {
    if (!arr.length) return 0;
    let s = 0;
    for (let i = 0; i < arr.length; i++) s += arr[i];
    return s / arr.length;
  }

  function enrichBi(bi, v1) {
    bi.power_price = v1.round2(Math.abs(bi.fx_b.fx - bi.fx_a.fx));
    let pv = 0;
    for (let i = 1; i < bi.bars.length - 1; i++) pv += Number(bi.bars[i].volume || 0);
    bi.power_volume = pv;
    return bi;
  }

  function computeSma34(bars) {
    const out = new Array(bars.length).fill(null);
    if (bars.length < 34) return out;
    let rolling = 0;
    for (let i = 0; i < 34; i++) rolling += Number(bars[i].close);
    out[33] = rolling / 34.0;
    for (let i = 34; i < bars.length; i++) {
      rolling += Number(bars[i].close) - Number(bars[i - 34].close);
      out[i] = rolling / 34.0;
    }
    return out;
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

  function zsBounds(zsBis) {
    const first3 = zsBis.slice(0, 3);
    let zg = Infinity;
    let zd = -Infinity;
    for (let i = 0; i < first3.length; i++) {
      if (first3[i].high < zg) zg = first3[i].high;
      if (first3[i].low > zd) zd = first3[i].low;
    }
    return [zg, zd];
  }

  function zsIsValid(zsBis) {
    if (zsBis.length < 3) return false;
    const [zg, zd] = zsBounds(zsBis);
    if (zg <= zd) return false;
    for (let i = 0; i < zsBis.length; i++) {
      const bi = zsBis[i];
      if (
        (zg >= bi.high && bi.high >= zd) ||
        (zg >= bi.low && bi.low >= zd) ||
        (bi.high >= zg && zg > zd && zd >= bi.low)
      ) {
        continue;
      }
      return false;
    }
    return true;
  }

  function getZsSeq(bis, v1) {
    const modV1 = v1 || getV1();
    const groups = [];
    for (let i = 0; i < bis.length; i++) {
      const bi = bis[i];
      if (!groups.length) {
        groups.push([bi]);
        continue;
      }
      const cur = groups[groups.length - 1];
      const [zg, zd] = zsBounds(cur);
      if ((bi.direction === 'up' && bi.high < zd) || (bi.direction === 'down' && bi.low > zg)) {
        groups.push([bi]);
      } else {
        cur.push(bi);
      }
    }
    const valid = [];
    for (let i = 0; i < groups.length; i++) {
      const grp = groups[i];
      if (!zsIsValid(grp)) continue;
      const [zg, zd] = zsBounds(grp);
      let gg = -Infinity;
      let dd = Infinity;
      for (let j = 0; j < grp.length; j++) {
        if (grp[j].high > gg) gg = grp[j].high;
        if (grp[j].low < dd) dd = grp[j].low;
      }
      const zz = zd + (zg - zd) / 2.0;
      valid.push({
        start_time: grp[0].start_time,
        end_time: grp[grp.length - 1].end_time,
        start_dt: grp[0].start_dt,
        end_dt: grp[grp.length - 1].end_dt,
        sdir: grp[0].direction,
        edir: grp[grp.length - 1].direction,
        len_bis: grp.length,
        zg: modV1.round2(zg),
        zd: modV1.round2(zd),
        zz: modV1.round2(zz),
        gg: modV1.round2(gg),
        dd: modV1.round2(dd),
      });
    }
    return valid;
  }

  function evalV3aBs1(biList) {
    const ns = [21, 19, 17, 15, 13, 11, 9, 7, 5];
    for (let ni = 0; ni < ns.length; ni++) {
      const n = ns[ni];
      if (biList.length < n) continue;
      const bis = biList.slice(-n);
      const last = bis[n - 1];
      if (bis[0].direction !== last.direction) continue;
      let maxH = -Infinity;
      let minL = Infinity;
      for (let i = 0; i < n; i++) {
        if (bis[i].high > maxH) maxH = bis[i].high;
        if (bis[i].low < minL) minL = bis[i].low;
      }
      if (last.direction === 'down') {
        if (maxH !== bis[0].high || minL !== last.low) continue;
        const keyBis = [bis[0]];
        for (let k = 2; k < n - 2; k += 2) {
          if (bis[k].low < bis[k - 2].low) keyBis.push(bis[k]);
        }
        const bcP = last.power_price < Math.max(bis[n - 3].power_price, avg(keyBis.map(b => b.power_price)));
        const bcV = last.power_volume < Math.max(bis[n - 3].power_volume, avg(keyBis.map(b => b.power_volume)));
        const bcL = last.length < Math.max(bis[n - 3].length, avg(keyBis.map(b => b.length)));
        if (bcP && (bcV || bcL)) return ['buy', `一买·${n}笔`];
      } else {
        if (maxH !== last.high || minL !== bis[0].low) continue;
        const keyBis = [bis[0]];
        for (let k = 2; k < n - 2; k += 2) {
          if (bis[k].high > bis[k - 2].high) keyBis.push(bis[k]);
        }
        const bcP = last.power_price < Math.max(bis[n - 3].power_price, avg(keyBis.map(b => b.power_price)));
        const bcV = last.power_volume < Math.max(bis[n - 3].power_volume, avg(keyBis.map(b => b.power_volume)));
        const bcL = last.length < Math.max(bis[n - 3].length, avg(keyBis.map(b => b.length)));
        if (bcP && (bcV || bcL)) return ['sell', `一卖·${n}笔`];
      }
    }
    return null;
  }

  function evalV3bBs2(biList, barsUbi) {
    if (biList.length < 15 || barsUbi.length > 7) return null;
    const bis = biList.slice(-9);
    const last = bis[bis.length - 1];
    if (last.length < 7) return null;
    const lHi = last.fx_b.high;
    const lLo = last.fx_b.low;
    let zsCount = 0;
    for (let i = 0; i < bis.length - 1; i++) {
      if (bis[i].length < 7) continue;
      const fx = bis[i].fx_b;
      if (Math.max(fx.low, lLo) < Math.min(fx.high, lHi)) zsCount += 1;
    }
    if (zsCount >= 2) {
      return [last.direction === 'down' ? 'buy' : 'sell', `${last.direction === 'down' ? '二买' : '二卖'}·${zsCount}重`];
    }
    return null;
  }

  function evalV3cBs3(biList, sma34, timeToIdx) {
    if (biList.length >= 7) {
      const [b1, b2, b3, b4, b5] = biList.slice(-5);
      const zsZd = Math.max(b1.low, b3.low);
      const zsZg = Math.min(b1.high, b3.high);
      if (zsZd <= zsZg) {
        const e1 = b1.fx_b.elements[2].elements;
        const e3 = b3.fx_b.elements[2].elements;
        const e5 = b5.fx_b.elements[2].elements;
        const i1 = timeToIdx.get(e1[e1.length - 1].time);
        const i3 = timeToIdx.get(e3[e3.length - 1].time);
        const i5 = timeToIdx.get(e5[e5.length - 1].time);
        if (i1 !== undefined && i3 !== undefined && i5 !== undefined) {
          const m1 = sma34[i1];
          const m3 = sma34[i3];
          const m5 = sma34[i5];
          if (m1 !== null && m3 !== null && m5 !== null) {
            if (b5.direction === 'down' && b5.low > zsZg && m5 > m3 && m3 > m1) return ['buy', 'SMA三买'];
            if (b5.direction === 'up' && b5.high < zsZd && m5 < m3 && m3 < m1) return ['sell', 'SMA三卖'];
          }
        }
      }
    }
    if (biList.length >= 12) {
      const ns = [13, 11, 9, 7, 5];
      for (let ni = 0; ni < ns.length; ni++) {
        const n = ns[ni];
        if (biList.length < n + 1) continue;
        const bis = biList.slice(-(n + 1));
        if (bis[bis.length - 1].direction !== 'down' || bis[0].direction !== 'up') continue;
        const keyBis = [bis[0]];
        for (let k = 2; k < bis.length - 2; k += 2) {
          if (bis[k].high > bis[k - 2].high) keyBis.push(bis[k]);
        }
        if (keyBis.length < 2) continue;
        let minKeyH = Infinity;
        let maxKeyL = -Infinity;
        for (let i = 0; i < keyBis.length; i++) {
          if (keyBis[i].high < minKeyH) minKeyH = keyBis[i].high;
          if (keyBis[i].low > maxKeyL) maxKeyL = keyBis[i].low;
        }
        let minAllL = Infinity;
        for (let i = 0; i < bis.length; i++) if (bis[i].low < minAllL) minAllL = bis[i].low;
        const tbBreak = bis[bis.length - 1].low > minKeyH && minKeyH > maxKeyL;
        const tbPrice = bis[bis.length - 1].low < minAllL + 1.618 * avg(keyBis.map(b => b.power_price));
        if (tbBreak && tbPrice) return ['buy', `突破三买·${n + 1}笔`];
      }
    }
    return null;
  }

  function evalFiveBi(biList) {
    const bis = biList.slice(-5);
    const [bi1, bi2, bi3, bi4, bi5] = bis;
    const maxH = Math.max(...bis.map(b => b.high));
    const minL = Math.min(...bis.map(b => b.low));
    const p = b => b.power_price;
    if (bi1.direction === 'down') {
      if (Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) && maxH === bi1.high && p(bi5) < p(bi1)) {
        if ((minL === bi3.low && bi5.low < bi1.low) || minL === bi5.low) return ['buy', '5笔·aAb式底背驰'];
      }
      if (maxH === bi1.high && minL === bi5.low && bi4.high < bi2.low && p(bi5) < Math.max(p(bi3), p(bi1))) {
        return ['buy', '5笔·类趋势底背驰'];
      }
      if (
        (minL === bi1.low && bi5.high > Math.min(bi1.high, bi2.high) && Math.min(bi1.high, bi2.high) > bi5.low && bi5.low > bi1.low) ||
        (minL === bi3.low && bi5.high > bi3.high && bi3.high > bi5.low && bi5.low > bi3.low)
      ) {
        return ['buy', '5笔·上颈线突破'];
      }
      if (
        maxH === bi5.high && bi5.high > bi5.low &&
        bi5.low > Math.max(bi1.high, bi3.high) &&
        Math.max(bi1.high, bi3.high) > Math.min(bi1.high, bi3.high) &&
        Math.min(bi1.high, bi3.high) > Math.max(bi1.low, bi3.low) &&
        Math.max(bi1.low, bi3.low) > minL
      ) {
        return ['buy', '5笔·类三买'];
      }
    } else {
      if (Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) && minL === bi1.low && p(bi5) < p(bi1)) {
        if ((maxH === bi3.high && bi5.high > bi1.high) || maxH === bi5.high) return ['sell', '5笔·aAb式顶背驰'];
      }
      if (minL === bi1.low && maxH === bi5.high && p(bi5) < Math.max(p(bi1), p(bi3)) && bi4.low > bi2.high) {
        return ['sell', '5笔·类趋势顶背驰'];
      }
      if (
        (maxH === bi1.high && bi5.low < Math.max(bi1.low, bi2.low) && Math.max(bi1.low, bi2.low) < bi5.high && bi5.high < maxH) ||
        (maxH === bi3.high && bi5.low < bi3.low && bi3.low < bi5.high && bi5.high < maxH)
      ) {
        return ['sell', '5笔·下颈线突破'];
      }
      if (
        minL === bi5.low && bi5.low < bi5.high &&
        bi5.high < Math.min(bi1.low, bi3.low) &&
        Math.min(bi1.low, bi3.low) < Math.max(bi1.low, bi3.low) &&
        Math.max(bi1.low, bi3.low) < Math.min(bi1.high, bi3.high) &&
        Math.min(bi1.high, bi3.high) < maxH
      ) {
        return ['sell', '5笔·类三卖'];
      }
    }
    return null;
  }

  function evalSevenBi(biList) {
    const bis = biList.slice(-7);
    const [bi1, bi2, bi3, bi4, bi5, bi6, bi7] = bis;
    const maxH = Math.max(...bis.map(b => b.high));
    const minL = Math.min(...bis.map(b => b.low));
    const p = b => b.power_price;
    if (bi7.direction === 'down') {
      if (bi1.high === maxH && bi7.low === minL) {
        if (Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) && Math.max(bi2.low, bi4.low) > bi6.high && p(bi7) < p(bi5)) {
          return ['buy', '7笔·aAbcd底背驰'];
        }
        if (bi2.low > Math.min(bi4.high, bi6.high) && Math.min(bi4.high, bi6.high) > Math.max(bi4.low, bi6.low) && p(bi7) < (bi1.high - bi3.low)) {
          return ['buy', '7笔·abcAd底背驰'];
        }
        if (Math.min(bi2.high, bi4.high, bi6.high) > Math.max(bi2.low, bi4.low, bi6.low) && p(bi7) < p(bi1)) {
          return ['buy', '7笔·aAb底背驰'];
        }
        if (bi2.low > bi4.high && bi4.low > bi6.high && p(bi7) < Math.max(p(bi5), p(bi3), p(bi1))) {
          return ['buy', '7笔·类趋势底背驰'];
        }
      }
      if (
        bi4.low === minL &&
        Math.min(bi1.high, bi3.high) > Math.max(bi1.low, bi3.low) &&
        Math.min(bi5.high, bi7.high) > Math.max(bi5.low, bi7.low) &&
        Math.max(bi4.high, bi6.high) > Math.min(bi3.high, bi4.high) &&
        Math.max(bi1.low, bi3.low) < Math.max(bi5.high, bi7.high)
      ) {
        return ['buy', '7笔·向上中枢完成'];
      }
      if (
        Math.min(bi1.low, bi3.low) === minL &&
        Math.max(bi5.high, bi7.high) === maxH &&
        Math.min(bi5.low, bi7.low) > Math.max(bi1.high, bi3.high) &&
        Math.min(bi1.high, bi3.high) > Math.max(bi1.low, bi3.low)
      ) {
        return ['buy', '7笔·类三买'];
      }
    } else {
      if (bi1.low === minL && bi7.high === maxH) {
        if (bi6.low > Math.min(bi2.high, bi4.high) && Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) && p(bi7) < p(bi5)) {
          return ['sell', '7笔·aAbcd顶背驰'];
        }
        if (Math.min(bi4.high, bi6.high) > Math.max(bi4.low, bi6.low) && Math.max(bi4.low, bi6.low) > bi2.high && p(bi7) < (bi3.high - bi1.low)) {
          return ['sell', '7笔·abcAd顶背驰'];
        }
        if (Math.min(bi2.high, bi4.high, bi6.high) > Math.max(bi2.low, bi4.low, bi6.low) && p(bi7) < p(bi1)) {
          return ['sell', '7笔·aAb顶背驰'];
        }
        if (bi2.high < bi4.low && bi4.high < bi6.low && p(bi7) < Math.max(p(bi5), p(bi3), p(bi1))) {
          return ['sell', '7笔·类趋势顶背驰'];
        }
      }
      if (
        bi4.high === maxH &&
        Math.min(bi1.high, bi3.high) > Math.max(bi1.low, bi3.low) &&
        Math.min(bi5.high, bi7.high) > Math.max(bi5.low, bi7.low) &&
        Math.min(bi4.low, bi6.low) < Math.max(bi3.low, bi4.low) &&
        Math.min(bi1.high, bi3.high) > Math.min(bi5.low, bi7.low)
      ) {
        return ['sell', '7笔·向下中枢完成'];
      }
      if (
        Math.min(bi5.low, bi7.low) === minL &&
        Math.max(bi1.high, bi3.high) === maxH &&
        Math.max(bi7.high, bi5.high) < Math.min(bi1.low, bi3.low) &&
        Math.min(bi1.high, bi3.high) > Math.max(bi1.low, bi3.low)
      ) {
        return ['sell', '7笔·类三卖'];
      }
    }
    return null;
  }

  function evalNineBi(biList) {
    const bis = biList.slice(-9);
    const [bi1, bi2, bi3, bi4, bi5, bi6, bi7, bi8, bi9] = bis;
    const maxH = Math.max(...bis.map(b => b.high));
    const minL = Math.min(...bis.map(b => b.low));
    const p = b => b.power_price;
    if (bi9.direction === 'down') {
      if (minL === bi9.low && maxH === bi1.high) {
        if (
          Math.min(bi2.high, bi4.high, bi6.high, bi8.high) > Math.max(bi2.low, bi4.low, bi6.low, bi8.low) &&
          p(bi9) < p(bi1) && bi3.low >= bi1.low && bi7.high <= bi9.high
        ) {
          return ['buy', '9笔·aAb类一买'];
        }
        if (
          Math.min(bi2.high, bi4.high, bi6.high) > Math.max(bi2.low, bi4.low, bi6.low) &&
          Math.max(bi2.low, bi4.low, bi6.low) > bi8.high && p(bi9) < p(bi7)
        ) {
          return ['buy', '9笔·aAbcd类一买'];
        }
        if (
          bi3.low < bi1.low && bi7.high > bi9.high &&
          Math.min(bi4.high, bi6.high) > Math.max(bi4.low, bi6.low) &&
          (bi1.high - bi3.low) > (bi7.high - bi9.low)
        ) {
          return ['buy', '9笔·ABC类一买'];
        }
        if (
          bi8.high < bi6.low && bi6.low < bi6.high && bi6.high < bi4.low &&
          bi4.low < bi4.high && bi4.high < bi2.low &&
          p(bi9) < Math.max(p(bi1), p(bi3), p(bi5), p(bi7))
        ) {
          return ['buy', '9笔·类趋势一买'];
        }
      }
      if (
        maxH === Math.max(bi1.high, bi3.high) && minL === bi9.low &&
        Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) &&
        Math.min(bi2.low, bi4.low) > Math.max(bi6.high, bi8.high) &&
        Math.min(bi6.high, bi8.high) > Math.max(bi6.low, bi8.low) &&
        p(bi9) < p(bi5)
      ) {
        return ['buy', '9笔·aAbBc类一买'];
      }
      const oddH = Math.max(bi1.high, bi3.high, bi5.high, bi7.high);
      const oddMinH = Math.min(bi1.high, bi3.high, bi5.high, bi7.high);
      const oddMaxL = Math.max(bi1.low, bi3.low, bi5.low, bi7.low);
      if (
        maxH === bi9.high && bi9.high > bi9.low && bi9.low > oddH &&
        oddH > oddMinH && oddMinH > oddMaxL && oddMaxL > Math.min(bi3.low, bi5.low) &&
        Math.min(bi3.low, bi5.low) === minL
      ) {
        return ['buy', '9笔·类三买A'];
      }
      const o3H = Math.max(bi3.high, bi5.high, bi7.high);
      const o3MinH = Math.min(bi3.high, bi5.high, bi7.high);
      const o3MaxL = Math.max(bi3.low, bi5.low, bi7.low);
      if (
        p(bi8) < p(bi2) && maxH === bi9.high && bi9.high > bi9.low && bi9.low > o3H &&
        o3H > o3MinH && o3MinH > o3MaxL && o3MaxL > bi1.low && bi1.low === minL
      ) {
        return ['buy', '9笔·类三买B'];
      }
      if (minL === bi5.low && maxH === bi1.high && bi4.high < bi2.low) {
        const zd = Math.max(bi5.low, bi7.low);
        const zg = Math.min(bi5.high, bi7.high);
        const gg = Math.max(bi5.high, bi7.high);
        if (zg > zd && bi8.high > gg) {
          if (bi9.low > zg) return ['buy', '9笔·ZG三买'];
          if (bi9.high > gg && gg > zg && zg > bi9.low && bi9.low > zd) return ['buy', '9笔·类二买'];
        }
      }
    } else {
      if (maxH === bi9.high && minL === bi1.low) {
        if (
          bi6.low > Math.min(bi2.high, bi4.high) &&
          Math.min(bi2.high, bi4.high) > Math.max(bi2.low, bi4.low) &&
          Math.min(bi6.high, bi8.high) > Math.max(bi6.low, bi8.low) &&
          Math.max(bi2.high, bi4.high) < Math.min(bi6.low, bi8.low) &&
          p(bi9) < p(bi5)
        ) {
          return ['sell', '9笔·aAbBc类一卖'];
        }
        if (
          Math.min(bi2.high, bi4.high, bi6.high, bi8.high) > Math.max(bi2.low, bi4.low, bi6.low, bi8.low) &&
          p(bi9) < p(bi1) && bi3.high <= bi1.high && bi7.low >= bi9.low
        ) {
          return ['sell', '9笔·aAb类一卖'];
        }
        if (
          bi8.low > Math.min(bi2.high, bi4.high, bi6.high) &&
          Math.min(bi2.high, bi4.high, bi6.high) > Math.max(bi2.low, bi4.low, bi6.low) &&
          p(bi9) < p(bi7)
        ) {
          return ['sell', '9笔·aAbcd类一卖'];
        }
        if (
          bi3.high > bi1.high && bi7.low < bi9.low &&
          Math.min(bi4.high, bi6.high) > Math.max(bi4.low, bi6.low) &&
          (bi3.high - bi1.low) > (bi9.high - bi7.low)
        ) {
          return ['sell', '9笔·ABC类一卖'];
        }
        if (
          bi8.low > bi6.high && bi6.high > bi6.low && bi6.low > bi4.high &&
          bi4.high > bi4.low && bi4.low > bi2.high &&
          p(bi9) < Math.max(p(bi1), p(bi3), p(bi5), p(bi7))
        ) {
          return ['sell', '9笔·类趋势一卖'];
        }
      }
      if (
        maxH === bi1.high && minL === bi9.low &&
        bi9.high < Math.max(bi3.low, bi5.low, bi7.low) &&
        Math.max(bi3.low, bi5.low, bi7.low) < Math.min(bi3.high, bi5.high, bi7.high)
      ) {
        return ['sell', '9笔·类三卖A'];
      }
      if (minL === bi1.low && maxH === bi5.high && bi2.high < bi4.low) {
        const zd = Math.max(bi5.low, bi7.low);
        const zg = Math.min(bi5.high, bi7.high);
        const dd = Math.min(bi5.low, bi7.low);
        if (zg > zd && bi8.low < dd) {
          if (bi9.high < zd) return ['sell', '9笔·ZD三卖'];
          if (dd < zd && zd <= bi9.high && bi9.high < zg) return ['sell', '9笔·类二卖'];
        }
      }
    }
    return null;
  }

  function evalV3dMultiBi(biList, barsUbi) {
    if (barsUbi.length > 7) return null;
    if (biList.length >= 14) {
      const hit = evalNineBi(biList);
      if (hit) return hit;
    }
    if (biList.length >= 11) {
      const hit = evalSevenBi(biList);
      if (hit) return hit;
    }
    if (biList.length >= 7) {
      const hit = evalFiveBi(biList);
      if (hit) return hit;
    }
    return null;
  }

  function evalV3eThreeBi(biList, barsUbi) {
    if (biList.length < 7 || barsUbi.length > 7) return null;
    const [bi1, bi2, bi3] = biList.slice(-3);
    let cat = null;
    if (bi3.direction === 'down') {
      if (bi3.low > bi1.high) cat = '向下不重合';
      else if (bi2.low < bi3.low && bi3.low < bi1.high && bi1.high < bi2.high) cat = '向下奔走型';
      else if (bi1.high > bi3.high && bi1.low < bi3.low) cat = '向下收敛';
      else if (bi1.high < bi3.high && bi1.low > bi3.low) cat = '向下扩张';
      else if (bi3.low < bi1.low && bi3.high < bi1.high) cat = bi3.power_price < bi1.power_price ? '向下盘背' : '向下无背';
      if (cat === '向下盘背' || cat === '向下奔走型' || cat === '向下不重合') return ['buy', cat];
    } else {
      if (bi3.high < bi1.low) cat = '向上不重合';
      else if (bi2.low < bi1.low && bi1.low < bi3.high && bi3.high < bi2.high) cat = '向上奔走型';
      else if (bi1.high > bi3.high && bi1.low < bi3.low) cat = '向上收敛';
      else if (bi1.high < bi3.high && bi1.low > bi3.low) cat = '向上扩张';
      else if (bi3.low > bi1.low && bi3.high > bi1.high) cat = bi3.power_price < bi1.power_price ? '向上盘背' : '向上无背';
      if (cat === '向上盘背' || cat === '向上奔走型' || cat === '向上不重合') return ['sell', cat];
    }
    return null;
  }

  function analyzeCzscV3(bars, methodId = 'v3e_three_bi') {
    if (!V3_PRESET_MAP[methodId]) throw new Error(`Unknown V3 method_id: ${methodId}`);
    const v1 = getV1();
    const sma34 = computeSma34(bars || []);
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
            if (r.bi) biList.push(enrichBi(r.bi, v1));
            barsUbi = r.barsB;
          }
        } else {
          const r = v1.checkBi(barsUbi, minBiLen);
          barsUbi = r.barsB;
          if (r.bi) biList.push(enrichBi(r.bi, v1));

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
          if (methodId === 'v3a_bs1') hit = evalV3aBs1(biList);
          else if (methodId === 'v3b_bs2') hit = evalV3bBs2(biList, barsUbi);
          else if (methodId === 'v3c_bs3') hit = evalV3cBs3(biList, sma34, timeToIdx);
          else if (methodId === 'v3d_multi_bi') hit = evalV3dMultiBi(biList, barsUbi);
          else hit = evalV3eThreeBi(biList, barsUbi);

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
          ubi = { direction: 'up', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: v1.fmtDate(ext), end_v: ext.high };
        } else {
          let ext = rawUbi[0];
          rawUbi.forEach(x => { if (x.low < ext.low) ext = x; });
          ubi = { direction: 'down', start_time: lastBi.end_time, start_v: lastBi.end_v, end_time: ext.time, end_dt: v1.fmtDate(ext), end_v: ext.low };
        }
      }
    }

    const zss = getZsSeq(biList, v1);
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
      snr: b.snr,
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

  function markerShortText(methodId, sig) {
    const p = sig.direction === 'buy' ? 'B' : 'S';
    const tag = String(sig.sub_tag || '');
    if (methodId === 'v3a_bs1') return `${p}·${sig.direction === 'buy' ? '一买' : '一卖'}`;
    if (methodId === 'v3b_bs2') return `${p}·${sig.direction === 'buy' ? '二买' : '二卖'}`;
    if (methodId === 'v3c_bs3') return `${p}·${sig.direction === 'buy' ? '三买' : '三卖'}`;
    if (methodId === 'v3d_multi_bi') {
      const m = tag.match(/^(\d+笔)/);
      return `${p}·${m ? m[1] : '多笔'}`;
    }
    if (tag.includes('盘背')) return `${p}·盘背`;
    if (tag.includes('奔走')) return `${p}·奔走`;
    if (tag.includes('不重合')) return `${p}·不重`;
    return `${p}·三笔`;
  }

  function getChartOverlayData(bars, methodId) {
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], zsBoxes: [], markers: [], result: null };
    const mid = methodId || runtime.activeMethodId;
    const res = analyzeCzscV3(bars, mid);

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
        text: markerShortText(mid, s),
        size: 1,
      };
    });

    return { biPoints, ubiPoints, zsBoxes, markers, result: res };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    activeMethodId: 'v3e_three_bi',
    benchmark: null,
  };

  function getActiveLabel() {
    const p = V3_PRESET_MAP[runtime.activeMethodId];
    return p ? p.label : 'V3e·三笔完全分类';
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v3');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v3_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        const v1 = getV1();
        if (tab && tab.style.display !== 'none' && v1.getActiveStage && v1.getActiveStage() === 'v3') {
          renderV3Page();
        }
      }
    } catch (_) {}
  }

  function selectMethod(methodId) {
    if (!V3_PRESET_MAP[methodId]) return;
    runtime.activeMethodId = methodId;
    const v1 = getV1();
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    }
    renderV3Page();
  }

  function buildMethodHeaderBar(sym) {
    const v1 = getV1();
    if (typeof v1.buildStageTabsHtml === 'function') v1.buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V3_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activeMethodId === p.id ? 'active' : ''}" onclick="window.CzscV3Module.selectMethod('${p.id}')" title="${v1.escapeHtml(p.description)}">${v1.escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${v1.buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildBenchmarkHtml(v1) {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.methods)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v3_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const allRows = [bm.v1b_baseline].filter(Boolean).concat(bm.methods);
    const rows = allRows.map(v => {
      const isV3 = v.id !== 'v1_new_6k';
      const isCur = isV3 && runtime.activeMethodId === v.id;
      const clickAttr = isV3
        ? `onclick="window.CzscV3Module.selectMethod('${v1.escapeHtml(v.id)}')"`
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
          <h3>全市场 ${bm.total_symbols} 标的 · V3 中枢与买卖点 vs V1b 基准</h3>
          <span class="ls-tiny">共识别 <b>${bm.total_zs_pivots ?? '--'}</b> 个中枢 · 基准5日 <b>${base.fwd5_up_rate}%</b> · 10日 <b>${base.fwd10_up_rate}%</b></span>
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

  function renderV3Page() {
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

    const activeRes = analyzeCzscV3(workBars, runtime.activeMethodId);
    const activeBt = v1.runV1Backtest(workBars, activeRes.signals, btCfg);
    const activeMeta = V3_PRESET_MAP[runtime.activeMethodId] || V3_PRESETS[0];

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
    ].concat(V3_PRESETS.map(p => {
      const r = p.id === runtime.activeMethodId ? activeRes : analyzeCzscV3(workBars, p.id);
      const bt = p.id === runtime.activeMethodId ? activeBt : v1.runV1Backtest(workBars, r.signals, btCfg);
      return buildCmpRow(p.label, r, bt, runtime.activeMethodId === p.id, `onclick="window.CzscV3Module.selectMethod('${p.id}')"`);
    })).join('');

    const recentZss = (activeRes.zss || []).slice().reverse().slice(0, 8);
    const zsRows = recentZss.length
      ? recentZss.map(z => `
          <tr>
            <td>${v1.escapeHtml(z.start_dt)} ~ ${v1.escapeHtml(z.end_dt)}</td>
            <td>${z.len_bis} 笔</td>
            <td>[${z.zd.toFixed(2)}, ${z.zg.toFixed(2)}]</td>
            <td>${z.zz.toFixed(2)}</td>
            <td class="ls-tiny">[${z.dd.toFixed(2)}, ${z.gg.toFixed(2)}]</td>
          </tr>
        `).join('')
      : '<tr><td colspan="5" class="ls-muted" style="text-align:center;">该区间暂无有效三笔重叠中枢。</td></tr>';

    const recentSigs = activeRes.signals.slice().reverse().slice(0, 18);
    const sigRows = recentSigs.length
      ? recentSigs.map(s => {
          const isBuy = s.direction === 'buy';
          return `
            <tr>
              <td><span class="ls-badge ${isBuy ? 'hit' : 'miss'}">${isBuy ? 'B·买入' : 'S·卖出'}</span></td>
              <td>${v1.escapeHtml(s.confirm_date)}</td>
              <td class="ls-tiny">${v1.escapeHtml(s.peak_date)}</td>
              <td>+${s.lag_bars}K</td>
              <td><span class="czsc-fx-tag strong">${v1.escapeHtml(s.sub_tag)}</span></td>
              <td class="ls-tiny">${s.bi_len}K / ${s.bi_snr}</td>
              <td>${s.confirm_close.toFixed(2)}</td>
              <td>${s.bi_broken_later ? '<span class="czsc-broken-tag">后续破位</span>' : '<span class="up">稳固</span>'}</td>
            </tr>
          `;
        }).join('')
      : '<tr><td colspan="8" class="ls-muted" style="text-align:center;">当前策略在该区间暂无结构信号。</td></tr>';

    const ccy = v1.currencySymbol(sym);

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-draw-polygon"></i> 缠论 V3 中枢与买卖点 · ${v1.escapeHtml(sym)} <span class="sr-period">${v1.fmtDate(workBars[0])} ~ ${v1.fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前策略：<b>${v1.escapeHtml(activeMeta.name)}</b> · ${v1.escapeHtml(activeMeta.description)}（返回图表可实时查看琥珀色中枢区间）</div>
      </div>

      <div class="sr-grid">
        <div class="sr-card"><div class="sr-label">累计收益率</div><div class="sr-val ${activeBt.cumReturn >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cumReturn * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">年化 / 夏普</div><div class="sr-val ${activeBt.cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cagr * 100, 1)}</div><div class="ls-tiny">Sharpe ${v1.round2(activeBt.sharpe)}</div></div>
        <div class="sr-card"><div class="sr-label">最大回撤</div><div class="sr-val down">${v1.pctStr(activeBt.mdd * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">胜率 / 盈亏比</div><div class="sr-val">${v1.round1(activeBt.winRate * 100)}%</div><div class="ls-tiny">PF ${v1.round2(activeBt.profitFactor)} · ${activeBt.totalTrades} 笔</div></div>
        <div class="sr-card"><div class="sr-label">中枢 / 信号</div><div class="sr-val">${activeRes.summary.zsCount} 个</div><div class="ls-tiny">B${activeRes.summary.buyCount}/S${activeRes.summary.sellCount} · 破位 ${activeRes.summary.biBreakRate}%</div></div>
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
          <h3>当前标的 ${v1.escapeHtml(sym)} · V3 五大策略 vs V1b 基准对照</h3>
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
          <h3>已识别中枢（ZS）列表（最新 ${recentZss.length} 个有效中枢）</h3>
          <span class="ls-tiny">ZG=前三笔高点最小值 · ZD=前三笔低点最大值 · ZZ=中枢中轴</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>区间时间</th><th>笔数</th><th>中枢区 [ZD, ZG]</th><th>中轴 ZZ</th><th>极值 [DD, GG]</th></tr>
            </thead>
            <tbody>${zsRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期 V3 中枢与形态信号（无未来函数 · 执行价=确认日收盘）</h3>
          <span class="ls-tiny">来源：${v1.escapeHtml(activeMeta.source)}</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>方向</th><th>确认日</th><th>极值日</th><th>滞后</th><th>形态分类</th><th>笔长/SNR</th><th>确认价</th><th>结构稳固性</th></tr>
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
    V3_PRESETS,
    zsIsValid,
    getZsSeq,
    analyzeCzscV3,
    getChartOverlayData,
    initBenchmark,
    selectMethod,
    renderV3Page,
    getActiveMethodId: () => runtime.activeMethodId,
    getActiveLabel,
  };

  root.CzscV3Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
