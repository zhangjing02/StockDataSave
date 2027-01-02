// ============================================================
//  CZSC 美股量化平台 - Premium UI Integration
// ============================================================

const isLocal = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1' || window.location.protocol === 'file:';
const RAW_URL = isLocal ? '.' : 'https://raw.githubusercontent.com/zhangjing02/StockDataSave/data-sync';

const CONFIG = {
  RAW_BASE: RAW_URL,
  LOCAL_BASE: '.', // Default for relative path
  DATA_PATH: 'data',

  stocks: [
    'AAPL','MSFT','NVDA','TSLA','META','AMZN','GOOG','AMD',
    'PLTR','SMCI','ARM','ORCL','ASML','TSM','AVGO','MU',
    'RKLB','COIN','NFLX','DIS','RIVN','BABA','NIO','XPEV',
    'BA','DAL','OXY','ADBE','NVO','IBKR','PDD','BILI',
    'FCX','INTC','QCOM','NBIS','CRWV','SATS','SMR','OKLO',
    'HBM','SCCO','BZFD','BYND','LULU','DPZ','LLY','LEGN',
    'HUYA','DOYU','TAL','ZH','LI','FFAI'
  ],
  cn_stocks: [
    '600570.SS', '600111.SS'
  ],
  etfs: [
    'SPY','QQQ','IWM','SMH','ARKK','UVXY','KWEB','SOXS',
    'IGV','ARKG','ARKQ'
  ],
  crypto: [
    'BTC-USD','ETH-USD','BNB-USD','SOL-USD','XRP-USD',
    'DOGE-USD','ADA-USD','AVAX-USD','SHIB-USD','DOT-USD'
  ],

  names: {
    'AAPL':'Apple Inc.', 'MSFT':'Microsoft', 'NVDA':'NVIDIA',
    'TSLA':'Tesla', 'META':'Meta Platforms', 'AMZN':'Amazon',
    'GOOG':'Alphabet (Google)', 'AMD':'AMD', 'PLTR':'Palantir',
    'SMCI':'Super Micro', 'ARM':'ARM Holdings', 'ORCL':'Oracle',
    'ASML':'ASML', 'TSM':'Taiwan Semiconductor', 'AVGO':'Broadcom',
    'MU':'Micron', 'RKLB':'Rocket Lab', 'COIN':'Coinbase',
    'NFLX':'Netflix', 'DIS':'Disney', 'RIVN':'Rivian',
    'BABA':'Alibaba', 'NIO':'NIO', 'XPEV':'XPeng',
    'BA':'Boeing', 'DAL':'Delta Air Lines', 'OXY':'Occidental',
    'ADBE':'Adobe', 'NVO':'Novo Nordisk', 'IBKR':'Interactive Brokers',
    'PDD':'PDD Holdings', 'BILI':'Bilibili', 'FCX':'Freeport-McMoRan',
    'INTC':'Intel', 'QCOM':'Qualcomm',
    'NBIS':'Nebius', 'CRWV':'Coreweave', 'SATS':'EchoStar', 'SMR':'NuScale Power', 
    'OKLO':'Oklo', 'HBM':'Hudbay Minerals', 'SCCO':'Southern Copper', 
    'BZFD':'BuzzFeed', 'BYND':'Beyond Meat', 'LULU':'Lululemon', 'DPZ':'Domino\'s', 
    'LLY':'Eli Lilly', 'LEGN':'Legend Biotech', 'HUYA':'HUYA', 'DOYU':'DouYu', 
    'TAL':'TAL Education', 'ZH':'Zhihu', 'LI':'Li Auto', 'FFAI':'Faraday Future',
    '600570.SS':'恒生电子 (600570)', '600111.SS':'北方稀土 (600111)',
    'SPY':'S&P 500 ETF', 'QQQ':'Nasdaq 100 ETF', 'IWM':'Russell 2000 ETF',
    'SMH':'Semiconductor ETF', 'ARKK':'ARK Innovation ETF',
    'UVXY':'VIX ETF 1.5x', 'KWEB':'China Internet ETF', 'SOXS':'Semiconductor Bear',
    'IGV':'Tech-Software ETF', 'ARKG':'ARK Genomic ETF', 'ARKQ':'ARK Robo ETF',
    'BTC-USD':'Bitcoin', 'ETH-USD':'Ethereum', 'BNB-USD':'BNB',
    'SOL-USD':'Solana', 'XRP-USD':'XRP', 'DOGE-USD':'Dogecoin',
    'ADA-USD':'Cardano', 'AVAX-USD':'Avalanche', 'SHIB-USD':'Shiba Inu', 'DOT-USD':'Polkadot'
  }
};

function getCacheUrl(url) {
  if (url.includes('raw.githubusercontent.com')) {
    const separator = url.includes('?') ? '&' : '?';
    return `${url}${separator}t=${Date.now()}`;
  }
  return url;
}

window.APP_CONFIG = CONFIG;
window.getCacheUrl = getCacheUrl;


// ── State ────────────────────────────────────────────────
let state = {
  symbol:   'AAPL',
  tf:       '1d',
  sidebarTab: 'watchlist',
  wlCategory: 'stocks', // NEW: watchlist category
  wlFilter: '',
  searchKeyword: '',
  mainTab: 'chart', // NEW: current main tab
  indicators: {
    ma: { 5: false, 10: false, 20: true, 50: true, 120: false, 250: false },
    sub: { MACD: false, RSI: false, KDJ: false, CCI: false, BOLL: false },
    chips: true
  },
  chipsMode: 'vp',
  params: {
    boll: { n: 20, k: 2 },
    kdj: { n: 9, m1: 3, m2: 3 },
    rsi: { n: 14 },
    cci: { n: 14 }
  }
};

const INDICATOR_CONFIG = {
  ma: [5, 10, 20, 50, 120, 250],
  colors: {
    ma5: '#ffffff', ma10: '#f1c40f', ma20: '#fca311', 
    ma50: '#7a5af8', ma120: '#3498db', ma250: '#e91e63',
    boll_u: '#3498db', boll_m: '#7a5af8', boll_l: '#3498db'
  }
};

let pyodide = null;
let isPyodideLoading = false;

let chart = null;
let candleSeries, volumeSeries, emaSeries, smaSeries, areaSeries;
let currentTF = '1m'; 
let currentSymbol = 'AAPL';
let signalSeriesList = [];
let chanlunMarkers = [];
let maSeriesGroup = {}; // Store all MA series
let bollSeriesGroup = {}; // Store BOLL (Upper, Middle, Lower)
let subCharts = {};     // Store MACD/RSI/KDJ/CCI chart instances
let marketInfo = {};    // NEW: global market metadata (floatShares, etc.)
let chipHistory = [];   // Fallback CYQ history if API unavailable
let activeChipProfile = null; // Current rendered profile frame
let activeChipSeries = null;  // Loaded sparse daily series + prefix/CYQ typed arrays
let lastChipIndex = -1; // Track which index is currently shown
let lastHoverDate = ''; // Current crosshair date (YYYY-MM-DD)
let lastHoverClose = 0; // Current crosshair close price
let lastChipRenderKey = '';
let chipReqSeq = 0;     // Guard against stale async profile responses
let chipRangeTimer = null;
let lastChipRangeKey = '';
let chartLoadSeq = 0;   // Monotonic guard against out-of-order async loads

let chartReady;
let resolveChartReady;
chartReady = new Promise(resolve => { resolveChartReady = resolve; });

// ── Init ─────────────────────────────────────────────────
function bootstrap() {
  switchSidebarTab(state.sidebarTab);
  onSelectSymbol(state.symbol); // Initializes header text
  initChart();
  if (window.QuantApi && typeof window.QuantApi.checkHealth === 'function') {
    window.QuantApi.checkHealth();
    window.QuantApi.getJson('/api/v1/market/universe/stats').then(st => {
      if (st && st.total_symbols > 0) {
        const inp = document.getElementById('symbolSearch');
        if (inp) inp.placeholder = `搜索 ${Number(st.total_symbols).toLocaleString('en-US')} 只标的...`;
      }
    }).catch(() => {});
  }
  initFavorites();
  if (window.LowerShadowModule && typeof window.LowerShadowModule.initRemoteData === 'function') {
    window.LowerShadowModule.initRemoteData();
  }
  if (window.StrategyEvalModule && typeof window.StrategyEvalModule.initRemoteReport === 'function') {
    window.StrategyEvalModule.initRemoteReport();
  }
  if (window.SectorComparisonModule && typeof window.SectorComparisonModule.initSectorMap === 'function') {
    window.SectorComparisonModule.initSectorMap();
  }
  if (window.CzscV1Module && typeof window.CzscV1Module.initBenchmark === 'function') {
    window.CzscV1Module.initBenchmark();
  }
  if (window.CzscV2Module && typeof window.CzscV2Module.initBenchmark === 'function') {
    window.CzscV2Module.initBenchmark();
  }
  if (window.CzscV3Module && typeof window.CzscV3Module.initBenchmark === 'function') {
    window.CzscV3Module.initBenchmark();
  }
  if (window.CzscV4Module && typeof window.CzscV4Module.initBenchmark === 'function') {
    window.CzscV4Module.initBenchmark();
  }
  if (window.CzscV5Module && typeof window.CzscV5Module.initBenchmark === 'function') {
    window.CzscV5Module.initBenchmark();
  }
  if (window.CzscV6Module && typeof window.CzscV6Module.initBenchmark === 'function') {
    window.CzscV6Module.initBenchmark();
  }
  loadMarketInfo().then(() => {
      loadChartData(state.symbol, state.tf);
  });
  
  // Set default script
  const editor = document.getElementById('pythonEditor');
  if (editor) {
    editor.innerText = `# 示例：计算自定义指标并返回图表
# data_json 包含当前行情数据 (Open, High, Low, Close, Volume)
import pandas as pd
import json

# 1. 计算 5 周期简单移动平均线
df['SMA_5'] = df['Close'].rolling(window=5).mean()

# 2. 构造返回给主图的结果
# type: 'line', name: 指标名称, color: 线条颜色, data: 数值列表
results = [
    {
        "type": "line",
        "name": "Custom SMA 5",
        "color": "#f1c40f",
        "data": df['SMA_5'].tolist()
    }
]`;
  }
}

if (document.readyState === 'loading') { window.addEventListener('DOMContentLoaded', bootstrap); } 
else { bootstrap(); }

// ── Asset Selection Logic (Watchlist + Full-Market Universe Search) ──
let _univSearchTimer = null;
let _univSearchSeq = 0;

const MKT_BADGE_MAP = {
  us_stock: '美股',
  us_etf: '美ETF',
  cn_stock: 'A股',
  cn_etf: 'A股ETF',
  crypto: '加密',
};

function onSearchFocus() {
  renderSearchDropdown(state.searchKeyword || '');
}

function onSearchInput(val) {
  const q = (val || '').trim();
  state.searchKeyword = q.toLowerCase();
  renderSearchDropdown(state.searchKeyword);
  if (_univSearchTimer) clearTimeout(_univSearchTimer);
  if (q.length >= 1 && window.QuantApi && typeof window.QuantApi.getJson === 'function') {
    const seq = ++_univSearchSeq;
    _univSearchTimer = setTimeout(async () => {
      const data = await window.QuantApi.getJson(`/api/v1/market/search?q=${encodeURIComponent(q)}&limit=25`);
      if (seq !== _univSearchSeq) return;
      appendUniverseSearchResults(data, q);
    }, 180);
  }
}

// ── Cross-Market Favorites (Neon Postgres when logged in, localStorage guest) ──
state.favorites = [];
state.favSet = new Set();

const GUEST_FAV_KEY = 'sds_guest_favorites';

function inferMarketForSymbol(sym) {
  const s = String(sym || '').toUpperCase();
  if (s.endsWith('.SS') || s.endsWith('.SZ')) return 'cn_stock';
  if (s.endsWith('-USD')) return 'crypto';
  if ((CONFIG.etfs || []).includes(s)) return 'us_etf';
  return 'us_stock';
}

function applyFavoritesList(list) {
  state.favorites = Array.isArray(list) ? list : [];
  state.favSet = new Set(state.favorites.map(f => String(f.symbol || '').toUpperCase()));
  state.favorites.forEach(f => {
    const s = String(f.symbol || '').toUpperCase();
    if (f.display_name && !CONFIG.names[s]) CONFIG.names[s] = f.display_name;
  });
  const cntEl = document.getElementById('cnt-favorites');
  if (cntEl) cntEl.textContent = String(state.favorites.length);
  updateHeaderFavBtn();
  renderWatchlist();
}

function updateHeaderFavBtn() {
  const btn = document.getElementById('headerFavBtn');
  if (!btn) return;
  const active = state.favSet.has(String(state.symbol || '').toUpperCase());
  btn.classList.toggle('active', active);
  btn.innerHTML = `<i class="${active ? 'fas' : 'far'} fa-star"></i>`;
  btn.title = active ? '取消收藏当前标的' : '收藏当前标的';
}

async function syncFavoritesFromBackend() {
  const loggedIn = window.AuthModule && typeof window.AuthModule.isLoggedIn === 'function' && window.AuthModule.isLoggedIn();
  if (loggedIn && window.QuantApi) {
    const res = await window.QuantApi.requestDetailed('GET', '/api/v1/favorites');
    if (res.ok && res.data && Array.isArray(res.data.favorites)) {
      applyFavoritesList(res.data.favorites);
      return;
    }
  }
  try {
    const raw = window.localStorage ? window.localStorage.getItem(GUEST_FAV_KEY) : '[]';
    const parsed = JSON.parse(raw || '[]');
    applyFavoritesList(Array.isArray(parsed) ? parsed : []);
  } catch (_) {
    applyFavoritesList([]);
  }
}

async function toggleFavorite(sym, displayName, market) {
  const s = String(sym || state.symbol || '').trim().toUpperCase();
  if (!s) return;
  const nm = String(displayName || CONFIG.names[s] || s).trim();
  const mk = String(market || inferMarketForSymbol(s)).trim().toLowerCase();
  const isFav = state.favSet.has(s);
  const loggedIn = window.AuthModule && typeof window.AuthModule.isLoggedIn === 'function' && window.AuthModule.isLoggedIn();

  if (loggedIn && window.QuantApi) {
    const res = isFav
      ? await window.QuantApi.requestDetailed('DELETE', `/api/v1/favorites/${encodeURIComponent(s)}`)
      : await window.QuantApi.requestDetailed('POST', '/api/v1/favorites', { symbol: s, market: mk, display_name: nm });
    if (res.ok && res.data && Array.isArray(res.data.favorites)) {
      applyFavoritesList(res.data.favorites);
    }
  } else {
    let next = state.favorites.slice();
    if (isFav) next = next.filter(x => String(x.symbol).toUpperCase() !== s);
    else next.unshift({ symbol: s, market: mk, display_name: nm, created_at: new Date().toISOString() });
    try { window.localStorage.setItem(GUEST_FAV_KEY, JSON.stringify(next)); } catch (_) {}
    applyFavoritesList(next);
  }
}

