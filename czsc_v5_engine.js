/* ============================================================
 * CZSC V5 多级别联立共振引擎（周K + 日K，严格因果无未来函数）
 * 仅使用已完结自然周推进周线 CZSC 状态机，并输出紫色周线大中枢 wkZsBoxes
 * 导出：window.CzscV5Module / module.exports
 * ============================================================ */
(function (root) {
  'use strict';

  function getV1() {
    if (root.CzscV1Module) return root.CzscV1Module;
    if (typeof require === 'function') return require('./czsc_v1_engine.js');
    throw new Error('CzscV1Module must be loaded before CzscV5Module');
  }

  function getV3() {
    if (root.CzscV3Module) return root.CzscV3Module;
    if (typeof require === 'function') return require('./czsc_v3_engine.js');
    throw new Error('CzscV3Module must be loaded before CzscV5Module');
  }

  const V5_PRESETS = [
    {
      id: 'v5a_zs_resonance',
      label: 'V5a·大小中枢共振',
      short_tag: '共振',
      name: 'V5a 大小级别中枢共振 (V221221)',
      description: '周线与日线最近三笔均构成有效中枢，日线中枢低点高于周线中轴且日线向下笔完成触发共振买点。',
      source: 'cxt_zhong_shu_gong_zhen_V221221',
    },
    {
      id: 'v5b_wk_trend_d_bs',
      label: 'V5b·周顺势日底分',
      short_tag: '周顺',
      name: 'V5b 周顺势 + 日笔买卖',
      description: '仅在周线向上运行且收盘高于已完结周MA20时参与日线向下笔底分型；周线转弱或破周MA20时逢顶分型离场。',
      source: 'Multi-timeframe trend filter (Weekly BI + MA20)',
    },
    {
      id: 'v5c_wk_zs_break',
      label: 'V5c·跨级别三买卖',
      short_tag: '跨三',
      name: 'V5c 跨级别周中枢三买卖',
      description: '突破最近已确认周线中枢 ZG 后日线回踩不破 ZG 视为跨级别三买；跌破 ZD 或上方笔背驰离场。',
      source: 'Weekly ZS breakout + Daily pullback',
    },
    {
      id: 'v5d_wk_d_pause',
      label: 'V5d·区间套周日停顿',
      short_tag: '区套',
      name: 'V5d 区间套周日停顿共振',
      description: '周线向下笔已成笔确认且日线同步向下笔后出现分型停顿（收盘站稳k3高点），双周期同步锁定拐点。',
      source: 'Weekly BI + Daily pause resonance',
    },
  ];

  const V5_PRESET_MAP = {};
  V5_PRESETS.forEach(p => { V5_PRESET_MAP[p.id] = p; });

  function weekMondayKey(dateStr) {
    const parts = String(dateStr).slice(0, 10).split('-').map(Number);
    const ts = Math.floor(Date.UTC(parts[0], parts[1] - 1, parts[2]) / 1000);
    const dow = (new Date(ts * 1000).getUTCDay() + 6) % 7;
    return ts - dow * 86400;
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

  function enrichBiPower(bi, v1) {
    bi.power_price = v1.round2(Math.abs(bi.fx_b.fx - bi.fx_a.fx));
    return bi;
  }

  function stepCzscState(barsUbi, biList, bar, rawIdx, minBiLen, v1, signalByKey) {
    if (barsUbi.length < 2) {
      barsUbi.push(newBarFromRaw(bar, rawIdx, v1));
    } else {
      const res = v1.removeInclude(barsUbi[barsUbi.length - 2], barsUbi[barsUbi.length - 1], bar, rawIdx, true);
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
          if (r.bi) biList.push(enrichBiPower(r.bi, v1));
          barsUbi = r.barsB;
        }
      } else {
        const r = v1.checkBi(barsUbi, minBiLen);
        barsUbi = r.barsB;
        if (r.bi) biList.push(enrichBiPower(r.bi, v1));

        const lastBi = biList[biList.length - 1];
        const tail = barsUbi[barsUbi.length - 1];
        if ((lastBi.direction === 'up' && tail.high > lastBi.high) || (lastBi.direction === 'down' && tail.low < lastBi.low)) {
          if (signalByKey) {
            const brokenKey = `${lastBi.end_time}:${lastBi.direction}`;
            if (signalByKey.has(brokenKey)) signalByKey.get(brokenKey).bi_broken_later = true;
          }
          const anchorT = lastBi.bars[lastBi.bars.length - 2].time;
          barsUbi = lastBi.bars.slice(0, -2).concat(barsUbi.filter(x => x.time >= anchorT));
          biList.pop();
        }
      }
    }
    return barsUbi;
  }

  function evalV5Signal(methodId, wkBiList, wkZss, wkMa20, dBiList, dBarsUbi, bar) {
    if (methodId === 'v5a_zs_resonance') {
      if (wkBiList.length < 5 || dBiList.length < 5) return null;
      const w3 = wkBiList.slice(-3);
      const d3 = dBiList.slice(-3);
      const wZg = Math.min(...w3.map(b => b.high));
      const wZd = Math.max(...w3.map(b => b.low));
      const wZz = wZd + (wZg - wZd) / 2.0;
      const dZg = Math.min(...d3.map(b => b.high));
      const dZd = Math.max(...d3.map(b => b.low));
      const dDd = Math.min(...d3.map(b => b.low));
      const dGg = Math.max(...d3.map(b => b.high));
      if (!(wZd < wZg && dZd < dZg)) return null;
      if (dDd > wZz && dBiList[dBiList.length - 1].direction === 'down') return ['buy', '周中轴上共振买'];
      if (dGg < wZz && dBiList[dBiList.length - 1].direction === 'up') return ['sell', '周中轴下共振卖'];
      return null;
    }

    if (methodId === 'v5b_wk_trend_d_bs') {
      if (wkBiList.length < 2 || wkMa20 === null || dBiList.length < 3) return null;
      const wkDir = wkBiList[wkBiList.length - 1].direction === 'down' ? 'up' : 'down';
      const dLastDir = dBiList[dBiList.length - 1].direction;
      if (wkDir === 'up' && Number(bar.close) > wkMa20 && dLastDir === 'down') return ['buy', '周多·日底分'];
      if ((wkDir === 'down' || Number(bar.close) < wkMa20) && dLastDir === 'up') return ['sell', '周弱·日顶分'];
      return null;
    }

    if (methodId === 'v5c_wk_zs_break') {
      if (!wkZss.length || dBiList.length < 3) return null;
      const wzs = wkZss[wkZss.length - 1];
      const dLast = dBiList[dBiList.length - 1];
      const dPrev3 = dBiList[dBiList.length - 3];
      if (dLast.direction === 'down' && dLast.low > wzs.zg) return ['buy', '跨级别三买'];
      if (dLast.direction === 'up') {
        if (dLast.high < wzs.zd) return ['sell', '跨级别三卖'];
        if (dLast.high > wzs.zg && dLast.high > dPrev3.high && dLast.power_price < dPrev3.power_price) {
          return ['sell', '周上背驰卖'];
        }
      }
      return null;
    }

    if (methodId === 'v5d_wk_d_pause') {
      if (wkBiList.length < 3 || dBiList.length < 3 || dBarsUbi.length < 4 || dBarsUbi.length > 6) return null;
      const dLast = dBiList[dBiList.length - 1];
      if (dLast.length < 6) return null;
      const k3Raws = dLast.fx_b.elements[2].elements || [];
      if (!k3Raws.length || bar.time <= k3Raws[k3Raws.length - 1].time) return null;
      const k3High = Math.max(...k3Raws.map(r => Number(r.high)));
      const k3Low = Math.min(...k3Raws.map(r => Number(r.low)));
      const wkDir = wkBiList[wkBiList.length - 1].direction;
      if (wkDir === 'down' && dLast.direction === 'down' && Number(bar.close) > k3High) return ['buy', '周底·日停顿'];
      if (wkDir === 'up' && dLast.direction === 'up' && Number(bar.close) < k3Low) return ['sell', '周顶·日停顿'];
      return null;
    }

    throw new Error(`Unknown V5 method_id: ${methodId}`);
  }

  function analyzeCzscV5(bars, methodId = 'v5b_wk_trend_d_bs') {
    if (!V5_PRESET_MAP[methodId]) throw new Error(`Unknown V5 method_id: ${methodId}`);
    const v1 = getV1();
    const v3 = getV3();

    let wkBarsUbi = [];
    const wkBiList = [];
    let wkZss = [];
    const completedWkCloses = [];
    let wkMa20 = null;
    let curWkKey = null;
    let curWkBar = null;
    let wkRawIdx = 0;

    let dBarsUbi = [];
    const dBiList = [];
    const emittedKeys = new Set();
    const signalByKey = new Map();
    const signals = [];

    for (let i = 0; i < (bars || []).length; i++) {
      const bar = bars[i];
      const dt = v1.fmtDate(bar);
      const wkKey = weekMondayKey(dt);
      if (curWkKey === null) {
        curWkKey = wkKey;
        curWkBar = {
          time: bar.time, date: dt,
          open: Number(bar.open), high: Number(bar.high),
          low: Number(bar.low), close: Number(bar.close),
          volume: Number(bar.volume || 0),
        };
      } else if (wkKey !== curWkKey) {
        completedWkCloses.push(curWkBar.close);
        if (completedWkCloses.length >= 20) {
          let s = 0;
          for (let k = completedWkCloses.length - 20; k < completedWkCloses.length; k++) s += completedWkCloses[k];
          wkMa20 = s / 20.0;
        }
        wkBarsUbi = stepCzscState(wkBarsUbi, wkBiList, curWkBar, wkRawIdx, 5, v1, null);
        wkRawIdx += 1;
        wkZss = v3.getZsSeq(wkBiList, v1);

        curWkKey = wkKey;
        curWkBar = {
          time: bar.time, date: dt,
          open: Number(bar.open), high: Number(bar.high),
          low: Number(bar.low), close: Number(bar.close),
          volume: Number(bar.volume || 0),
        };
      } else {
        curWkBar.time = bar.time;
        curWkBar.date = dt;
        if (Number(bar.high) > curWkBar.high) curWkBar.high = Number(bar.high);
        if (Number(bar.low) < curWkBar.low) curWkBar.low = Number(bar.low);
        curWkBar.close = Number(bar.close);
        curWkBar.volume += Number(bar.volume || 0);
      }

      dBarsUbi = stepCzscState(dBarsUbi, dBiList, bar, i, 6, v1, signalByKey);

      if (dBiList.length) {
        const lastBi = dBiList[dBiList.length - 1];
        const sigKey = `${lastBi.end_time}:${lastBi.direction}`;
        const peakIdx = lastBi.fx_b.raw_idx;
        if (!emittedKeys.has(sigKey) && i > peakIdx) {
          const hit = evalV5Signal(methodId, wkBiList, wkZss, wkMa20, dBiList, dBarsUbi, bar);
          if (hit) {
            const [sigDir, subTag] = hit;
            emittedKeys.add(sigKey);
            const sig = {
              confirm_idx: i,
              confirm_time: bar.time,
              confirm_date: dt,
              confirm_close: v1.round2(Number(bar.close)),
              peak_idx: peakIdx,
              peak_time: lastBi.end_time,
              peak_date: lastBi.end_dt,
              peak_price: v1.round2(lastBi.end_v),
              lag_bars: i - peakIdx,
              direction: sigDir,
              sub_tag: subTag,
              wk_bi_dir: wkBiList.length ? wkBiList[wkBiList.length - 1].direction : 'none',
              wk_ma20: wkMa20 !== null ? v1.round2(wkMa20) : null,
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
    if (dBiList.length && dBarsUbi.length) {
      const lastBi = dBiList[dBiList.length - 1];
      const rawUbi = [];
      dBarsUbi.forEach(nb => (nb.elements || []).forEach(e => rawUbi.push(e)));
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

    const cleanBi = b => ({
      start_dt: b.start_dt, end_dt: b.end_dt,
      start_time: b.start_time, end_time: b.end_time,
      direction: b.direction,
      start_v: v1.round2(b.start_v), end_v: v1.round2(b.end_v),
      high: v1.round2(b.high), low: v1.round2(b.low),
      length: b.length, snr: b.snr, fx_b_power: b.fx_b.power_str,
    });

    const buys = signals.filter(s => s.direction === 'buy').length;
    const sells = signals.filter(s => s.direction === 'sell').length;
    const avgLag = signals.length ? v1.round2(signals.reduce((a, b) => a + b.lag_bars, 0) / signals.length) : 0;
    const brokenCnt = signals.filter(s => s.bi_broken_later).length;
    const breakRate = signals.length ? v1.round1((brokenCnt / signals.length) * 100) : 0;

    return {
      method_id: methodId,
      bis: dBiList.map(cleanBi),
      ubi,
      wk_bis: wkBiList.map(cleanBi),
      wk_zss: wkZss,
      signals,
      summary: {
        biCount: dBiList.length,
        wkBiCount: wkBiList.length,
        wkZsCount: wkZss.length,
        buyCount: buys,
        sellCount: sells,
        avgLagBars: avgLag,
        biBreakRate: breakRate,
      },
    };
  }

  function getChartOverlayData(bars, methodId) {
    if (!Array.isArray(bars) || bars.length < 10) return { biPoints: [], ubiPoints: [], wkZsBoxes: [], markers: [], result: null };
    const mid = methodId || runtime.activeMethodId;
    const res = analyzeCzscV5(bars, mid);
    const meta = V5_PRESET_MAP[mid] || V5_PRESETS[0];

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

    const wkZsBoxes = (res.wk_zss || []).slice(-10).filter(z => z.end_time > z.start_time && z.zg > z.zd);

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

    return { biPoints, ubiPoints, wkZsBoxes, markers, result: res };
  }

  // ── Browser Runtime Controller ────────────────────────────

  const runtime = {
    activeMethodId: 'v5b_wk_trend_d_bs',
    benchmark: null,
  };

  function getActiveLabel() {
    const p = V5_PRESET_MAP[runtime.activeMethodId];
    return p ? p.label : 'V5b·周顺势日底分';
  }

  async function initBenchmark() {
    if (typeof fetch !== 'function') return;
    try {
      let data = null;
      if (root.QuantApi && typeof root.QuantApi.getJson === 'function') {
        data = await root.QuantApi.getJson('/api/v1/strategy/benchmarks?stage=v5');
      }
      if (!data) {
        const wrapUrl = typeof root.getCacheUrl === 'function' ? root.getCacheUrl : (u => u);
        const res = await fetch(wrapUrl('./czsc_v5_benchmark.json'));
        if (res.ok) data = await res.json();
      }
      if (data) {
        runtime.benchmark = data;
        const tab = document.getElementById('tabStrategy');
        const v1 = getV1();
        if (tab && tab.style.display !== 'none' && v1.getActiveStage && v1.getActiveStage() === 'v5') {
          renderV5Page();
        }
      }
    } catch (_) {}
  }

  function selectMethod(methodId) {
    if (!V5_PRESET_MAP[methodId]) return;
    runtime.activeMethodId = methodId;
    const v1 = getV1();
    if (typeof v1.updateSidebarVerBadge === 'function') v1.updateSidebarVerBadge();
    if (typeof root.loadSignals === 'function') {
      root.loadSignals(v1.getRuntimeSymbol(), root.currentTF || '1d');
    }
    renderV5Page();
  }

  function buildMethodHeaderBar(sym) {
    const v1 = getV1();
    if (typeof v1.buildStageTabsHtml === 'function') v1.buildStageTabsHtml();
    const bar = document.getElementById('czscVersionBar');
    if (!bar) return;
    const pills = V5_PRESETS.map(p =>
      `<button type="button" class="czsc-v-pill ${runtime.activeMethodId === p.id ? 'active' : ''}" onclick="window.CzscV5Module.selectMethod('${p.id}')" title="${v1.escapeHtml(p.description)}">${v1.escapeHtml(p.label)}</button>`
    ).join('');
    bar.innerHTML = `${v1.buildSymbolSelectHtml(sym)}<div class="czsc-preset-bar">${pills}</div>`;
  }

  function buildBenchmarkHtml(v1) {
    const bm = runtime.benchmark;
    if (!bm || !Array.isArray(bm.methods)) {
      return '<div class="ls-empty-inline">暂未加载到 <code>czsc_v5_benchmark.json</code>。</div>';
    }
    const base = bm.baseline || {};
    const allRows = [bm.v1b_baseline].filter(Boolean).concat(bm.methods);
    const rows = allRows.map(v => {
      const isV5 = v.id !== 'v1_new_6k';
      const isCur = isV5 && runtime.activeMethodId === v.id;
      const clickAttr = isV5
        ? `onclick="window.CzscV5Module.selectMethod('${v1.escapeHtml(v.id)}')"`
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
          <h3>全市场 ${bm.total_symbols} 标的 · V5 多级别共振 vs V1b 基准</h3>
          <span class="ls-tiny">共识别 <b>${bm.total_wk_zs_pivots ?? '--'}</b> 个周线中枢 · 基准5日 <b>${base.fwd5_up_rate}%</b> · 10日 <b>${base.fwd10_up_rate}%</b></span>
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

  function renderV5Page() {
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

    const activeRes = analyzeCzscV5(workBars, runtime.activeMethodId);
    const activeBt = v1.runV1Backtest(workBars, activeRes.signals, btCfg);
    const activeMeta = V5_PRESET_MAP[runtime.activeMethodId] || V5_PRESETS[0];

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
    ].concat(V5_PRESETS.map(p => {
      const r = p.id === runtime.activeMethodId ? activeRes : analyzeCzscV5(workBars, p.id);
      const bt = p.id === runtime.activeMethodId ? activeBt : v1.runV1Backtest(workBars, r.signals, btCfg);
      return buildCmpRow(p.label, r, bt, runtime.activeMethodId === p.id, `onclick="window.CzscV5Module.selectMethod('${p.id}')"`);
    })).join('');

    const wkZss = (activeRes.wk_zss || []).slice().reverse().slice(0, 6);
    const wkZsRows = wkZss.length
      ? wkZss.map(z => `
          <tr>
            <td>${v1.escapeHtml(z.start_dt)} ~ ${v1.escapeHtml(z.end_dt)}</td>
            <td>${z.len_bis} 笔</td>
            <td>[${z.zd.toFixed(2)}, ${z.zg.toFixed(2)}]</td>
            <td>${z.zz.toFixed(2)}</td>
            <td class="ls-tiny">[${z.dd.toFixed(2)}, ${z.gg.toFixed(2)}]</td>
          </tr>
        `).join('')
      : '<tr><td colspan="5" class="ls-muted" style="text-align:center;">该区间已完结周线暂无有效三笔重叠中枢。</td></tr>';

    const recentSigs = activeRes.signals.slice().reverse().slice(0, 18);
    const sigRows = recentSigs.length
      ? recentSigs.map(s => {
          const isBuy = s.direction === 'buy';
          return `
            <tr>
              <td><span class="ls-badge ${isBuy ? 'hit' : 'miss'}">${isBuy ? 'B·买入' : 'S·卖出'}</span></td>
              <td>${v1.escapeHtml(s.confirm_date)}</td>
              <td><span class="czsc-fx-tag strong">${v1.escapeHtml(s.sub_tag)}</span></td>
              <td class="ls-tiny">${s.wk_bi_dir === 'down' ? '周下笔' : (s.wk_bi_dir === 'up' ? '周上笔' : '--')}</td>
              <td class="ls-tiny">${s.wk_ma20 != null ? s.wk_ma20.toFixed(2) : '--'}</td>
              <td>${s.confirm_close.toFixed(2)}</td>
              <td>${s.bi_broken_later ? '<span class="czsc-broken-tag">后续破位</span>' : '<span class="up">稳固</span>'}</td>
            </tr>
          `;
        }).join('')
      : '<tr><td colspan="7" class="ls-muted" style="text-align:center;">当前共振策略在该区间暂无信号。</td></tr>';

    const ccy = v1.currencySymbol(sym);

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3><i class="fas fa-layer-group"></i> 缠论 V5 多级别联立共振 · ${v1.escapeHtml(sym)} <span class="sr-period">${v1.fmtDate(workBars[0])} ~ ${v1.fmtDate(workBars[workBars.length - 1])}</span></h3>
        <div class="sr-note">当前策略：<b>${v1.escapeHtml(activeMeta.name)}</b> · ${v1.escapeHtml(activeMeta.description)}（返回图表可查看紫色周线大中枢）</div>
      </div>

      <div class="sr-grid">
        <div class="sr-card"><div class="sr-label">累计收益率</div><div class="sr-val ${activeBt.cumReturn >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cumReturn * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">年化 / 夏普</div><div class="sr-val ${activeBt.cagr >= 0 ? 'up' : 'down'}">${v1.pctStr(activeBt.cagr * 100, 1)}</div><div class="ls-tiny">Sharpe ${v1.round2(activeBt.sharpe)}</div></div>
        <div class="sr-card"><div class="sr-label">最大回撤</div><div class="sr-val down">${v1.pctStr(activeBt.mdd * 100, 2)}</div></div>
        <div class="sr-card"><div class="sr-label">胜率 / 盈亏比</div><div class="sr-val">${v1.round1(activeBt.winRate * 100)}%</div><div class="ls-tiny">PF ${v1.round2(activeBt.profitFactor)} · ${activeBt.totalTrades} 笔</div></div>
        <div class="sr-card"><div class="sr-label">周中枢 / 信号</div><div class="sr-val">${activeRes.summary.wkZsCount} 个</div><div class="ls-tiny">B${activeRes.summary.buyCount}/S${activeRes.summary.sellCount} · 周笔 ${activeRes.summary.wkBiCount}</div></div>
      </div>

      <div class="sr-chart-section">
        <div class="sr-chart-header">
          <span class="sr-chart-title"><i class="fas fa-chart-area"></i> 累计资产净值曲线（${v1.escapeHtml(activeMeta.label)} · 严格因果周K）</span>
          <span class="sr-capital-info">初始 ${ccy}${Math.round(activeBt.initialCapital).toLocaleString()} → 最终 ${ccy}${Math.round(activeBt.finalCapital).toLocaleString()}</span>
        </div>
        <div id="equityChartContainer" class="equity-chart-box"></div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>当前标的 ${v1.escapeHtml(sym)} · V5 四大共振策略 vs V1b 基准对照</h3>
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
          <h3>周线大中枢（WK ZS）列表（共 ${activeRes.summary.wkZsCount} 个）</h3>
          <span class="ls-tiny">由已完结自然周推进生成，无未来函数</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>区间时间</th><th>周笔数</th><th>周中枢区 [ZD, ZG]</th><th>中轴 ZZ</th><th>极值 [DD, GG]</th></tr>
            </thead>
            <tbody>${wkZsRows}</tbody>
          </table>
        </div>
      </div>

      <div class="ls-section-card" style="margin-top:14px;">
        <div class="ls-card-head">
          <h3>近期 V5 多级别共振信号（执行价=确认日收盘）</h3>
          <span class="ls-tiny">来源：${v1.escapeHtml(activeMeta.source)}</span>
        </div>
        <div class="ls-table-wrap">
          <table class="ls-table">
            <thead>
              <tr><th>方向</th><th>确认日</th><th>共振类型</th><th>周笔方向</th><th>周MA20</th><th>确认价</th><th>结构稳固性</th></tr>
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
    V5_PRESETS,
    weekMondayKey,
    analyzeCzscV5,
    getChartOverlayData,
    initBenchmark,
    selectMethod,
    renderV5Page,
    getActiveMethodId: () => runtime.activeMethodId,
    getActiveLabel,
  };

  root.CzscV5Module = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
