/* ============================================================
 * CZSC V2 “当下笔结束” 五大流派引擎（零未来函数）
 * 严格复用 CzscV1Module 的 removeInclude / checkFx / checkFxs / checkBi / runV1Backtest
 * 导出：window.CzscV2Module / module.exports
 * ============================================================ */
(function (root) {
  'use strict';

  function getV1() {
    if (root.CzscV1Module) return root.CzscV1Module;
    if (typeof require === 'function') return require('./czsc_v1_engine.js');
    throw new Error('CzscV1Module must be loaded before CzscV2Module');
  }

  const V2_VERIFY_MAX_UBI = 7;

  const V2_PRESETS = [
    {
      id: 'v2a_pause',
      label: 'V2a·分型停顿',
      short_tag: '停顿',
      name: 'V2a 分型停顿 (V230406/V230106)',
      description: '分型形成后等待后续K线收盘站稳分型第3根K线极值（强实体突破整个分型标记为强停顿），过滤假毛刺。',
      source: 'zdy_bi_end_V230406 + byi_bi_end_V230106',
    },
    {
      id: 'v2b_verify_fx',
      label: 'V2b·验证分型',
      short_tag: '验证',
      name: 'V2b 验证分型 (V230107)',
      description: '要求未完成笔内出现同向二次分型且不再创新低/新高（底抬高/顶降低）形成双确认，降低抄底接刀风险。',
      source: 'byi_bi_end_V230107',
    },
    {
      id: 'v2c_biaoli',
      label: 'V2c·表里关系',
      short_tag: '表里',
      name: 'V2c 表里关系 (V230101)',
      description: '未完成笔长度超过7根无包含K线且同向分型延伸时判定表里一致转折，用时间与结构换取更高确定性。',
      source: 'cxt_bi_status_V230101',
    },
    {
      id: 'v2d_mini_zs',
      label: 'V2d·小中枢波峰',
      short_tag: '中枢',
      name: 'V2d 笔内小中枢波峰 (V230618)',
      description: '将笔内K线价格区间映射到100分位统计重叠波峰数作为近似次级别中枢，并要求内部最后两段分型振幅收敛。',
      source: 'cxt_bi_end_V230618',
    },
    {
      id: 'v2e_fast_break',
      label: 'V2e·快速突破',
      short_tag: '快突',
      name: 'V2e 快速反向突破 (V230815)',
      description: '成笔后前4根无包含K线内迅速反向突破前一笔极值（反包上破/下破），捕捉V型反转与剧烈洗盘。',
      source: 'cxt_bi_end_V230815',
    },
  ];

  const V2_PRESET_MAP = {};
  V2_PRESETS.forEach(p => { V2_PRESET_MAP[p.id] = p; });

  function solid(b) { return Math.abs(Number(b.close) - Number(b.open)); }
  function upper(b) { return Number(b.high) - Math.max(Number(b.open), Number(b.close)); }
  function lower(b) { return Math.min(Number(b.open), Number(b.close)) - Number(b.low); }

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

  function calZsNumber(rawBars) {
    const sample = rawBars.slice(0, -1);
    if (sample.length < 2) return 0;
    let maxP = -Infinity;
    let minP = Infinity;
    for (let i = 0; i < sample.length; i++) {
      const h = Number(sample[i].high);
      const l = Number(sample[i].low);
      if (h > maxP) maxP = h;
      if (l < minP) minP = l;
    }
    const rng = maxP - minP;
    if (rng <= 0) return 0;

    const counts = new Array(101).fill(0);
    for (let i = 0; i < sample.length; i++) {
      const hiIdx = Math.min(100, Math.max(0, Math.trunc(100.0 * (Number(sample[i].high) - minP) / rng)));
      const loIdx = Math.min(100, Math.max(0, Math.trunc(100.0 * (Number(sample[i].low) - minP) / rng)));
      for (let k = loIdx; k <= hiIdx; k++) counts[k] += 1;
    }

    let peakCount = 0;
    for (let k = 1; k < 100; k++) {
      if (counts[k] === 1 && counts[k] < counts[k - 1]) peakCount += 1;
    }
    return peakCount;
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

  function evalV2Signal(methodId, biList, barsUbi, bar, v1, verifyMaxUbi) {
    if (!biList.length || !barsUbi.length) return null;
    const lastBi = biList[biList.length - 1];
    const dir = lastBi.direction;
    const barTime = bar.time;
    const barClose = Number(bar.close);
    const barOpen = Number(bar.open);

    if (methodId === 'v2a_pause') {
      if (biList.length < 3 || barsUbi.length < 4 || barsUbi.length > 6 || lastBi.length < 6) return null;
      const k3Raws = lastBi.fx_b.elements[2].elements || [];
      if (!k3Raws.length || barTime <= k3Raws[k3Raws.length - 1].time) return null;
      let k3High = -Infinity;
      let k3Low = Infinity;
      for (let i = 0; i < k3Raws.length; i++) {
        const h = Number(k3Raws[i].high);
        const l = Number(k3Raws[i].low);
        if (h > k3High) k3High = h;
        if (l < k3Low) k3Low = l;
      }
      const fxRaws = rawBarsOfFx(lastBi.fx_b);
      const sBody = solid(bar);
      const wickMax = Math.max(upper(bar), lower(bar));
      if (dir === 'down' && barClose > k3High) {
        let fxHi = -Infinity;
        for (let i = 0; i < fxRaws.length; i++) if (Number(fxRaws[i].high) > fxHi) fxHi = Number(fxRaws[i].high);
        const isStrong = barClose > fxHi && barClose > barOpen && sBody > wickMax;
        return ['buy', isStrong ? '强停顿' : '标准停顿'];
      }
      if (dir === 'up' && barClose < k3Low) {
        let fxLo = Infinity;
        for (let i = 0; i < fxRaws.length; i++) if (Number(fxRaws[i].low) < fxLo) fxLo = Number(fxRaws[i].low);
        const isStrong = barClose < fxLo && barClose < barOpen && sBody > wickMax;
        return ['sell', isStrong ? '强停顿' : '标准停顿'];
      }
      return null;
    }

    if (methodId === 'v2b_verify_fx') {
      if (biList.length < 3 || barsUbi.length > verifyMaxUbi) return null;
      const ubiFxs = v1.checkFxs(barsUbi);
      if (ubiFxs.length < 3) return null;
      const fx1 = ubiFxs[ubiFxs.length - 3];
      const fx2 = ubiFxs[ubiFxs.length - 2];
      const fx3 = ubiFxs[ubiFxs.length - 1];
      const fx3Elems = fx3.elements[2].elements || [];
      const fx3LastRaw = fx3Elems[fx3Elems.length - 1];
      if (!fx3LastRaw) return null;
      if (!(lastBi.fx_b.time === fx1.time && fx1.mark === fx3.mark && barTime === fx3LastRaw.time)) return null;
      const raws12 = rawBarsOfFx(fx1).concat(rawBarsOfFx(fx2));
      let hiC = -Infinity;
      let loC = Infinity;
      for (let i = 0; i < raws12.length; i++) {
        const c = Number(raws12[i].close);
        if (c > hiC) hiC = c;
        if (c < loC) loC = c;
      }
      const sBody = solid(bar);
      const wickMax = Math.max(upper(bar), lower(bar));
      if (dir === 'down' && fx1.mark === 'D' && fx3.low > fx1.low) {
        const isStrong = sBody > wickMax && barClose > barOpen && barClose > hiC;
        return ['buy', isStrong ? '强验证' : '弱验证'];
      }
      if (dir === 'up' && fx1.mark === 'G' && fx3.high < fx1.high) {
        const isStrong = sBody > wickMax && barClose < barOpen && barClose < loC;
        return ['sell', isStrong ? '强验证' : '弱验证'];
      }
      return null;
    }

    if (methodId === 'v2c_biaoli') {
      if (biList.length < 3) return null;
      const ubiFxs = v1.checkFxs(barsUbi);
      if (!ubiFxs.length) return null;
      const v1State = dir === 'down'
        ? (barsUbi.length > 7 ? '向上' : '向下')
        : (barsUbi.length > 7 ? '向下' : '向上');
      const lastUfx = ubiFxs[ubiFxs.length - 1];
      const v2State = lastUfx.mark === 'D'
        ? (v1State === '向下' ? '底分' : '延伸')
        : (v1State === '向上' ? '顶分' : '延伸');
      if (dir === 'down' && v1State === '向上' && v2State === '延伸') return ['buy', '向上延伸'];
      if (dir === 'up' && v1State === '向下' && v2State === '延伸') return ['sell', '向下延伸'];
      return null;
    }

    if (methodId === 'v2d_mini_zs') {
      if (biList.length < 7 || barsUbi.length > 5) return null;
      const zsCount = calZsNumber(rawBarsOfBi(lastBi));
      const biFxs = v1.checkFxs(lastBi.bars);
      if (
        biFxs.length >= 4 &&
        zsCount >= 1 &&
        Math.abs(biFxs[biFxs.length - 4].fx - biFxs[biFxs.length - 3].fx) >
          Math.abs(biFxs[biFxs.length - 2].fx - biFxs[biFxs.length - 1].fx)
      ) {
        return [dir === 'down' ? 'buy' : 'sell', `${zsCount}小中枢`];
      }
      return null;
    }

    if (methodId === 'v2e_fast_break') {
      if (biList.length < 5 || barsUbi.length >= 5) return null;
      const lastNb = barsUbi[barsUbi.length - 1];
      if (dir === 'down' && lastNb.high > lastBi.high) return ['buy', '反包上破'];
      if (dir === 'up' && lastNb.low < lastBi.low) return ['sell', '反包下破'];
      return null;
    }

    throw new Error(`Unknown V2 method_id: ${methodId}`);
  }

  function analyzeCzscV2(bars, methodId = 'v2a_pause', verifyMaxUbi = V2_VERIFY_MAX_UBI) {
    if (!V2_PRESET_MAP[methodId]) throw new Error(`Unknown V2 method_id: ${methodId}`);
    const v1 = getV1();
    const minBiLen = 6;
    const enableInc = true;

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
              if ((fxA.mark === 'D' && fx.low <= fxA.low) || (fxA.mark === 'G' && fx.high >= fxA.high)) {
                fxA = fx;
              }
            }
            const t0 = fxA.elements[0].time;
            barsUbi = barsUbi.filter(x => x.time >= t0);
            const r = v1.checkBi(barsUbi, minBiLen);
            if (r.bi) biList.push(r.bi);
            barsUbi = r.barsB;
          }
        } else {
          const r = v1.checkBi(barsUbi, minBiLen);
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
        const peakIdx = lastBi.fx_b.raw_idx;
        if (!emittedKeys.has(sigKey) && i > peakIdx) {
          const hit = evalV2Signal(methodId, biList, barsUbi, bar, v1, verifyMaxUbi);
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

  function getChartOverlayData(bars, methodId) {
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], markers: [], result: null };
    const mid = methodId || runtime.activeMethodId;
    const verifyMax = (runtime.benchmark && runtime.benchmark.verify_max_ubi) || V2_VERIFY_MAX_UBI;
    const res = analyzeCzscV2(bars, mid, verifyMax);
    const meta = V2_PRESET_MAP[mid] || V2_PRESETS[0];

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
      const label = mid === 'v2d_mini_zs' ? s.sub_tag : meta.short_tag;
      return {
        time: Number(s.confirm_time),
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: isBuy ? '#00FFD1' : '#FF5E5E',
        shape: isBuy ? 'arrowUp' : 'arrowDown',
        text: `${isBuy ? 'B' : 'S'}·${label}`,
        size: 1,
      };
    });

    return { biPoints, ubiPoints, markers, result: res };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    activeMethodId: 'v2a_pause',
    benchmark: null,
  };

  function getActiveLabel() {
    const p = V2_PRESET_MAP[runtime.activeMethodId];
    return p ? p.label : 'V2a·分型停顿';
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v2');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v2_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        const v1 = getV1();
        if (tab && tab.style.display !== 'none' && v1.getActiveStage && v1.getActiveStage() === 'v2') {
          renderV2Page();
        }
      }
    } catch (_) {}
  }

  function selectMethod(methodId) {
    if (!V2_PRESET_MAP[methodId]) return;
    runtime.activeMethodId = methodId;
    const v1 = getV1();
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    }
    renderV2Page();
  }

  function buildMethodHeaderBar(sym) {
    const v1 = getV1();
    if (typeof v1.buildStageTabsHtml === 'function') v1.buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V2_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activeMethodId === p.id ? 'active' : ''}" onclick="window.CzscV2Module.selectMethod('${p.id}')" title="${v1.escapeHtml(p.description)}">${v1.escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${v1.buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildBenchmarkHtml(v1) {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.methods)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v2_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const allRows = [bm.v1b_baseline].filter(Boolean).concat(bm.methods);
    const rows = allRows.map(v => {
      const isV2 = v.id !== 'v1_new_6k';
      const isCur = isV2 && runtime.activeMethodId === v.id;
      const clickAttr = isV2
        ? `onclick="window.CzscV2Module.selectMethod('${v1.escapeHtml(v.id)}')"`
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
          <h3>全市场 ${bm.total_symbols} 标的 · V2 五大笔结束流派 vs V1b 基准</h3>
          <span class="ls-tiny">基准5日 <b>${base.fwd5_up_rate}%</b> · 10日 <b>${base.fwd10_up_rate}%</b> · 零未来函数</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>流派</th><th>买/卖</th><th>滞后</th><th>破位率</th><th>5日(超额)</th><th>10日(超额)</th><th>胜率(笔)</th><th>盈亏比</th><th>中位年化</th><th>中位回撤</th><th>夏普</th></tr>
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
              <tr><th>流派</th><th>牛市 5日(超额)</th><th>震荡 5日(超额)</th><th>熊市 5日(超额)</th></tr>
            </thead>
            <tbody>${regimeRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderV2Page() {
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
    const verifyMax = (runtime.benchmark && runtime.benchmark.verify_max_ubi) || V2_VERIFY_MAX_UBI;

    const activeRes = analyzeCzscV2(workBars, runtime.activeMethodId, verifyMax);
    const activeBt = v1.runV1Backtest(workBars, activeRes.signals, btCfg);
    const activeMeta = V2_PRESET_MAP[runtime.activeMethodId] || V2_PRESETS[0];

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
    ].concat(V2_PRESETS.map(p => {
      const r = p.id === runtime.activeMethodId ? activeRes : analyzeCzscV2(workBars, p.id, verifyMax);
      const bt = p.id === runtime.activeMethodId ? activeBt : v1.runV1Backtest(workBars, r.signals, btCfg);
      return buildCmpRow(p.label, r, bt, runtime.activeMethodId === p.id, `onclick="window.CzscV2Module.selectMethod('${p.id}')"`);
    })).join('');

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
      : '<tr><td colspan="8" class="ls-muted" style="text-align:center;">当前流派在该区间暂无触发信号。</td></tr>';

    const ccy = v1.currencySymbol(sym);

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-bolt"></i> 缠论 V2 笔结束验证 · ${v1.escapeHtml(sym)} <span class="sr-period">${v1.fmtDate(workBars[0])} ~ ${v1.fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前流派：<b>${v1.escapeHtml(activeMeta.name)}</b> · ${v1.escapeHtml(activeMeta.description)}</div>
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
          <h3>当前标的 ${v1.escapeHtml(sym)} · V2 五流派 vs V1b 基准对照</h3>
          <span class="ls-tiny">点击任意行切换流派并同步主 K 线图</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>流派</th><th>买/卖</th><th>滞后</th><th>破位率</th><th>胜率(笔)</th><th>累计收益</th><th>最大回撤</th><th>夏普</th><th>盈亏比</th></tr>
            </thead>
            <tbody>${cmpRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期 V2 笔结束信号（无未来函数 · 执行价=确认日收盘）</h3>
          <span class="ls-tiny">来源：${v1.escapeHtml(activeMeta.source)}</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>方向</th><th>确认日</th><th>极值日</th><th>滞后</th><th>子类型</th><th>笔长/SNR</th><th>确认价</th><th>结构稳固性</th></tr>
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
    V2_PRESETS,
    V2_VERIFY_MAX_UBI,
    calZsNumber,
    analyzeCzscV2,
    getChartOverlayData,
    initBenchmark,
    selectMethod,
    renderV2Page,
    getActiveMethodId: () => runtime.activeMethodId,
    getActiveLabel,
  };

  root.CzscV2Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