function initFavorites() {
  if (window.AuthModule && typeof window.AuthModule.onAuthChange === 'function') {
    window.AuthModule.onAuthChange(() => { syncFavoritesFromBackend(); });
  }
  syncFavoritesFromBackend();
}

function appendUniverseSearchResults(data, query) {
  const dd = document.getElementById('searchDropdown');
  if (!dd || dd.style.display === 'none') return;
  const oldSec = dd.querySelector('.search-universe-section');
  if (oldSec) oldSec.remove();
  const emptyEl = dd.querySelector('.search-local-empty');
  const items = (data && Array.isArray(data.items)) ? data.items : [];
  if (!items.length) return;
  if (emptyEl) emptyEl.remove();

  const sec = document.createElement('div');
  sec.className = 'search-universe-section';
  const title = document.createElement('div');
  title.className = 'search-cat-title';
  title.innerText = `全市场索引 (${Number(data.total_universe || 0).toLocaleString('en-US')} 只)`;
  sec.appendChild(title);

  items.forEach(it => {
    const sym = String(it.symbol || '').toUpperCase();
    const nm = String(it.name || sym);
    const mktKey = String(it.market || inferMarketForSymbol(sym));
    const mkt = MKT_BADGE_MAP[mktKey] || mktKey;
    const isFav = state.favSet.has(sym);
    const pxStr = it.last_close != null ? `${mktKey.startsWith('cn_') ? '¥' : '$'}${Number(it.last_close).toFixed(2)}` : '';
    const item = document.createElement('div');
    item.className = 'search-item';
    item.onclick = () => {
      onSelectSymbol(sym, nm);
      hideSearchDropdown();
    };
    item.innerHTML = `
      <div class="search-item-top">
        <span class="name">${sym}</span>
        <div class="search-item-right">
          <span class="search-mkt-badge">${mkt}</span>
          <button type="button" class="search-star-btn ${isFav ? 'active' : ''}" title="${isFav ? '取消收藏' : '收藏'}"><i class="${isFav ? 'fas' : 'far'} fa-star"></i></button>
        </div>
      </div>
      <div class="search-item-meta">
        <span class="sub">${nm}</span>
        ${pxStr ? `<span class="search-px">${pxStr}</span>` : ''}
      </div>
    `;
    const starBtn = item.querySelector('.search-star-btn');
    if (starBtn) {
      starBtn.onclick = (ev) => {
        ev.stopPropagation();
        toggleFavorite(sym, nm, mktKey).then(() => {
          const nowFav = state.favSet.has(sym);
          starBtn.classList.toggle('active', nowFav);
          starBtn.innerHTML = `<i class="${nowFav ? 'fas' : 'far'} fa-star"></i>`;
        });
      };
    }
    sec.appendChild(item);
  });
  dd.appendChild(sec);
}

function renderSearchDropdown(query = '') {
  const dd = document.getElementById('searchDropdown');
  if (!dd) return;
  dd.innerHTML = '';
  dd.style.display = 'block';

  const categories = [
    { id: 'stocks', label: '热门美股' },
    { id: 'cn_stocks', label: 'A股跟踪' },
    { id: 'etfs', label: '精选 ETF' },
    { id: 'crypto', label: '加密货币' }
  ];

  let hasResults = false;

  categories.forEach(cat => {
    const list = CONFIG[cat.id] || [];
    const filtered = list.filter(s => {
      const name = CONFIG.names[s] || '';
      return !query || s.toLowerCase().includes(query) || name.toLowerCase().includes(query);
    });

    if (filtered.length > 0) {
      hasResults = true;
      const title = document.createElement('div');
      title.className = 'search-cat-title';
      title.innerText = cat.label;
      dd.appendChild(title);

      filtered.forEach(sym => {
        const item = document.createElement('div');
        item.className = 'search-item';
        item.onclick = () => {
          onSelectSymbol(sym, CONFIG.names[sym] || sym);
          hideSearchDropdown();
        };
        item.innerHTML = `
          <div class="name">${sym}</div>
          <div class="sub">${CONFIG.names[sym] || ''}</div>
        `;
        dd.appendChild(item);
      });
    }
  });

  if (!hasResults) {
    dd.innerHTML = `<div class="search-local-empty" style="padding:14px; color:#94a3b8; font-size:12px; text-align:center;">${query ? '正在检索全市场索引...' : '未找到匹配资产'}</div>`;
  }
}

function hideSearchDropdown() {
  const dd = document.getElementById('searchDropdown');
  if (dd) dd.style.display = 'none';
  document.getElementById('symbolSearch').value = '';
}

// Close dropdown when clicking outside
document.addEventListener('click', (e) => {
  const box = document.querySelector('.search-box');
  if (box && !box.contains(e.target)) {
    hideSearchDropdown();
  }
});

// ── Watchlist & Search Logic ─────────────────────────────
// ── End of search logic ───────────────────────────────────

// ── Sidebar Mode Tabs (click or Tab key) ──────────────────
function switchSidebarTab(tab) {
  state.sidebarTab = tab === 'controls' ? 'controls' : 'watchlist';
  const paneWl = document.getElementById('sidebarPaneWatchlist');
  const paneCtrl = document.getElementById('sidebarPaneControls');
  if (paneWl) paneWl.style.display = state.sidebarTab === 'watchlist' ? 'flex' : 'none';
  if (paneCtrl) paneCtrl.style.display = state.sidebarTab === 'controls' ? 'flex' : 'none';

  document.querySelectorAll('#sidebarTabs .sb-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.sbTab === state.sidebarTab);
  });

  if (state.sidebarTab === 'watchlist') {
    renderWatchlist();
  }
}

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Tab' || e.ctrlKey || e.metaKey || e.altKey) return;
  const el = document.activeElement;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)) {
    return;
  }
  e.preventDefault();
  switchSidebarTab(state.sidebarTab === 'watchlist' ? 'controls' : 'watchlist');
});

// ── Persistent Watchlist Panel ───────────────────────────
function getSymbolCategory(sym) {
  if ((CONFIG.stocks || []).includes(sym)) return 'stocks';
  if ((CONFIG.cn_stocks || []).includes(sym)) return 'cn_stocks';
  if ((CONFIG.etfs || []).includes(sym)) return 'etfs';
  if ((CONFIG.crypto || []).includes(sym)) return 'crypto';
  return state.wlCategory;
}

function switchWatchlistCategory(cat) {
  state.wlCategory = cat;
  renderWatchlist();
}

function onWatchlistFilter(val) {
  state.wlFilter = (val || '').trim().toLowerCase();
  renderWatchlist();
}

function renderWatchlist() {
  const container = document.getElementById('watchlistItems');
  if (!container) return;

  const stocks = CONFIG.stocks || [];
  const cnStocks = CONFIG.cn_stocks || [];
  const etfs = CONFIG.etfs || [];
  const crypto = CONFIG.crypto || [];

  const totalEl = document.getElementById('wlTotalCount');
  if (totalEl) totalEl.textContent = String(stocks.length + cnStocks.length + etfs.length + crypto.length);
  const cStocks = document.getElementById('cnt-stocks');
  if (cStocks) cStocks.textContent = String(stocks.length);
  const cCn = document.getElementById('cnt-cn_stocks');
  if (cCn) cCn.textContent = String(cnStocks.length);
  const cEtfs = document.getElementById('cnt-etfs');
  if (cEtfs) cEtfs.textContent = String(etfs.length);
  const cCrypto = document.getElementById('cnt-crypto');
  if (cCrypto) cCrypto.textContent = String(crypto.length);
  const cFav = document.getElementById('cnt-favorites');
  if (cFav) cFav.textContent = String((state.favorites || []).length);

  document.querySelectorAll('#wlTabs .wl-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.cat === state.wlCategory && !state.wlFilter);
  });

  const q = state.wlFilter;
  const items = [];
  if (q) {
    const seen = new Set();
    [
      { list: (state.favorites || []).map(f => String(f.symbol || '').toUpperCase()), tag: '收藏' },
      { list: stocks, tag: '美股' },
      { list: cnStocks, tag: 'A股' },
      { list: etfs, tag: 'ETF' },
      { list: crypto, tag: '加密' }
    ].forEach(group => {
      group.list.forEach(sym => {
        if (seen.has(sym)) return;
        const favObj = (state.favorites || []).find(f => String(f.symbol || '').toUpperCase() === sym);
        const name = CONFIG.names[sym] || (favObj && favObj.display_name) || '';
        if (sym.toLowerCase().includes(q) || name.toLowerCase().includes(q)) {
          seen.add(sym);
          items.push({ sym, name, tag: group.tag });
        }
      });
    });
  } else if (state.wlCategory === 'favorites') {
    (state.favorites || []).forEach(f => {
      const sym = String(f.symbol || '').toUpperCase();
      const name = CONFIG.names[sym] || f.display_name || '';
      const tag = MKT_BADGE_MAP[f.market] || (sym.endsWith('.SS') || sym.endsWith('.SZ') ? 'A股' : '美股');
      items.push({ sym, name, tag });
    });
  } else {
    (CONFIG[state.wlCategory] || []).forEach(sym => {
      items.push({ sym, name: CONFIG.names[sym] || '', tag: '' });
    });
  }

  container.innerHTML = '';
  if (items.length === 0) {
    const tip = state.wlCategory === 'favorites' && !q
      ? '暂无收藏标的，点击任意股票或顶部星标 ☆ 即可加入收藏。'
      : '无匹配标的';
    container.innerHTML = `<div class="wl-empty">${tip}</div>`;
    return;
  }

  let activeBtn = null;
  items.forEach(({ sym, name, tag }) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'wl-item' + (sym === state.symbol ? ' active' : '');
    btn.dataset.symbol = sym;
    const isFav = state.favSet.has(sym);
    btn.onclick = () => {
      onSelectSymbol(sym, name);
      if (state.mainTab === 'news') switchMainTab('chart');
    };
    const alertState = (window.LowerShadowModule && typeof window.LowerShadowModule.getSymbolAlertState === 'function')
      ? window.LowerShadowModule.getSymbolAlertState(sym)
      : null;
    const alertBadge = alertState === 'triggered'
      ? '<span class="wl-alert-dot triggered" title="最新日K触发长下影承接">⚡</span>'
      : alertState === 'pending'
        ? '<span class="wl-alert-dot pending" title="长下影预测验证中">⏳</span>'
        : '';
    btn.innerHTML = `
      <div class="wl-left">
        <span class="wl-ticker">${sym}${alertBadge}</span>
        <span class="wl-name">${name}</span>
      </div>
      <div class="wl-right">
        ${tag ? `<span class="wl-cat-badge">${tag}</span>` : ''}
        <span class="wl-star-btn ${isFav ? 'active' : ''}" role="button" title="${isFav ? '取消收藏' : '收藏'}"><i class="${isFav ? 'fas' : 'far'} fa-star"></i></span>
      </div>
    `;
    const starEl = btn.querySelector('.wl-star-btn');
    if (starEl) {
      starEl.onclick = (ev) => {
        ev.stopPropagation();
        toggleFavorite(sym, name);
      };
    }
    container.appendChild(btn);
    if (sym === state.symbol) activeBtn = btn;
  });

  if (activeBtn) {
    activeBtn.scrollIntoView({ block: 'nearest' });
  }
}

function onSelectSymbol(sym, displayName) {
  state.symbol = sym;
  currentSymbol = sym;
  window.currentSymbol = sym;
  if (displayName && !CONFIG.names[sym]) {
    CONFIG.names[sym] = displayName;
  }
  updateHeaderFavBtn();
  if (!state.wlFilter && state.wlCategory !== 'favorites') {
    state.wlCategory = getSymbolCategory(sym);
  }
  renderWatchlist();
  
  // Update header and title
  const name = CONFIG.names[sym] || sym;
  const headerSymbolName = document.getElementById('headerSymbolName');
  if (headerSymbolName) headerSymbolName.innerText = `${name} (${sym})`;

  // Immediately synchronize research/eval modules so switching tabs never shows stale AAPL
  if (window.LowerShadowModule && typeof window.LowerShadowModule.setActiveSymbol === 'function') {
    window.LowerShadowModule.setActiveSymbol(sym);
  }
  if (window.StrategyEvalModule && typeof window.StrategyEvalModule.setActiveSymbol === 'function') {
    window.StrategyEvalModule.setActiveSymbol(sym);
  }
  if (window.CzscV1Module && typeof window.CzscV1Module.setActiveSymbol === 'function') {
    window.CzscV1Module.setActiveSymbol(sym);
  }
  if (window.OptionsMonitorModule && typeof window.OptionsMonitorModule.setActiveSymbol === 'function') {
    window.OptionsMonitorModule.setActiveSymbol(sym);
  }
  if (window.PaperTradingModule && typeof window.PaperTradingModule.setActiveSymbol === 'function') {
    window.PaperTradingModule.setActiveSymbol(sym);
  }
  if (window.StrategyIdeModule && typeof window.StrategyIdeModule.setActiveSymbol === 'function') {
    window.StrategyIdeModule.setActiveSymbol(sym);
  }
  
  loadChartData(state.symbol, state.tf);
}

function openPaperTrade(sym, side, strategyId) {
  const target = sym || state.symbol;
  if (window.PaperTradingModule && typeof window.PaperTradingModule.openTradeTicket === 'function') {
    window.PaperTradingModule.openTradeTicket(target, side || 'buy', strategyId);
  }
  switchMainTab('paper');
}

window.openPaperOptionTrade = function (underlying, contractSymbol, side) {
  if (window.PaperTradingModule && typeof window.PaperTradingModule.openOptionTrade === 'function') {
    window.PaperTradingModule.openOptionTrade(underlying, contractSymbol, side || 'buy');
  }
  switchMainTab('paper');
};

