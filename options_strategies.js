// ============================================================
//  US Options Strategy Builder, Reg T Margin & Broker Order Guide
//  Educational combo simulator driven by the active stock's live chain.
// ============================================================
(function (root) {
  'use strict';

  const STRATEGIES = [
    {
      id: 'covered_call',
      name: '备兑看涨',
      en: 'Covered Call',
      view: '震荡/温和看涨',
      viewCls: 'neutral',
      level: 1,
      account: '现金账户 / 保证金账户均可',
      stockReq: '必须持有 100 股正股 / 组',
      orderKind: '组合单 (Covered Stock / Buy-Write) 或持股后单独卖 Call',
      summary: '手里拿着 100 股正股，同时卖出 1 张价外 Call 收取权利金，相当于给股票“收房租”。',
      pros: '震荡市持续降低持仓成本，跌时权利金提供小幅缓冲。',
      cons: '股价暴涨突破行权价后上方收益封顶（股票被按行权价卖走）；暴跌时正股仍承担大幅亏损。',
      riskTip: '如遇分红除息日前一天且 Call 已深度实值，可能被提前行权导致正股被叫走。',
    },
    {
      id: 'cash_secured_put',
      name: '现金担保看跌',
      en: 'Cash-Secured Put',
      view: '温和看涨/想低价接股',
      viewCls: 'bull',
      level: 1,
      account: '现金账户（冻结全额接股现金）/ 保证金账户',
      stockReq: '无需持股（需足额美元现金或购买力）',
      orderKind: '单腿卖出开仓限价单 (Sell to Open Limit)',
      summary: '在心里觉得便宜的支撑位卖出 1 张价外 Put，没跌破白赚权利金，跌破则用预留现金打折接走 100 股正股。',
      pros: '比直接挂限价买正股多赚一笔权利金；想长期持有的好公司非常适合。',
      cons: '个股出现基本面黑天鹅暴跌时，仍需按行权价高价接股，亏损接近持股。',
      riskTip: '现金账户必须 100% 锁定 K×100×组数；切忌在财报雷区或垃圾股上满仓卖 Put。',
    },
    {
      id: 'long_call',
      name: '买入看涨',
      en: 'Long Call',
      view: '趋势看大涨',
      viewCls: 'bull',
      level: 2,
      account: '现金账户 / 保证金账户均可',
      stockReq: '无需持股',
      orderKind: '单腿买入开仓限价单 (Buy to Open Limit)',
      summary: '支付一笔固定权利金，押注到期前股价大幅突破行权价，以小博大。',
      pros: '最大亏损严格锁定为权利金；上涨空间理论上无限；操作最简单。',
      cons: '每天都要付时间损耗（Theta）；股价横盘或涨得不够快也会亏损。',
      riskTip: '到期日若为价内（哪怕仅 0.01 美元）会自动行权买下 100 股，账户资金不足会被券商强平。',
    },
    {
      id: 'protective_put',
      name: '保护性看跌',
      en: 'Protective Put',
      view: '持股买保险',
      viewCls: 'hedge',
      level: 2,
      account: '现金账户 / 保证金账户均可',
      stockReq: '必须持有 100 股正股 / 组',
      orderKind: '买入看跌期权与正股联动（Married Put 或单独 Buy Put）',
      summary: '持有 100 股正股的同时买入 1 张 Put，给持仓买一份“跌破行权价就赔付”的保险。',
      pros: '保留全部上涨弹性，同时把下跌最大亏损锁死在行权价附近。',
      cons: '需要持续支出权利金（类似车险保费），长期上涨震荡市会拖累收益率。',
      riskTip: '常用于财报前、宏观大事件前或锁住浮盈但不想立即卖出触发税负时。',
    },
    {
      id: 'bull_call_spread',
      name: '牛市看涨价差',
      en: 'Bull Call Spread',
      view: '温和看涨（降成本）',
      viewCls: 'bull',
      level: 3,
      account: '通常需保证金账户且权益 ≥ $2,000（Reg T）',
      stockReq: '无需持股',
      orderKind: '垂直借方组合单 (Vertical Debit Spread Limit)',
      summary: '买一张平值/浅价内 Call，同时卖一张更高行权价的价外 Call 补贴保费，用封顶收益换更低成本与更近平衡点。',
      pros: '比单买 Call 便宜得多，且大幅抵消时间损耗（Theta）与隐含波动率回落风险。',
      cons: '涨超上方卖出 Call 的行权价后不再多赚。',
      riskTip: '务必使用券商「组合下单/垂直价差」一次发单，避免分两腿下单遇行情急动造成“瘸腿风险”。',
    },
    {
      id: 'bear_put_spread',
      name: '熊市看跌价差',
      en: 'Bear Put Spread',
      view: '温和看跌（降成本）',
      viewCls: 'bear',
      level: 3,
      account: '通常需保证金账户且权益 ≥ $2,000（Reg T）',
      stockReq: '无需持股',
      orderKind: '垂直借方组合单 (Vertical Debit Spread Limit)',
      summary: '买一张平值 Put，同时卖一张更低行权价的价外 Put 补贴成本，押注股价适度回调。',
      pros: '最大亏损仅限净支出权利金，比融券做空正股风险可控且无借券利息。',
      cons: '跌破下方卖出 Put 的行权价后收益封顶。',
      riskTip: '建议在到期前平仓落袋，防止收盘价刚好卡在两腿行权价之间产生钉盘（Pin Risk）。',
    },
    {
      id: 'bull_put_spread',
      name: '牛市看跌信用价差',
      en: 'Bull Put Credit Spread',
      view: '支撑位收租（偏多）',
      viewCls: 'bull',
      level: 3,
      account: '必须保证金账户且权益 ≥ $2,000（Reg T）',
      stockReq: '无需持股（券商锁定价差宽度减收入）',
      orderKind: '垂直贷方组合单 (Vertical Credit Spread Limit)',
      summary: '卖一张支撑位附近的价外 Put 收钱，同时买一张更低的 Put 当“安全气囊”封死极端大跌亏损。',
      pros: '胜率通常较高，只要到期股价不跌破卖出腿（哪怕横盘或微跌）就能全额收走权利金；时间流逝对你有利。',
      cons: '盈亏比通常偏小（赚小钱、亏时最多亏掉价差宽度减权利金）。',
      riskTip: '单边暴跌穿透两腿时亏光全部保证金；多数交易者会在亏损达收入 2 倍或到期前主动止损。',
    },
    {
      id: 'iron_condor',
      name: '铁鹰组合',
      en: 'Iron Condor',
      view: '区间震荡双边收租',
      viewCls: 'neutral',
      level: 3,
      account: '必须保证金账户且权益 ≥ $2,000（Reg T）',
      stockReq: '无需持股（通常仅收单边最大价差保证金）',
      orderKind: '四腿组合限价单 (Iron Condor Net Credit Limit)',
      summary: '同时卖出一个 Bull Put 价差和一个 Bear Call 价差，画出一个“盈利走廊”，到期股价落在区间内即双边全收租。',
      pros: '只要不突破上下两道防线就能赚钱；多数美国券商按 FINRA 规则只收单边保证金，资金利用率高。',
      cons: '四条腿买卖价差成本较高；单边黑天鹅突破任一翼就会触及最大亏损。',
      riskTip: '必须用四腿一体化组合单挂在中间价（Mid）成交，切忌逐腿手动下单；避开财报周或选择宽翼降低爆穿概率。',
    },
    {
      id: 'long_straddle',
      name: '买入跨式',
      en: 'Long Straddle',
      view: '赌双向大波动（如财报）',
      viewCls: 'vol',
      level: 2,
      account: '现金账户 / 保证金账户均可',
      stockReq: '无需持股',
      orderKind: '双腿组合借方限价单 (Straddle Net Debit Limit)',
      summary: '同时买入同一行权价（平值 ATM）的 Call 和 Put，不赌涨跌方向，只赌股价大幅突破任一侧盈亏平衡点。',
      pros: '只要暴涨或暴跌幅度超过总权利金支出就盈利，理论收益无限。',
      cons: '双重权利金成本高，双倍时间损耗（Theta），且财报后隐含波动率骤降（IV Crush）极易双杀。',
      riskTip: '切勿只在财报当晚高 IV 时无脑买跨式，先核对盈亏平衡所需涨跌幅是否大于历史财报实际波动。',
    },
  ];

  const STRAT_MAP = {};
  STRATEGIES.forEach((s) => { STRAT_MAP[s.id] = s; });

  const state = {
    strategyId: 'bull_call_spread',
    exp: '',
    qty: 1,
    showEduTable: false,
    lastSymbol: '',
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

  function fmtUsd(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    const n = Number(v);
    const sign = n < 0 ? '-' : '';
    return `${sign}$${Math.abs(n).toLocaleString('en-US', { maximumFractionDigits: 0 })}`;
  }

  function fmtSignedUsd(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
    const n = Number(v);
    const sign = n < 0 ? '-' : (n > 0 ? '+' : '');
    return `${sign}$${Math.abs(n).toLocaleString('en-US', { maximumFractionDigits: 0 })}`;
  }

  function fmtCompactUsd(v) {
    const n = Number(v || 0);
    const abs = Math.abs(n);
    const sign = n < 0 ? '-' : (n > 0 ? '+' : '');
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
    return `${sign}$${abs.toFixed(0)}`;
  }

  function refPrice(c, action) {
    const bid = Number(c.bid || 0);
    const ask = Number(c.ask || 0);
    const mid = Number(c.mid || 0);
    const last = Number(c.last_price || 0);
    if (action === 'buy') {
      if (ask > 0) return ask;
      if (mid > 0) return mid;
      if (last > 0) return last;
      return bid > 0 ? bid : 0;
    }
    if (bid > 0) return bid;
    if (mid > 0) return mid;
    if (last > 0) return last;
    return ask > 0 ? ask : 0;
  }

  function pickDefaultExpiry(contracts, expirations) {
    const list = (Array.isArray(expirations) && expirations.length)
      ? expirations
      : Array.from(new Set(contracts.map((c) => c.expiration).filter(Boolean))).sort();
    if (!list.length) return '';
    if (state.exp && list.includes(state.exp)) return state.exp;
    const dteByExp = new Map();
    contracts.forEach((c) => {
      if (c.expiration && !dteByExp.has(c.expiration)) {
        dteByExp.set(c.expiration, Number(c.dte || 0));
      }
    });
    const cands = list.filter((e) => (dteByExp.get(e) || 0) >= 10);
    const pool = cands.length ? cands : list;
    return pool.slice().sort((a, b) => Math.abs((dteByExp.get(a) || 0) - 30) - Math.abs((dteByExp.get(b) || 0) - 30))[0];
  }

  function pickByDeltaOrPct(list, targetAbsDelta, targetStrike, excludeSet) {
    const avail = list.filter((c) => !excludeSet.has(c.contract_symbol));
    if (!avail.length) return null;
    const withDelta = avail.filter((c) => c.delta != null && Number.isFinite(Number(c.delta)));
    if (withDelta.length >= 3) {
      return withDelta.slice().sort((a, b) => {
        const da = Math.abs(Math.abs(Number(a.delta)) - targetAbsDelta);
        const db = Math.abs(Math.abs(Number(b.delta)) - targetAbsDelta);
        if (Math.abs(da - db) > 0.03) return da - db;
        return Number(b.open_interest || 0) - Number(a.open_interest || 0);
      })[0];
    }
    return avail.slice().sort((a, b) => Math.abs(Number(a.strike) - targetStrike) - Math.abs(Number(b.strike) - targetStrike))[0];
  }

  function pickAtm(list, spot) {
    if (!list.length) return null;
    return list.slice().sort((a, b) => {
      const da = Math.abs(Number(a.strike) - spot);
      const db = Math.abs(Number(b.strike) - spot);
      if (Math.abs(da - db) > 0.01) return da - db;
      return Number(b.open_interest || 0) - Number(a.open_interest || 0);
    })[0];
  }

  function buildStrategyLegs(stratId, contracts, spot, exp) {
    const sub = contracts.filter((c) => c.expiration === exp && (Number(c.ask || 0) > 0 || Number(c.bid || 0) > 0 || Number(c.last_price || 0) > 0));
    const calls = sub.filter((c) => c.option_type === 'call').sort((a, b) => Number(a.strike) - Number(b.strike));
    const puts = sub.filter((c) => c.option_type === 'put').sort((a, b) => Number(a.strike) - Number(b.strike));
    const used = new Set();

    const makeOptLeg = (action, contract) => contract ? ({
      kind: 'option',
      action,
      optionType: contract.option_type,
      strike: Number(contract.strike),
      price: refPrice(contract, action),
      contract,
    }) : null;

    const stockLeg = {
      kind: 'stock',
      action: 'buy',
      optionType: 'stock',
      strike: spot,
      price: spot,
      contract: null,
    };

    if (stratId === 'covered_call') {
      const sc = pickByDeltaOrPct(calls.filter((c) => Number(c.strike) >= spot * 0.99), 0.30, spot * 1.06, used);
      return sc ? [stockLeg, makeOptLeg('sell', sc)] : [];
    }
    if (stratId === 'cash_secured_put') {
      const sp = pickByDeltaOrPct(puts.filter((c) => Number(c.strike) <= spot * 1.01), 0.30, spot * 0.94, used);
      return sp ? [makeOptLeg('sell', sp)] : [];
    }
    if (stratId === 'long_call') {
      const lc = pickAtm(calls, spot);
      return lc ? [makeOptLeg('buy', lc)] : [];
    }
    if (stratId === 'protective_put') {
      const lp = pickByDeltaOrPct(puts.filter((c) => Number(c.strike) <= spot * 1.01), 0.35, spot * 0.95, used);
      return lp ? [stockLeg, makeOptLeg('buy', lp)] : [];
    }
    if (stratId === 'bull_call_spread') {
      const lc = pickAtm(calls, spot);
      if (!lc) return [];
      used.add(lc.contract_symbol);
      const higherCalls = calls.filter((c) => Number(c.strike) > Number(lc.strike));
      const sc = pickByDeltaOrPct(higherCalls, 0.25, Number(lc.strike) * 1.06, used) || higherCalls[0];
      return (lc && sc) ? [makeOptLeg('buy', lc), makeOptLeg('sell', sc)] : [];
    }
    if (stratId === 'bear_put_spread') {
      const lp = pickAtm(puts, spot);
      if (!lp) return [];
      used.add(lp.contract_symbol);
      const lowerPuts = puts.filter((c) => Number(c.strike) < Number(lp.strike));
      const sp = pickByDeltaOrPct(lowerPuts, 0.25, Number(lp.strike) * 0.94, used) || lowerPuts[lowerPuts.length - 1];
      return (lp && sp) ? [makeOptLeg('buy', lp), makeOptLeg('sell', sp)] : [];
    }
    if (stratId === 'bull_put_spread') {
      const sp = pickByDeltaOrPct(puts.filter((c) => Number(c.strike) < spot * 0.99), 0.30, spot * 0.94, used) || pickAtm(puts, spot * 0.95);
      if (!sp) return [];
      used.add(sp.contract_symbol);
      const lowerPuts = puts.filter((c) => Number(c.strike) < Number(sp.strike));
      const lp = pickByDeltaOrPct(lowerPuts, 0.14, Number(sp.strike) * 0.94, used) || lowerPuts[lowerPuts.length - 1];
      return (sp && lp) ? [makeOptLeg('sell', sp), makeOptLeg('buy', lp)] : [];
    }
    if (stratId === 'iron_condor') {
      const sp = pickByDeltaOrPct(puts.filter((c) => Number(c.strike) < spot * 0.99), 0.28, spot * 0.93, used);
      if (sp) used.add(sp.contract_symbol);
      const lowerPuts = sp ? puts.filter((c) => Number(c.strike) < Number(sp.strike)) : [];
      const lp = sp ? (pickByDeltaOrPct(lowerPuts, 0.12, Number(sp.strike) * 0.94, used) || lowerPuts[lowerPuts.length - 1]) : null;
      if (lp) used.add(lp.contract_symbol);
      const sc = pickByDeltaOrPct(calls.filter((c) => Number(c.strike) > spot * 1.01), 0.28, spot * 1.07, used);
      if (sc) used.add(sc.contract_symbol);
      const higherCalls = sc ? calls.filter((c) => Number(c.strike) > Number(sc.strike)) : [];
      const lc = sc ? (pickByDeltaOrPct(higherCalls, 0.12, Number(sc.strike) * 1.06, used) || higherCalls[0]) : null;
      return (lp && sp && sc && lc && Number(lp.strike) < Number(sp.strike) && Number(sp.strike) < Number(sc.strike) && Number(sc.strike) < Number(lc.strike))
        ? [makeOptLeg('buy', lp), makeOptLeg('sell', sp), makeOptLeg('sell', sc), makeOptLeg('buy', lc)]
        : [];
    }
    if (stratId === 'long_straddle') {
      const lc = pickAtm(calls, spot);
      if (!lc) return [];
      const sameStrikePut = puts.find((p) => Math.abs(Number(p.strike) - Number(lc.strike)) < 0.01) || pickAtm(puts, Number(lc.strike));
      return (lc && sameStrikePut) ? [makeOptLeg('buy', lc), makeOptLeg('buy', sameStrikePut)] : [];
    }
    return [];
  }

  function evalPnlAtPrice(legs, px, qty) {
    const mult = 100 * qty;
    let total = 0;
    legs.forEach((leg) => {
      if (leg.kind === 'stock') {
        total += (leg.action === 'buy' ? (px - leg.price) : (leg.price - px)) * mult;
      } else {
        const intr = leg.optionType === 'call' ? Math.max(0, px - leg.strike) : Math.max(0, leg.strike - px);
        total += (leg.action === 'buy' ? (intr - leg.price) : (leg.price - intr)) * mult;
      }
    });
    return total;
  }

  function evaluateStrategy(stratId, legs, spot, qty) {
    const safeQty = Math.max(1, Math.min(100, Math.round(Number(qty) || 1)));
    const mult = 100 * safeQty;
    const strat = STRAT_MAP[stratId] || STRATEGIES[0];
    const optLegs = legs.filter((l) => l.kind === 'option');
    let netOptPerShare = 0; // + = Net Credit, - = Net Debit
    let netDelta = 0;
    let netGamma = 0;
    let netThetaUsd = 0;
    let netVegaUsd = 0;

    legs.forEach((l) => {
      const sign = l.action === 'buy' ? 1 : -1;
      if (l.kind === 'stock') {
        netDelta += sign * mult;
      } else {
        netOptPerShare += (l.action === 'sell' ? l.price : -l.price);
        const c = l.contract || {};
        if (c.delta != null) netDelta += sign * Number(c.delta) * mult;
        if (c.gamma != null) netGamma += sign * Number(c.gamma) * mult;
        if (c.theta != null) netThetaUsd += sign * Number(c.theta) * mult;
        if (c.vega != null) netVegaUsd += sign * Number(c.vega) * mult;
      }
    });

    const netOptCashflow = netOptPerShare * mult; // + = credit received, - = debit paid
    const isCredit = netOptCashflow > 0.01;
    const isDebit = netOptCashflow < -0.01;

    // FINRA Rule 4210 / Reg T estimated buying power / margin requirement
    let marginRequired = 0;
    let marginFormula = '';
    if (stratId === 'covered_call') {
      const credit = Math.max(0, netOptCashflow);
      marginRequired = Math.max(0, spot * mult - credit);
      marginFormula = `正股成本 ${fmtUsd(spot * mult)} − 权利金 ${fmtUsd(credit)}`;
    } else if (stratId === 'cash_secured_put') {
      const k = optLegs[0].strike;
      const credit = Math.max(0, netOptCashflow);
      marginRequired = Math.max(0, k * mult - credit);
      marginFormula = `现金担保 K×100×组数 (${fmtUsd(k * mult)}) − 权利金 ${fmtUsd(credit)}`;
    } else if (stratId === 'long_call' || stratId === 'long_straddle') {
      marginRequired = Math.abs(Math.min(0, netOptCashflow));
      marginFormula = `仅需支付净权利金（无额外保证金）`;
    } else if (stratId === 'protective_put') {
      marginRequired = spot * mult + Math.abs(Math.min(0, netOptCashflow));
      marginFormula = `正股成本 ${fmtUsd(spot * mult)} + Put 保费 ${fmtUsd(Math.abs(netOptCashflow))}`;
    } else if (stratId === 'bull_call_spread' || stratId === 'bear_put_spread') {
      marginRequired = Math.abs(Math.min(0, netOptCashflow));
      marginFormula = `借方价差仅冻结净支出权利金`;
    } else if (stratId === 'bull_put_spread') {
      const ks = optLegs.map((l) => l.strike).sort((a, b) => a - b);
      const width = ks[1] - ks[0];
      const credit = Math.max(0, netOptCashflow);
      marginRequired = Math.max(0, width * mult - credit);
      marginFormula = `单边价差宽度 ${fmtUsd(width * mult)} − 净收权利金 ${fmtUsd(credit)}`;
    } else if (stratId === 'iron_condor') {
      const puts = optLegs.filter((l) => l.optionType === 'put').map((l) => l.strike).sort((a, b) => a - b);
      const calls = optLegs.filter((l) => l.optionType === 'call').map((l) => l.strike).sort((a, b) => a - b);
      const putW = puts.length === 2 ? (puts[1] - puts[0]) : 0;
      const callW = calls.length === 2 ? (calls[1] - calls[0]) : 0;
      const maxW = Math.max(putW, callW);
      const credit = Math.max(0, netOptCashflow);
      marginRequired = Math.max(0, maxW * mult - credit);
      marginFormula = `单边最大宽度 ${fmtUsd(maxW * mult)} − 双边净权利金 ${fmtUsd(credit)}`;
    }

    // Payoff curve + breakevens
    const strikes = optLegs.map((l) => l.strike).concat([spot]);
    const minK = Math.min(...strikes);
    const maxK = Math.max(...strikes);
    const pad = Math.max((maxK - minK) * 0.75, spot * 0.14, 5);
    const pMin = Math.max(0.01, minK - pad);
    const pMax = maxK + pad;
    const steps = 160;
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const px = pMin + ((pMax - pMin) * i) / steps;
      pts.push({ price: px, pnl: evalPnlAtPrice(legs, px, safeQty) });
    }
    const breakevens = [];
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1];
      const b = pts[i];
      if ((a.pnl < 0 && b.pnl >= 0) || (a.pnl > 0 && b.pnl <= 0)) {
        const frac = Math.abs(a.pnl) / Math.max(Math.abs(a.pnl) + Math.abs(b.pnl), 1e-9);
        const be = a.price + (b.price - a.price) * frac;
        if (!breakevens.some((x) => Math.abs(x - be) < 0.05)) breakevens.push(be);
      }
    }

    // Exact analytic Max Profit / Max Loss
    const pnlAt0 = evalPnlAtPrice(legs, 0, safeQty);
    const pnlAtInf = evalPnlAtPrice(legs, maxK + spot * 10, safeQty);
    const pnlAtInf2 = evalPnlAtPrice(legs, maxK + spot * 11, safeQty);
    const slopeInf = pnlAtInf2 - pnlAtInf;
    const samplePnls = pts.map((p) => p.pnl).concat([pnlAt0]);
    const strikesPnls = optLegs.map((l) => evalPnlAtPrice(legs, l.strike, safeQty));
    const boundedMax = Math.max(...samplePnls, ...strikesPnls);
    const boundedMin = Math.min(...samplePnls, ...strikesPnls);

    const hasUnlimitedGain = slopeInf > 1e-3;
    const hasUnlimitedLoss = slopeInf < -1e-3;
    const maxProfitUsd = hasUnlimitedGain ? null : Math.max(0, boundedMax);
    const maxLossUsd = hasUnlimitedLoss ? null : Math.min(0, boundedMin);
    const maxProfitLabel = hasUnlimitedGain ? '理论无限（上不封顶）' : fmtSignedUsd(maxProfitUsd);
    const maxLossLabel = hasUnlimitedLoss ? '理论无限' : fmtSignedUsd(maxLossUsd);
    const romPct = (!hasUnlimitedGain && marginRequired > 0) ? (maxProfitUsd / marginRequired) * 100 : null;

    return {
      strat,
      legs,
      spot,
      qty: safeQty,
      netOptPerShare,
      netOptCashflow,
      isCredit,
      isDebit,
      marginRequired,
      marginFormula,
      maxProfitUsd,
      maxProfitLabel,
      maxLossUsd,
      maxLossLabel,
      romPct,
      breakevens,
      netDelta,
      netGamma,
      netThetaUsd,
      netVegaUsd,
      pMin,
      pMax,
      pts,
    };
  }

  function renderComboPayoffSvg(ev) {
    const W = 820;
    const H = 250;
    const padL = 68;
    const padR = 24;
    const padT = 34;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const allY = ev.pts.map((p) => p.pnl).concat([0]);
    let yMin = Math.min(...allY);
    let yMax = Math.max(...allY);
    const ySpan = Math.max(yMax - yMin, 100);
    yMin -= ySpan * 0.14;
    yMax += ySpan * 0.14;
    const xSpan = Math.max(ev.pMax - ev.pMin, 1);
    const xOf = (px) => padL + ((px - ev.pMin) / xSpan) * plotW;
    const yOf = (pnl) => padT + ((yMax - pnl) / (yMax - yMin)) * plotH;
    const y0 = yOf(0);

    const profitPts = [`${xOf(ev.pts[0].price).toFixed(1)},${y0.toFixed(1)}`];
    const lossPts = [`${xOf(ev.pts[0].price).toFixed(1)},${y0.toFixed(1)}`];
    ev.pts.forEach((p) => {
      const xp = xOf(p.price).toFixed(1);
      profitPts.push(`${xp},${Math.min(y0, yOf(p.pnl)).toFixed(1)}`);
      lossPts.push(`${xp},${Math.max(y0, yOf(p.pnl)).toFixed(1)}`);
    });
    const lastX = xOf(ev.pts[ev.pts.length - 1].price).toFixed(1);
    profitPts.push(`${lastX},${y0.toFixed(1)}`);
    lossPts.push(`${lastX},${y0.toFixed(1)}`);
    const linePts = ev.pts.map((p) => `${xOf(p.price).toFixed(1)},${yOf(p.pnl).toFixed(1)}`).join(' ');

    const markers = [{ px: ev.spot, label: `现价 $${ev.spot.toFixed(1)}`, color: '#38bdf8', dash: '4,3' }];
    ev.breakevens.forEach((be, idx) => {
      markers.push({ px: be, label: `平衡${ev.breakevens.length > 1 ? idx + 1 : ''} $${be.toFixed(1)}`, color: '#fbbf24', dash: '5,2' });
    });
    markers.sort((a, b) => a.px - b.px);
    const markerSvg = markers.map((m, idx) => {
      const mx = xOf(m.px);
      if (mx < padL || mx > W - padR) return '';
      const prevX = idx > 0 ? xOf(markers[idx - 1].px) : -999;
      const close = Math.abs(mx - prevX) < 76;
      const yTxt = close ? padT + 14 * ((idx % 2) + 1) : padT - 10;
      const anchor = mx < padL + 58 ? 'start' : (mx > W - padR - 58 ? 'end' : 'middle');
      const tx = anchor === 'start' ? mx + 4 : (anchor === 'end' ? mx - 4 : mx);
      return `<line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${padT + plotH}" stroke="${m.color}" stroke-width="1.35" stroke-dasharray="${m.dash}" /><text x="${tx.toFixed(1)}" y="${yTxt.toFixed(1)}" fill="${m.color}" font-size="10" font-weight="600" text-anchor="${anchor}">${esc(m.label)}</text>`;
    }).join('');

    const strikeDots = ev.legs.filter((l) => l.kind === 'option').map((l) => {
      const sx = xOf(l.strike);
      const sy = yOf(evalPnlAtPrice(ev.legs, l.strike, ev.qty));
      const col = l.action === 'buy' ? '#34d399' : '#fb7185';
      return `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="4" fill="${col}" stroke="#0f172a" stroke-width="1.2"><title>${l.action === 'buy' ? '买入' : '卖出'} $${l.strike} ${l.optionType.toUpperCase()}</title></circle>`;
    }).join('');

    let xTicks = '';
    for (let i = 0; i <= 7; i++) {
      const px = ev.pMin + (xSpan * i) / 7;
      xTicks += `<text x="${xOf(px).toFixed(1)}" y="${H - 12}" fill="rgba(255,255,255,0.52)" font-size="10" text-anchor="middle">$${px.toFixed(0)}</text>`;
    }

    return `
      <svg viewBox="0 0 ${W} ${H}" class="om-svg-chart om-payoff-svg" preserveAspectRatio="xMidYMid meet">
        <polygon points="${profitPts.join(' ')}" fill="rgba(16,185,129,0.22)" />
        <polygon points="${lossPts.join(' ')}" fill="rgba(248,113,113,0.20)" />
        <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${W - padR}" y2="${y0.toFixed(1)}" stroke="rgba(255,255,255,0.34)" stroke-width="1.1" />
        <polyline points="${linePts}" fill="none" stroke="#22d3ee" stroke-width="2.3" />
        ${strikeDots}
        ${markerSvg}
        <text x="${padL - 7}" y="${padT + 9}" fill="#34d399" font-size="9.5" text-anchor="end">${fmtCompactUsd(yMax)}</text>
        <text x="${padL - 7}" y="${(y0 + 3).toFixed(1)}" fill="rgba(255,255,255,0.75)" font-size="9.5" text-anchor="end">$0</text>
        <text x="${padL - 7}" y="${padT + plotH}" fill="#f87171" font-size="9.5" text-anchor="end">${fmtCompactUsd(yMin)}</text>
        ${xTicks}
      </svg>
    `;
  }

  function renderEduTable() {
    if (!state.showEduTable) return '';
    return `
      <div class="os-edu-box">
        <div class="os-edu-title"><i class="fas fa-graduation-cap"></i> 美股券商期权权限 1~4 级与保证金通用规则（以 IBKR / Charles Schwab / 富途 / 老虎 等美股 Reg T 规则为准）</div>
        <div class="om-table-wrap">
          <table class="om-table os-edu-table">
            <thead><tr><th>等级</th><th>可交易策略</th><th>账户要求</th><th>保证金计算公式（FINRA Rule 4210 / Reg T）</th><th>常见风控提示</th></tr></thead>
            <tbody>
              <tr><td><span class="os-lvl l1">Level 1</span></td><td>备兑看涨（Covered Call）、现金担保看跌（CSP）</td><td>现金账户或保证金账户</td><td>CC 需持 100 股正股；CSP 冻结 <code>行权价 × 100 − 权利金</code></td><td>资金占用最大，但不易爆仓</td></tr>
              <tr><td><span class="os-lvl l2">Level 2</span></td><td>在 L1 基础上增加单买 Call / Put、保护性 Put、跨式买方</td><td>现金账户或保证金账户</td><td>仅付 100% 权利金，无额外维持保证金</td><td>留意到期实值自动行权导致资金不足</td></tr>
              <tr><td><span class="os-lvl l3">Level 3</span></td><td>垂直借方/贷方价差、铁鹰（Iron Condor）、日历价差等定义风险组合</td><td>通常必须<strong>保证金账户且权益 ≥ $2,000</strong></td><td>借方仅付净权利金；贷方 = <code>单边最大宽度 × 100 − 净收权利金</code>（铁鹰只收单边）</td><td>必须用「组合单」防瘸腿；防范周五钉盘风险</td></tr>
              <tr><td><span class="os-lvl l4">Level 4</span></td><td>裸卖 Call、裸卖宽跨式（未对冲卖方，风险无限）</td><td>保证金账户 + 高经验/资产审批（通常 $25,000+）</td><td><code>权利金 + max(20%×标的值 − 价外额, 10%×标的值)</code> 且盘中随股价动态追保</td><td>新手严禁碰裸卖 Call，暴涨可瞬间穿仓</td></tr>
            </tbody>
          </table>
        </div>
        <div class="os-edu-notes">
          <span><strong>PDT 日内交易规则</strong> 保证金账户权益低于 $25,000 时，5 个交易日内日内交易（T+0 同日开平仓）最多 3 次。</span>
          <span><strong>本页保证金说明</strong> 均按 FINRA Rule 4210 / Reg T 标准公式估算，实际以券商下单预览界面的 Buying Power Reduction（购买力扣减）为准。</span>
        </div>
      </div>
    `;
  }

  function renderSection(contracts, summary, expirations) {
    if (!Array.isArray(contracts) || !contracts.length || !summary || !Number(summary.spot)) return '';
    const sym = String(summary.symbol || '');
    if (state.lastSymbol !== sym) {
      state.lastSymbol = sym;
      state.exp = '';
    }
    const spot = Number(summary.spot);
    const exp = pickDefaultExpiry(contracts, expirations);
    const exps = (Array.isArray(expirations) && expirations.length)
      ? expirations
      : Array.from(new Set(contracts.map((c) => c.expiration).filter(Boolean))).sort();
    const strat = STRAT_MAP[state.strategyId] || STRATEGIES[0];
    const legs = buildStrategyLegs(strat.id, contracts, spot, exp);
    const ev = legs.length ? evaluateStrategy(strat.id, legs, spot, state.qty) : null;

    const netTicketLabel = ev
      ? (ev.isCredit ? `净贷方限价单（Net Credit Limit）· 收取 $${Math.abs(ev.netOptPerShare).toFixed(2)} / 股` : `净借方限价单（Net Debit Limit）· 支出 $${Math.abs(ev.netOptPerShare).toFixed(2)} / 股`)
      : '';

    return `
      <div class="os-wrap">
        <div class="om-card-head" style="margin-bottom:10px;">
          <div class="om-card-title"><i class="fas fa-chess-knight"></i> 期权组合策略科普 · 券商下单与保证金模拟器 · ${esc(sym)}</div>
          <div class="om-badges">
            <label class="om-muted">到期日
              <select class="om-select" onchange="window.OptionsStrategyModule.setExp(this.value)">
                ${exps.map((e) => `<option value="${esc(e)}" ${e === exp ? 'selected' : ''}>${esc(e)}</option>`).join('')}
              </select>
            </label>
            <label class="om-muted">组数
              <input class="om-input" style="width:56px;" type="number" min="1" max="100" value="${state.qty}" onchange="window.OptionsStrategyModule.setQty(this.value)" />
            </label>
            <button type="button" class="om-btn ${state.showEduTable ? 'primary' : ''}" onclick="window.OptionsStrategyModule.toggleEduTable()">
              <i class="fas fa-book-open"></i> ${state.showEduTable ? '收起' : '查看'}券商 1~4 级权限与保证金表
            </button>
          </div>
        </div>

        ${renderEduTable()}

        <div class="os-strat-grid">
          ${STRATEGIES.map((st) => `
            <button type="button" class="os-strat-btn ${st.id === strat.id ? 'active' : ''}" onclick="window.OptionsStrategyModule.selectStrategy('${st.id}')">
              <div class="os-strat-top">
                <strong>${esc(st.name)}</strong>
                <span class="os-lvl l${st.level}">L${st.level}</span>
              </div>
              <div class="os-strat-en">${esc(st.en)}</div>
              <span class="os-view ${st.viewCls}">${esc(st.view)}</span>
            </button>
          `).join('')}
        </div>

        ${ev ? `
          <div class="os-explain-box">
            <div class="os-explain-main">
              <strong>${esc(strat.name)}（${esc(strat.en)}）</strong> · ${esc(strat.summary)}
            </div>
            <div class="os-explain-cols">
              <div><span class="pos">优点</span> ${esc(strat.pros)}</div>
              <div><span class="neg">局限</span> ${esc(strat.cons)}</div>
              <div><span class="os-warn-txt">避坑</span> ${esc(strat.riskTip)}</div>
            </div>
          </div>

          <div class="om-kpi-grid four" style="margin-bottom:10px;">
            <div class="om-kpi macro">
              <div class="om-kpi-lbl">券商估算保证金 / 资金占用</div>
              <div class="om-kpi-val">${fmtUsd(ev.marginRequired)}</div>
              <div class="om-kpi-sub">${esc(ev.marginFormula)}</div>
            </div>
            <div class="om-kpi gain">
              <div class="om-kpi-lbl">到期最大收益 / 资金回报率</div>
              <div class="om-kpi-val pos">${esc(ev.maxProfitLabel)}</div>
              <div class="om-kpi-sub">${ev.romPct != null ? `占保证金比 ${ev.romPct.toFixed(1)}%（Reg T 估算）` : '上涨空间不封顶'}</div>
            </div>
            <div class="om-kpi risk">
              <div class="om-kpi-lbl">到期最大承担风险</div>
              <div class="om-kpi-val neg">${esc(ev.maxLossLabel)}</div>
              <div class="om-kpi-sub">${ev.isCredit ? '到期股价保持安全区即可获利' : '不含手续费与滑点'}</div>
            </div>
            <div class="om-kpi">
              <div class="om-kpi-lbl">盈亏平衡点 & 组合净 Greeks</div>
              <div class="om-kpi-val" style="font-size:14px;">${ev.breakevens.length ? ev.breakevens.map((b) => `$${b.toFixed(2)}`).join(' / ') : '--'}</div>
              <div class="om-kpi-sub">Δ ${ev.netDelta >= 0 ? '+' : ''}${ev.netDelta.toFixed(1)} · Θ ${ev.netThetaUsd >= 0 ? '+' : ''}$${ev.netThetaUsd.toFixed(1)}/天 · V ${ev.netVegaUsd >= 0 ? '+' : ''}$${ev.netVegaUsd.toFixed(1)}</div>
            </div>
          </div>

          <div class="om-chart-box" style="margin-top:0;">
            <div class="om-chart-legend">
              <span class="leg exp-line">组合到期盈亏线（${ev.qty} 组）</span>
              <span class="leg spot">现价 Spot</span>
              <span class="leg mp">盈亏平衡点</span>
              <span class="leg call">买入腿行权价点</span>
              <span class="leg put">卖出腿行权价点</span>
            </div>
            ${renderComboPayoffSvg(ev)}
          </div>

          <div class="os-ticket">
            <div class="os-ticket-head">
              <div><strong>券商组合下单模拟单（照着点即可）</strong> · <span class="om-muted">${esc(strat.orderKind)}</span></div>
              <span class="om-tag ${ev.isCredit ? 'good' : ''}">${esc(netTicketLabel)}</span>
            </div>
            <div class="om-table-wrap">
              <table class="om-table">
                <thead><tr><th>腿</th><th>操作方向</th><th>数量</th><th>实盘代码</th><th>行权价</th><th>参考单价</th><th>单腿权利金/市值</th><th>流动性 (OI / 挂单)</th></tr></thead>
                <tbody>
                  ${ev.legs.map((l, i) => {
                    const isBuy = l.action === 'buy';
                    if (l.kind === 'stock') {
                      return `<tr><td>#${i + 1}</td><td><span class="om-cp call">买入正股</span></td><td>${ev.qty * 100} 股</td><td class="mono">${esc(sym)}</td><td>$${l.price.toFixed(2)}</td><td>$${l.price.toFixed(2)}</td><td>-${fmtUsd(l.price * 100 * ev.qty)}</td><td>正股现货</td></tr>`;
                    }
                    const c = l.contract;
                    const cash = (isBuy ? -1 : 1) * l.price * 100 * ev.qty;
                    const bkSz = isBuy ? Number(c.ask_size || 0) : Number(c.bid_size || 0);
                    return `
                      <tr>
                        <td>#${i + 1}</td>
                        <td><span class="om-cp ${isBuy ? 'call' : 'put'}">${isBuy ? 'BUY 买入' : 'SELL 卖出'}</span></td>
                        <td>${ev.qty} 张</td>
                        <td class="mono">${esc(c.contract_symbol)}</td>
                        <td>$${l.strike.toFixed(2)} ${l.optionType.toUpperCase()}</td>
                        <td>$${l.price.toFixed(2)} <span class="om-muted">(${isBuy ? '卖一' : '买一'})</span></td>
                        <td class="${cash >= 0 ? 'pos' : 'neg'}">${fmtSignedUsd(cash)}</td>
                        <td>OI ${Number(c.open_interest || 0).toLocaleString('en-US')}${bkSz > 0 ? ` · 挂单 ${bkSz}` : ''}</td>
                      </tr>
                    `;
                  }).join('')}
                </tbody>
              </table>
            </div>
            <div class="os-req-grid">
              <div class="os-req-item"><span class="os-req-lbl">所需期权权限</span><strong>Level ${strat.level}</strong></div>
              <div class="os-req-item"><span class="os-req-lbl">账户与门槛要求</span><strong>${esc(strat.account)}</strong></div>
              <div class="os-req-item"><span class="os-req-lbl">正股持仓要求</span><strong>${esc(strat.stockReq)}</strong></div>
              <div class="os-req-item"><span class="os-req-lbl">预计权利金净变动</span><strong class="${ev.netOptCashflow >= 0 ? 'pos' : 'neg'}">${fmtSignedUsd(ev.netOptCashflow)}</strong></div>
            </div>
            <div class="os-steps-tip">
              <strong>实操下单三步口诀</strong>
              ① 在券商 App（IBKR / 富途 / 老虎 / Schwab 等）切到「期权策略 / 组合下单」页面，把上面 ${ev.legs.length} 条腿放进<strong>同一笔订单</strong>发送，严禁逐条拆单以防价格跳动导致“瘸腿”。
              ② 订单类型选「限价单（Limit）」，先挂在理论中间价（Mid）附近尝试成交，每 1~2 分钟小幅让价，不要用市价单吃宽价差。
              ③ 到期日美东收盘前务必主动评估平仓，避开收盘价紧贴行权价引发的<strong>钉盘（Pin Risk）</strong>和被动行权追保。
            </div>
          </div>
        ` : `<div class="om-notice">到期日 ${esc(exp)} 的活跃行权价数量不足以自动匹配 <strong>${esc(strat.name)}</strong> 的全部腿，请切换上方其他到期日。</div>`}
      </div>
    `;
  }

  function triggerRerender() {
    if (root.OptionsMonitorModule && typeof root.OptionsMonitorModule.renderPage === 'function') {
      root.OptionsMonitorModule.renderPage();
    }
  }

  function selectStrategy(id) {
    if (!STRAT_MAP[id]) return;
    state.strategyId = id;
    triggerRerender();
  }

  function setExp(exp) {
    state.exp = exp || '';
    triggerRerender();
  }

  function setQty(val) {
    state.qty = Math.max(1, Math.min(100, Math.round(Number(val) || 1)));
    triggerRerender();
  }

  function toggleEduTable() {
    state.showEduTable = !state.showEduTable;
    triggerRerender();
  }

  function onSymbolChanged(sym) {
    if (sym && sym !== state.lastSymbol) {
      state.lastSymbol = sym;
      state.exp = '';
    }
  }

  root.OptionsStrategyModule = {
    STRATEGIES,
    buildStrategyLegs,
    evaluateStrategy,
    renderSection,
    selectStrategy,
    setExp,
    setQty,
    toggleEduTable,
    onSymbolChanged,
  };
})(typeof window !== 'undefined' ? window : globalThis);