function switchMainTab(tabId) {
  state.mainTab = tabId;
  const tabs = document.querySelectorAll('.chart-tab-content');
  const navItems = document.querySelectorAll('.nav-item');
  
  tabs.forEach(t => t.style.display = 'none');
  navItems.forEach(n => n.classList.remove('active'));
  
  document.getElementById('tab' + tabId.charAt(0).toUpperCase() + tabId.slice(1)).style.display = 'block';
  // Match nav item explicitly by onclick attribute so order changes never drift
  const targetTab = tabId === 'strategy' ? 'chart' : tabId;
  navItems.forEach(n => {
    const oc = n.getAttribute('onclick') || '';
    if (oc.includes(`'${targetTab}'`)) n.classList.add('active');
  });
  
  if(tabId === 'chart') {
    // Refresh chart size
    setTimeout(() => {
      const box = document.getElementById('chartContainer');
      if (chart && box && box.clientWidth > 0 && box.clientHeight > 0) {
        chart.applyOptions({ width: box.clientWidth, height: box.clientHeight });
      }
    }, 80);
  } else if (tabId === 'paper') {
    if (window.PaperTradingModule) {
      window.PaperTradingModule.ensureSymbolSynced(state.symbol);
    }
  } else if (tabId === 'lab') {
    if (window.StrategyIdeModule) {
      window.StrategyIdeModule.ensureSymbolSynced(state.symbol);
    }
  } else if (tabId === 'lowerShadow') {
    if (window.LowerShadowModule) {
      if (typeof window.LowerShadowModule.ensureSymbolSynced === 'function') {
        window.LowerShadowModule.ensureSymbolSynced(state.symbol);
      } else {
        window.LowerShadowModule.renderPage();
      }
    }
  } else if (tabId === 'eval') {
    if (window.StrategyEvalModule) {
      if (typeof window.StrategyEvalModule.ensureSymbolSynced === 'function') {
        window.StrategyEvalModule.ensureSymbolSynced(state.symbol);
      } else {
        window.StrategyEvalModule.renderPage();
      }
    }
  } else if (tabId === 'strategy') {
    if (window.CzscV1Module) {
      if (typeof window.CzscV1Module.ensureSymbolSynced === 'function') {
        window.CzscV1Module.ensureSymbolSynced(state.symbol);
      } else {
        window.CzscV1Module.renderPage();
      }
    }
  } else if (tabId === 'options') {
    if (window.OptionsMonitorModule) {
      window.OptionsMonitorModule.ensureSymbolSynced(state.symbol);
    }
  } else if (tabId === 'news') {
    loadNews();
  }
}

function openLowerShadowAlerts() {
  switchMainTab('lowerShadow');
  setTimeout(() => {
    const el = document.getElementById('lsDailyRadarSection');
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, 60);
}

async function loadPyodideRuntime() {
  if (pyodide) return pyodide;
  if (isPyodideLoading) return new Promise(resolve => {
    const check = setInterval(() => { if(pyodide) { clearInterval(check); resolve(pyodide); } }, 100);
  });

  isPyodideLoading = true;
  const consoleEl = document.getElementById('labConsole');
  consoleEl.innerHTML = '<div><i class="fas fa-spinner fa-spin"></i> 正在初始化 Python 运行时 (Pyodide)...</div>';
  
  try {
    pyodide = await loadPyodide();
    consoleEl.innerHTML += '<div><i class="fas fa-check"></i> 运行时已加载，正在安装依赖 (pandas, numpy)...</div>';
    await pyodide.loadPackage(['pandas', 'numpy']);
    consoleEl.innerHTML += '<div><i class="fas fa-check"></i> 准备就绪，可以执行脚本。</div>';
    isPyodideLoading = false;
    return pyodide;
  } catch (err) {
    consoleEl.innerHTML += `<div style="color:var(--accent-red)">❌ 初始化失败: ${err.message}</div>`;
    isPyodideLoading = false;
    throw err;
  }
}

async function runCustomPython() {
  const code = document.getElementById('pythonEditor').innerText;
  const consoleEl = document.getElementById('labConsole');
  consoleEl.innerHTML = '<div><i class="fas fa-play"></i> 脚本执行中...</div>';
  
  try {
    const py = await loadPyodideRuntime();
    
    // Prepare data - convert current price data to JSON/Dict for Python
    // We use the last 500 points for performance
    const chartData = getVisibleData(); // Helper to get latest loaded data
    if (!chartData || chartData.length === 0) {
      throw new Error("无可用行情数据，请先在行情中心加载资产。");
    }

    // Inject data into Python environment
    py.globals.set('data_json', JSON.stringify(chartData));
    
    const wrapperCode = `
import pandas as pd
import json
import io

df = pd.read_json(io.StringIO(data_json))
# Ensure columns are standard
df.columns = [c.capitalize() for c in df.columns]

# User code start
${code}
# User code end

# Return results as JSON
json.dumps(results if 'results' in locals() else [])
    `;

    const resultJson = await py.runPythonAsync(wrapperCode);
    const results = JSON.parse(resultJson);
    
    consoleEl.innerHTML += '<div><i class="fas fa-check"></i> 执行成功!</div>';
    renderLabResults(results);
    
  } catch (err) {
    consoleEl.innerHTML += `<div style="color:var(--accent-red)">❌ 执行错误: ${err.message}</div>`;
    console.error(err);
  }
}

function getVisibleData() {
  // Try to extract data from current active series
  // This is a simplified version, in real app we'd keep original data in state
  return currentPriceData || []; // We'll update loadChartData to save this
}

let currentPriceData = []; // Buffer for Pyodide

function renderLabResults(results) {
  if (!chart || !results || !Array.isArray(results)) return;
  
  // Clear old lab indicators if any
  if (state.labSeriesList) {
    state.labSeriesList.forEach(s => chart.removeSeries(s));
  }
  state.labSeriesList = [];

  results.forEach(res => {
    if (res.type === 'line') {
      const series = chart.addLineSeries({
        color: res.color || '#00F5D4',
        lineWidth: 2,
        title: res.name
      });
      // Map data back to timestamps
      const data = res.data.map((val, i) => ({
        time: currentPriceData[i].time,
        value: val
      })).filter(d => d.value !== null && d.value !== undefined);
      
      series.setData(data);
      state.labSeriesList.push(series);
    }
  });

  // Switch back to chart to show results
  setTimeout(() => switchMainTab('chart'), 500);
}

function switchTF(tf, btn) {
  state.tf = tf;
  currentTF = tf;
  document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  
  // Toggle Visibility: If 1m or 5d, show line chart. Else show candlestick.
  if (tf === '1m' || tf === '5d') {
    if(candleSeries) candleSeries.applyOptions({ visible: false });
    if(areaSeries) areaSeries.applyOptions({ visible: true });
    if(emaSeries) emaSeries.applyOptions({ visible: false });
    if(smaSeries) smaSeries.applyOptions({ visible: false });
  } else {
    if(candleSeries) candleSeries.applyOptions({ visible: true });
    if(areaSeries) areaSeries.applyOptions({ visible: false });
    if(emaSeries) emaSeries.applyOptions({ visible: true });
    if(smaSeries) smaSeries.applyOptions({ visible: true });
  }
  
  loadChartData(state.symbol, state.tf);
}

// ── Chart Subsystem ──────────────────────────────────────
function initChart() {
  const container = document.getElementById('chartContainer');
  if (!container) return;

  try {
    chart = LightweightCharts.createChart(container, {
      width:  container.clientWidth || 800,
      height: container.clientHeight || 500,
      layout: { 
        background: { type: 'solid', color: 'transparent' }, 
        textColor: 'rgba(255, 255, 255, 0.45)', // More subtle axis text
        fontFamily: "'Inter', sans-serif"
      },
      grid: {
        vertLines: { color: 'rgba(255, 255, 255, 0.02)' }, // Ultra subtle grid
        horzLines: { color: 'rgba(255, 255, 255, 0.02)' }
      },
      crosshair: { 
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: 'rgba(255, 255, 255, 0.2)', labelBackgroundColor: '#1e293b' },
        horzLine: { color: 'rgba(255, 255, 255, 0.2)', labelBackgroundColor: '#1e293b' }
      },
      rightPriceScale: { borderColor: 'rgba(255, 255, 255, 0.05)' },
      localization: {
        locale: 'zh-CN',
        dateFormat: 'yyyy-MM-dd',
        timeFormatter: (ts) => {
          const d = new Date(ts * 1000);
          return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
        }
      },
      timeScale: { 
        borderColor: 'rgba(255, 255, 255, 0.05)', 
        timeVisible: true, 
        secondsVisible: false
      }
    });

    candleSeries = chart.addCandlestickSeries({
      upColor: '#00F5D4', wickUpColor: '#00F5D4',
      downColor: '#FF9F9F', wickDownColor: '#FF9F9F',
      borderVisible: false
    });

    volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: 'v-scale'
    });
    
    // Explicitly fix the volume scale overlapping and proportions
    chart.priceScale('v-scale').applyOptions({
      visible: false,
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    // Added Area series for "分时"
    areaSeries = chart.addAreaSeries({
      topColor: 'rgba(0, 245, 212, 0.4)',
      bottomColor: 'rgba(0, 245, 212, 0.0)',
      lineColor: '#00F5D4',
      lineWidth: 2,
    });
    areaSeries.applyOptions({ visible: false });

    areaSeries.applyOptions({ visible: false });

    // Multi-MA initialization
    INDICATOR_CONFIG.ma.forEach(period => {
      maSeriesGroup[period] = chart.addLineSeries({
        color: INDICATOR_CONFIG.colors[`ma${period}`] || '#fff',
        lineWidth: 1,
        crosshairMarkerVisible: false,
        priceLineVisible: false,
        lastValueVisible: false,
        title: `MA${period}`,
        visible: state.indicators.ma[period] || false
      });
    });

    // BOLL Series initialization
    ['u', 'm', 'l'].forEach(key => {
        bollSeriesGroup[key] = chart.addLineSeries({
            color: INDICATOR_CONFIG.colors[`boll_${key}`],
            lineWidth: 1,
            lineStyle: key === 'm' ? 0 : 2, // Dashed for upper/lower
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
            visible: state.indicators.sub.BOLL || false
        });
    });

    let chipResizeTimer = null;
    const applyChartSize = () => {
      if (!chart || !container) return;
      const w = Math.floor(container.clientWidth);
      const h = Math.floor(container.clientHeight);
      if (w > 0 && h > 0) {
        chart.applyOptions({ width: w, height: h });
      }
    };
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => {
        applyChartSize();
        if (chipResizeTimer) clearTimeout(chipResizeTimer);
        chipResizeTimer = setTimeout(() => loadChips(state.symbol), 120);
      });
      ro.observe(container);
    }
    window.addEventListener('resize', () => {
      applyChartSize();
      loadChips(state.symbol);
    });
    
    resolveChartReady();
  } catch (err) { console.error('Error creating chart:', err); }
}

async function loadChartData(symbol, tf) {
  const mySeq = ++chartLoadSeq;
  showLoading(true);
  hideError();

  let fetchTf = tf;
  // Mapping for frontend TFs to CSV suffixes
  if (tf === '5d' || tf === '1m') fetchTf = '1m';
  else if (tf === '1wk') fetchTf = '1wk';
  else if (tf === '3mo') fetchTf = '3mo';
  else if (tf === '1y') fetchTf = '1y';
  else if (tf === '1mo') fetchTf = '1mo';
  else fetchTf = '1d';

  try {
    let data = await fetchPriceData(symbol, fetchTf);
    if (mySeq !== chartLoadSeq) return;
    if (!data || data.length === 0) {
      if(tf !== '1d') {
          // fallback to 1d
          data = await fetchPriceData(symbol, '1d');
          if (mySeq !== chartLoadSeq) return;
      }
      if(!data || data.length === 0) {
          showError(`⚠️ No data found for ${symbol}.`);
          if (window.LowerShadowModule) {
            await window.LowerShadowModule.onSymbolDataLoaded(symbol, fetchTf, [], []);
          }
          if (window.StrategyEvalModule) {
            await window.StrategyEvalModule.onSymbolDataLoaded(symbol, fetchTf, []);
          }
          if (window.SectorComparisonModule) {
            await window.SectorComparisonModule.onSymbolDataLoaded(chart, symbol, fetchTf, []);
          }
          return;
      }
    }

    await renderChart(data, tf);
    if (mySeq !== chartLoadSeq) return;
    currentPriceData = data; // Save for Lab
    updateStats(symbol, data);

    // Sync strategy/eval panels immediately before slower signal/chip requests
    if (window.LowerShadowModule) {
      await window.LowerShadowModule.onSymbolDataLoaded(symbol, fetchTf, data, []);
      if (mySeq !== chartLoadSeq) return;
    }
    if (window.StrategyEvalModule) {
      await window.StrategyEvalModule.onSymbolDataLoaded(symbol, fetchTf, data);
      if (mySeq !== chartLoadSeq) return;
    }
    if (window.SectorComparisonModule) {
      await window.SectorComparisonModule.onSymbolDataLoaded(chart, symbol, fetchTf, data);
      if (mySeq !== chartLoadSeq) return;
    }
    if (window.CzscV1Module) {
      await window.CzscV1Module.onSymbolDataLoaded(symbol, fetchTf, data);
      if (mySeq !== chartLoadSeq) return;
    }

    await loadSignals(symbol, fetchTf);
    if (mySeq !== chartLoadSeq) return;
    activeChipProfile = null;
    activeChipSeries = null;
    lastChipRangeKey = '';
    lastChipRenderKey = '';
    lastHoverDate = '';
    lastHoverClose = 0;
    await loadChips(symbol, true); // Load split-adjusted dynamic Volume Profile / CYQ series

  } catch (e) {
    if (mySeq !== chartLoadSeq) return;
    showError(`❌ Failed to load: ${e.message}`);
  } finally {
    if (mySeq === chartLoadSeq) showLoading(false);
  }
}

async function fetchPriceData(symbol, tf) {
  // Mapping for frontend TFs to CSV suffixes
  let fetchInterval = tf;
  if(tf === '5d') fetchInterval = '1m';

  // Stage 1: Prefer Cloud Run / Local FastAPI (/api/v1 backed by R2 Parquet)
  if (window.QuantApi && typeof window.QuantApi.getJson === 'function') {
    const apiData = await window.QuantApi.getJson(
      `/api/v1/market/bars?symbol=${encodeURIComponent(symbol)}&tf=${encodeURIComponent(fetchInterval)}`
    );
    if (apiData && Array.isArray(apiData.bars) && apiData.bars.length > 0) {
      return apiData.bars
        .map(b => {
          const vol = Number(b.volume || 0);
          return {
            time: Number(b.time),
            open: Number(b.open),
            high: Number(b.high),
            low: Number(b.low),
            close: Number(b.close),
            value: vol,
            volume: vol
          };
        })
        .sort((a, b) => a.time - b.time);
    }
  }

  // Stage 2: Silent fallback to GitHub data-sync CSV
  const url = getCacheUrl(`${CONFIG.RAW_BASE}/${CONFIG.DATA_PATH}/${symbol}_${fetchInterval}.csv`);
  const res = await fetch(url);
  if (!res.ok) return [];
  const text = await res.text();
  return parseCSV(text);
}

function parseCSV(text) {
  if (!text || !text.trim()) return [];
  const lines = text.trim().split('\n');
  if (lines.length < 2) return [];
  const headers = lines[0].toLowerCase().split(',').map(h => h.trim());
  const dtIdx = ['dt', 'date', 'datetime', 'timestamp']
    .map(k => headers.indexOf(k))
    .find(i => i !== -1) ?? -1;
  if (dtIdx === -1) return [];
  const oIdx  = headers.indexOf('open');
  const hIdx  = headers.indexOf('high');
  const lIdx  = headers.indexOf('low');
  const cIdx  = headers.indexOf('close');
  const vIdx  = headers.indexOf('vol') !== -1 ? headers.indexOf('vol') : headers.indexOf('volume');

  const rows = [];
  for (let i = 1; i < lines.length; i++) {
    const cols = lines[i].split(',');
    if (cols.length < 5) continue;
    
    let timeStr = cols[dtIdx];
    if (!timeStr) continue;
    
    // Better date parsing constraint for YYYY-MM-DD formats
    let ts;
    try { 
      let cleanStr = timeStr.replace(' ','T');
      if (!cleanStr.includes('T')) cleanStr += 'T00:00:00Z';
      else if (!cleanStr.includes('+') && !cleanStr.endsWith('Z')) cleanStr += 'Z';
      
      ts = Math.floor(new Date(cleanStr).getTime() / 1000); 
    } catch(e) { continue; }
    
    if (isNaN(ts)) continue;
    const vol = vIdx >= 0 ? parseFloat(cols[vIdx]) : 0;
    rows.push({
      time: ts,
      open: parseFloat(cols[oIdx]),
      high: parseFloat(cols[hIdx]),
      low:  parseFloat(cols[lIdx]),
      close:parseFloat(cols[cIdx]),
      value: vol,   // for volumeSeries histogram
      volume: vol   // for calculateCYQ chips engine
    });
  }
  return rows.sort((a,b) => a.time - b.time);
}

// Math logic for Indicators
function calculateSMA(data, period) {
    const res = [];
    let sum = 0;
    for (let i = 0; i < data.length; i++) {
        sum += data[i].close;
        if (i >= period) sum -= data[i - period].close;
        if (i >= period - 1) res.push({ time: data[i].time, value: sum / period });
    }
    return res;
}

function calculateEMA(data, period) {
    const res = [];
    if(data.length === 0) return res;
    const k = 2 / (period + 1);
    let ema = data[0].close;
    for (let i = 0; i < data.length; i++) {
        if(i > 0) ema = (data[i].close - ema) * k + ema;
        if (i >= period - 1) res.push({ time: data[i].time, value: ema });
    }
    return res;
}

function calculateRSI(data, period = 14) {
    const res = [];
    if (data.length <= period) return res;
    let gains = 0, losses = 0;
    for (let i = 1; i <= period; i++) {
        let diff = data[i].close - data[i - 1].close;
        if (diff >= 0) gains += diff; else losses -= diff;
    }
    let avgGain = gains / period, avgLoss = losses / period;
    res.push({ time: data[period].time, value: 100 - (100 / (1 + avgGain / avgLoss)) });

    for (let i = period + 1; i < data.length; i++) {
        let diff = data[i].close - data[i - 1].close;
        let gain = diff >= 0 ? diff : 0, loss = diff < 0 ? -diff : 0;
        avgGain = (avgGain * (period - 1) + gain) / period;
        avgLoss = (avgLoss * (period - 1) + loss) / period;
        res.push({ time: data[i].time, value: 100 - (100 / (1 + avgGain / avgLoss)) });
    }
    return res;
}

function calculateMACD(data) {
    const ema12 = calculateEMA(data, 12);
    const ema26 = calculateEMA(data, 26);
    const emaMap12 = {}; ema12.forEach(d => emaMap12[d.time] = d.value);
    
    const diffData = [];
    ema26.forEach(d => {
        if (emaMap12[d.time]) diffData.push({ time: d.time, value: emaMap12[d.time] - d.value });
    });
    
    const deaData = calculateEMA(diffData.map(d => ({close: d.value, time: d.time})), 9);
    const deaMap = {}; deaData.forEach(d => deaMap[d.time] = d.value);
    
    const histData = [];
    diffData.forEach(d => {
        if (deaMap[d.time]) histData.push({ 
            time: d.time, 
            value: (d.value - deaMap[d.time]) * 2,
            color: (d.value - deaMap[d.time]) >= 0 ? 'rgba(0, 245, 212, 0.5)' : 'rgba(255, 159, 159, 0.5)'
        });
    });
    return { diff: diffData, dea: deaData, hist: histData };
}

function calculateBOLL(data, n = 20, k = 2) {
    if (data.length < n) return { upper: [], middle: [], lower: [] };
    const middle = calculateSMA(data, n);
    const upper = [], lower = [];
    
    for (let i = n - 1; i < data.length; i++) {
        let sumSq = 0;
        const avg = middle[i - (n - 1)].value;
        for (let j = i - (n - 1); j <= i; j++) {
            sumSq += Math.pow(data[j].close - avg, 2);
        }
        const std = Math.sqrt(sumSq / n);
        upper.push({ time: data[i].time, value: avg + k * std });
        lower.push({ time: data[i].time, value: avg - k * std });
    }
    return { upper, middle, lower };
}

function calculateKDJ(data, n = 9, m1 = 3, m2 = 3) {
    const res = { k: [], d: [], j: [] };
    if (data.length < n) return res;
    
    let k = 50, d = 50;
    for (let i = 0; i < data.length; i++) {
        if (i < n - 1) continue;
        const lowN = Math.min(...data.slice(i - n + 1, i + 1).map(d => d.low));
        const highN = Math.max(...data.slice(i - n + 1, i + 1).map(d => d.high));
        const rsv = highN === lowN ? 0 : ((data[i].close - lowN) / (highN - lowN)) * 100;
        k = ( (m1 - 1) * k + rsv) / m1;
        d = ( (m2 - 1) * d + k) / m2;
        const j = 3 * k - 2 * d;
        res.k.push({ time: data[i].time, value: k });
        res.d.push({ time: data[i].time, value: d });
        res.j.push({ time: data[i].time, value: j });
    }
    return res;
}

function calculateCCI(data, n = 14) {
    const res = [];
    if (data.length < n) return res;
    for (let i = n - 1; i < data.length; i++) {
        const slice = data.slice(i - n + 1, i + 1);
        const tpArr = slice.map(d => (d.high + d.low + d.close) / 3);
        const maTp = tpArr.reduce((a, b) => a + b) / n;
        const md = tpArr.map(tp => Math.abs(tp - maTp)).reduce((a, b) => a + b) / n;
        const cci = md === 0 ? 0 : (tpArr[n-1] - maTp) / (0.015 * md);
        res.push({ time: data[i].time, value: cci });
    }
    return res;
}

function toggleMA(period, visible) {
  state.indicators.ma[period] = visible;
  if (maSeriesGroup[period]) {
    maSeriesGroup[period].applyOptions({ visible });
  }
}

function toggleIndicator(type, visible) {
  state.indicators.sub[type] = visible;
  renderChart(currentPriceData, state.tf);
}

function updateSubCharts(data) {
  const container = document.getElementById('indicatorPanes');
  if (!container) return;

  // Define standard sub-chart keys to maintain specific order
  const subKeys = ['MACD', 'KDJ', 'RSI', 'CCI'];

  subKeys.forEach(key => {
    const isVisible = state.indicators.sub[key];
    let pane = document.getElementById(`pane-${key}`);

    if (isVisible) {
      if (!pane) {
        // Create new pane if it doesn't exist
        pane = document.createElement('div');
        pane.id = `pane-${key}`;
        pane.className = 'indicator-pane';
        container.appendChild(pane);

        const subChart = LightweightCharts.createChart(pane, {
          width: pane.clientWidth,
          height: 140, // Increased height for better visibility
          layout: { 
            background: { type: 'solid', color: 'transparent' }, 
            textColor: 'rgba(255,255,255,0.4)', 
            fontSize: 10,
            fontFamily: "'Inter', sans-serif"
          },
          grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(255,255,255,0.02)' } },
          localization: {
            locale: 'zh-CN',
            dateFormat: 'yyyy-MM-dd',
            timeFormatter: (ts) => {
              const d = new Date(ts * 1000);
              return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
            }
          },
          timeScale: { visible: false },
          rightPriceScale: { borderColor: 'transparent' },
          crosshair: { mode: LightweightCharts.CrosshairMode.Normal }
        });

        subCharts[key] = { chart: subChart, series: [] };

        if (key === 'MACD') {
          subCharts[key].series = [
            subChart.addLineSeries({ color: '#fca311', lineWidth: 1, title: 'DIFF', lastValueVisible: false, priceLineVisible: false }),
            subChart.addLineSeries({ color: '#7a5af8', lineWidth: 1, title: 'DEA', lastValueVisible: false, priceLineVisible: false }),
            subChart.addHistogramSeries({ title: 'HIST', lastValueVisible: false, priceLineVisible: false })
          ];
        } else if (key === 'RSI') {
          subCharts[key].series = [
            subChart.addLineSeries({ color: '#3498db', lineWidth: 1, title: `RSI`, lastValueVisible: false, priceLineVisible: false })
          ];
        } else if (key === 'KDJ') {
          subCharts[key].series = [
            subChart.addLineSeries({ color: '#ffffff', lineWidth: 1, title: 'K', lastValueVisible: false, priceLineVisible: false }),
            subChart.addLineSeries({ color: '#f1c40f', lineWidth: 1, title: 'D', lastValueVisible: false, priceLineVisible: false }),
            subChart.addLineSeries({ color: '#e91e63', lineWidth: 1, title: 'J', lastValueVisible: false, priceLineVisible: false })
          ];
        } else if (key === 'CCI') {
          subCharts[key].series = [
            subChart.addLineSeries({ color: '#00f5d4', lineWidth: 1, title: 'CCI', lastValueVisible: false, priceLineVisible: false })
          ];
        }

        // Sync time scale
        chart.timeScale().subscribeVisibleTimeRangeChange(range => {
          subChart.timeScale().setVisibleRange(range);
        });
      }
      
      // Update data regardless of whether it's new or existing
      if (key === 'MACD') {
        const res = calculateMACD(data);
        subCharts[key].series[0].setData(res.diff);
        subCharts[key].series[1].setData(res.dea);
        subCharts[key].series[2].setData(res.hist);
      } else if (key === 'RSI') {
        const res = calculateRSI(data, state.params.rsi.n);
        subCharts[key].series[0].setData(res);
      } else if (key === 'KDJ') {
        const res = calculateKDJ(data, state.params.kdj.n, state.params.kdj.m1, state.params.kdj.m2);
        subCharts[key].series[0].setData(res.k);
        subCharts[key].series[1].setData(res.d);
        subCharts[key].series[2].setData(res.j);
      } else if (key === 'CCI') {
        const res = calculateCCI(data, state.params.cci.n);
        subCharts[key].series[0].setData(res);
      }
    } else {
      // Remove if hidden
      if (pane) {
        pane.remove();
        delete subCharts[key];
      }
    }
  });
}

// --- Parameter & Overlay Controls ---
function openIndicatorSettings() {
    const el = document.getElementById('indSettingsOverlay');
    if (el) el.classList.add('active');
}
function closeIndicatorSettings() {
    const el = document.getElementById('indSettingsOverlay');
    if (el) el.classList.remove('active');
}
function updateIndicatorParam(ind, key, val) {
    state.params[ind][key] = parseFloat(val);
    // Refresh chart to apply new params
    if (currentPriceData.length) renderChart(currentPriceData, state.tf);
}
function toggleChipsVisibility(visible) {
    state.indicators.chips = visible;
    const chipsBox = document.querySelector('.chips-box');
    if (chipsBox) chipsBox.style.display = visible ? 'block' : 'none';
}

/** 
 * Unified Signal Generation (EMA/SMA Crossover)
 * Used by both loadSignals (visual) and runBacktest (engine)
 */
function getTrendSignals(data) {
  if (data.length < 50) return [];
  const ema20 = calculateEMA(data, 20);
  const sma50 = calculateSMA(data, 50);
  const emaMap = {}; ema20.forEach(x => emaMap[x.time] = x.value);
  const smaMap = {}; sma50.forEach(x => smaMap[x.time] = x.value);
  
  let markers = [];
  let prevAbove = null;
  
  data.forEach(bar => {
    const e = emaMap[bar.time], s = smaMap[bar.time];
    if (e == null || s == null) return;
    const above = e > s;
    if (prevAbove !== null && above !== prevAbove) {
       markers.push({
         time: bar.time,
         position: above ? 'belowBar' : 'aboveBar',
         color: above ? '#00FFD1' : '#FF5E5E',
         shape: above ? 'arrowUp' : 'arrowDown',
         text: above ? 'BUY ★' : 'SELL ★',
         size: 2, // Larger markers
         type: above ? 'Buy1' : 'Sell1'
       });
    }
    prevAbove = above;
  });
  return markers;
}

async function renderChart(data, tf) {
  await chartReady;

  if (!candleSeries || !volumeSeries || !chart) return;
  let processedData = [...data];
  if (tf === '5d') {
     processedData = processedData.slice(-5 * 390); // ~5 days
  } else if (tf === '1m') {
     processedData = processedData.slice(-390); // ~1 day
  }

  // Update Series
  if (tf === '1m' || tf === '5d') {
    areaSeries.setData(processedData.map(d => ({ time: d.time, value: d.close })));
    candleSeries.setData([]);
  } else {
    candleSeries.setData(processedData);
    areaSeries.setData([]);
  }
  
  volumeSeries.setData(processedData.map(d => ({
    time: d.time,
    value: d.value,
    color: d.close >= d.open ? 'rgba(0, 245, 212, 0.4)' : 'rgba(255, 159, 159, 0.4)'
  })));
  
  // Render MAs
  INDICATOR_CONFIG.ma.forEach(p => {
    if (maSeriesGroup[p]) {
      const maData = calculateEMA(processedData, p);
      maSeriesGroup[p].setData(maData);
    }
  });

  // Render Sub Charts
  updateSubCharts(processedData);

  // Render BOLL if active
  if (state.indicators.sub.BOLL) {
    const bollRes = calculateBOLL(processedData, state.params.boll.n, state.params.boll.k);
    bollSeriesGroup.u.setData(bollRes.upper);
    bollSeriesGroup.m.setData(bollRes.middle);
    bollSeriesGroup.l.setData(bollRes.lower);
    ['u','m','l'].forEach(k => bollSeriesGroup[k].applyOptions({ visible: true }));
  } else {
    ['u','m','l'].forEach(k => bollSeriesGroup[k].applyOptions({ visible: false }));
  }

  // Note: Old .c-ema / .c-sma text updates removed as MA info is now 
  // part of the interactive MA pills or can be added to the series legends if needed.

  // Optional: Auto-fit only on first load or symbol change
  // chart.timeScale().fitContent(); 
}

async function loadSignals(symbol, tf) {
  if (!chart || !candleSeries) return;
  
  // 1. Clear existing
  signalSeriesList.forEach(s => chart.removeSeries(s));
  signalSeriesList = [];
  chanlunMarkers = [];
  syncChartMarkers();

  const cb = document.getElementById('toggleChanlunBtn');
  if (cb && !cb.checked) return;

  // Stage 0: Prefer real in-browser CZSC V1~V5 causal engine (zero future leakage, Up+Down bis, ZS/WK-ZS boxes, B+S markers)
  if (window.CzscV1Module && Array.isArray(currentPriceData) && currentPriceData.length >= 10 && tf !== '1m' && tf !== '5d') {
    const ov = window.CzscV1Module.getChartOverlayData(currentPriceData);
    const drawZsBoxes = (boxes, fillRgba, borderRgba, midRgba) => {
      if (!Array.isArray(boxes) || !boxes.length) return;
      boxes.forEach(zs => {
        if (!(zs.end_time > zs.start_time && zs.zg > zs.zd)) return;
        const boxFill = chart.addBaselineSeries({
          baseValue: { type: 'price', price: zs.zd },
          topFillColor1: fillRgba,
          topFillColor2: fillRgba,
          topLineColor: borderRgba,
          topLineWidth: 1,
          bottomFillColor1: 'transparent',
          bottomFillColor2: 'transparent',
          bottomLineColor: 'transparent',
          lastValueVisible: false,
          priceLineVisible: false,
          crosshairMarkerVisible: false,
        });
        boxFill.setData([
          { time: Number(zs.start_time), value: Number(zs.zg) },
          { time: Number(zs.end_time), value: Number(zs.zg) },
        ]);
        signalSeriesList.push(boxFill);

        const zdLine = chart.addLineSeries({
          color: borderRgba,
          lineWidth: 1,
          lastValueVisible: false,
          priceLineVisible: false,
          crosshairMarkerVisible: false,
        });
        zdLine.setData([
          { time: Number(zs.start_time), value: Number(zs.zd) },
          { time: Number(zs.end_time), value: Number(zs.zd) },
        ]);
        signalSeriesList.push(zdLine);

        const zzLine = chart.addLineSeries({
          color: midRgba,
          lineWidth: 1,
          lineStyle: LightweightCharts.LineStyle.Dashed,
          lastValueVisible: false,
          priceLineVisible: false,
          crosshairMarkerVisible: false,
        });
        zzLine.setData([
          { time: Number(zs.start_time), value: Number(zs.zz) },
          { time: Number(zs.end_time), value: Number(zs.zz) },
        ]);
        signalSeriesList.push(zzLine);
      });
    };
    drawZsBoxes(ov.zsBoxes, 'rgba(245, 158, 11, 0.14)', 'rgba(245, 158, 11, 0.85)', 'rgba(245, 158, 11, 0.4)');
    drawZsBoxes(ov.wkZsBoxes, 'rgba(168, 85, 247, 0.14)', 'rgba(168, 85, 247, 0.85)', 'rgba(168, 85, 247, 0.45)');
    if (ov.biPoints && ov.biPoints.length > 1) {
      const biSer = chart.addLineSeries({
        color: '#60a5fa',
        lineWidth: 2,
        lastValueVisible: false,
        priceLineVisible: false,
        lineStyle: 0,
      });
      biSer.setData(uniqueByTime(ov.biPoints));
      signalSeriesList.push(biSer);
    }
    if (ov.ubiPoints && ov.ubiPoints.length === 2) {
      const ubiSer = chart.addLineSeries({
        color: '#fca311',
        lineWidth: 1,
        lastValueVisible: false,
        priceLineVisible: false,
        lineStyle: LightweightCharts.LineStyle.Dashed,
      });
      ubiSer.setData(uniqueByTime(ov.ubiPoints));
      signalSeriesList.push(ubiSer);
    }
    chanlunMarkers = (ov.markers || []).slice();
    syncChartMarkers();
    return;
  }

  // 2. Hybrid Load Logic
  let loaded = false;
  try {
    // Stage 1: Prefer Cloud Run / Local FastAPI (/api/v1/strategy/czsc/run)
    if (window.QuantApi && typeof window.QuantApi.postJson === 'function') {
      const apiData = await window.QuantApi.postJson('/api/v1/strategy/czsc/run', {
        symbol,
        timeframe: tf,
        stage: 'v1'
      });
      if (apiData && ((apiData.bis && apiData.bis.length > 0) || (apiData.markers && apiData.markers.length > 0))) {
        renderSignalData({ bi: apiData.bis || [], markers: apiData.markers || [] });
        loaded = true;
      }
    }

    // Stage 2: Fallback to Remote JSON (GitHub data-sync)
    if (!loaded) {
      const url = getCacheUrl(`${CONFIG.RAW_BASE}/${CONFIG.DATA_PATH}/analysis/${symbol}_${tf}_signals.json`);
      console.log(`[Signals] Fetching Remote: ${url}`);
      const res = await fetch(url);
      if (res.ok) {
        const s = await res.json();
        renderSignalData(s);
        loaded = true;
      }
    }
  } catch (e) {
    console.warn('[Signals] Hybrid load warning:', e);
  }

  if (!loaded) console.log(`[Signals] No markers found for ${symbol}_${tf}.`);
}

/** Helper to render signal data from JSON */
function renderSignalData(s) {
  if (s.bi && s.bi.length > 0) {
    const ser = chart.addLineSeries({ 
      color: '#60a5fa', lineWidth: 1, lastValueVisible: false, priceLineVisible: false,
      lineStyle: LightweightCharts.LineStyle.Dashed 
    });
    signalSeriesList.push(ser);
    const pts = [];
    s.bi.forEach(b => {
      const t1 = parseDt(b.start_dt), t2 = parseDt(b.end_dt);
      const isUp = (b.direction || '').toLowerCase() === 'up';
      const startV = Number.isFinite(Number(b.start_v))
        ? Number(b.start_v)
        : (isUp ? Number(b.low) : Number(b.high));
      const endV = Number.isFinite(Number(b.end_v))
        ? Number(b.end_v)
        : (isUp ? Number(b.high) : Number(b.low));
      if (t1 && Number.isFinite(startV)) pts.push({ time: t1, value: startV });
      if (t2 && Number.isFinite(endV)) pts.push({ time: t2, value: endV });
    });
    ser.setData(uniqueByTime(pts));
  }
  if (s.markers && s.markers.length > 0) {
    chanlunMarkers = s.markers.slice();
  } else {
    chanlunMarkers = [];
  }
  syncChartMarkers();
}


// ── Volume Profile & CYQ Subsystem (1m + TBBO Backed) ──
function formatUnixDateUTC(sec) {
  if (!sec || !Number.isFinite(Number(sec))) return '';
  return new Date(Number(sec) * 1000).toISOString().slice(0, 10);
}

function getVisibleDateRange() {
  const data = currentPriceData || [];
  if (!data.length) return { start: '', end: '' };
  let i0 = 0;
  let i1 = data.length - 1;
  try {
    const lr = chart && chart.timeScale ? chart.timeScale().getVisibleLogicalRange() : null;
    if (lr && Number.isFinite(lr.from) && Number.isFinite(lr.to)) {
      i0 = Math.max(0, Math.min(data.length - 1, Math.floor(lr.from)));
      i1 = Math.max(i0, Math.min(data.length - 1, Math.ceil(lr.to)));
    }
  } catch (_) {}
  return {
    start: formatUnixDateUTC(data[i0].time),
    end: formatUnixDateUTC(data[i1].time),
  };
}

function buildChipSeriesIndex(raw) {
  const days = Array.isArray(raw?.days) ? raw.days : [];
  const centersArr = Array.isArray(raw?.centers) ? raw.centers : [];
  const B = centersArr.length;
  const N = days.length;
  if (B === 0 || N === 0) return null;

  const dates = new Array(N);
  const closes = new Float64Array(N);
  const centers = new Float64Array(centersArr);
  const prefVol = new Float64Array((N + 1) * B);
  const prefBuy = new Float64Array((N + 1) * B);
  const prefSell = new Float64Array((N + 1) * B);
  const cyqVol = new Float32Array(N * B);
  const cyqCur = new Float64Array(B);

  const floatShares = Number(raw.float_shares || 0);
  const medVol = Math.max(1, Number(raw.median_vol || 1));

  for (let i = 0; i < N; i++) {
    const d = days[i];
    dates[i] = String(d.dt || '').slice(0, 10);
    closes[i] = Number(d.c || 0);
    const dv = Number(d.v || 0);
    const prevOff = i * B;
    const curOff = (i + 1) * B;

    // Copy prefix rows
    prefVol.set(prefVol.subarray(prevOff, prevOff + B), curOff);
    prefBuy.set(prefBuy.subarray(prevOff, prevOff + B), curOff);
    prefSell.set(prefSell.subarray(prevOff, prevOff + B), curOff);

    // Turnover decay for CYQ
    const to = (floatShares > 0)
      ? Math.min(0.30, Math.max(0.001, dv / floatShares))
      : Math.min(0.15, Math.max(0.005, 0.02 * (dv / medVol)));
    const decay = 1.0 - to;
    for (let b = 0; b < B; b++) cyqCur[b] *= decay;

    // Accumulate sparse non-zero 1m bins
    const sparse = Array.isArray(d.b) ? d.b : [];
    for (let j = 0; j < sparse.length; j++) {
      const tup = sparse[j];
      const bi = tup[0];
      if (bi < 0 || bi >= B) continue;
      const v = Number(tup[1] || 0);
      const bv = Number(tup[2] || 0);
      const sv = Number(tup[3] || 0);
      prefVol[curOff + bi] += v;
      prefBuy[curOff + bi] += bv;
      prefSell[curOff + bi] += sv;
      cyqCur[bi] += v;
    }
    cyqVol.set(cyqCur, i * B);
  }

  return {
    symbol: raw.symbol,
    source: raw.source || 'databento_1m',
    step: Number(raw.step || 0),
    bins: B,
    N,
    dates,
    closes,
    centers,
    prefVol,
    prefBuy,
    prefSell,
    cyqVol,
  };
}

function findDateIdxLE(dates, target) {
  if (!dates.length) return -1;
  if (!target) return dates.length - 1;
  let lo = 0, hi = dates.length - 1, ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (dates[mid] <= target) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

function findDateIdxGE(dates, target) {
  if (!dates.length) return 0;
  if (!target) return 0;
  let lo = 0, hi = dates.length - 1, ans = dates.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (dates[mid] >= target) {
      ans = mid;
      hi = mid - 1;
    } else {
      lo = mid + 1;
    }
  }
  return ans;
}

function buildProfileAt(series, mode, startDt, endDt, refCloseOverride) {
  if (!series || series.N === 0) return null;
  const B = series.bins;
  const endIdx = findDateIdxLE(series.dates, endDt);
  if (endIdx < 0) return null;
  const startIdxRaw = startDt ? findDateIdxGE(series.dates, startDt) : Math.max(0, endIdx - 90);
  const startIdx = Math.min(endIdx, Math.max(0, startIdxRaw));

  const vol = new Float64Array(B);
  const buy = new Float64Array(B);
  const sell = new Float64Array(B);
  let totVol = 0;
  let totDir = 0;

  if (mode === 'cyq') {
    const off = endIdx * B;
    for (let b = 0; b < B; b++) {
      const v = series.cyqVol[off + b];
      vol[b] = v;
      totVol += v;
    }
  } else {
    const sOff = startIdx * B;
    const eOff = (endIdx + 1) * B;
    for (let b = 0; b < B; b++) {
      const v = Math.max(0, series.prefVol[eOff + b] - series.prefVol[sOff + b]);
      const bv = Math.max(0, series.prefBuy[eOff + b] - series.prefBuy[sOff + b]);
      const sv = Math.max(0, series.prefSell[eOff + b] - series.prefSell[sOff + b]);
      vol[b] = v;
      buy[b] = bv;
      sell[b] = sv;
      totVol += v;
      totDir += bv + sv;
    }
  }

  if (totVol <= 0) return null;

  // POC & 70% Value Area
  let pocIdx = 0;
  let maxV = 0;
  for (let b = 0; b < B; b++) {
    if (vol[b] > maxV) {
      maxV = vol[b];
      pocIdx = b;
    }
  }
  const targetVa = totVol * 0.70;
  let acc = vol[pocIdx];
  let lo = pocIdx, hi = pocIdx;
  while (acc < targetVa && (lo > 0 || hi < B - 1)) {
    const lv = lo > 0 ? vol[lo - 1] : -1;
    const hv = hi < B - 1 ? vol[hi + 1] : -1;
    if (hv >= lv && hi < B - 1) {
      hi += 1;
      acc += hv;
    } else if (lo > 0) {
      lo -= 1;
      acc += lv;
    } else {
      break;
    }
  }

  const refClose = (refCloseOverride && refCloseOverride > 0) ? refCloseOverride : series.closes[endIdx];
  let profitVol = 0;
  const levels = [];
  for (let b = 0; b < B; b++) {
    if (vol[b] <= 0) continue;
    const px = series.centers[b];
    if (px <= refClose) profitVol += vol[b];
    levels.push({
      price: px,
      volume: vol[b],
      buy_vol: buy[b],
      sell_vol: sell[b],
    });
  }

  const hasDelta = (mode === 'vp') && ((totDir / totVol) >= 0.10);
  const srcOut = mode === 'cyq'
    ? (series.source.startsWith('databento') ? 'databento_1m' : series.source)
    : (hasDelta ? 'databento_1m_tbbo' : (series.source.startsWith('databento') ? 'databento_1m' : series.source));

  return {
    mode,
    source: srcOut,
    has_delta: hasDelta,
    activeDate: series.dates[endIdx],
    start: series.dates[startIdx],
    end: series.dates[endIdx],
    poc: series.centers[pocIdx],
    vah: series.centers[hi],
    val: series.centers[lo],
    ref_close: refClose,
    profit_ratio_pct: (profitVol / totVol) * 100,
    levels,
  };
}

function renderChipFrameForDate(hoverDt, hoverClose, force = false) {
  if (!state.indicators.chips || !activeChipSeries) return;
  const mode = state.chipsMode || 'vp';
  const vr = getVisibleDateRange();
  const endDt = hoverDt || vr.end || activeChipSeries.dates[activeChipSeries.N - 1];
  const startDt = mode === 'vp' ? vr.start : '';
  const rKey = `${activeChipSeries.symbol}|${mode}|${startDt}|${endDt}`;
  if (!force && rKey === lastChipRenderKey && activeChipProfile) {
    renderChips(activeChipProfile);
    return;
  }
  const prof = buildProfileAt(activeChipSeries, mode, startDt, endDt, hoverClose);
  if (prof) {
    activeChipProfile = prof;
    lastChipRenderKey = rKey;
    renderChips(prof);
  }
}

function setChipsMode(mode) {
  const m = mode === 'cyq' ? 'cyq' : 'vp';
  state.chipsMode = m;
  document.querySelectorAll('#chipsModeBar .chips-mode-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.mode === m);
  });
  lastChipRenderKey = '';
  if (state.indicators.chips) {
    if (activeChipSeries) {
      renderChipFrameForDate(lastHoverDate, lastHoverClose, true);
    } else {
      loadChips(state.symbol, true);
    }
  }
}
window.setChipsMode = setChipsMode;

async function loadChips(symbol, forceFetch = false) {
  const container = document.getElementById('chartContainer');
  if (!container) return;

  let canvas = document.getElementById('chipsCanvas');
  if (!canvas) {
    canvas = document.createElement('canvas');
    canvas.id = 'chipsCanvas';
    canvas.style.position = 'absolute';
    canvas.style.left = '0';
    canvas.style.top = '0';
    canvas.style.pointerEvents = 'none';
    canvas.style.zIndex = '10';
    container.style.position = 'relative';
    container.style.overflow = 'visible';
    container.appendChild(canvas);
  }

  const w = container.clientWidth || container.offsetWidth;
  const h = container.clientHeight || container.offsetHeight;
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;

  if (!state.indicators.chips) {
    clearChips();
    return;
  }

  // Attach 60-FPS crosshair scrubbing listener once
  if (chart && !chart._hasChipCrosshairListener && chart.subscribeCrosshairMove) {
    chart.subscribeCrosshairMove(param => {
      if (!state.indicators.chips || !activeChipSeries) return;
      const bars = currentPriceData || [];
      if (!bars.length) return;
      let dtStr = '';
      let closePx = 0;
      if (param && param.point && (param.time !== undefined || param.logical !== undefined)) {
        if (typeof param.time === 'number') {
          dtStr = formatUnixDateUTC(param.time);
        } else if (typeof param.time === 'string') {
          dtStr = param.time.slice(0, 10);
        } else if (param.time && typeof param.time === 'object' && param.time.year) {
          const y = param.time.year;
          const m = String(param.time.month).padStart(2, '0');
          const d = String(param.time.day).padStart(2, '0');
          dtStr = `${y}-${m}-${d}`;
        }
        if (param.logical !== undefined && Number.isFinite(param.logical)) {
          const idx = Math.max(0, Math.min(bars.length - 1, Math.round(param.logical)));
          if (!dtStr) dtStr = formatUnixDateUTC(bars[idx].time);
          closePx = Number(bars[idx].close || 0);
        }
      }
      if (dtStr) {
        lastHoverDate = dtStr;
        lastHoverClose = closePx;
        renderChipFrameForDate(dtStr, closePx, false);
      } else {
        const vr = getVisibleDateRange();
        lastHoverDate = '';
        lastHoverClose = 0;
        renderChipFrameForDate(vr.end, 0, false);
      }
    });
    chart._hasChipCrosshairListener = true;
  }

  // Attach pan/zoom listener once: instant 60-FPS redraw from local prefix arrays (zero network calls)
  if (chart && !chart._hasChipRangeListener && chart.timeScale) {
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
      if (!state.indicators.chips) return;
      if (activeChipSeries) {
        renderChipFrameForDate(lastHoverDate, lastHoverClose, true);
      } else if (activeChipProfile) {
        renderChips(activeChipProfile);
      }
    });
    chart._hasChipRangeListener = true;
  }

  if (!forceFetch && activeChipSeries && activeChipSeries.symbol === symbol.toUpperCase()) {
    renderChipFrameForDate(lastHoverDate, lastHoverClose, true);
    return;
  }

  const mySeq = ++chipReqSeq;
  let loaded = false;

  // Stage 1: Fetch compact sparse daily 1m+TBBO series ONCE per symbol
  if (window.QuantApi && typeof window.QuantApi.getJson === 'function') {
    const raw = await window.QuantApi.getJson(
      `/api/v1/market/volume-profile/series?symbol=${encodeURIComponent(symbol)}&bins=180`,
      { timeoutMs: 15000 }
    );
    if (mySeq !== chipReqSeq) return;
    const built = buildChipSeriesIndex(raw);
    if (built) {
      activeChipSeries = built;
      lastChipRenderKey = '';
      renderChipFrameForDate(lastHoverDate, lastHoverClose, true);
      loaded = true;
    }
  }

  // Stage 2: Offline local fallback (triangular distribution + adaptive ETF turnover)
  if (!loaded && mySeq === chipReqSeq) {
    const data = (currentPriceData || []).filter(d => d.volume > 0 && d.high > 0 && d.low > 0);
    if (data.length > 0) {
      const info = marketInfo[symbol] || {};
      const floatShares = info.floatShares || info.totalShares || null;
      chipHistory = calculateCYQ(data, floatShares);
      lastChipIndex = chipHistory.length - 1;
      const fallbackFrame = chipHistory[lastChipIndex];
      activeChipSeries = null;
      activeChipProfile = {
        mode: 'cyq',
        source: 'local_triangular',
        has_delta: false,
        activeDate: formatUnixDateUTC(data[lastChipIndex].time),
        ref_close: data[lastChipIndex].close,
        levels: (fallbackFrame && fallbackFrame.levels) || [],
      };
      renderChips(activeChipProfile);
      loaded = true;
    }
  }

  if (!loaded && mySeq === chipReqSeq) clearChips();
}

async function loadMarketInfo() {
    try {
        if (window.QuantApi && typeof window.QuantApi.getWatchlistCached === 'function') {
            const wl = await window.QuantApi.getWatchlistCached();
            if (wl && wl.market_info && Object.keys(wl.market_info).length > 0) {
                marketInfo = wl.market_info;
                console.log('[MarketInfo] Loaded metadata from /api/v1.');
                return;
            }
        }
        const isLocal = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1';
        const base = isLocal ? CONFIG.LOCAL_BASE : CONFIG.RAW_BASE;
        const url = getCacheUrl(`${base}/data/market_info.json`);
        const res = await fetch(url);
        if (res.ok) {
            marketInfo = await res.json();
            console.log('[MarketInfo] Loaded metadata.');
        }
    } catch (e) {
        console.warn('[MarketInfo] Failed to load metadata:', e);
    }
}

/**
 * Local fallback CYQ Algorithm (triangular price distribution + adaptive ETF turnover)
 */
function calculateCYQ(ohlcv, floatShares) {
    if (!ohlcv || ohlcv.length === 0) return [];

    const history = [];
    const currentDist = new Map();
    const lows = ohlcv.map(d => d.low);
    const highs = ohlcv.map(d => d.high);
    const minP = Math.min(...lows);
    const maxP = Math.max(...highs);
    let step = (maxP - minP) / 80;
    if (step <= 0) step = 0.01;

    const volsSorted = ohlcv.map(d => d.volume || 0).filter(v => v > 0).sort((a, b) => a - b);
    const medVol = volsSorted.length ? volsSorted[Math.floor(volsSorted.length / 2)] : 1;

    for (let i = 0; i < ohlcv.length; i++) {
        const bar = ohlcv[i];
        const turnover = (floatShares && floatShares > 0)
            ? Math.min(0.30, Math.max(0.001, bar.volume / floatShares))
            : Math.min(0.15, Math.max(0.005, 0.02 * (bar.volume / medVol)));
        const decay = 1 - turnover;

        for (const [price, vol] of currentDist) {
            currentDist.set(price, vol * decay);
        }

        const mid = (bar.open + bar.high + bar.low + bar.close) * 0.25;
        const halfSpan = Math.max((bar.high - bar.low) * 0.5, step);
        const startBin = Math.floor(bar.low / step) * step;
        const binsTmp = [];
        let wSum = 0;
        for (let p = startBin; p <= bar.high + step * 0.5; p += step) {
            const pb = Math.round(p / step) * step;
            const w = Math.max(0.08, 1 - Math.abs(pb - mid) / (halfSpan + step * 0.5));
            binsTmp.push([pb, w]);
            wSum += w;
        }
        if (wSum > 0) {
            for (const [pb, w] of binsTmp) {
                currentDist.set(pb, (currentDist.get(pb) || 0) + bar.volume * (w / wSum));
            }
        }

        const levels = [];
        for (const [price, volume] of currentDist) {
            if (volume > 0.0001) {
                levels.push({ price: Number(price), volume: Number(volume), buy_vol: 0, sell_vol: 0 });
            }
        }
        history.push({ date: bar.time, levels });
    }
    return history;
}


function clearChips() {
  const canvas = document.getElementById('chipsCanvas');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
}

/**
 * Called by all indicator toggle checkboxes in the sidebar.
 * @param {string} key  - 'chips' | 'BOLL' | 'MACD' | 'RSI' | 'KDJ' | 'CCI'
 * @param {boolean} on  - new toggle state
 */
function toggleIndicator(key, on) {
  if (key === 'chips') {
    state.indicators.chips = on;
    const bar = document.getElementById('chipsModeBar');
    if (bar) bar.style.display = on ? 'grid' : 'none';
    if (on) {
      if (activeChipProfile) renderChips(activeChipProfile);
      loadChips(state.symbol, false);
    } else {
      clearChips();
    }
    return;
  }

  if (key === 'BOLL') {
    state.indicators.sub.BOLL = on;
    ['u','m','l'].forEach(k => bollSeriesGroup[k]?.applyOptions({ visible: on }));
    return;
  }

  // MACD / RSI / KDJ / CCI – sub-chart toggles
  if (state.indicators.sub.hasOwnProperty(key)) {
    state.indicators.sub[key] = on;
    updateSubCharts(currentPriceData || []);
    return;
  }
}


function renderChips(data) {
  if (!state.indicators.chips) return;
  const canvas = document.getElementById('chipsCanvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const pxWidth  = canvas.width;
  const pxHeight = canvas.height;
  if (pxWidth === 0 || pxHeight === 0) return;

  const levels = data?.levels || [];
  if (levels.length === 0) return;

  ctx.clearRect(0, 0, pxWidth, pxHeight);
  if (!candleSeries || !chart) return;

  const barData = (currentPriceData || []);
  const currentPrice = Number(data?.ref_close || (barData[barData.length - 1]?.close) || 0);
  const maxVol = Math.max(...levels.map(l => Number(l.volume || 0)));
  if (maxVol <= 0) return;

  const priceScaleW = chart.priceScale('right').width() || 60;
  const chartAreaW  = pxWidth - priceScaleW;
  const profileMaxW = Math.min(220, chartAreaW * 0.16);
  const rightEdge   = chartAreaW;

  // Dynamic vertical bar height matching actual pixel spacing between bins
  let stepPx = 3;
  if (levels.length >= 2) {
    const yA = candleSeries.priceToCoordinate(levels[0].price);
    const yB = candleSeries.priceToCoordinate(levels[1].price);
    if (yA !== null && yB !== null) {
      stepPx = Math.max(1.5, Math.min(10, Math.abs(yB - yA) - 0.8));
    }
  }

  // 70% Value Area band (VAL..VAH)
  const vah = Number(data?.vah || 0);
  const val = Number(data?.val || 0);
  if (vah > 0 && val > 0 && vah >= val) {
    const yTop = candleSeries.priceToCoordinate(vah);
    const yBot = candleSeries.priceToCoordinate(val);
    if (yTop !== null && yBot !== null) {
      const bandY = Math.min(yTop, yBot);
      const bandH = Math.abs(yBot - yTop);
      ctx.fillStyle = 'rgba(56, 189, 248, 0.06)';
      ctx.fillRect(rightEdge - profileMaxW, bandY, profileMaxW, bandH);
    }
  }

  // Linear volume profile bars (NO sqrt distortion)
  const hasDelta = Boolean(data?.has_delta);
  levels.forEach(level => {
    const y = candleSeries.priceToCoordinate(level.price);
    if (y === null || y < 0 || y > pxHeight) return;

    const totalV = Number(level.volume || 0);
    const norm = totalV / maxVol;
    const barW = Math.max(1, norm * profileMaxW);

    if (hasDelta) {
      const bv = Number(level.buy_vol || 0);
      const sv = Number(level.sell_vol || 0);
      const dSum = bv + sv;
      if (dSum > 0) {
        const sellW = barW * (sv / dSum);
        const buyW = barW - sellW;
        // Sell (overhead / aggressive sell) right-aligned, Buy (aggressive buy) to its left
        ctx.fillStyle = 'rgba(244, 63, 94, 0.56)';
        ctx.fillRect(rightEdge - sellW, y - stepPx / 2, sellW, stepPx);
        ctx.fillStyle = 'rgba(16, 185, 129, 0.62)';
        ctx.fillRect(rightEdge - barW, y - stepPx / 2, buyW, stepPx);
        return;
      }
    }

    ctx.fillStyle = level.price <= currentPrice
      ? 'rgba(16, 185, 129, 0.52)'   // below spot = profit / support zone
      : 'rgba(244, 63, 94, 0.46)';   // above spot = trapped / resistance zone
    ctx.fillRect(rightEdge - barW, y - stepPx / 2, barW, stepPx);
  });

  // Helper to draw horizontal reference lines with left-side collision-aware pills
  // (keeps clear of right-edge MA20 / MA50 / sector overlay price tags)
  const pocPx = Number(data?.poc || 0) || levels.reduce((a, b) => (a.volume > b.volume ? a : b)).price;
  const refs = [
    { px: pocPx, label: `POC ${pocPx.toFixed(2)}`, color: '#fbbf24', border: 'rgba(251, 191, 36, 0.45)', dash: [6, 3], lw: 1.5, priority: 0 },
  ];
  if (vah > 0) refs.push({ px: vah, label: `VAH ${vah.toFixed(2)}`, color: '#38bdf8', border: 'rgba(56, 189, 248, 0.42)', dash: [3, 3], lw: 1.0, priority: 1 });
  if (val > 0) refs.push({ px: val, label: `VAL ${val.toFixed(2)}`, color: '#38bdf8', border: 'rgba(56, 189, 248, 0.42)', dash: [3, 3], lw: 1.0, priority: 2 });

  const pillH = 15;
  const minLy = 34;
  const maxLy = Math.max(minLy, pxHeight - 8);
  const placedCenterY = [];
  const lineLeft = rightEdge - profileMaxW;

  // Draw all horizontal lines first so pills always sit cleanly on top
  const visibleRefs = [];
  refs.forEach(ref => {
    const ry = candleSeries.priceToCoordinate(ref.px);
    if (ry === null || ry < 0 || ry > pxHeight) return;
    ctx.save();
    ctx.beginPath();
    ctx.setLineDash(ref.dash);
    ctx.strokeStyle = ref.color;
    ctx.lineWidth = ref.lw;
    ctx.moveTo(lineLeft, ry);
    ctx.lineTo(rightEdge, ry);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
    visibleRefs.push({ ...ref, ry });
  });

  // Sort by priority (POC stays closest to its exact line; VAH/VAL stagger if within 18px)
  visibleRefs.sort((a, b) => a.priority - b.priority);
  visibleRefs.forEach(ref => {
    let cy = Math.max(minLy + pillH / 2 - 12, Math.min(maxLy - 4, ref.ry));
    if (cy < minLy) cy = minLy;
    let guard = 0;
    while (placedCenterY.some(py => Math.abs(py - cy) < 18) && guard < 6) {
      guard += 1;
      const candDown = cy + 18;
      const candUp = cy - 18;
      if (candDown <= maxLy - 4 && !placedCenterY.some(py => Math.abs(py - candDown) < 18)) {
        cy = candDown;
      } else if (candUp >= minLy && !placedCenterY.some(py => Math.abs(py - candUp) < 18)) {
        cy = candUp;
      } else {
        cy = Math.min(maxLy - 4, candDown);
      }
    }
    placedCenterY.push(cy);

    ctx.save();
    ctx.font = '600 10px Inter, sans-serif';
    const tw = ctx.measureText(ref.label).width;
    const pillW = tw + 8;
    // Anchor pill just left of the volume profile strip so it clears both bars and right-edge MA/sector tags
    const pxLeft = Math.max(6, lineLeft - pillW - 4);
    const pyTop = cy - pillH / 2;

    ctx.fillStyle = 'rgba(10, 16, 26, 0.82)';
    ctx.strokeStyle = ref.border;
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(pxLeft, pyTop, pillW, pillH, 4);
    else ctx.rect(pxLeft, pyTop, pillW, pillH);
    ctx.fill();
    ctx.stroke();

    // Small connector tick if staggered vertically away from exact line
    if (Math.abs(cy - ref.ry) > 3) {
      ctx.beginPath();
      ctx.strokeStyle = ref.border;
      ctx.lineWidth = 1;
      ctx.moveTo(pxLeft + pillW, cy);
      ctx.lineTo(lineLeft, ref.ry);
      ctx.stroke();
    }

    ctx.fillStyle = ref.color;
    ctx.textAlign = 'left';
    ctx.fillText(ref.label, pxLeft + 4, pyTop + 11);
    ctx.restore();
  });

  // Provenance badge at top-right of profile
  const srcMap = {
    databento_1m_tbbo: '1m+TBBO真数据',
    databento_1m: '1m真成交',
    daily_triangular: '日K三角估算',
    local_triangular: '本地三角估算',
  };
  const modeTag = data?.mode === 'cyq' ? 'CYQ' : 'VP';
  const dtTag = data?.activeDate ? ` · ${data.activeDate}` : '';
  const srcTag = srcMap[data?.source] || '估算';
  const profTxt = data?.profit_ratio_pct != null ? ` · 获利盘 ${Number(data.profit_ratio_pct).toFixed(1)}%` : '';
  const badge = `${modeTag}${dtTag} · ${srcTag}${profTxt}`;

  ctx.save();
  ctx.font = '600 10px Inter, sans-serif';
  const tw = ctx.measureText(badge).width;
  const bx = Math.max(8, rightEdge - tw - 14);
  const by = 10;
  ctx.fillStyle = 'rgba(10, 16, 26, 0.78)';
  ctx.strokeStyle = data?.source && data.source.startsWith('databento') ? 'rgba(0, 245, 212, 0.45)' : 'rgba(251, 191, 36, 0.4)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  if (ctx.roundRect) ctx.roundRect(bx, by, tw + 10, 18, 5);
  else ctx.rect(bx, by, tw + 10, 18);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = data?.source && data.source.startsWith('databento') ? '#00f5d4' : '#fbbf24';
  ctx.textAlign = 'left';
  ctx.fillText(badge, bx + 5, by + 12.5);
  ctx.restore();
}

// Handler for the sidebar strategy toggle
function toggleChanlunIndicators(checked) {
  loadSignals(state.symbol, state.tf);
}

function parseDt(str) {
  if (!str) return null;
  let cleanStr = str.replace(' ','T');
  if (!cleanStr.includes('T')) cleanStr += 'T00:00:00Z';
  else if (!cleanStr.includes('+') && !cleanStr.endsWith('Z')) cleanStr += 'Z';
  const d = new Date(cleanStr);
  return isNaN(d.getTime()) ? null : Math.floor(d.getTime() / 1000);
}

function uniqueByTime(arr) {
  const seen = new Set();
  return arr.filter(i => {
    if (seen.has(i.time)) return false;
    seen.add(i.time);
    return true;
  }).sort((a,b) => a.time - b.time);
}

function updateStats(sym, data) {
  if (!data.length) return;
  const last = data[data.length - 1];
  
  // Improved Daily Change Logic:
  // We need current price vs start-of-session price.
  // For simplicity, if we have enough data (at least 2 bars), we use the one before last as 'previous' reference.
  // In a real pro app, we'd fetch the specific 'Prev Close'.
  let prevClose = last.open; 
  if (data.length > 1) {
    prevClose = data[data.length - 2].close;
  }
  
  const chg = (((last.close - prevClose) / prevClose) * 100).toFixed(2);
  const isUp = last.close >= prevClose;
  
  const isCN = String(sym || '').toUpperCase().endsWith('.SS') || String(sym || '').toUpperCase().endsWith('.SZ');
  const currency = isCN ? '¥' : '$';
  const priceStr = currency + (last.close || 0).toFixed(last.close < 1 ? 4 : 2);
  const chgStr = `${isUp?'+':''}${chg}%`;

  // Update Top Stats Cards
  setStat('qPrice', priceStr);
  const qSub = document.getElementById('qSubPrice');
  if(qSub) {
      qSub.textContent = chgStr;
      qSub.className = 's-sub ' + (isUp ? 'up' : 'down');
  }
  
  setStat('qChg', chgStr, isUp ? 'up' : 'down');
  const dec = last.close < 1 ? 4 : 2;
  setStat('qHigh', currency + (Number(last.high) || 0).toFixed(dec));
  setStat('qLow',  currency + (Number(last.low) || 0).toFixed(dec));
  const win52 = data.slice(-252);
  const high52 = Math.max(...win52.map(d => Number(d.high) || 0));
  const low52 = Math.min(...win52.filter(d => Number(d.low) > 0).map(d => Number(d.low)));
  const qHighSub = document.getElementById('qHighSub');
  const qLowSub = document.getElementById('qLowSub');
  if (qHighSub && Number.isFinite(high52)) qHighSub.textContent = `52W高 ${currency}${high52.toFixed(dec)}`;
  if (qLowSub && Number.isFinite(low52)) qLowSub.textContent = `52W低 ${currency}${low52.toFixed(dec)}`;
  
  // Sync with main header (redundant but safe)
  const headerName = document.getElementById('headerSymbolName');
  if (headerName) {
    headerName.innerHTML = `${sym}: ${priceStr} <span class="wl-chg ${isUp?'up':'down'}" style="font-size:14px; margin-left:12px;">${chgStr}</span>`;
  }
}
// ── Backtest Engine (JS Port of Python BacktestEngine) ──
/**
 * Core backtest runner - ported from Python BacktestEngine
 * @param {Array} klineData  - Array of {time, open, high, low, close, value} objects (sorted asc by time unix ts)
 * @param {Array} signals    - Array of {time, type} where type is 'Buy1'|'Buy2'|'Sell1'|'Sell2'
 * @param {Object} config    - { initialCapital, commissionRate, direction }
 */
function runBacktestEngine(klineData, signals, config) {
  const { initialCapital = 100000, commissionRate = 0.001, direction = 'long_only' } = config;
  if (!klineData || klineData.length < 2) return { error: '数据不足，无法回测' };

  // Build signal lookup map: unixTs -> target position (1=long, -1=short, 0=flat)
  const signalMap = {};
  signals.forEach(sig => {
    const t = typeof sig.time === 'number' ? sig.time : parseDt(sig.time);
    if (!t) return;
    const isBuy  = sig.type && (sig.type.startsWith('Buy')  || sig.type.startsWith('buy'));
    const isSell = sig.type && (sig.type.startsWith('Sell') || sig.type.startsWith('sell'));
    if (isBuy)  signalMap[t] = 1;
    if (isSell) signalMap[t] = -1;
  });

  // Apply direction filter
  const applyDirection = (pos) => {
    if (direction === 'long_only')  return pos > 0  ? pos : 0;
    if (direction === 'short_only') return pos < 0  ? pos : 0;
    return pos;
  };

  // Simulate
  let cash = initialCapital;
  const equityArr   = [];
  const dateArr     = [];
  const trades      = [];
  let currentPos    = 0;
  let sharesHeld    = 0;

  klineData.forEach((bar) => {
    const price    = bar.close;
    const rawSig   = signalMap[bar.time];
    const targetPos = rawSig !== undefined ? applyDirection(rawSig) : currentPos;

    if (targetPos !== currentPos) {
      // Close existing position first
      if (currentPos !== 0) {
        const revenue = sharesHeld * price;
        const fee = Math.abs(revenue) * commissionRate;
        cash += revenue - fee;
        if (trades.length > 0 && trades[trades.length - 1].status === 'open') {
          const t = trades[trades.length - 1];
          t.exitTime  = bar.time;
          t.exitPrice = price;
          t.exitFee   = fee;
          // Fixed profit calculation: (Price - EntryPrice) * Shares - Fees
          t.profit    = (t.type === 'long') ? (sharesHeld * (price - t.entryPrice) - (t.entryFee + fee)) : (Math.abs(sharesHeld) * (t.entryPrice - price) - (t.entryFee + fee));
          t.profitPct = t.profit / t.entryCash;
          t.status    = 'closed';
        }
      }
      // Open new position
      if (targetPos !== 0) {
        const fee  = cash * commissionRate;
        const avail = cash - fee;
        sharesHeld = targetPos > 0 ? avail / price : -(avail / price);
        cash      -= sharesHeld * price;
        trades.push({
          type:       targetPos > 0 ? 'long' : 'short',
          entryTime:  bar.time,
          entryPrice: price,
          entryFee:   fee,
          entryCash:  avail,
          shares:     sharesHeld,
          status:     'open'
        });
      } else {
        sharesHeld = 0;
      }
      currentPos = targetPos;
    }

    equityArr.push(cash + sharesHeld * price);
    dateArr.push(bar.time);
  });

  // ─── Performance Metrics ───────────────────────────────────
  const closedTrades = trades.filter(t => t.status === 'closed');
  const initCap  = initialCapital;
  const finalCap = equityArr[equityArr.length - 1];

  const cumReturn = (finalCap / initCap) - 1;
  const deltaDays = (dateArr[dateArr.length - 1] - dateArr[0]) / 86400;
  const years     = deltaDays > 0 ? deltaDays / 365.25 : 0;
  const cagr      = years > 0 && finalCap > 0 ? Math.pow(finalCap / initCap, 1 / years) - 1 : 0;

  // Max Drawdown
  let peak = equityArr[0], mdd = 0, mddStartIdx = 0, mddEndIdx = 0, tempPeak = 0;
  for (let i = 0; i < equityArr.length; i++) {
    if (equityArr[i] > peak) { peak = equityArr[i]; tempPeak = i; }
    const dd = (equityArr[i] - peak) / peak;
    if (dd < mdd) { mdd = dd; mddStartIdx = tempPeak; mddEndIdx = i; }
  }

  // Sharpe ratio (annualized, risk-free = 0)
  const dailyRets = [];
  for (let i = 1; i < equityArr.length; i++) {
    dailyRets.push((equityArr[i] - equityArr[i-1]) / equityArr[i-1]);
  }
  const meanRet = dailyRets.reduce((a,b) => a+b, 0) / (dailyRets.length || 1);
  const stdRet  = Math.sqrt(dailyRets.reduce((s,r) => s + (r - meanRet)**2, 0) / (dailyRets.length || 1));
  const sharpe  = stdRet !== 0 ? (meanRet / stdRet) * Math.sqrt(252) : 0;

  // Trade stats
  const winners   = closedTrades.filter(t => t.profit > 0);
  const losers    = closedTrades.filter(t => t.profit <= 0);
  const winRate   = closedTrades.length > 0 ? winners.length / closedTrades.length : 0;
  const grossProfit = winners.reduce((s,t) => s + t.profit, 0);
  const grossLoss   = Math.abs(losers.reduce((s,t) => s + t.profit, 0));
  const profitFactor = grossLoss > 0 ? grossProfit / grossLoss : (grossProfit > 0 ? 999 : 0);

  // Advanced Stats
  let maxSingleProfit = 0, maxSingleProfitDate = 0;
  let maxSingleLoss = 0, maxSingleLossDate = 0;
  
  closedTrades.forEach(t => {
    if (t.profitPct > maxSingleProfit) { maxSingleProfit = t.profitPct; maxSingleProfitDate = t.exitTime; }
    if (t.profitPct < maxSingleLoss) { maxSingleLoss = t.profitPct; maxSingleLossDate = t.exitTime; }
  });

  return {
    cumReturn, cagr, mdd,
    mddStartDate: dateArr[mddStartIdx],
    mddEndDate:   dateArr[mddEndIdx],
    sharpe, winRate, profitFactor,
    maxSingleProfit, maxSingleProfitDate,
    maxSingleLoss, maxSingleLossDate,
    totalTrades:  closedTrades.length,
    initialCapital: initCap,
    finalCapital:   finalCap,
    trades: closedTrades,
    equity: equityArr.map((v, i) => ({ time: dateArr[i], value: v }))
  };
}

function fmtPct(n) { return (n >= 0 ? '+' : '') + (n * 100).toFixed(2) + '%'; }
function fmtTs(ts) {
  if (!ts) return '--';
  const d = new Date(ts * 1000);
  // 使用本地时间格式，避免 UTC 导致日期偏移
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

async function runBacktest() {
  if (window.CzscV1Module && typeof window.CzscV1Module.runFromForm === 'function') {
    window.CzscV1Module.runFromForm();
    return;
  }
  const btn = document.getElementById('backtestRunBtn') || document.querySelector('.backtest-btn');
  if (btn) { btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> 回测中...'; btn.disabled = true; }

  const resPanel = document.getElementById('backtestResults');
  if (resPanel) resPanel.innerHTML = '<div class="sr-empty"><i class="fas fa-spinner fa-spin"></i><div>正在加载数据与策略信号...</div></div>';

  try {
    // ── 1. Load OHLCV Data ──
    const sym = currentSymbol || 'AAPL';
    const tf  = (currentTF === '1m' || currentTF === '5d') ? '1d' : currentTF;
    let data  = [];
    const csvUrl = getCacheUrl(`${CONFIG.RAW_BASE}/${CONFIG.DATA_PATH}/${sym}_${tf}.csv`);
    const res = await fetch(csvUrl);
    if (res.ok) data = parseCSV(await res.text());

    if (!data.length) {
      if (resPanel) resPanel.innerHTML = '<div class="sr-empty">未找到该标的历史数据，请先点击侧边栏标的加载行情。</div>';
      if (btn) { btn.innerHTML = '<i class="fas fa-play"></i> 开始回测'; btn.disabled = false; }
      return;
    }

    // ── 2. Apply Date Range Filter ──
    const startVal = document.getElementById('bt-start-date')?.value;
    const endVal   = document.getElementById('bt-end-date')?.value  || new Date().toISOString().slice(0, 10);
    const startTs  = startVal ? Math.floor(new Date(startVal).getTime() / 1000) : 0;
    const endTs    = Math.floor(new Date(endVal).getTime() / 1000) + 86400;
    const filtered = data.filter(d => d.time >= startTs && d.time <= endTs);

    if (filtered.length < 5) {
      if (resPanel) resPanel.innerHTML = '<div class="sr-empty">日期区间内数据不足 (至少需要5根K线)，请扩大范围。</div>';
      if (btn) { btn.innerHTML = '<i class="fas fa-play"></i> 开始回测'; btn.disabled = false; }
      return;
    }

    // ── 3. Call FastAPI Backend for Signals ──
    let sigData = [];
    let isCzscUsed = false;

    // Show Loading Progress
    const loadingEl = document.getElementById('bt-loading');
    if (loadingEl) loadingEl.style.display = 'block';

    try {
      // Stage 1: Prefer Cloud Run / Local FastAPI (/api/v1/strategy/czsc/run)
      if (window.QuantApi && typeof window.QuantApi.postJson === 'function') {
        const apiData = await window.QuantApi.postJson('/api/v1/strategy/czsc/run', {
          symbol: sym,
          timeframe: tf,
          stage: 'v1'
        });
        if (apiData && Array.isArray(apiData.markers) && apiData.markers.length > 0) {
          sigData = apiData.markers;
        }
      }

      // Stage 2: Remote Fallback
      if (sigData.length === 0) {
        const sigUrl = getCacheUrl(`${CONFIG.RAW_BASE}/${CONFIG.DATA_PATH}/analysis/${sym}_${tf}_signals.json`);
        console.log(`[Backtest] Fetching remote signals: ${sigUrl}`);
        const sigRes = await fetch(sigUrl);
        if (sigRes.ok) {
          const sj = await sigRes.json();
          sigData = sj.markers || [];
        }
      }
      isCzscUsed = sigData.length > 0;
    } catch(e) {
      console.error(e);
    } finally {
      if (loadingEl) loadingEl.style.display = 'none';
    }

    // Fallback logic removed as per user request.
    // We only use sigData if it was successfully loaded from the JSON analysis metadata.

    // ── 4. Run Engine ──
    const capital    = parseFloat(document.getElementById('bt-capital')?.value || 100000);
    const commission = parseFloat(document.getElementById('bt-commission')?.value || 0.1) / 100;
    const direction  = document.getElementById('bt-direction')?.value || 'long_only';

    const result = runBacktestEngine(filtered, sigData, {
      initialCapital: capital,
      commissionRate: commission,
      direction
    });

    if (result.error) {
      if (resPanel) resPanel.innerHTML = `<div class="sr-empty">${result.error}</div>`;
      if (btn) { btn.innerHTML = '<i class="fas fa-play"></i> 开始回测'; btn.disabled = false; }
      return;
    }

    // ── 5. Render Markers on chart ──
    if (candleSeries && result.trades.length > 0) {
      const markers = [];
      result.trades.forEach(t => {
        markers.push({ time: t.entryTime, position: 'belowBar', color: '#00F5D4', shape: 'arrowUp',   text: `B@${t.entryPrice.toFixed(2)}` });
        if (t.exitTime) markers.push({ time: t.exitTime,  position: 'aboveBar', color: '#FF9F9F', shape: 'arrowDown', text: `S(${fmtPct(t.profitPct)})` });
      });
      markers.sort((a,b) => a.time - b.time);
      try { candleSeries.setMarkers(markers); } catch(e) {}
    }

    // ── 6. Render Results Panel ──
    const inclusion = document.getElementById('s-inclusion')?.value || 'None';
    const biType = document.getElementById('s-bi-type')?.value || 'Standard';
    
    const signalNote = isCzscUsed
      ? `✨ 采用缠论信号回测 (参数: ${inclusion}, ${biType})`
      : `⚠️ 未发现缠论预分析信号，已自动切换至 EMA(20)/SMA(50) 趋势系统进行基准回测。`;

    const cards = [
      { label: '累计收益率',   val: fmtPct(result.cumReturn),  cls: result.cumReturn >= 0 ? 'positive':'negative' },
      { label: '年化收益率',   val: fmtPct(result.cagr),       cls: result.cagr >= 0 ? 'positive':'negative' },
      { label: '最大回撤',     val: fmtPct(result.mdd),        cls: 'negative' },
      { label: '夏普比率',     val: result.sharpe.toFixed(2),  cls: result.sharpe >= 1 ? 'positive': result.sharpe >= 0 ? '' : 'negative' },
      { label: '胜率',         val: fmtPct(result.winRate),    cls: result.winRate >= 0.5 ? 'positive' : 'negative' },
      { label: '盈亏比',       val: result.profitFactor === 999 ? '∞' : result.profitFactor.toFixed(2), cls: result.profitFactor >= 1.5 ? 'positive' : 'negative' },
      { label: '最大单笔盈利', val: fmtPct(result.maxSingleProfit), cls: 'positive' },
      { label: '总交易次数',   val: result.totalTrades + ' 次',  cls: '' },
    ];
    
    const cardsHtml = cards.map(c => `
      <div class="sr-card">
        <div class="sr-label">${c.label}</div>
        <div class="sr-val ${c.cls}">${c.val}</div>
      </div>
    `).join('');

    const mddRange = result.totalTrades > 0
      ? `最大回撤周期: ${fmtTs(result.mddStartDate)} ➔ ${fmtTs(result.mddEndDate)}`
      : '';
    const maxProfitTs = result.maxSingleProfitDate ? `单笔最佳成交日: ${fmtTs(result.maxSingleProfitDate)}` : '';

    resPanel.innerHTML = `
      <div class="sr-header-info">
        <h3>📊 策略回测报告 · ${sym} <span class="sr-period">${fmtTs(filtered[0].time)} ~ ${fmtTs(filtered[filtered.length-1].time)}</span></h3>
        <div class="sr-note">${signalNote}</div>
      </div>
      <div class="sr-grid">${cardsHtml}</div>
      <div class="sr-meta-row">
        <span><i class="far fa-calendar-check"></i> ${mddRange}</span>
        <span><i class="far fa-star"></i> ${maxProfitTs}</span>
      </div>
      <div class="sr-chart-section">
        <div class="sr-chart-header">
          <span class="sr-chart-title"><i class="fas fa-chart-area"></i> 累计资产净值曲线 (Equity Curve)</span>
          <span class="sr-capital-info">初始: $${result.initialCapital.toLocaleString()} ➔ 最终: $${result.finalCapital.toLocaleString()}</span>
        </div>
        <div id="equityChartContainer" class="equity-chart-box"></div>
      </div>
    `;

    // ── 7. Render equity curve ──
    renderEquityCurve(result.equity, result.initialCapital);

  } catch(err) {
    console.error('Backtest error:', err);
    if (resPanel) resPanel.innerHTML = `<div class="sr-empty">回测执行出错: ${err.message}</div>`;
  } finally {
    if (btn) { btn.innerHTML = '<i class="fas fa-play"></i> 开始回测'; btn.disabled = false; }
  }
}

function renderEquityCurve(equityData, initialCapital) {
  const container = document.getElementById('equityChartContainer');
  if (!container || !equityData || !equityData.length) return;

  try {
    const eqChart = LightweightCharts.createChart(container, {
      width:  container.clientWidth || 400,
      height: 220,
      layout: {
        background: { type: 'solid', color: 'rgba(0,0,0,0)' },
        textColor: 'rgba(255,255,255,0.5)',
        fontFamily: "'Inter', sans-serif"
      },
      grid: {
        vertLines: { color: 'rgba(255,255,255,0.04)' },
        horzLines: { color: 'rgba(255,255,255,0.04)' }
      },
      localization: {
        locale: 'zh-CN',
        dateFormat: 'yyyy-MM-dd',
        timeFormatter: (ts) => {
          const d = new Date(ts * 1000);
          return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
        }
      },
      timeScale: { borderVisible: false },
      rightPriceScale: { borderVisible: false },
      handleScroll: false,
      handleScale: false
    });

    const areaSer = eqChart.addAreaSeries({
      lineColor: '#2196F3',
      topColor:  'rgba(33,150,243,0.35)',
      bottomColor: 'rgba(33,150,243,0.0)',
      lineWidth: 2
    });
    // Add baseline
    const baselineSer = eqChart.addLineSeries({
      color: 'rgba(255,255,255,0.2)',
      lineWidth: 1,
      lineStyle: 2, // dashed
      lastValueVisible: false,
      priceLineVisible: false
    });

    const baselineData = equityData.map(d => ({ time: d.time, value: initialCapital }));
    areaSer.setData(equityData);
    baselineSer.setData(baselineData);
    eqChart.timeScale().fitContent();

    // Resize observer
    const ro = new ResizeObserver(entries => {
      for (const entry of entries) {
        eqChart.resize(entry.contentRect.width, 220);
      }
    });
    ro.observe(container);
  } catch(e) {
    console.error('Equity chart error:', e);
  }
}
window.renderEquityCurve = renderEquityCurve;

// ── Overlay Controls ──
function syncChartMarkers() {
  if (!candleSeries) return;
  const merged = [];
  const cbChan = document.getElementById('toggleChanlunBtn');
  if (!cbChan || cbChan.checked) {
    chanlunMarkers.forEach(m => { if (m && m.time != null) merged.push(m); });
  }
  const cbLs = document.getElementById('toggleLowerShadowBtn');
  if (window.LowerShadowModule && (!cbLs || cbLs.checked)) {
    window.LowerShadowModule.getChartMarkers().forEach(m => { if (m && m.time != null) merged.push(m); });
  }
  merged.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
  try { candleSeries.setMarkers(merged); } catch (e) {}
}

function toggleSectorOverlay(checked) {
  if (window.SectorComparisonModule) {
    window.SectorComparisonModule.setOverlayEnabled(checked);
  }
}

function toggleLowerShadowOverlay(checked) {
  syncChartMarkers();
  if (window.LowerShadowModule) window.LowerShadowModule.updateQuickStrip();
}

function toggleChanlunIndicators(checked) {
  if (checked) {
    loadSignals(currentSymbol, currentTF);
  } else {
    signalSeriesList.forEach(s => chart.removeSeries(s));
    signalSeriesList = [];
    chanlunMarkers = [];
    syncChartMarkers();
  }
}



function setStat(id, val, cls) {
  const el = document.getElementById(id);
  if (el) { 
      el.textContent = val; 
      if(cls) el.className = el.dataset.origClass ? el.dataset.origClass + ' ' + cls : (el.closest('.s-val') ? 's-val ' + cls : 'i-val ' + cls); 
  }
}

function showLoading(s) {
  const el = document.getElementById('loadingOverlay');
  if (el) el.style.display = s ? 'flex' : 'none';
}
function showError(msg) {
  showLoading(false);
  const err = document.getElementById('errorBox');
  if (err) { err.textContent = msg; err.style.display = 'block'; }
}
function hideError() {
  const err = document.getElementById('errorBox');
  if (err) err.style.display = 'none';
}

// ── News Integration ──
async function loadNews() {
  const newsContainer = document.getElementById('newsContent');
  if (!newsContainer) return;
  
  newsContainer.innerHTML = '<div class="news-loading"><i class="fas fa-spinner fa-spin"></i> 正在从云端加载今日财经简报...</div>';
  
  try {
    const toLocalDate = (dt) => {
      const y = dt.getFullYear();
      const m = String(dt.getMonth() + 1).padStart(2, '0');
      const d = String(dt.getDate()).padStart(2, '0');
      return `${y}-${m}-${d}`;
    };

    const candidates = [];
    const now = new Date();
    for (let i = 0; i < 3; i++) {
      const dt = new Date(now);
      dt.setDate(now.getDate() - i);
      candidates.push(toLocalDate(dt));
    }

    let markdown = '';
    let matchedDate = '';
    for (const day of candidates) {
      const url = getCacheUrl(`${CONFIG.RAW_BASE}/data/news/${day}.md`);
      const res = await fetch(url);
      if (!res.ok) continue;
      markdown = await res.text();
      matchedDate = day;
      break;
    }

    if (!markdown) {
      newsContainer.innerHTML = `<div class="news-empty"><i class="far fa-calendar-times"></i> 最近 3 天新闻简报尚未生成（${candidates[0]} ~ ${candidates[candidates.length - 1]}）。</div>`;
      return;
    }

    const title = `<div class="news-meta">简报日期：${matchedDate}</div>`;
    // Sanitize broken Python-dict URL syntax before markdown parsing
    const cleanedMd = markdown.replace(/\]\(\{\s*['"]url['"]\s*:\s*['"]([^'"]+)['"][^}]*\}\)/g, ']($1)');
    // Use marked if available, otherwise fallback to simple pre-wrap
    if (window.marked) {
      newsContainer.innerHTML = `${title}<div class="markdown-body">${marked.parse(cleanedMd)}</div>`;
      newsContainer.querySelectorAll('.markdown-body a').forEach(a => {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
      });
    } else {
      newsContainer.innerHTML = `${title}<pre style="white-space: pre-wrap; color: var(--text-primary); font-family: inherit;">${cleanedMd}</pre>`;
    }
  } catch (e) {
    console.error('[News] Load error:', e);
    newsContainer.innerHTML = `<div class="news-error">❌ 加载新闻失败: ${e.message}</div>`;
  }
}
