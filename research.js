/* Research Lab — nine institutional-style modules.
   Inputs live in localStorage (with JSON import/export). Everything that can be
   computed from the free-data snapshot is computed here; manual assumptions are
   marked in each module's footer note. */
(function () {
  'use strict';

  var KEY = 'wsd_research_v1';
  var FILES = ['fundamentals', 'technical', 'dcf', 'earnings', 'dividends', 'sectors', 'patterns', 'market', 'returns'];
  var MODULES = [
    ['screener', 'Screener'], ['dcf', 'DCF Valuation'], ['portfolio', 'Portfolio Risk'],
    ['earnings', 'Pre-Earnings'], ['builder', 'Portfolio Builder'], ['technical', 'Technical Card'],
    ['dividends', 'Dividend Planner'], ['sectors', 'Sector Landscape'], ['patterns', 'Pattern Finder']
  ];
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var DEFAULTS = {
    screener: { risk: 'moderate', amount: 10000, horizon: 'y10', sectors: [], ltBuy: false },
    dcf: { ticker: 'AAPL', growth: null, margin: null, wacc: null, mode: 'perpetuity', terminalGrowth: 2.5, terminalMultiple: 18 },
    portfolio: { totalValue: 100000, holdings: [] },
    earnings: { ticker: null },
    builder: { age: 40, income: 100000, savings: 50000, goal: 'Retirement', risk: 'moderate', account: 'taxable', monthly: null },
    technical: { ticker: 'AAPL', entry: null, shares: null },
    dividends: { amount: 100000, monthlyGoal: 500, account: 'taxable', bracket: 22, picks: 18 },
    sectors: { sector: 'Technology' },
    patterns: { ticker: 'AAPL', lookback: '5y' }
  };

  var S = { data: null, loaded: false, loading: null, tab: 'screener', byT: null };
  var state = loadState();

  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  /* kept for backward compatibility with older imports */
  function merge(def, got) {
    var out = clone(def);
    if (!got || typeof got !== 'object') return out;
    Object.keys(def).forEach(function (k) {
      if (got[k] === undefined) return;
      if (def[k] && typeof def[k] === 'object' && !Array.isArray(def[k])) out[k] = merge(def[k], got[k]);
      else out[k] = got[k];
    });
    Object.keys(got).forEach(function (k) { if (!(k in out)) out[k] = got[k]; });
    return out;
  }
  function numOr(v, d) { var n = Number(v); return (v === null || v === undefined || v === '' || !isFinite(n)) ? d : n; }
  function pickOne(v, allowed, d) { return allowed.indexOf(v) >= 0 ? v : d; }

  /* Rebuild every input section from DEFAULTS, keeping only values of the
     expected type. localStorage can hold an older schema, a hand-edited
     import, or a value that is not an array where the UI expects one - each of
     those used to throw inside a render function and blank the module. */
  function repairState(got) {
    var out = clone(DEFAULTS);
    if (!got || typeof got !== 'object' || Array.isArray(got)) return out;
    var sc = (got.screener && typeof got.screener === 'object') ? got.screener : {};
    out.screener.risk = pickOne(sc.risk, ['low', 'moderate', 'high'], DEFAULTS.screener.risk);
    out.screener.amount = numOr(sc.amount, DEFAULTS.screener.amount);
    out.screener.horizon = pickOne(sc.horizon, ['y5', 'y10', 'y15'], DEFAULTS.screener.horizon);
    out.screener.sectors = Array.isArray(sc.sectors) ? sc.sectors.filter(function (x) { return typeof x === 'string'; }) : [];
    out.screener.ltBuy = !!sc.ltBuy;

    var dc = (got.dcf && typeof got.dcf === 'object') ? got.dcf : {};
    out.dcf.ticker = typeof dc.ticker === 'string' && dc.ticker ? dc.ticker : DEFAULTS.dcf.ticker;
    out.dcf.growth = dc.growth === null || dc.growth === undefined ? null : numOr(dc.growth, null);
    out.dcf.margin = dc.margin === null || dc.margin === undefined ? null : numOr(dc.margin, null);
    out.dcf.wacc = dc.wacc === null || dc.wacc === undefined ? null : numOr(dc.wacc, null);
    out.dcf.mode = pickOne(dc.mode, ['perpetuity', 'multiple'], DEFAULTS.dcf.mode);
    out.dcf.terminalGrowth = numOr(dc.terminalGrowth, DEFAULTS.dcf.terminalGrowth);
    out.dcf.terminalMultiple = numOr(dc.terminalMultiple, DEFAULTS.dcf.terminalMultiple);

    var pf = (got.portfolio && typeof got.portfolio === 'object') ? got.portfolio : {};
    out.portfolio.totalValue = numOr(pf.totalValue, DEFAULTS.portfolio.totalValue);
    /* Older exports stored holdings as a {TICKER: weight} map; accept both
       shapes instead of discarding the portfolio. */
    var rawH = pf.holdings;
    if (rawH && !Array.isArray(rawH) && typeof rawH === 'object') {
      rawH = Object.keys(rawH).map(function (k) { return { ticker: k, weight: rawH[k] }; });
    }
    out.portfolio.holdings = Array.isArray(rawH) ? rawH.filter(function (h) {
      return h && typeof h === 'object' && !Array.isArray(h) && typeof h.ticker === 'string' && h.ticker;
    }).map(function (h) { return { ticker: h.ticker.toUpperCase(), weight: numOr(h.weight, 0) }; }) : [];

    var ea = (got.earnings && typeof got.earnings === 'object') ? got.earnings : {};
    out.earnings.ticker = typeof ea.ticker === 'string' && ea.ticker ? ea.ticker : null;

    var bd = (got.builder && typeof got.builder === 'object') ? got.builder : {};
    out.builder.age = numOr(bd.age, DEFAULTS.builder.age);
    out.builder.income = numOr(bd.income, DEFAULTS.builder.income);
    out.builder.savings = numOr(bd.savings, DEFAULTS.builder.savings);
    out.builder.monthly = bd.monthly === null || bd.monthly === undefined ? null : numOr(bd.monthly, null);
    out.builder.goal = typeof bd.goal === 'string' && bd.goal ? bd.goal : DEFAULTS.builder.goal;
    out.builder.risk = pickOne(bd.risk, ['conservative', 'moderate', 'growth', 'aggressive'], DEFAULTS.builder.risk);
    out.builder.account = typeof bd.account === 'string' && bd.account ? bd.account : DEFAULTS.builder.account;

    var te = (got.technical && typeof got.technical === 'object') ? got.technical : {};
    out.technical.ticker = typeof te.ticker === 'string' && te.ticker ? te.ticker : DEFAULTS.technical.ticker;
    out.technical.entry = te.entry === null || te.entry === undefined ? null : numOr(te.entry, null);
    out.technical.shares = te.shares === null || te.shares === undefined ? null : numOr(te.shares, null);

    var dv = (got.dividends && typeof got.dividends === 'object') ? got.dividends : {};
    out.dividends.amount = numOr(dv.amount, DEFAULTS.dividends.amount);
    out.dividends.monthlyGoal = numOr(dv.monthlyGoal, DEFAULTS.dividends.monthlyGoal);
    out.dividends.account = pickOne(dv.account, ['taxable', '401k', 'traditional-ira', 'roth-ira', 'hsa'], DEFAULTS.dividends.account);
    out.dividends.bracket = numOr(dv.bracket, DEFAULTS.dividends.bracket);
    out.dividends.picks = numOr(dv.picks, DEFAULTS.dividends.picks);

    var se = (got.sectors && typeof got.sectors === 'object') ? got.sectors : {};
    out.sectors.sector = typeof se.sector === 'string' && se.sector ? se.sector : DEFAULTS.sectors.sector;

    var pa = (got.patterns && typeof got.patterns === 'object') ? got.patterns : {};
    out.patterns.ticker = typeof pa.ticker === 'string' && pa.ticker ? pa.ticker : DEFAULTS.patterns.ticker;
    out.patterns.lookback = pickOne(pa.lookback, ['1y', '3y', '5y', '10y', 'max'], DEFAULTS.patterns.lookback);

    return out;
  }
  function loadState() {
    try {
      var raw = localStorage.getItem(KEY);
      if (raw) return repairState(JSON.parse(raw));
    } catch (e) {}
    return clone(DEFAULTS);
  }
  function saveState() { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) {} }
  function $(id) { return document.getElementById(id); }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function r1(v) { return Math.round(v * 10) / 10; }
  function nf(v, d) { d = d === undefined ? 1 : d; if (v === null || v === undefined || isNaN(v)) return '-'; return Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); }
  function pf(v, d) { d = d === undefined ? 1 : d; if (v === null || v === undefined || isNaN(v)) return '-'; return (v >= 0 ? '+' : '') + nf(v, d) + '%'; }
  function cap(v) { if (v === null || v === undefined || isNaN(v)) return '-'; var a = Math.abs(v); if (a >= 1e12) return '$' + (v / 1e12).toFixed(2) + 'T'; if (a >= 1e9) return '$' + (v / 1e9).toFixed(1) + 'B'; if (a >= 1e6) return '$' + (v / 1e6).toFixed(0) + 'M'; return '$' + nf(v, 0); }
  function esc_(s) { return (typeof esc === 'function') ? esc(s) : String(s == null ? '' : s); }

  function toneClass(v, good, bad) { return v === null || v === undefined ? 'text-gray-400' : v >= good ? 'text-emerald-400' : v <= bad ? 'text-red-400' : 'text-gray-200'; }

  /* -------------------------------------------------- data loading */
  function fetchOne(f, attempt) {
    attempt = attempt || 0;
    return fetch('data/research/' + f + '.json', { cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error(f + ' HTTP ' + r.status);
      return r.json();
    }).catch(function (err) {
      /* A single flaky request (Pages CDN hiccup, offline blip) used to leave
         the whole Research tab showing an error. Retry once before giving up. */
      if (attempt < 1) return new Promise(function (res) { setTimeout(res, 500); }).then(function () { return fetchOne(f, attempt + 1); });
      throw err;
    });
  }

  function fetchAll() {
    return Promise.all(FILES.map(function (f) {
      return fetchOne(f, 0);
    })).then(function (res) {
      S.data = {};
      FILES.forEach(function (f, i) { S.data[f] = res[i]; });
      S.byT = {};
      (S.data.fundamentals.stocks || []).forEach(function (s) { S.byT[s.ticker] = s; });
      S.loaded = true;
    });
  }

  /* -------------------------------------------------- shared widgets */
  function moduleNote(auto, manual) {
    return '<div class="text-[10px] text-gray-500 mt-4 pt-2 border-t border-[#1f2328] leading-relaxed">' +
      '<span class="text-emerald-400/80">Auto (free data):</span> ' + esc_(auto) +
      (manual ? ' <span class="text-blue-400/80">| Manual assumptions:</span> ' + esc_(manual) : '') + '</div>';
  }
  function pill(text, cls) { return '<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ' + (cls || 'bg-[#0a0c0f] text-gray-300') + '">' + esc_(text) + '</span>'; }
  function select(id, opts, val) {
    return '<select id="' + id + '" class="mt-1 w-full bg-[#0a0c0f] border border-[#262b33] rounded-md px-2 py-1.5 text-xs text-gray-200">' +
      opts.map(function (o) { var v = Array.isArray(o) ? o[0] : o; var l = Array.isArray(o) ? o[1] : o; return '<option value="' + esc_(v) + '"' + (String(val) === String(v) ? ' selected' : '') + '>' + esc_(l) + '</option>'; }).join('') + '</select>';
  }
  function numInput(id, val, step, min) {
    return '<input id="' + id + '" type="number" value="' + (val === null || val === undefined ? '' : esc_(val)) + '"' + (step ? ' step="' + step + '"' : '') + (min !== undefined ? ' min="' + min + '"' : '') + ' class="mt-1 w-full bg-[#0a0c0f] border border-[#262b33] rounded-md px-2 py-1.5 text-xs text-gray-200">';
  }
  function slider(id, val, min, max, step) {
    return '<input id="' + id + '" type="range" min="' + min + '" max="' + max + '" step="' + step + '" value="' + val + '" class="w-full accent-blue-500">';
  }
  function openTicker(t) { if (typeof openDetail === 'function') { try { openDetail(t); return; } catch (e) {} } }
  function tableWrap(headers, rowsHtml) {
    return '<div class="overflow-x-auto card rounded-xl"><table class="w-full text-[11px] min-w-[680px]">' +
      '<thead><tr class="text-[10px] uppercase text-gray-500 border-b border-[#1f2328]">' +
      headers.map(function (h) { return '<th class="text-left py-2 px-2 font-medium whitespace-nowrap">' + h + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rowsHtml + '</tbody></table></div>';
  }

  /* ==================================================== 1. SCREENER */
  function renderScreener(host) {
    var st = state.screener;
    var stocks = S.data.fundamentals.stocks || [];
    var sectors = [];
    stocks.forEach(function (s) { if (s.sector && sectors.indexOf(s.sector) < 0) sectors.push(s.sector); });
    sectors.sort();
    var pref = Array.isArray(st.sectors) ? st.sectors : [];
    var riskMax = { low: 4, moderate: 6.5, high: 10 }[st.risk] || 10;
    var hzLabel = { y5: '5 years', y10: '10 years', y15: '15 years' };
    var ltBuy = !!st.ltBuy;
    var getLt = function (s) {
      if (typeof window.ltRecordForTicker === 'function') {
        try { return window.ltRecordForTicker(s.ticker); } catch (e) { return null; }
      }
      return null;
    };
    var getConv = function (s) {
      if (typeof window.ltConvictionForTicker === 'function') {
        try { return window.ltConvictionForTicker(s.ticker); } catch (e) { return null; }
      }
      if (typeof window.ltConviction === 'function') {
        try { return window.ltConviction(s); } catch (e) { return null; }
      }
      return null;
    };

    // The long_term.json record is refreshed by the long-term pipeline and is
    // authoritative for verdict/conviction; the research snapshot can lag a day.
    var rows = stocks.map(function (s) {
      var lt = getLt(s);
      if (!lt) return s;
      return Object.assign({}, s, {
        verdict: lt.verdict, verdict_key: lt.verdict_key,
        fundamental_score: lt.fundamental_score !== undefined ? lt.fundamental_score : s.fundamental_score,
        horizons: lt.horizons || s.horizons,
        margin_of_safety_pct: lt.margin_of_safety_pct,
        dcf_intrinsic: lt.dcf ? lt.dcf.intrinsic_value : null,
        fcf_yield: lt.fcf_yield_pct,
      });
    });
    rows = rows.filter(function (s) { return s.price && s.fundamental_score !== null && s.fundamental_score !== undefined; });
    if (ltBuy) rows = rows.filter(function (s) { return s.verdict_key === 'buy_value'; });
    if (pref.length) rows = rows.filter(function (s) { return pref.indexOf(s.sector) >= 0; });
    rows = rows.filter(function (s) { var rk = (s.risk && s.risk.score !== null) ? s.risk.score : 5; return rk <= riskMax; });
    rows = rows.map(function (s) {
      var h = s.horizons ? s.horizons[st.horizon] : null;
      var rk = (s.risk && s.risk.score !== null) ? s.risk.score : 5;
      var conv = ltBuy ? getConv(s) : null;
      var convScore = conv && conv.score !== null && conv.score !== undefined ? conv.score : 0;
      var base = 0.45 * (h || 0) + 0.35 * (s.fundamental_score || 0) + 0.2 * (100 - rk * 10);
      var sc = ltBuy ? (0.6 * convScore + 0.4 * base) : base;
      return Object.assign({}, s, { _h: h, _rk: rk, _sc: sc, _conv: conv });
    }).sort(function (a, b) { return b._sc - a._sc; });
    var matchCount = rows.length;
    rows = rows.slice(0, 10);

    var chips = sectors.map(function (sec) {
      var on = pref.indexOf(sec) >= 0;
      return '<button data-rl-sec="' + esc_(sec) + '" class="px-2 py-1 rounded-md text-[10px] border transition ' +
        (on ? 'bg-blue-600 border-blue-500 text-white' : 'bg-[#15181d] border-[#262b33] text-gray-400 hover:text-gray-200') + '">' + esc_(sec) + '</button>';
    }).join('');

    var trs = rows.map(function (s) {
      var pe = s.pe, spe = s.sector_pe;
      var peVs = (pe && spe) ? (pe / spe - 1) * 100 : null;
      var ds = s.dividend_stats || {};
      var rk = s.risk || {};
      var shares = Math.max(0, Math.floor((st.amount / Math.max(rows.length, 1)) / s.price));
      return '<tr class="border-b border-[#1f2328] hover:bg-white/[.02]">' +
        '<td class="py-2 px-2"><div class="font-semibold text-white cursor-pointer hover:text-blue-400" data-rl-open="' + esc_(s.ticker) + '">' + esc_(s.ticker) + '</div>' +
        '<div class="text-[10px] text-gray-500 max-w-[150px] truncate">' + esc_(s.name) + '</div>' +
        (ltBuy && s._conv ? '<div class="mt-1">' + pill('CONVICTION ' + s._conv.level.toUpperCase() + ' \u00b7 ' + nf(s._conv.score, 0), s._conv.level === 'high' ? 'bg-emerald-500/15 text-emerald-300' : s._conv.level === 'medium' ? 'bg-blue-500/15 text-blue-300' : 'bg-amber-500/15 text-amber-300') + '</div>' : '') +
        '</td>' +
        '<td class="py-2 px-2 text-gray-400">' + esc_(s.sector || '-') + '</td>' +
        '<td class="py-2 px-2 mono text-gray-200">$' + nf(s.price, 2) + '</td>' +
        '<td class="py-2 px-2 mono text-gray-200">' + (pe ? nf(pe, 1) + 'x' : '-') +
        (peVs !== null ? ' <span class="text-[10px] ' + (peVs <= 0 ? 'text-emerald-400' : 'text-amber-400') + '">' + (peVs >= 0 ? '+' : '') + nf(peVs, 0) + '% vs sec</span>' : '') + '</td>' +
        '<td class="py-2 px-2 mono ' + toneClass(s.revenue_cagr, 10, 0) + '">' + pf(s.revenue_cagr, 1) + '</td>' +
        '<td class="py-2 px-2 mono text-gray-200">' + (s.debt_to_equity !== null && s.debt_to_equity !== undefined ? nf(s.debt_to_equity, 0) + '%' : '-') + '</td>' +
        '<td class="py-2 px-2 mono text-gray-200">' + (s.dividend_yield ? nf(s.dividend_yield, 2) + '%' : '-') +
        (ds.safety_label ? ' <span class="text-[9px] ' + (ds.safety_label === 'Safe' ? 'text-emerald-400' : ds.safety_label === 'Moderate' ? 'text-blue-400' : 'text-amber-400') + '">' + esc_(ds.safety_label) + '</span>' : '') + '</td>' +
        '<td class="py-2 px-2">' + pill((s.moat && s.moat.rating) || '-', s.moat && s.moat.rating === 'Strong' ? 'bg-emerald-500/15 text-emerald-400' : s.moat && s.moat.rating === 'Moderate' ? 'bg-blue-500/15 text-blue-400' : 'bg-amber-500/15 text-amber-400') + '</td>' +
        '<td class="py-2 px-2 mono text-gray-300">' + (s.target_low && s.target_high ? '$' + nf(s.target_low, 0) + ' - $' + nf(s.target_high, 0) : '-') + '</td>' +
        '<td class="py-2 px-2"><span class="mono ' + (rk.score >= 7 ? 'text-red-400' : rk.score >= 5 ? 'text-amber-400' : 'text-emerald-400') + '">' + nf(rk.score, 1) + '</span><span class="text-[10px] text-gray-500">/10 ' + esc_(rk.label || '') + '</span>' +
        (rk.reasons && rk.reasons.length ? '<div class="text-[9px] text-gray-500 max-w-[170px] truncate" title="' + esc_(rk.reasons.join('; ')) + '">' + esc_(rk.reasons[0]) + '</div>' : '') + '</td>' +
        '<td class="py-2 px-2 mono text-[10px] text-gray-300">' + (s.entry_low && s.entry_high ? '$' + nf(s.entry_low, 2) + ' - $' + nf(s.entry_high, 2) : '-') +
        (s.stop ? '<div class="text-red-400/80">stop $' + nf(s.stop, 2) + '</div>' : '') + '</td>' +
        '<td class="py-2 px-2 mono text-gray-300">' + shares + '</td>' +
        '</tr>';
    }).join('');

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-2 sm:grid-cols-4 gap-2">' +
      '<label class="text-[10px] text-gray-500">Risk tolerance' + select('rl-scr-risk', [['low', 'Low'], ['moderate', 'Moderate'], ['high', 'High']], st.risk) + '</label>' +
      '<label class="text-[10px] text-gray-500">Investment amount ($)' + numInput('rl-scr-amt', st.amount, 100, 100) + '</label>' +
      '<label class="text-[10px] text-gray-500">Time horizon' + select('rl-scr-hz', [['y5', '5 years'], ['y10', '10 years'], ['y15', '15 years']], st.horizon) + '</label>' +
      '<div class="text-[10px] text-gray-500">Matches<div class="mt-1 text-lg font-bold mono text-white">' + matchCount + '</div></div>' +
      '</div>' +
      '<div class="mt-2 flex flex-wrap items-center gap-1.5">' +
      '<span class="text-[10px] text-gray-500 mr-1">Universe</span>' +
      '<button id="rl-scr-ltbuy" class="px-2.5 py-1 rounded-md text-[11px] font-medium border transition ' + (ltBuy ? 'bg-emerald-600 border-emerald-500 text-white' : 'bg-[#15181d] border-[#262b33] text-gray-400 hover:text-gray-200') + '">Long-Term Buy only</button>' +
      (ltBuy ? '<span class="text-[10px] text-gray-500">BUY - UNDERVALUED QUALITY names, ranked by conviction (60%) + horizon fit, fundamentals and risk (40%).</span>' : '<span class="text-[10px] text-gray-500">All scored stocks. Turn on Long-Term Buy only to restrict to the BUY - UNDERVALUED QUALITY bucket.</span>') +
      '</div>' +
      '<div class="mt-2"><div class="text-[10px] text-gray-500 mb-1">Preferred sectors (none selected = all)</div><div class="flex flex-wrap gap-1">' + chips + '</div></div>' +
      '</div>' +
      '<div class="text-[10px] text-gray-500 mb-2">Ranked by ' + (ltBuy ? 'conviction score (60%) + ' : '') + hzLabel[st.horizon] + ' fit' + (ltBuy ? '' : ' (45%)') + ' + fundamental score' + (ltBuy ? '' : ' (35%)') + ' + risk inverse' + (ltBuy ? '' : ' (20%)') + '. Position size shown assumes equal-weight across the ' + rows.length + ' names.</div>' +
      (rows.length ? tableWrap(['Ticker', 'Sector', 'Price', 'P/E vs sector', '5y rev CAGR', 'D/E', 'Div yield', 'Moat', '12m bear / bull', 'Risk (1-10)', 'Entry / stop', 'Est. shares'],
        trs) : '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No stocks match these filters. Loosen the risk tolerance or clear sector filters.</div>') +
      moduleNote('P/E, sector median P/E, 5y revenue CAGR, debt/equity, dividend yield + safety score, moat rating, analyst/volatility targets, risk score, entry zone and stop (from price data).',
        'risk tolerance, amount, horizon, sector preferences; position sizing (equal weight).');

    var riskEl = $('rl-scr-risk'); if (riskEl) riskEl.onchange = function () { state.screener.risk = riskEl.value; saveState(); renderScreener(host); };
    var hzEl = $('rl-scr-hz'); if (hzEl) hzEl.onchange = function () { state.screener.horizon = hzEl.value; saveState(); renderScreener(host); };
    var amtEl = $('rl-scr-amt'); if (amtEl) amtEl.onchange = function () { state.screener.amount = parseFloat(amtEl.value) || 0; saveState(); renderScreener(host); };
    var ltEl = $('rl-scr-ltbuy'); if (ltEl) ltEl.onclick = function () { state.screener.ltBuy = !state.screener.ltBuy; saveState(); renderScreener(host); };
    host.querySelectorAll('[data-rl-sec]').forEach(function (b) {
      b.onclick = function () {
        var sec = b.getAttribute('data-rl-sec');
        var i = state.screener.sectors.indexOf(sec);
        if (i >= 0) state.screener.sectors.splice(i, 1); else state.screener.sectors.push(sec);
        saveState(); renderScreener(host);
      };
    });
    host.querySelectorAll('[data-rl-open]').forEach(function (el) { el.onclick = function () { openTicker(el.getAttribute('data-rl-open')); }; });
  }

  /* ==================================================== 2. DCF */
  function dcfBase(ticker) {
    var d = S.data.dcf, s = d.stocks[ticker];
    if (!s) return null;
    var rf = d.risk_free_rate_pct !== null && d.risk_free_rate_pct !== undefined ? d.risk_free_rate_pct : 4.5;
    var erp = d.default_erp_pct || 4.5;
    var beta = (s.beta !== null && s.beta !== undefined) ? s.beta : 1;
    var ke = rf + beta * erp;
    var debt = s.total_debt || 0, cash = s.cash || 0, mcap = s.market_cap || 0;
    var kdPre = (s.cost_of_debt_pct !== null && s.cost_of_debt_pct !== undefined) ? s.cost_of_debt_pct : 5;
    var tax = (s.tax_rate !== null && s.tax_rate !== undefined) ? s.tax_rate : 0.21;
    var kd = kdPre * (1 - tax);
    var we = (mcap + debt) > 0 ? mcap / (mcap + debt) : 1, wd = 1 - we;
    var wacc = we * ke + wd * kd;
    var rg = s.revenue_cagr;
    if (rg === null || rg === undefined) rg = (s.revenue_growth !== null && s.revenue_growth !== undefined) ? s.revenue_growth * 100 : 6;
    var growth = clamp(rg, 2, 25);
    var margin = (s.operating_margin !== null && s.operating_margin !== undefined) ? s.operating_margin : 20;
    var fcfMargin = (s.fcf_margin !== null && s.fcf_margin !== undefined) ? s.fcf_margin : Math.max(margin - 5, 5);
    return { rf: rf, erp: erp, beta: beta, ke: ke, kdPre: kdPre, kd: kd, tax: tax, we: we, wd: wd, wacc: wacc, growth: growth, margin: margin, fcfMargin: fcfMargin, s: s };
  }

  function dcfRun(ticker, p) {
    var b = dcfBase(ticker);
    if (!b) return null;
    var s = b.s;
    if (!s.revenue_ttm || !s.shares || s.shares <= 0) return null;
    var fcfMargin = Math.max(0, p.margin + (b.fcfMargin - b.margin));
    var rev = s.revenue_ttm, rows = [], pv = 0, disc = Math.pow(1 + p.wacc / 100, 1);
    for (var t = 1; t <= 5; t++) {
      rev = rev * (1 + p.growth / 100);
      var op = rev * p.margin / 100;
      var fcf = rev * fcfMargin / 100;
      var df = Math.pow(1 + p.wacc / 100, t);
      var pvFcf = fcf / df;
      pv += pvFcf;
      rows.push({ year: t, revenue: rev, op: op, fcf: fcf, pv: pvFcf });
    }
    var fcf5 = rows[4].fcf, tv;
    if (p.mode === 'multiple') tv = fcf5 * p.terminalMultiple;
    else {
      var spread = p.wacc / 100 - p.terminalGrowth / 100;
      tv = spread > 0.005 ? fcf5 * (1 + p.terminalGrowth / 100) / spread : 0;
    }
    var pvTv = tv / Math.pow(1 + p.wacc / 100, 5);
    var ev = pv + pvTv;
    var equity = ev - (s.net_debt || 0);
    var fair = equity / s.shares;
    var price = s.price;
    return {
      rows: rows, fcfMargin: fcfMargin, pv: pv, tv: tv, pvTv: pvTv, ev: ev, equity: equity, fair: fair, price: price,
      upside: price ? (fair / price - 1) * 100 : null
    };
  }

  function dcfParams() {
    var st = state.dcf;
    return { growth: st.growth, margin: st.margin, wacc: st.wacc, mode: st.mode, terminalGrowth: st.terminalGrowth, terminalMultiple: st.terminalMultiple };
  }

  function dcfOutHtml() {
    var st = state.dcf, t = st.ticker, b = dcfBase(t);
    if (!b) return '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No DCF inputs for ' + esc_(t) + '.</div>';
    var r = dcfRun(t, dcfParams());
    if (!r) return '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">DCF not available for ' + esc_(t) + ': revenue, shares or positive FCF missing.</div>';
    var s = b.s;
    var verdict = r.upside === null ? { label: 'No price', cls: 'bg-[#0a0c0f] text-gray-300' }
      : r.upside >= 10 ? { label: 'UNDERVALUED', cls: 'bg-emerald-500/15 text-emerald-400' }
      : r.upside <= -10 ? { label: 'OVERVALUED', cls: 'bg-red-500/15 text-red-400' }
      : { label: 'FAIRLY VALUED', cls: 'bg-blue-500/15 text-blue-400' };

    var proj = r.rows.map(function (x) {
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">Y' + x.year + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + cap(x.revenue) + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + cap(x.op) + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + cap(x.fcf) + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-300">' + cap(x.pv) + '</td></tr>';
    }).join('');

    var waccRows = [
      ['Risk-free rate (10y ^TNX)', nf(b.rf, 2) + '%'],
      ['Equity risk premium (assumed)', nf(b.erp, 2) + '%'],
      ['Beta', nf(b.beta, 2)],
      ['Cost of equity (rf + beta x ERP)', nf(b.ke, 2) + '%'],
      ['Pre-tax cost of debt', nf(b.kdPre, 2) + '%'],
      ['Tax rate', nf(b.tax * 100, 1) + '%'],
      ['After-tax cost of debt', nf(b.kd, 2) + '%'],
      ['Equity weight', nf(b.we * 100, 0) + '%'],
      ['Debt weight', nf(b.wd * 100, 0) + '%'],
      ['Computed WACC', nf(b.wacc, 2) + '%'],
      ['WACC used (slider)', nf(st.wacc, 2) + '%']
    ].map(function (x) {
      return '<div class="flex justify-between bg-[#0a0c0f] rounded px-2 py-1"><span class="text-gray-500">' + esc_(x[0]) + '</span><span class="mono text-gray-200">' + esc_(x[1]) + '</span></div>';
    }).join('');

    // sensitivity: WACC rows x growth cols
    var waccs = [-2, -1, 0, 1, 2].map(function (d) { return r1(st.wacc + d); });
    var growths = [-2, -1, 0, 1, 2].map(function (d) { return r1(Math.max(0.5, st.growth + d)); });
    var sensHead = '<tr class="border-b border-[#1f2328] text-[10px] text-gray-500"><th class="py-1.5 px-2 text-left">WACC \\ growth</th>' +
      growths.map(function (g) { return '<th class="py-1.5 px-2 text-right">' + nf(g, 1) + '%</th>'; }).join('') + '</tr>';
    var sensRows = waccs.map(function (w) {
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">' + nf(w, 2) + '%</td>' +
        growths.map(function (g) {
          var rr = dcfRun(t, { growth: g, margin: st.margin, wacc: w, mode: st.mode, terminalGrowth: st.terminalGrowth, terminalMultiple: st.terminalMultiple });
          if (!rr || !rr.fair) return '<td class="py-1.5 px-2 text-right text-gray-600">-</td>';
          var up = rr.fair / rr.price - 1;
          var cls = up >= 0.1 ? 'text-emerald-400' : up <= -0.1 ? 'text-red-400' : 'text-gray-300';
          return '<td class="py-1.5 px-2 text-right mono ' + cls + '">$' + nf(rr.fair, 0) + '</td>';
        }).join('') + '</tr>';
    }).join('');

    // model-breaking assumptions
    var dg = dcfRun(t, Object.assign(dcfParams(), { growth: Math.max(0.5, st.growth - 2) }));
    var dm = dcfRun(t, Object.assign(dcfParams(), { margin: st.margin - 2 }));
    var dw = dcfRun(t, Object.assign(dcfParams(), { wacc: st.wacc + 1 }));
    var dt = st.mode === 'multiple'
      ? dcfRun(t, Object.assign(dcfParams(), { terminalMultiple: st.terminalMultiple - 4 }))
      : dcfRun(t, Object.assign(dcfParams(), { terminalGrowth: Math.max(0, st.terminalGrowth - 0.5) }));
    function impact(rr) { return rr && rr.fair ? (rr.fair / r.fair - 1) * 100 : null; }
    var breaks = [
      ['Growth 2pp lower', impact(dg), '$' + nf(dg && dg.fair, 0)],
      ['Margin 2pp lower', impact(dm), '$' + nf(dm && dm.fair, 0)],
      ['WACC 1pp higher', impact(dw), '$' + nf(dw && dw.fair, 0)],
      [st.mode === 'multiple' ? 'Terminal multiple 4x lower' : 'Terminal growth 0.5pp lower', impact(dt), '$' + nf(dt && dt.fair, 0)]
    ];

    return '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="flex flex-wrap items-center justify-between gap-2">' +
      '<div><div class="text-[10px] text-gray-500">' + esc_(s.name || t) + ' · ' + esc_(s.sector || '') + '</div>' +
      '<div class="flex items-center gap-2 mt-0.5"><span class="text-2xl font-bold text-white mono">$' + nf(r.fair, 2) + '</span>' +
      '<span class="text-xs text-gray-500">fair value</span>' + pill(verdict.label, verdict.cls) + '</div>' +
      '<div class="text-[11px] text-gray-400 mt-1">Current price <span class="mono text-gray-200">$' + nf(r.price, 2) + '</span> · upside ' +
      '<span class="mono ' + (r.upside >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(r.upside, 1) + '</span></div></div>' +
      '<div class="grid grid-cols-3 gap-1.5 text-center">' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">EV</div><div class="text-sm font-bold mono text-gray-200">' + cap(r.ev) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Net debt</div><div class="text-sm font-bold mono text-gray-200">' + cap(s.net_debt) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Shares</div><div class="text-sm font-bold mono text-gray-200">' + nf(s.shares / 1e6, 0) + 'M</div></div>' +
      '</div></div></div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div><div class="text-xs font-semibold text-gray-200 mb-1">5-year projection (FCF margin ' + nf(r.fcfMargin, 1) + '%)</div>' +
      tableWrap(['Year', 'Revenue', 'Op income', 'Free cash flow', 'PV of FCF'], proj) + '</div>' +
      '<div><div class="text-xs font-semibold text-gray-200 mb-1">WACC breakdown</div><div class="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">' + waccRows + '</div></div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div><div class="text-xs font-semibold text-gray-200 mb-1">Terminal value</div>' +
      '<div class="grid grid-cols-2 gap-1 text-[11px]">' +
      '<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">Method</span><span class="mono text-gray-200">' + (st.mode === 'multiple' ? esc_(nf(st.terminalMultiple, 1) + 'x FCF') : esc_('Perpetuity ' + nf(st.terminalGrowth, 1) + '%')) + '</span></div>' +
      '<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">Terminal value</span><span class="mono text-gray-200">' + cap(r.tv) + '</span></div>' +
      '<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">PV of terminal</span><span class="mono text-gray-200">' + cap(r.pvTv) + '</span></div>' +
      '<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">PV of FCF (Y1-5)</span><span class="mono text-gray-200">' + cap(r.pv) + '</span></div>' +
      '</div></div>' +
      '<div><div class="text-xs font-semibold text-gray-200 mb-1">Sensitivity: fair value per share</div>' +
      '<div class="overflow-x-auto"><table class="w-full text-[11px] min-w-[460px]">' + sensHead + sensRows + '</table></div></div>' +
      '</div>' +

      '<div class="card rounded-lg p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Key model-breaking assumptions</div>' +
      '<div class="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">' +
      breaks.map(function (b2) {
        return '<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">' + esc_(b2[0]) + '</span>' +
          '<span class="mono ' + (b2[1] === null ? 'text-gray-600' : b2[1] < -20 ? 'text-red-400' : b2[1] < 0 ? 'text-amber-400' : 'text-emerald-400') + '">' +
          esc_(b2[2]) + (b2[1] !== null ? ' (' + pf(b2[1], 0) + ')' : '') + '</span></div>';
      }).join('') + '</div>' +
      '<div class="text-[10px] text-gray-500 mt-2">A DCF is an assumption machine: the fair value moves far more with growth, margin and discount rate than with any company fact. Treat the range around the base case as the answer, not the single number.</div></div>';
  }

  function renderDcf(host) {
    var st = state.dcf;
    var stocks = S.data.dcf.stocks;
    var tickers = Object.keys(stocks).sort();
    if (!stocks[st.ticker]) st.ticker = tickers[0];

    function resetDefaults() {
      var b = dcfBase(st.ticker);
      if (!b) return;
      if (st.growth === null || st.growth === undefined) st.growth = Math.round(b.growth * 2) / 2;
      if (st.margin === null || st.margin === undefined) st.margin = Math.round(b.margin * 2) / 2;
      if (st.wacc === null || st.wacc === undefined) st.wacc = Math.round(b.wacc * 4) / 4;
    }
    resetDefaults();

    var sel = '<select id="rl-dcf-ticker" class="mt-1 w-full bg-[#0a0c0f] border border-[#262b33] rounded-md px-2 py-1.5 text-xs text-gray-200">' +
      tickers.map(function (t) { return '<option value="' + esc_(t) + '"' + (t === st.ticker ? ' selected' : '') + '>' + esc_(t + ' — ' + ((stocks[t] || {}).name || '')) + '</option>'; }).join('') + '</select>';

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">' +
      '<label class="text-[10px] text-gray-500">Ticker' + sel + '</label>' +
      '<div><div class="text-[10px] text-gray-500 flex justify-between"><span>Revenue growth (Y1-5)</span><span id="rl-dcf-gval" class="mono text-gray-300">' + nf(st.growth, 1) + '%</span></div>' + slider('rl-dcf-g', st.growth, 0, 25, 0.5) + '</div>' +
      '<div><div class="text-[10px] text-gray-500 flex justify-between"><span>Operating margin</span><span id="rl-dcf-mval" class="mono text-gray-300">' + nf(st.margin, 1) + '%</span></div>' + slider('rl-dcf-m', st.margin, 0, 65, 0.5) + '</div>' +
      '<div><div class="text-[10px] text-gray-500 flex justify-between"><span>WACC (discount rate)</span><span id="rl-dcf-wval" class="mono text-gray-300">' + nf(st.wacc, 2) + '%</span></div>' + slider('rl-dcf-w', st.wacc, 4, 18, 0.25) + '</div>' +
      '</div>' +
      '<div class="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">' +
      '<div class="text-[10px] text-gray-500">Terminal value method' + select('rl-dcf-mode', [['perpetuity', 'Perpetuity growth'], ['multiple', 'Exit multiple (x FCF)']], st.mode) + '</div>' +
      '<div id="rl-dcf-term">' + (st.mode === 'multiple'
        ? '<div class="text-[10px] text-gray-500 flex justify-between"><span>Terminal multiple</span><span id="rl-dcf-tval" class="mono text-gray-300">' + nf(st.terminalMultiple, 1) + 'x</span></div>' + slider('rl-dcf-t', st.terminalMultiple, 6, 40, 0.5)
        : '<div class="text-[10px] text-gray-500 flex justify-between"><span>Terminal growth</span><span id="rl-dcf-tval" class="mono text-gray-300">' + nf(st.terminalGrowth, 1) + '%</span></div>' + slider('rl-dcf-t', st.terminalGrowth, 0, 5, 0.1)) + '</div>' +
      '</div></div>' +
      '<div id="rl-dcf-out">' + dcfOutHtml() + '</div>' +
      moduleNote('revenue, operating margin, FCF margin, net debt, shares, beta, tax rate, cost of debt, risk-free rate; WACC computed from CAPM + after-tax cost of debt; 5-year projection and sensitivity derived from the sliders.',
        'growth, operating margin, WACC, terminal growth or exit multiple. These are your assumptions, not facts.');

    var tSel = $('rl-dcf-ticker');
    if (tSel) tSel.onchange = function () {
      state.dcf.ticker = tSel.value;
      state.dcf.growth = null; state.dcf.margin = null; state.dcf.wacc = null;
      saveState(); renderDcf(host);
    };
    function bind() {
      var g = $('rl-dcf-g'), m = $('rl-dcf-m'), w = $('rl-dcf-w'), t = $('rl-dcf-t'), mode = $('rl-dcf-mode');
      if (g) g.oninput = function () { state.dcf.growth = parseFloat(g.value); $('rl-dcf-gval').textContent = nf(state.dcf.growth, 1) + '%'; saveState(); $('rl-dcf-out').innerHTML = dcfOutHtml(); };
      if (m) m.oninput = function () { state.dcf.margin = parseFloat(m.value); $('rl-dcf-mval').textContent = nf(state.dcf.margin, 1) + '%'; saveState(); $('rl-dcf-out').innerHTML = dcfOutHtml(); };
      if (w) w.oninput = function () { state.dcf.wacc = parseFloat(w.value); $('rl-dcf-wval').textContent = nf(state.dcf.wacc, 2) + '%'; saveState(); $('rl-dcf-out').innerHTML = dcfOutHtml(); };
      if (t) t.oninput = function () {
        if (state.dcf.mode === 'multiple') { state.dcf.terminalMultiple = parseFloat(t.value); $('rl-dcf-tval').textContent = nf(state.dcf.terminalMultiple, 1) + 'x'; }
        else { state.dcf.terminalGrowth = parseFloat(t.value); $('rl-dcf-tval').textContent = nf(state.dcf.terminalGrowth, 1) + '%'; }
        saveState(); $('rl-dcf-out').innerHTML = dcfOutHtml();
      };
      if (mode) mode.onchange = function () { state.dcf.mode = mode.value; saveState(); renderDcf(host); };
    }
    bind();
  }

  /* ==================================================== 3. PORTFOLIO RISK */
  function seriesMap(ticker) {
    var r = S.data.returns.series[ticker];
    if (!r) return null;
    var m = {}; r.dates.forEach(function (d, i) { m[d] = r.r[i]; });
    return { map: m, dates: r.dates, r: r.r };
  }
  function pearson(xs, ys) {
    var n = xs.length; if (n < 10) return null;
    var mx = 0, my = 0, i;
    for (i = 0; i < n; i++) { mx += xs[i]; my += ys[i]; }
    mx /= n; my /= n;
    var cov = 0, vx = 0, vy = 0;
    for (i = 0; i < n; i++) { var a = xs[i] - mx, b = ys[i] - my; cov += a * b; vx += a * a; vy += b * b; }
    if (vx <= 0 || vy <= 0) return null;
    return cov / Math.sqrt(vx * vy);
  }
  function corrOf(a, b) {
    if (!a || !b) return null;
    var xs = [], ys = [];
    a.dates.forEach(function (d, i) { var y = b.map[d]; if (y !== undefined && a.r[i] !== null) { xs.push(a.r[i]); ys.push(y); } });
    return pearson(xs, ys);
  }
  function betaOf(a, b) {
    if (!a || !b) return null;
    var xs = [], ys = [];
    a.dates.forEach(function (d, i) { var y = b.map[d]; if (y !== undefined && a.r[i] !== null) { xs.push(a.r[i]); ys.push(y); } });
    if (xs.length < 20) return null;
    var mx = 0, my = 0, i;
    for (i = 0; i < xs.length; i++) { mx += xs[i]; my += ys[i]; }
    mx /= xs.length; my /= ys.length;
    var cov = 0, v = 0;
    for (i = 0; i < xs.length; i++) { cov += (xs[i] - mx) * (ys[i] - my); v += (ys[i] - my) * (ys[i] - my); }
    return v > 0 ? cov / v : null;
  }

  function portCompute() {
    var ph = state.portfolio;
    var holds = (Array.isArray(ph.holdings) ? ph.holdings : []).filter(function (h) { return h && typeof h === 'object' && h.ticker && h.weight > 0; });
    var tw = holds.reduce(function (a, h) { return a + h.weight; }, 0);
    var hs = holds.map(function (h) { return { ticker: String(h.ticker).toUpperCase(), w: h.weight / (tw || 1) * 100 }; });

    var spy = seriesMap('SPY'), tlt = seriesMap('TLT');

    var items = hs.map(function (h) {
      var f = S.byT[h.ticker] || null;
      var sm = seriesMap(h.ticker);
      return {
        ticker: h.ticker, w: h.w, f: f,
        sector: f ? (f.sector || 'Other') : 'Fund / Other',
        country: f ? (f.country || '-') : '-',
        beta: f && f.beta !== null ? f.beta : null,
        dollarVolume: f && f.dollar_volume ? f.dollar_volume : null,
        tltBeta: sm ? betaOf(sm, tlt) : null,
        spyBeta: sm && spy ? betaOf(sm, spy) : null,
        dd2008: f && f.stress ? f.stress.dd_2008 : null,
        dd2020: f && f.stress ? f.stress.dd_2020 : null,
        price: f ? f.price : null
      };
    });

    // sector concentration
    var sec = {};
    items.forEach(function (x) { sec[x.sector] = (sec[x.sector] || 0) + x.w; });
    var sectors = Object.keys(sec).map(function (k) { return { name: k, w: sec[k] }; }).sort(function (a, b) { return b.w - a.w; });

    // countries
    var cty = {};
    items.forEach(function (x) { var c = x.country && x.country !== '-' ? x.country : 'Unknown'; cty[c] = (cty[c] || 0) + x.w; });
    var countries = Object.keys(cty).map(function (k) { return { name: k, w: cty[k] }; }).sort(function (a, b) { return b.w - a.w; });

    // correlation matrix (cap at 8 holdings for readability/perf)
    var cm = items.slice(0, 8);
    var corr = [];
    for (var i = 0; i < cm.length; i++) {
      corr.push([]);
      for (var j = 0; j < cm.length; j++) {
        corr[i].push(i === j ? 1 : corrOf(seriesMap(cm[i].ticker), seriesMap(cm[j].ticker)));
      }
    }

    // weighted metrics
    var portTltBeta = 0, portSpyBeta = 0, portBeta = 0, haveT = 0, haveS = 0, haveB = 0;
    items.forEach(function (x) { if (x.tltBeta !== null) { portTltBeta += x.tltBeta * x.w; haveT += x.w; } if (x.spyBeta !== null) { portSpyBeta += x.spyBeta * x.w; haveS += x.w; } if (x.beta !== null) { portBeta += x.beta * x.w; haveB += x.w; } });
    portTltBeta = haveT ? portTltBeta / haveT : null;
    portSpyBeta = haveS ? portSpyBeta / haveS : null;
    portBeta = haveB ? portBeta / haveB : null;

    // stress: weighted historical drawdowns where available, else beta scaled
    var dd08 = 0, w08 = 0, dd20 = 0, w20 = 0;
    items.forEach(function (x) {
      if (x.dd2008 !== null) { dd08 += x.dd2008 * x.w; w08 += x.w; }
      if (x.dd2020 !== null) { dd20 += x.dd2020 * x.w; w20 += x.w; }
    });
    dd08 = w08 ? dd08 / w08 : null; dd20 = w20 ? dd20 / w20 : null;

    // concentration alerts
    var alerts = [];
    items.forEach(function (x) { if (x.w >= 25) alerts.push(x.ticker + ' is ' + nf(x.w, 1) + '% of the portfolio - a single stock this large is a concentrated position'); });
    var top3 = items.slice().sort(function (a, b) { return b.w - a.w; }).slice(0, 3).reduce(function (a, x) { return a + x.w; }, 0);
    if (top3 > 50) alerts.push('Top 3 holdings are ' + nf(top3, 0) + '% of the portfolio');
    if (sectors.length && sectors[0].w > 40) alerts.push(sectors[0].name + ' is ' + nf(sectors[0].w, 0) + '% of the portfolio');

    // liquidity
    var liq = items.map(function (x) {
      var cls = 'Unknown', days = null;
      if (x.dollarVolume) {
        cls = x.dollarVolume >= 5e8 ? 'High' : x.dollarVolume >= 5e7 ? 'Medium' : 'Low';
        if (ph.totalValue && x.price) {
          var posVal = ph.totalValue * x.w / 100;
          days = (x.dollarVolume > 0) ? (posVal / (x.dollarVolume * 0.1)) : null; // days if you are 10% of ADV
        }
      }
      return { ticker: x.ticker, w: x.w, cls: cls, days: days };
    });

    // rebalance to equal weight
    var eq = items.length ? 100 / items.length : 0;
    var rebal = items.map(function (x) { return { ticker: x.ticker, w: x.w, diff: eq - x.w }; });

    // hedges
    var hedges = [];
    if (sectors.length && sectors[0].w > 35) hedges.push({ ticker: 'VTI', why: 'Broad US market ETF to dilute ' + sectors[0].name + ' concentration (' + nf(sectors[0].w, 0) + '%)' });
    if (portTltBeta !== null && portTltBeta < -0.3) hedges.push({ ticker: 'SHY', why: 'Short-duration Treasuries to reduce interest-rate sensitivity (portfolio TLT beta ' + nf(portTltBeta, 2) + ')' });
    if (portBeta !== null && portBeta > 1.2) hedges.push({ ticker: 'BND', why: 'Aggregate bonds to lower equity beta (' + nf(portBeta, 2) + ')' });
    if (items.some(function (x) { return x.country && x.country !== '-' && x.country !== 'United States'; }) === false && items.length) {
      hedges.push({ ticker: 'VXUS', why: 'International equity for geographic diversification (currently US-only or unknown)' });
    }
    if (hedges.length < 3) hedges.push({ ticker: 'GLD', why: 'Gold as a crisis diversifier with low correlation to equities' });
    hedges = hedges.slice(0, 3);

    return { items: items, sectors: sectors, countries: countries, corr: corr, cm: cm, portTltBeta: portTltBeta, portSpyBeta: portSpyBeta, portBeta: portBeta, dd08: dd08, dd20: dd20, alerts: alerts, liq: liq, rebal: rebal, hedges: hedges, tw: tw };
  }

  function heatColor(v) {
    if (v === null || v === undefined) return 'background:rgba(120,120,120,.12);color:#6b7280';
    var a = Math.min(1, Math.abs(v));
    if (v >= 0) return 'background:rgba(52,211,153,' + (0.12 + a * 0.55).toFixed(2) + ');color:#e5e7eb';
    return 'background:rgba(248,113,113,' + (0.12 + a * 0.55).toFixed(2) + ');color:#e5e7eb';
  }

  function renderPortfolio(host) {
    var ph = state.portfolio;
    var pc = portCompute();
    var holds = Array.isArray(ph.holdings) ? ph.holdings : [];
    var listHtml = holds.length ? holds.map(function (h, i) {
      return '<span class="inline-flex items-center gap-1 bg-[#0a0c0f] border border-[#262b33] rounded px-2 py-1 text-[11px]">' +
        '<span class="mono text-gray-200">' + esc_(h.ticker) + '</span><span class="mono text-gray-500">' + nf(h.weight, 1) + '%</span>' +
        '<button data-rl-rm="' + i + '" class="text-gray-500 hover:text-red-400 ml-1">x</button></span>';
    }).join('') : '<span class="text-[11px] text-gray-500">No holdings yet. Add tickers with weights.</span>';

    var matrixHtml = '';
    if (pc.cm.length >= 2) {
      matrixHtml = '<div class="overflow-x-auto"><table class="text-[10px] border-collapse">' +
        '<tr><th></th>' + pc.cm.map(function (x) { return '<th class="px-1 py-1 text-gray-400 font-medium">' + esc_(x.ticker) + '</th>'; }).join('') + '</tr>' +
        pc.cm.map(function (x, i) {
          return '<tr><td class="px-1 py-1 text-gray-400 mono">' + esc_(x.ticker) + '</td>' +
            pc.corr[i].map(function (v) { return '<td class="px-1 py-1 text-center mono" style="' + heatColor(v) + ';min-width:44px">' + (v === null ? '-' : v.toFixed(2)) + '</td>'; }).join('') + '</tr>';
        }).join('') + '</table></div>';
    }

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end">' +
      '<label class="text-[10px] text-gray-500">Total portfolio value ($)' + numInput('rl-pf-total', ph.totalValue, 1000, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Ticker' + '<input id="rl-pf-ticker" type="text" placeholder="AAPL" class="mt-1 w-full bg-[#0a0c0f] border border-[#262b33] rounded-md px-2 py-1.5 text-xs text-gray-200 uppercase">' + '</label>' +
      '<label class="text-[10px] text-gray-500">Weight (%)' + numInput('rl-pf-weight', '', 1, 0) + '</label>' +
      '<button id="rl-pf-add" class="px-3 py-2 rounded-md bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold">Add holding</button>' +
      '</div>' +
      '<div class="mt-2 flex flex-wrap gap-1.5">' + listHtml + '</div>' +
      '</div>' +
      (pc.items.length ? '' : '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">Add at least two holdings to see the risk report.</div>') +
      (pc.items.length ? (
        '<div class="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-3">' +
        '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Portfolio beta (vs SPY)</div><div class="text-lg font-bold mono text-gray-200">' + (pc.portSpyBeta !== null ? nf(pc.portSpyBeta, 2) : '-') + '</div></div>' +
        '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Rate sensitivity (TLT beta)</div><div class="text-lg font-bold mono ' + (pc.portTltBeta !== null && pc.portTltBeta < -0.3 ? 'text-amber-400' : 'text-gray-200') + '">' + (pc.portTltBeta !== null ? nf(pc.portTltBeta, 2) : '-') + '</div></div>' +
        '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">2008-like stress</div><div class="text-lg font-bold mono text-red-400">' + (pc.dd08 !== null ? nf(pc.dd08, 1) + '%' : '-') + '</div></div>' +
        '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">2020-like stress</div><div class="text-lg font-bold mono text-red-400">' + (pc.dd20 !== null ? nf(pc.dd20, 1) + '%' : '-') + '</div></div>' +
        '</div>' +

        (pc.alerts.length ? '<div class="card rounded-xl p-3 mb-3 border-amber-500/30"><div class="text-xs font-semibold text-amber-400 mb-1">Concentration alerts</div>' +
          pc.alerts.map(function (a) { return '<div class="text-[11px] text-amber-300/90">• ' + esc_(a) + '</div>'; }).join('') + '</div>' : '') +

        '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Correlation matrix (1y daily returns)</div>' + (matrixHtml || '<div class="text-[11px] text-gray-500">Not enough return data for a matrix.</div>') +
        '<div class="flex items-center gap-2 mt-2 text-[10px] text-gray-500"><span class="px-2 py-0.5 rounded" style="background:rgba(248,113,113,.35)">-1</span><span class="px-2 py-0.5 rounded" style="background:rgba(120,120,120,.12)">0</span><span class="px-2 py-0.5 rounded" style="background:rgba(52,211,153,.45)">+1</span></div></div>' +

        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Sector concentration</div>' +
        pc.sectors.map(function (s) {
          return '<div class="flex items-center gap-2 text-[11px] mb-1"><span class="w-36 truncate text-gray-400">' + esc_(s.name) + '</span>' +
            '<div class="flex-1 h-2 bg-[#0a0c0f] rounded overflow-hidden"><div class="h-full bg-blue-500" style="width:' + Math.min(100, s.w).toFixed(1) + '%"></div></div>' +
            '<span class="mono text-gray-300 w-12 text-right">' + nf(s.w, 1) + '%</span></div>';
        }).join('') +
        '<div class="text-xs font-semibold text-gray-200 mt-3 mb-2">Geographic exposure</div>' +
        pc.countries.map(function (c) {
          return '<div class="flex justify-between text-[11px] text-gray-400"><span>' + esc_(c.name) + '</span><span class="mono text-gray-300">' + nf(c.w, 1) + '%</span></div>';
        }).join('') +
        '<div class="text-[10px] text-gray-500 mt-1">Country of the issuing company from the profile feed; this is a proxy for currency exposure, not a true currency breakdown.</div></div>' +
        '</div>' +

        '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Worst-case scenarios (illustrative)</div>' +
        '<div class="grid grid-cols-5 sm:grid-cols-5 gap-1 text-center">' +
        [['Mild pullback', -10, 0.35], ['Correction', -20, 0.30], ['Recession bear', -35, 0.20], ['Severe crisis', -50, 0.10], ['Melt-up', 20, 0.05]].map(function (sc) {
          var betaAdj = pc.portSpyBeta !== null ? sc[1] * pc.portSpyBeta : sc[1];
          return '<div class="bg-[#0a0c0f] rounded p-1.5"><div class="text-[9px] text-gray-500 leading-tight">' + esc_(sc[0]) + '</div>' +
            '<div class="text-sm font-bold mono ' + (betaAdj >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + nf(betaAdj, 1) + '%</div>' +
            '<div class="text-[9px] text-gray-600">~' + nf(sc[2] * 100, 0) + '% odds</div></div>';
        }).join('') + '</div>' +
        '<div class="text-[10px] text-gray-500 mt-2">Scenario moves are scaled by the portfolio beta to SPY. The odds are illustrative base rates, not forecasts.</div></div>' +

        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Holding liquidity</div>' +
        pc.liq.map(function (l) {
          var cls = l.cls === 'High' ? 'text-emerald-400' : l.cls === 'Medium' ? 'text-blue-400' : l.cls === 'Low' ? 'text-red-400' : 'text-gray-400';
          return '<div class="flex justify-between text-[11px]"><span class="mono text-gray-300">' + esc_(l.ticker) + ' <span class="text-gray-500">' + nf(l.w, 1) + '%</span></span>' +
            '<span class="' + cls + '">' + esc_(l.cls) + (l.days !== null ? ' <span class="text-gray-500">· ' + nf(l.days, 2) + ' days at 10% ADV</span>' : '') + '</span></div>';
        }).join('') +
        '<div class="text-[10px] text-gray-500 mt-1">Days to exit assumes you are 10% of average daily dollar volume.</div></div>' +
        '</div>' +

        '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Rebalancing suggestions (to equal weight)</div>' +
        pc.rebal.map(function (r) {
          return '<div class="flex justify-between text-[11px]"><span class="mono text-gray-300">' + esc_(r.ticker) + ' <span class="text-gray-500">' + nf(r.w, 1) + '% → ' + nf(r.w + r.diff, 1) + '%</span></span>' +
            '<span class="mono ' + (r.diff > 0.05 ? 'text-emerald-400' : r.diff < -0.05 ? 'text-red-400' : 'text-gray-500') + '">' + (r.diff >= 0 ? '+' : '') + nf(r.diff, 1) + ' pp</span></div>';
        }).join('') +
        '<div class="text-[10px] text-gray-500 mt-1">Equal weight is a reference, not a recommendation. Adjust to your own conviction.</div></div>' +

        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Top 3 risk hedges</div>' +
        pc.hedges.map(function (h) {
          return '<div class="text-[11px] mb-1.5"><span class="mono text-blue-400">' + esc_(h.ticker) + '</span> <span class="text-gray-400">— ' + esc_(h.why) + '</span></div>';
        }).join('') +
        '<div class="text-[10px] text-gray-500 mt-1">Hedge tickers are suggestions to research, not trades.</div></div>' +
        '</div>' +

        '<div class="card rounded-xl p-3"><div class="text-xs font-semibold text-gray-200 mb-2">Holdings</div>' +
        tableWrap(['Ticker', 'Weight', 'Sector', 'Country', 'Beta', 'SPY beta', 'TLT beta', '2008 DD', '2020 DD'],
          pc.items.map(function (x) {
            return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-200">' + esc_(x.ticker) + '</td>' +
              '<td class="py-1.5 px-2 mono">' + nf(x.w, 1) + '%</td>' +
              '<td class="py-1.5 px-2 text-gray-400">' + esc_(x.sector) + '</td>' +
              '<td class="py-1.5 px-2 text-gray-400">' + esc_(x.country) + '</td>' +
              '<td class="py-1.5 px-2 mono">' + (x.beta !== null ? nf(x.beta, 2) : '-') + '</td>' +
              '<td class="py-1.5 px-2 mono">' + (x.spyBeta !== null ? nf(x.spyBeta, 2) : '-') + '</td>' +
              '<td class="py-1.5 px-2 mono">' + (x.tltBeta !== null ? nf(x.tltBeta, 2) : '-') + '</td>' +
              '<td class="py-1.5 px-2 mono text-red-400">' + (x.dd2008 !== null ? nf(x.dd2008, 1) + '%' : '-') + '</td>' +
              '<td class="py-1.5 px-2 mono text-red-400">' + (x.dd2020 !== null ? nf(x.dd2020, 1) + '%' : '-') + '</td></tr>';
          }).join('')) +
        '</div>'
      ) : '') +
      moduleNote('correlations and betas (1y daily returns), sector/country concentration, liquidity, historical drawdowns (2008/2020), concentration alerts.',
        'holdings and weights, total portfolio value; equal-weight rebalancing target; scenario odds are illustrative.');

    var addBtn = $('rl-pf-add');
    if (addBtn) addBtn.onclick = function () {
      var t = ($('rl-pf-ticker').value || '').trim().toUpperCase();
      var w = parseFloat($('rl-pf-weight').value);
      if (!t || !(w > 0)) return;
      state.portfolio.holdings.push({ ticker: t, weight: w });
      saveState(); renderPortfolio(host);
    };
    var totEl = $('rl-pf-total');
    if (totEl) totEl.onchange = function () { state.portfolio.totalValue = parseFloat(totEl.value) || 0; saveState(); renderPortfolio(host); };
    host.querySelectorAll('[data-rl-rm]').forEach(function (b) {
      b.onclick = function () { state.portfolio.holdings.splice(parseInt(b.getAttribute('data-rl-rm'), 10), 1); saveState(); renderPortfolio(host); };
    });
  }

  /* ==================================================== 4. PRE-EARNINGS BRIEF */
  function earningsList() {
    var e = S.data.earnings.stocks || {};
    var rows = Object.keys(e).map(function (t) { return { ticker: t, next: e[t].next ? e[t].next.date : null, name: e[t].name }; });
    rows.sort(function (a, b) {
      if (!a.next && !b.next) return a.ticker < b.ticker ? -1 : 1;
      if (!a.next) return 1;
      if (!b.next) return -1;
      return a.next < b.next ? -1 : 1;
    });
    return rows;
  }
  function daysUntil(iso) {
    if (!iso) return null;
    var d = new Date(iso + 'T00:00:00');
    var now = new Date(); now.setHours(0, 0, 0, 0);
    return Math.round((d - now) / 86400000);
  }
  function renderEarnings(host) {
    var st = state.earnings;
    var all = S.data.earnings.stocks || {};
    var list = earningsList();
    if (!st.ticker || !all[st.ticker]) st.ticker = (list[0] || {}).ticker || null;
    var e = all[st.ticker];
    if (!e) { host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No earnings data loaded.</div>'; return; }
    var dte = e.next ? daysUntil(e.next.date) : null;
    var implied = e.implied_move ? e.implied_move.implied_move_pct : null;
    var past = e.past || [];
    var beats = past.filter(function (p) { return p.surprise_pct !== null && p.surprise_pct !== undefined && p.surprise_pct > 0; }).length;
    var avgSurprise = past.length ? past.reduce(function (a, p) { return a + (p.surprise_pct || 0); }, 0) / past.length : null;
    var react = e.reactions || [];
    var avgDay1 = react.length ? react.reduce(function (a, r) { return a + (r.day1_pct || 0); }, 0) / react.length : null;
    var absDay1 = react.length ? react.reduce(function (a, r) { return a + Math.abs(r.day1_pct || 0); }, 0) / react.length : null;

    // decision summary
    var decision, dcls, dtext;
    if (e.fundamental_score === null || e.fundamental_score === undefined) {
      decision = 'WAIT'; dcls = 'bg-[#0a0c0f] text-gray-300'; dtext = 'No fundamental score for this name - no basis to take a view before the report.';
    } else if (e.fundamental_score >= 70 && (avgDay1 === null || avgDay1 >= 0)) {
      decision = 'BUY BEFORE'; dcls = 'bg-emerald-500/15 text-emerald-400'; dtext = 'Quality score ' + nf(e.fundamental_score, 0) + '/100 and the last four reports did not produce a negative average reaction. The fundamentals are the thesis; earnings is the catalyst.';
    } else if (e.fundamental_score < 50) {
      decision = 'SELL BEFORE'; dcls = 'bg-red-500/15 text-red-400'; dtext = 'Weak fundamentals (' + nf(e.fundamental_score, 0) + '/100). Holding into a report on a weak business is hoping, not investing.';
    } else {
      decision = 'WAIT'; dcls = 'bg-amber-500/15 text-amber-400'; dtext = 'Mixed picture: fundamentals ' + nf(e.fundamental_score, 0) + '/100. Let the report print and reassess rather than guessing the gap.';
    }

    var est = (e.eps_estimate || []).filter(function (x) { return ['0q', '+1q', '0y', '+1y'].indexOf(x.period) >= 0; });
    var revEst = (e.revenue_estimate || []).filter(function (x) { return ['0q', '+1q', '0y', '+1y'].indexOf(x.period) >= 0; });
    var trend = e.eps_trend || [];
    var growthEst = e.growth_estimates || [];

    var optHtml = '<div class="card rounded-xl p-4 mb-3">' +
      '<div class="text-xs font-semibold text-gray-200 mb-2">Consensus estimates (this quarter, next quarter, this year, next year)</div>' +
      tableWrap(['Period', 'EPS avg', 'EPS low', 'EPS high', 'Analysts', 'EPS growth', 'Revenue avg', 'Rev growth'],
        ['0q', '+1q', '0y', '+1y'].map(function (p) {
          var a = est.find(function (x) { return x.period === p; }) || {};
          var r = revEst.find(function (x) { return x.period === p; }) || {};
          return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">' + esc_(p) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-200">' + (a.avg !== undefined ? nf(a.avg, 2) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + (a.low !== undefined ? nf(a.low, 2) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + (a.high !== undefined ? nf(a.high, 2) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + (a.numberOfAnalysts !== undefined ? nf(a.numberOfAnalysts, 0) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono ' + (a.growth >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (a.growth !== undefined ? pf(a.growth * 100, 1) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-200">' + (r.avg !== undefined ? cap(r.avg) : '-') + '</td>' +
            '<td class="py-1.5 px-2 mono ' + (r.growth >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (r.growth !== undefined ? pf(r.growth * 100, 1) : '-') + '</td></tr>';
        }).join('')) + '</div>';

    var revTrendHtml = trend.length ? '<div class="card rounded-xl p-4 mb-3"><div class="text-xs font-semibold text-gray-200 mb-2">Estimate revisions (how analyst EPS estimates moved)</div>' +
      tableWrap(['Period', 'Current', '7 days ago', '30 days ago', '60 days ago', '90 days ago'],
        trend.filter(function (x) { return ['0q', '0y', '+1y'].indexOf(x.period) >= 0; }).map(function (x) {
          var delta = x.current - x['90daysAgo'];
          return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">' + esc_(x.period) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-200">' + nf(x.current, 2) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + nf(x['7daysAgo'], 2) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + nf(x['30daysAgo'], 2) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + nf(x['60daysAgo'], 2) + '</td>' +
            '<td class="py-1.5 px-2 mono text-gray-400">' + nf(x['90daysAgo'], 2) + '</td></tr>';
        }).join('')) + '<div class="text-[10px] text-gray-500 mt-1">Rising estimates into a print are the strongest single pre-earnings signal; falling estimates are the opposite.</div></div>' : '';

    var qrev = (e.quarterly_revenue || []);
    var qrevHtml = qrev.length ? '<div class="card rounded-xl p-4 mb-3"><div class="text-xs font-semibold text-gray-200 mb-2">Quarterly revenue trend (company total)</div>' +
      '<div class="flex items-end gap-2 h-28">' + qrev.slice().reverse().map(function (q) {
        var mx = Math.max.apply(null, qrev.map(function (x) { return x.value || 0; })) || 1;
        var h = Math.max(4, (q.value || 0) / mx * 100);
        return '<div class="flex-1 flex flex-col items-center justify-end h-full"><div class="text-[9px] mono text-gray-400 mb-1">' + cap(q.value) + '</div>' +
          '<div class="w-full bg-blue-500/60 rounded-t" style="height:' + h + '%"></div>' +
          '<div class="text-[9px] text-gray-500 mt-1">' + esc_(String(q.period).slice(0, 7)) + '</div></div>';
      }).join('') + '</div><div class="text-[10px] text-gray-500 mt-1">True segment revenue is not in the free feed - this is company-level revenue. Use the company 10-Q for segment detail.</div></div>' : '';

    var hist = past.map(function (p) {
      var sur = p.surprise_pct;
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">' + esc_(p.date) + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + (p.eps_estimate !== null && p.eps_estimate !== undefined ? nf(p.eps_estimate, 2) : '-') + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + (p.eps_reported !== null && p.eps_reported !== undefined ? nf(p.eps_reported, 2) : '-') + '</td>' +
        '<td class="py-1.5 px-2 mono ' + (sur > 0 ? 'text-emerald-400' : sur < 0 ? 'text-red-400' : 'text-gray-400') + '">' + (sur !== null && sur !== undefined ? pf(sur, 1) : '-') + '</td></tr>';
    }).join('');

    var rea = react.map(function (r) {
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">' + esc_(r.date) + '</td>' +
        '<td class="py-1.5 px-2 mono ' + (r.day1_pct >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(r.day1_pct, 1) + '</td>' +
        '<td class="py-1.5 px-2 mono ' + (r.day5_pct >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(r.day5_pct, 1) + '</td></tr>';
    }).join('');

    var bull = e.target_high ? (e.target_high / e.price - 1) * 100 : null;
    var bear = e.target_low ? (e.target_low / e.price - 1) * 100 : null;

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-1 sm:grid-cols-3 gap-2">' +
      '<label class="text-[10px] text-gray-500">Ticker' + select('rl-earn-ticker', list.map(function (r) { return [r.ticker, r.ticker + ' — ' + (r.name || '') + (r.next ? ' · ' + r.next : ' · no date')]; }), st.ticker) + '</label>' +
      '<div class="text-[10px] text-gray-500">Next earnings<div class="mt-1 text-sm font-bold mono text-white">' + (e.next ? esc_(e.next.date) + (dte !== null ? ' <span class="text-gray-400 font-normal">in ' + dte + ' days</span>' : '') : 'date unknown') + '</div></div>' +
      '<label class="text-[10px] text-gray-500">Earnings date <span class="text-gray-600">(editable)</span><input id="rl-earn-date" type="date" value="' + (e.next ? e.next.date : '') + '" class="mt-1 w-full bg-[#0a0c0f] border border-[#262b33] rounded-md px-2 py-1.5 text-xs text-gray-200"></label>' +
      '</div></div>' +

      '<div class="card rounded-xl p-4 mb-3" style="border-color:rgba(59,130,246,.35)">' +
      '<div class="flex flex-wrap items-center gap-2">' +
      '<span class="px-3 py-1 rounded-lg text-sm font-bold ' + dcls + '">' + decision + '</span>' +
      '<span class="text-[11px] text-gray-400">' + esc_(st.ticker) + ' · ' + esc_(e.name || '') + '</span>' +
      '<span class="text-[10px] text-gray-500 ml-auto">Fundamentals ' + nf(e.fundamental_score, 0) + '/100 · Fwd PE ' + (e.fwd_pe ? nf(e.fwd_pe, 1) + 'x' : '-') + '</span></div>' +
      '<div class="text-[11px] text-gray-300 mt-2">' + esc_(dtext) + '</div></div>' +

      '<div class="grid grid-cols-2 sm:grid-cols-5 gap-2 mb-3">' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Options-implied move</div><div class="text-lg font-bold mono text-white">' + (implied !== null ? '±' + nf(implied, 1) + '%' : '-') + '</div><div class="text-[9px] text-gray-600">' + (e.implied_move ? 'straddle $' + nf(e.implied_move.straddle, 2) + ' · ' + e.implied_move.expiration : 'no chain') + '</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">EPS beats (last ' + past.length + ')</div><div class="text-lg font-bold mono text-emerald-400">' + beats + ' / ' + past.length + '</div><div class="text-[9px] text-gray-600">avg surprise ' + pf(avgSurprise, 1) + '</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Avg 1-day reaction</div><div class="text-lg font-bold mono ' + (avgDay1 >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(avgDay1, 1) + '</div><div class="text-[9px] text-gray-600">avg absolute ' + pf(absDay1, 1) + '</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Analyst targets</div><div class="text-sm font-bold mono text-gray-200">$' + nf(e.target_low, 0) + ' – $' + nf(e.target_high, 0) + '</div><div class="text-[9px] text-gray-600">mean $' + nf(e.target_mean, 0) + ' · ' + (e.analyst_count || '-') + ' analysts</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Recommendation</div><div class="text-lg font-bold mono text-gray-200">' + nf(e.recommendation_mean, 2) + '</div><div class="text-[9px] text-gray-600">' + esc_(e.recommendation_key || '-') + ' (1=strong buy, 5=sell)</div></div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Last ' + past.length + ' quarters: actual vs consensus</div>' +
      tableWrap(['Reported', 'EPS est.', 'EPS actual', 'Surprise'], hist) + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Post-earnings price reaction history</div>' +
      tableWrap(['Reported', 'Day 1', '5-day'], rea) + '</div>' +
      '</div>' +
      optHtml + revTrendHtml + qrevHtml +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Bull case</div>' +
      '<div class="text-[11px] text-emerald-300/90">If the company beats and guides up, the options market is pricing a ±' + (implied !== null ? nf(implied, 1) : '-') + '% move. The high analyst target implies ' + (bull !== null ? pf(bull, 1) : '-') + ' from the current price.</div>' +
      '<div class="text-[11px] text-gray-400 mt-2">' + esc_(e.name || '') + ' fundamentals ' + nf(e.fundamental_score, 0) + '/100. ' + (e.fundamental_score >= 70 ? 'Quality business: a beat is more likely to be sustainable than a one-quarter pop.' : 'Average quality: treat any beat as a trade, not a new thesis.') + '</div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Bear case</div>' +
      '<div class="text-[11px] text-red-300/90">A miss or weak guidance could move the stock by the same implied ±' + (implied !== null ? nf(implied, 1) : '-') + '%. The low analyst target implies ' + (bear !== null ? pf(bear, 1) : '-') + '.</div>' +
      '<div class="text-[11px] text-gray-400 mt-2">Average absolute 1-day reaction over the last ' + react.length + ' reports was ' + pf(absDay1, 1) + '. ' + (past.length && beats < past.length ? 'The company has missed in ' + (past.length - beats) + ' of the last ' + past.length + '.' : 'Recent estimates have been met or beaten, which is not a guarantee.') + '</div></div>' +
      '</div>' +
      moduleNote('next earnings date, last 4 quarters actual vs consensus, consensus estimates and revisions, analyst targets, options-implied move, post-earnings price reactions, quarterly revenue.',
        'earnings date (editable). Decision summary is a ruleset on the fundamental score and reaction history, not analyst opinion.');

    var ts = $('rl-earn-ticker');
    if (ts) ts.onchange = function () { state.earnings.ticker = ts.value; saveState(); renderEarnings(host); };
    var de = $('rl-earn-date');
    if (de) de.onchange = function () { if (state.earnings.ticker === st.ticker) { e.next = e.next || {}; e.next.date = de.value; renderEarnings(host); } };
  }

  /* ==================================================== 5. PORTFOLIO BUILDER */
  var ETFS = function () { return S.data.market.etfs || []; };
  function findEtf(t) { return ETFS().find(function (e) { return e.ticker === t; }) || null; }
  function builderPlan() {
    var b = state.builder;
    var risk = b.risk || 'moderate';
    var base = { conservative: { stocks: 35, bonds: 50, alt: 15 }, moderate: { stocks: 60, bonds: 30, alt: 10 }, growth: { stocks: 80, bonds: 15, alt: 5 }, aggressive: { stocks: 90, bonds: 5, alt: 5 } }[risk] || { stocks: 60, bonds: 30, alt: 10 };
    var age = Number(b.age) || 40;
    if (age < 30) base = { stocks: base.stocks + 5, bonds: Math.max(0, base.bonds - 5), alt: base.alt };
    if (age > 55) base = { stocks: Math.max(0, base.stocks - 10), bonds: base.bonds + 10, alt: base.alt };
    var growthTilt = Math.max(0, Math.min(10, +(b.growthTilt || 0)));
    base.stocks = Math.min(95, base.stocks + growthTilt); base.bonds = Math.max(0, 100 - base.stocks - base.alt);

    function pickETFs(cat, weights) {
      var list = ETFS().filter(function (e) { return e.category === cat; });
      var out = [];
      if (cat === 'US equity') {
        out.push({ ticker: 'VTI', label: 'Core', pct: Math.round(weights * 0.55) });
        out.push({ ticker: 'SPY', label: 'Core', pct: Math.round(weights * 0.15) });
        out.push({ ticker: 'QQQ', label: 'Satellite', pct: Math.round(weights * 0.15) });
        out.push({ ticker: 'SCHD', label: 'Satellite', pct: Math.round(weights * 0.10) });
      } else if (cat === 'International') {
        out.push({ ticker: 'VXUS', label: 'Core', pct: Math.round(weights * 0.75) });
        out.push({ ticker: 'VWO', label: 'Satellite', pct: Math.round(weights * 0.25) });
      } else if (cat === 'Bonds') {
        out.push({ ticker: 'BND', label: 'Core', pct: Math.round(weights * 0.70) });
        out.push({ ticker: 'SGOV', label: 'Core', pct: Math.round(weights * 0.30) });
      } else {
        out.push({ ticker: 'VNQ', label: 'Satellite', pct: Math.round(weights * 0.50) });
        out.push({ ticker: 'GLD', label: 'Satellite', pct: Math.round(weights * 0.50) });
      }
      return out.filter(function (x) { return x.pct > 0; });
    }

    var alloc = [];
    alloc = alloc.concat(pickETFs('US equity', base.stocks * 0.85));
    alloc = alloc.concat(pickETFs('International', base.stocks * 0.15));
    alloc = alloc.concat(pickETFs('Bonds', base.bonds));
    alloc = alloc.concat(pickETFs('Alternatives', base.alt));
    // normalise
    var tot = alloc.reduce(function (a, x) { return a + x.pct; }, 0) || 1;
    alloc.forEach(function (x) { x.pct = Math.round(x.pct / tot * 1000) / 10; });

    // expected return range from ETF history
    var wRet = 0, wVol = 0, wDd = 0, wWorst = 0, wCount = 0;
    alloc.forEach(function (a) {
      var e = findEtf(a.ticker); if (!e) return;
      var r = e.cagr_10y !== null && e.cagr_10y !== undefined ? e.cagr_10y : (e.cagr_15y || 6);
      wRet += r * a.pct * 10; wVol += (e.vol_pct || 15) * a.pct * 10; wDd += (e.max_drawdown_pct || -25) * a.pct * 10; wWorst += (e.worst_year_pct || -20) * a.pct * 10; wCount++;
    });
    var rPct = tot ? wRet / 100 : 0;
    var volPct = tot ? wVol / 100 : 0;
    var ddPct = tot ? wDd / 100 : 0;
    var worstYr = tot ? wWorst / 100 : 0;

    var monthly = b.monthly !== null && b.monthly !== undefined && b.monthly > 0 ? Number(b.monthly) : ((b.savings ? Number(b.savings) * 0.02 / 12 : 0) + (b.income ? Number(b.income) * 0.10 / 12 : 0));
    monthly = Math.round(monthly);

    var acct = b.account || 'taxable';
    var taxNotes = {
      '401k': 'Pre-tax contributions lower taxable income now; withdrawals are taxed as ordinary income. Asset location: bonds belong here first. Match at least the employer match - it is an immediate 50-100% return.',
      'traditional-ira': 'Deductible now if income allows, taxed on withdrawal. No RMDs before 73. Bonds are the most tax-inefficient asset, so hold them here rather than in the taxable account.',
      'roth-ira': 'After-tax money in, tax-free growth and withdrawals. The highest-growth satellites (QQQ, small caps) are the best fit because you never pay on the gains.',
      'hsa': 'Triple tax advantage when used for medical costs - the most tax-efficient account if you can fund it. Hold the highest-return assets here.',
      'taxable': 'No contribution limit. Prefer broad index funds (VTI/VXUS) over active funds; tax-loss harvesting and long-term holding are your main levers. Municipal bonds compete with Treasuries only in the higher brackets.'
    }[acct] || 'Tax treatment depends on the account type.';

    return { alloc: alloc, base: base, monthly: monthly, rPct: rPct, volPct: volPct, ddPct: ddPct, worstYr: worstYr, taxNotes: taxNotes, growthTilt: growthTilt };
  }

  function renderBuilder(host) {
    var b = state.builder;
    var p = builderPlan();
    var totPct = p.alloc.reduce(function (a, x) { return a + x.pct; }, 0) || 1;
    var allocRows = p.alloc.map(function (a) {
      var e = findEtf(a.ticker);
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-200">' + esc_(a.ticker) + '</td>' +
        '<td class="py-1.5 px-2 text-gray-400">' + esc_(e ? e.name : a.ticker) + '</td>' +
        '<td class="py-1.5 px-2">' + pill(a.label, a.label === 'Core' ? 'bg-emerald-500/15 text-emerald-400' : 'bg-blue-500/15 text-blue-400') + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + nf(a.pct, 1) + '%</td>' +
        '<td class="py-1.5 px-2 mono text-gray-400">' + (e && e.cagr_10y !== null ? nf(e.cagr_10y, 1) + '%' : (e && e.cagr_15y ? nf(e.cagr_15y, 1) + '%' : '-')) + '</td>' +
        '<td class="py-1.5 px-2 mono text-red-400">' + (e && e.max_drawdown_pct !== null ? nf(e.max_drawdown_pct, 1) + '%' : '-') + '</td></tr>';
    }).join('');

    // DCA schedule
    var months = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
    var dca = months.map(function (m) {
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 text-gray-400">Month ' + m + '</td>' + p.alloc.map(function (a) {
        return '<td class="py-1.5 px-2 mono text-gray-300">$' + nf(p.monthly * a.pct / 100, 0) + '</td>';
      }).join('') + '</tr>';
    }).join('');
    var dcaHead = '<tr class="border-b border-[#1f2328] text-[10px] text-gray-500"><th class="py-1.5 px-2 text-left">Month</th>' + p.alloc.map(function (a) { return '<th class="py-1.5 px-2 text-right">' + esc_(a.ticker) + '</th>'; }).join('') + '</tr>';

    var benchmark = findEtf('SPY');
    var ipText = 'INVESTMENT POLICY STATEMENT\n\n' +
      'Client: participant, age ' + b.age + ', ' + esc_(b.account) + ' account, risk profile ' + b.risk + '.\n' +
      'Objective: ' + esc_(b.goal || 'long-term growth') + '.\n' +
      'Allocation: ' + p.base.stocks + '% equities / ' + p.base.bonds + '% bonds / ' + p.base.alt + '% alternatives.\n' +
      'Core/satellite: broad index ETFs (VTI, VXUS, BND) are core; sector and thematic ETFs are satellite and capped.\n' +
      'Expected annual return range: ' + nf(Math.max(0, p.rPct - p.volPct * 0.5), 1) + '% to ' + nf(p.rPct + p.volPct * 0.5, 1) + '% (from ETF history); standard deviation ' + nf(p.volPct, 1) + '%.\n' +
      'Stress: a 2008-style drawdown would be roughly ' + nf(p.ddPct, 1) + '%; worst calendar year ' + nf(p.worstYr, 1) + '%.\n' +
      'Rebalancing: review quarterly; rebalance when any sleeve drifts more than 5 percentage points (or 25% relative) from target.\n' +
      'Funding: ' + p.monthly + '$ per month, dollar-cost averaged; increase with income.\n' +
      'Tax: ' + esc_(p.taxNotes) + '\n' +
      'Review: annually, or after a major life event. This is a plan, not a guarantee.\n';

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2">' +
      '<label class="text-[10px] text-gray-500">Age' + numInput('rl-b-age', b.age, 1, 18) + '</label>' +
      '<label class="text-[10px] text-gray-500">Income ($/yr)' + numInput('rl-b-income', b.income, 1000, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Savings ($)' + numInput('rl-b-savings', b.savings, 500, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Goal' + select('rl-b-goal', ['Retirement', 'Financial independence', 'House', 'Education', 'Capital preservation', 'Growth'], b.goal) + '</label>' +
      '<label class="text-[10px] text-gray-500">Risk tolerance' + select('rl-b-risk', [['conservative', 'Conservative'], ['moderate', 'Moderate'], ['growth', 'Growth'], ['aggressive', 'Aggressive']], b.risk) + '</label>' +
      '<label class="text-[10px] text-gray-500">Account' + select('rl-b-acct', [['taxable', 'Taxable brokerage'], ['401k', '401(k) / 403(b)'], ['traditional-ira', 'Traditional IRA'], ['roth-ira', 'Roth IRA'], ['hsa', 'HSA']], b.account) + '</label>' +
      '<label class="text-[10px] text-gray-500">Monthly contribution' + numInput('rl-b-monthly', b.monthly === null ? '' : b.monthly, 50, 0) + '</label>' +
      '</div></div>' +

      '<div class="grid grid-cols-2 sm:grid-cols-5 gap-2 mb-3">' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Expected return</div><div class="text-lg font-bold mono text-emerald-400">' + nf(p.rPct, 1) + '%</div><div class="text-[9px] text-gray-600">10y ETF CAGR blend</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Expected range</div><div class="text-sm font-bold mono text-gray-200">' + nf(Math.max(0, p.rPct - p.volPct * 0.5), 1) + '% – ' + nf(p.rPct + p.volPct * 0.5, 1) + '%</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Volatility</div><div class="text-lg font-bold mono text-gray-200">' + nf(p.volPct, 1) + '%</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Max bad-year (hist.)</div><div class="text-lg font-bold mono text-red-400">' + nf(p.worstYr, 1) + '%</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">2008-like drawdown</div><div class="text-lg font-bold mono text-red-400">' + nf(p.ddPct, 1) + '%</div></div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Allocation</div>' +
      tableWrap(['ETF', 'Name', 'Role', 'Weight', '10y CAGR', 'Max DD'], allocRows) + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Monthly DCA schedule ($' + nf(p.monthly, 0) + '/month)</div>' +
      '<div class="overflow-x-auto"><table class="w-full text-[11px] min-w-[420px]">' + dcaHead + dca + '</table></div>' +
      '<div class="text-[10px] text-gray-500 mt-2">Buy the same amount on the same day each month and ignore the price. Consistency is the whole edge.</div></div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Rebalancing policy</div>' +
      '<div class="text-[11px] text-gray-300">Review quarterly. Rebalance when a sleeve drifts more than <b>5 percentage points</b> (or 25% relative) from target - check on the same calendar date each quarter so you do not trade on price noise.</div>' +
      '<div class="text-[11px] text-gray-400 mt-2">Benchmark: SPY returned ' + nf(benchmark && benchmark.cagr_10y, 1) + '% a year over 10 years; this blend is expected at roughly ' + nf(p.rPct, 1) + '% with a different risk profile. Compare risk-adjusted, not raw return.</div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Account-specific tax efficiency</div>' +
      '<div class="text-[11px] text-gray-300">' + esc_(p.taxNotes) + '</div></div>' +
      '</div>' +

      '<div class="card rounded-xl p-4 mb-3"><div class="flex items-center justify-between mb-2"><div class="text-xs font-semibold text-gray-200">One-page Investment Policy Statement</div>' +
      '<button id="rl-ips-copy" class="px-2 py-1 rounded bg-blue-600 hover:bg-blue-500 text-white text-[10px]">Copy IPS</button></div>' +
      '<pre id="rl-ips-text" class="text-[10px] text-gray-400 whitespace-pre-wrap bg-[#0a0c0f] rounded p-3 max-h-72 overflow-y-auto">' + esc_(ipText) + '</pre></div>' +
      moduleNote('ETF returns, volatility, drawdowns and worst years from 15 years of price history; allocation math; DCA splits.',
        'age, income, savings, goal, risk tolerance, account type, monthly contribution. Expected returns are historical blends, not forecasts.');

    ['b-age', 'b-income', 'b-savings', 'b-monthly'].forEach(function (id) {
      var el = $('rl-' + id);
      if (el) el.onchange = function () {
        if (id === 'b-age') state.builder.age = parseInt(el.value, 10) || 0;
        if (id === 'b-income') state.builder.income = parseFloat(el.value) || 0;
        if (id === 'b-savings') state.builder.savings = parseFloat(el.value) || 0;
        if (id === 'b-monthly') state.builder.monthly = el.value === '' ? null : (parseFloat(el.value) || 0);
        saveState(); renderBuilder(host);
      };
    });
    ['b-goal', 'b-risk', 'b-acct'].forEach(function (id) {
      var el = $('rl-' + id);
      if (el) el.onchange = function () {
        if (id === 'b-goal') state.builder.goal = el.value;
        if (id === 'b-risk') state.builder.risk = el.value;
        if (id === 'b-acct') state.builder.account = el.value;
        saveState(); renderBuilder(host);
      };
    });
    var cp = $('rl-ips-copy');
    if (cp) cp.onclick = function () { try { if (navigator.clipboard) navigator.clipboard.writeText(ipText); cp.textContent = 'Copied'; setTimeout(function () { cp.textContent = 'Copy IPS'; }, 1500); } catch (e) {} };
  }

  /* ==================================================== 6. TECHNICAL CARD */
  function renderTechnical(host) {
    var st = state.technical;
    var tech = S.data.technical.stocks || {};
    var tickers = Object.keys(tech).filter(function (t) { return tech[t] && !tech[t].error; }).sort();
    if (!st.ticker || !tech[st.ticker]) st.ticker = tickers[0];
    var t = tech[st.ticker];
    if (!t) { host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No technical data.</div>'; return; }
    var conf = t.confidence || {};
    var cc = conf.label === 'Strong Buy' ? 'bg-emerald-500/20 text-emerald-300' : conf.label === 'Buy' ? 'bg-emerald-500/15 text-emerald-400' : conf.label === 'Accumulate' ? 'bg-blue-500/15 text-blue-400' : conf.label === 'Neutral' ? 'bg-gray-500/20 text-gray-300' : conf.label === 'Reduce' ? 'bg-amber-500/15 text-amber-400' : conf.label === 'Sell' || conf.label === 'Strong Sell' ? 'bg-red-500/15 text-red-400' : 'bg-gray-700/40 text-gray-300';
    var ma = t.ma || {};
    var maRows = [50, 100, 200].map(function (n) {
      var x = (ma.signals || {})['ma' + n] || {};
      return '<div class="flex justify-between bg-[#0a0c0f] rounded px-2 py-1 text-[11px]"><span class="text-gray-500">' + n + '-day MA</span><span class="mono text-gray-300">$' + nf(x.level, 2) + '</span><span class="mono ' + (x.pct >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (x.signal || '-') + '</span></div>';
    }).join('');
    var sr = t.support_resistance || {};
    var pat = t.patterns || [];
    var fib = t.fib || null;
    var plan = t.trade_plan || {};
    var pos = st.entry && st.shares ? (st.entry * st.shares) : null;
    var posPnl = pos && t.price ? (t.price - st.entry) / st.entry * 100 : null;

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3">' +
      '<div class="grid grid-cols-1 sm:grid-cols-4 gap-2">' +
      '<label class="text-[10px] text-gray-500">Ticker' + select('rl-tech-ticker', tickers.map(function (x) { return [x, x]; }), st.ticker) + '</label>' +
      '<label class="text-[10px] text-gray-500">Your entry price (optional)' + numInput('rl-tech-entry', st.entry, 0.01, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Shares (optional)' + numInput('rl-tech-shares', st.shares, 1, 0) + '</label>' +
      '<div class="text-[10px] text-gray-500">Confidence<div class="mt-1"><span class="px-2 py-1 rounded text-[11px] font-bold ' + cc + '">' + esc_(conf.label || '-') + '</span> <span class="mono text-gray-400">' + nf(conf.score, 2) + '</span></div></div>' +
      '</div>' +
      (posPnl !== null ? '<div class="mt-2 text-[11px] text-gray-400">Position ' + nf(st.shares, 0) + ' shares at $' + nf(st.entry, 2) + ' = ' + ' $' + nf(pos, 0) + ' · now ' + '<span class="mono ' + (posPnl >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(posPnl, 1) + '</span></div>' : '') +
      '</div>' +

      '<div class="grid grid-cols-3 gap-2 mb-3">' +
      ['daily', 'weekly', 'monthly'].map(function (k) {
        var v = (t.trend || {})[k] || '-';
        return '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">' + k + ' trend</div><div class="text-lg font-bold ' + (v === 'Up' ? 'text-emerald-400' : v === 'Down' ? 'text-red-400' : 'text-gray-300') + '">' + esc_(v) + '</div></div>';
      }).join('') + '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Moving averages</div>' +
      '<div class="space-y-1">' + maRows + '</div>' + (ma.cross ? '<div class="text-[11px] text-amber-400 mt-1">' + esc_(ma.cross) + '</div>' : '') + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Momentum</div>' +
      '<div class="text-[11px] text-gray-300 mb-1">RSI ' + esc_(nf((t.rsi || {}).value, 1)) + ' — ' + esc_((t.rsi || {}).reading || '') + '</div>' +
      '<div class="text-[11px] text-gray-300 mb-1">MACD — ' + esc_((t.macd || {}).reading || '') + '</div>' +
      '<div class="text-[11px] text-gray-300 mb-1">Bollinger — ' + esc_((t.bollinger || {}).reading || '') + '</div>' +
      '<div class="text-[11px] text-gray-300">Volume — ' + esc_((t.volume_trend || {}).reading || '-') + '</div></div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-3 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Support &amp; resistance</div>' +
      '<div class="text-[10px] uppercase text-gray-500">Resistance</div>' + (sr.resistances || []).map(function (x) { return '<div class="mono text-[12px] text-red-400">$' + nf(x, 2) + '</div>'; }).join('') +
      '<div class="text-[10px] uppercase text-gray-500 mt-2">Support</div>' + (sr.supports || []).map(function (x) { return '<div class="mono text-[12px] text-emerald-400">$' + nf(x, 2) + '</div>'; }).join('') +
      '<div class="text-[10px] text-gray-500 mt-2">52w range $' + nf(sr.low_52w, 2) + ' – $' + nf(sr.high_52w, 2) + '</div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Chart patterns</div>' +
      (pat.length ? pat.map(function (p) { return '<div class="text-[11px] mb-1"><span class="text-gray-200">' + esc_(p.name) + '</span><div class="text-[10px] text-gray-500">' + esc_(p.note) + '</div></div>'; }).join('') : '<div class="text-[11px] text-gray-500">No notable pattern detected.</div>') + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Fibonacci bounces</div>' +
      (fib && fib.levels ? fib.levels.map(function (l) {
        return '<div class="flex justify-between text-[11px]"><span class="text-gray-500">' + nf(l.ratio * 100, 1) + '%</span><span class="mono text-gray-300">$' + nf(l.price, 2) + '</span></div>';
      }).join('') + '<div class="text-[10px] text-gray-500 mt-1">' + (fib.bounce_zone ? 'Bounce zone $' + nf(fib.bounce_zone[0], 2) + '–$' + nf(fib.bounce_zone[1], 2) + ' · ' + fib.direction + ' leg' : '') + '</div>' : '<div class="text-[11px] text-gray-500">Not enough data.</div>') + '</div>' +
      '</div>' +

      '<div class="card rounded-xl p-4 mb-3"><div class="text-xs font-semibold text-gray-200 mb-2">Trade plan</div>' +
      '<div class="grid grid-cols-4 gap-2 text-center">' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Ideal entry</div><div class="text-sm font-bold mono text-gray-200">$' + nf(plan.entry_low, 2) + ' – $' + nf(plan.entry_high, 2) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Stop loss</div><div class="text-sm font-bold mono text-red-400">$' + nf(plan.stop, 2) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Profit target</div><div class="text-sm font-bold mono text-emerald-400">$' + nf(plan.target, 2) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Risk / reward</div><div class="text-sm font-bold mono ' + (plan.risk_reward >= 2 ? 'text-emerald-400' : plan.risk_reward >= 1 ? 'text-gray-200' : 'text-amber-400') + '">' + nf(plan.risk_reward, 2) + '</div></div>' +
      '</div>' +
      '<div class="text-[10px] text-gray-500 mt-2">Entry is the nearest support; stop is two daily ranges below (ATR), target is the nearest resistance. A risk/reward under 1 means the next resistance is closer than the stop.</div></div>' +

      '<div id="rl-tech-chart" class="card rounded-xl p-3 mb-3" style="height:280px"></div>' +
      moduleNote('trend, moving averages, RSI/MACD/Bollinger readings, volume trend, support/resistance levels, chart patterns, Fibonacci levels, ATR, trade plan, 1-year price series.',
        'entry price and share count (optional). Confidence is a ruleset score on the indicators above, not a prediction.');

    var ts = $('rl-tech-ticker');
    if (ts) ts.onchange = function () { state.technical.ticker = ts.value; saveState(); renderTechnical(host); };
    ['tech-entry', 'tech-shares'].forEach(function (id) {
      var el = $('rl-' + id);
      if (el) el.onchange = function () {
        if (id === 'tech-entry') state.technical.entry = parseFloat(el.value) || null;
        else state.technical.shares = parseFloat(el.value) || null;
        saveState(); renderTechnical(host);
      };
    });
    // small price chart via lightweight-charts if available
    try {
      var elc = $('rl-tech-chart');
      if (elc && window.LightweightCharts && t.series) {
        elc.innerHTML = '';
        var ch = LightweightCharts.createChart(elc, { width: elc.clientWidth, height: 250, layout: { background: { color: 'transparent' }, textColor: '#9ca3af' }, grid: { vertLines: { color: '#1a1d22' }, horzLines: { color: '#1a1d22' } }, rightPriceScale: { borderColor: '#262b33' }, timeScale: { borderColor: '#262b33' } });
        var s = ch.addAreaSeries({ lineColor: '#60a5fa', topColor: 'rgba(96,165,250,.25)', bottomColor: 'rgba(0,0,0,0)' });
        s.setData(t.series.map(function (p) { return { time: p.d, value: p.c }; }));
        ch.timeScale().fitContent();
        window.__rlTechChart = ch;
      }
    } catch (e) {}
  }

  /* ==================================================== 7. DIVIDEND PLANNER */
  function renderDividends(host) {
    var st = state.dividends;
    var payers = S.data.dividends.payers || [];
    var target = st.picks || 18;
    var ranked = payers.slice().sort(function (a, b) { return (b.safety_score || 0) - (a.safety_score || 0); });
    // keep 15-20: take top ~60% safest and ~40% highest yield for balance
    var n = Math.max(15, Math.min(20, target));
    var safeCount = Math.round(n * 0.6);
    var topSafe = ranked.slice(0, safeCount);
    var rest = ranked.slice(safeCount).sort(function (a, b) { return (b.yield_pct || 0) - (a.yield_pct || 0); });
    var picks = topSafe.concat(rest.slice(0, n - topSafe.length)).sort(function (a, b) { return (b.safety_score || 0) - (a.safety_score || 0); });
    var avgYield = picks.length ? picks.reduce(function (a, p) { return a + (p.yield_pct || 0); }, 0) / picks.length : 0;
    var avgSafe = picks.length ? picks.reduce(function (a, p) { return a + (p.safety_score || 0); }, 0) / picks.length : 0;
    var avgGrowth = picks.length ? picks.reduce(function (a, p) { return a + (p.div_cagr_5y_pct || 0); }, 0) / picks.length : 0;
    var amount = Number(st.amount) || 0;
    var taxRate = (Number(st.bracket) || 0) / 100;
    var acct = st.account || 'taxable';
    var afterTaxYield = acct === 'taxable' ? avgYield * (1 - taxRate) : avgYield;
    var annualIncome = amount * afterTaxYield / 100;
    var monthlyGoal = Number(st.monthlyGoal) || 0;
    var shortfall = monthlyGoal * 12 - annualIncome;

    var rows = picks.map(function (p) {
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-white">' + esc_(p.ticker) + '</td>' +
        '<td class="py-1.5 px-2 text-gray-400 max-w-[150px] truncate">' + esc_(p.name) + '</td>' +
        '<td class="py-1.5 px-2 text-gray-500">' + esc_(p.sector || '') + '</td>' +
        '<td class="py-1.5 px-2 mono text-gray-200">' + nf(p.yield_pct, 2) + '%</td>' +
        '<td class="py-1.5 px-2"><span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ' + (p.safety_score >= 8 ? 'bg-emerald-500/15 text-emerald-400' : p.safety_score >= 6 ? 'bg-blue-500/15 text-blue-400' : p.safety_score >= 4 ? 'bg-amber-500/15 text-amber-400' : 'bg-red-500/15 text-red-400') + '">' + nf(p.safety_score, 1) + '/10</span> <span class="text-[9px] text-gray-500">' + esc_(p.safety_label || '') + '</span></td>' +
        '<td class="py-1.5 px-2 mono text-gray-300">' + (p.streak_years || 0) + 'y</td>' +
        '<td class="py-1.5 px-2 mono text-gray-300">' + (p.payout_ratio_pct !== null ? nf(p.payout_ratio_pct, 0) + '%' : '-') + '</td>' +
        '<td class="py-1.5 px-2 mono ' + ((p.div_cagr_5y_pct || 0) >= 5 ? 'text-emerald-400' : 'text-gray-300') + '">' + (p.div_cagr_5y_pct !== null ? pf(p.div_cagr_5y_pct, 1) : '-') + '</td></tr>';
    }).join('');

    // sector breakdown
    var secMap = {};
    picks.forEach(function (p) { secMap[p.sector || 'Other'] = (secMap[p.sector || 'Other'] || 0) + 1; });
    var secHtml = Object.keys(secMap).sort(function (a, b) { return secMap[b] - secMap[a]; }).map(function (k) {
      return '<div class="flex justify-between text-[11px]"><span class="text-gray-400">' + esc_(k) + '</span><span class="mono text-gray-300">' + secMap[k] + '</span></div>';
    }).join('');

    // monthly income projection table: raise 3%/yr dividends + 3%/yr contributions? show 10 years
    var proj = [];
    var inc = annualIncome, yieldNow = avgYield / 100, dgrowth = Math.max(0.02, avgGrowth / 100);
    for (var y = 1; y <= 10; y++) {
      inc = inc * (1 + dgrowth);
      proj.push({ y: y, income: inc, monthly: inc / 12 });
    }

    // DRIP compounding chart (simple SVG bars)
    var maxV = 1, vals = [];
    var val = amount || 1;
    for (var yy = 0; yy <= 10; yy++) {
      vals.push(val);
      if (yy < 10) val = val * (1 + (avgYield / 100) * (1 + dgrowth));
      if (val > maxV) maxV = val;
    }
    var bars = vals.map(function (v, i) {
      var h = Math.max(2, v / maxV * 100);
      var lbl = v >= 1000 ? '$' + Math.round(v / 1000) + 'k' : '$' + Math.round(v);
      return '<div class="flex-1 min-w-0 flex flex-col items-center justify-end h-full"><div class="text-[9px] mono text-gray-500 truncate max-w-full">' + lbl + '</div><div class="w-full bg-emerald-500/50 rounded-t" style="height:' + h + '%"></div><div class="text-[9px] text-gray-600">Y' + i + '</div></div>';
    }).join('');

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3"><div class="grid grid-cols-2 sm:grid-cols-4 gap-2">' +
      '<label class="text-[10px] text-gray-500">Investment amount ($)' + numInput('rl-div-amt', st.amount, 1000, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Monthly income goal ($)' + numInput('rl-div-goal', st.monthlyGoal, 50, 0) + '</label>' +
      '<label class="text-[10px] text-gray-500">Account' + select('rl-div-acct', [['taxable', 'Taxable brokerage'], ['401k', '401(k)'], ['traditional-ira', 'Traditional IRA'], ['roth-ira', 'Roth IRA'], ['hsa', 'HSA']], st.account) + '</label>' +
      '<label class="text-[10px] text-gray-500">Tax bracket' + select('rl-div-bracket', [10, 12, 22, 24, 32, 35, 37], st.bracket) + '</label>' +
      '</div></div>' +

      '<div class="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-3">' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Avg yield (' + picks.length + ' picks)</div><div class="text-lg font-bold mono text-emerald-400">' + nf(avgYield, 2) + '%</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">After-tax yield</div><div class="text-lg font-bold mono text-gray-200">' + nf(afterTaxYield, 2) + '%</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Annual income</div><div class="text-lg font-bold mono text-emerald-400">$' + nf(annualIncome, 0) + '</div></div>' +
      '<div class="card rounded-lg p-2.5"><div class="text-[9px] uppercase text-gray-500">Avg safety / growth</div><div class="text-sm font-bold mono text-gray-200">' + nf(avgSafe, 1) + '/10 · ' + pf(avgGrowth, 1) + '</div></div>' +
      '</div>' +

      (shortfall > 0 ? '<div class="card rounded-xl p-3 mb-3 border-amber-500/30 text-[11px] text-amber-300/90">To reach $' + nf(monthlyGoal, 0) + '/month after tax you need about $' + nf(monthlyGoal * 12 / Math.max(afterTaxYield, 0.01) * 100, 0) + ' invested at this yield — a gap of $' + nf(shortfall * 12 / Math.max(afterTaxYield, 0.01) * 100, 0) + '.</div>' : '' ) +

      '<div class="mb-3">' + tableWrap(['Ticker', 'Name', 'Sector', 'Yield', 'Safety (1-10)', 'Growth streak', 'Payout', '5y div growth'], rows) + '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Sector breakdown</div>' + secHtml + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Monthly income projection (dividends growing ' + nf(Math.max(2, avgGrowth), 1) + '%/yr)</div>' +
      tableWrap(['Year', 'Annual income', 'Monthly income'], proj.map(function (p) { return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-400">Year ' + p.y + '</td><td class="py-1.5 px-2 mono text-gray-200">$' + nf(p.income, 0) + '</td><td class="py-1.5 px-2 mono text-emerald-400">$' + nf(p.monthly, 0) + '</td></tr>'; }).join('')) + '</div>' +
      '</div>' +

      '<div class="card rounded-xl p-4 mb-3"><div class="text-xs font-semibold text-gray-200 mb-2">10-year DRIP compounding (dividends reinvested)</div>' +
      '<div class="flex items-end gap-1 h-36">' + bars + '</div>' +
      '<div class="text-[10px] text-gray-500 mt-2">Assumes the average yield and 5-year dividend growth hold and that dividends are reinvested at the current yield. A simplified illustration, not a projection.</div></div>' +
      moduleNote('current yield, dividend growth streak, 5y dividend CAGR, payout ratio, FCF payout, safety score, sector, fire-safety of payout.',
        'investment amount, income goal, account type, tax bracket. After-tax yield assumes qualified dividends at the selected ordinary bracket - verify your own tax situation.');

    [['div-amt', 'amount'], ['div-goal', 'monthlyGoal']].forEach(function (pair) {
      var el = $('rl-' + pair[0]);
      if (el) el.onchange = function () { state.dividends[pair[1]] = parseFloat(el.value) || 0; saveState(); renderDividends(host); };
    });
    var ac = $('rl-div-acct'); if (ac) ac.onchange = function () { state.dividends.account = ac.value; saveState(); renderDividends(host); };
    var br = $('rl-div-bracket'); if (br) br.onchange = function () { state.dividends.bracket = parseInt(br.value, 10) || 0; saveState(); renderDividends(host); };
  }

  /* ==================================================== 8. SECTOR LANDSCAPE */
  function renderSectors(host) {
    var st = state.sectors;
    var secs = S.data.sectors.sectors || {};
    var names = Object.keys(secs).sort();
    if (!st.sector || !secs[st.sector]) st.sector = names[0];
    var s = secs[st.sector];
    if (!s) { host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No sector data.</div>'; return; }

    var cmp = tableWrap(['Company', 'Market cap', 'Revenue', 'Rev CAGR', 'Gross margin', 'Op margin', 'Net margin', 'ROIC', 'P/E', 'Fwd P/E', 'R&D % rev', 'Moat'],
      (s.members || []).map(function (m) {
        return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2"><div class="font-semibold text-white cursor-pointer hover:text-blue-400" data-rl-open="' + esc_(m.ticker) + '">' + esc_(m.ticker) + '</div><div class="text-[10px] text-gray-500 max-w-[130px] truncate">' + esc_(m.name) + '</div></td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + cap(m.market_cap) + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-300">' + cap(m.revenue) + '</td>' +
          '<td class="py-1.5 px-2 mono ' + toneClass(m.revenue_cagr, 10, 0) + '">' + pf(m.revenue_cagr, 1) + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.gross_margin !== null ? nf(m.gross_margin, 1) + '%' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.operating_margin !== null ? nf(m.operating_margin, 1) + '%' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.profit_margin !== null ? nf(m.profit_margin, 1) + '%' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.roic_pct !== null ? nf(m.roic_pct, 1) + '%' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.pe ? nf(m.pe, 1) + 'x' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-200">' + (m.fwd_pe ? nf(m.fwd_pe, 1) + 'x' : '-') + '</td>' +
          '<td class="py-1.5 px-2 mono text-gray-300">' + (m.r_and_d_pct !== null ? nf(m.r_and_d_pct, 1) + '%' : '-') + '</td>' +
          '<td class="py-1.5 px-2">' + pill((m.moat && m.moat.rating) || '-', m.moat && m.moat.rating === 'Strong' ? 'bg-emerald-500/15 text-emerald-400' : 'bg-amber-500/15 text-amber-400') + '</td></tr>';
      }).join(''));

    var pillarBar = function (label, v) {
      return '<div class="flex items-center gap-2 text-[10px]"><span class="w-16 text-gray-500">' + label + '</span><div class="flex-1 h-1.5 bg-[#0a0c0f] rounded overflow-hidden"><div class="h-full bg-blue-500" style="width:' + clamp(v, 0, 100) + '%"></div></div><span class="mono text-gray-400 w-6 text-right">' + nf(v, 0) + '</span></div>';
    };
    var moatHtml = (s.members || []).slice(0, 4).map(function (m) {
      var p = m.moat_pillars || {};
      return '<div class="mb-2"><div class="text-[11px] text-gray-200 font-semibold mb-1">' + esc_(m.ticker) + ' <span class="text-gray-500 font-normal">' + esc_(p.note || '') + '</span></div>' +
        pillarBar('Brand', p.brand || 0) + pillarBar('Cost', p.cost || 0) + pillarBar('Network', p.network || 0) + pillarBar('Switching', p.switching || 0) + '</div>';
    }).join('');

    var shareHtml = Object.keys(s.share_trend_pp || {}).length ? tableWrap(['Company', '3y revenue share shift'], Object.keys(s.share_trend_pp).map(function (t) {
      var v = s.share_trend_pp[t];
      return '<tr class="border-b border-[#1f2328]"><td class="py-1.5 px-2 mono text-gray-300">' + esc_(t) + '</td><td class="py-1.5 px-2 mono ' + (v >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (v >= 0 ? '+' : '') + nf(v, 2) + ' pp</td></tr>';
    }).join('')) : '<div class="text-[11px] text-gray-500">Share data needs at least two years of revenue history.</div>';

    var swotHtml = (s.swot || []).map(function (w) {
      return '<div class="card rounded-lg p-3"><div class="text-xs font-semibold text-white mb-1">' + esc_(w.ticker) + ' SWOT</div>' +
        '<div class="text-[10px] text-emerald-400 uppercase mb-0.5">Strengths</div>' + w.strengths.map(function (x) { return '<div class="text-[11px] text-gray-300">• ' + esc_(x) + '</div>'; }).join('') +
        '<div class="text-[10px] text-red-400 uppercase mt-1 mb-0.5">Weaknesses</div>' + w.weaknesses.map(function (x) { return '<div class="text-[11px] text-gray-300">• ' + esc_(x) + '</div>'; }).join('') +
        '<div class="text-[10px] text-blue-400 uppercase mt-1 mb-0.5">Opportunities</div>' + w.opportunities.map(function (x) { return '<div class="text-[11px] text-gray-300">• ' + esc_(x) + '</div>'; }).join('') +
        '<div class="text-[10px] text-amber-400 uppercase mt-1 mb-0.5">Threats</div>' + w.threats.map(function (x) { return '<div class="text-[11px] text-gray-300">• ' + esc_(x) + '</div>'; }).join('') + '</div>';
    }).join('');

    var best = s.best_pick;
    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3"><label class="text-[10px] text-gray-500">Sector' + select('rl-sec-sector', names, st.sector) + '</label>' +
      '<div class="text-[10px] text-gray-500 mt-2">Coverage: ' + (s.count || 0) + ' companies tracked in this dashboard\'s universe. Metrics are for the tracked names, not the whole market.</div></div>' +
      (best ? '<div class="card rounded-xl p-3 mb-3 border-emerald-500/30"><div class="flex items-center gap-2"><span class="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 text-[10px] font-bold">BEST PICK</span><span class="text-sm font-bold text-white mono">' + esc_(best.ticker) + '</span><span class="text-[11px] text-gray-400">' + esc_(best.name) + '</span></div><div class="text-[11px] text-gray-400 mt-1">' + esc_(best.rationale) + '</div></div>' : '') +
      '<div class="mb-3">' + cmp + '</div>' +
      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Moat pillars (computed proxies)</div>' + moatHtml + '<div class="text-[10px] text-gray-500">Proxies from margins, scale and growth - not an analyst moat rating.</div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">3-year market share trend</div>' + shareHtml + '</div>' +
      '</div>' +
      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' + swotHtml + '</div>' +
      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Top sector threats</div>' + (s.threats || []).map(function (t) { return '<div class="text-[11px] text-amber-300/90">• ' + esc_(t) + '</div>'; }).join('') + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">12-month catalysts</div>' + ((s.catalysts || []).length ? s.catalysts.map(function (c) { return '<div class="text-[11px] text-gray-300"><span class="mono">' + esc_(c.ticker) + '</span> earnings ' + esc_(c.date) + '</div>'; }).join('') : '<div class="text-[11px] text-gray-500">No scheduled earnings dates in the feed.</div>') + '</div>' +
      '</div>' +
      moduleNote('size, revenue, margins, ROIC, valuations, R&D spend, share trend, moat proxies, SWOT inputs, sector threats, best pick.',
        'sector selector only. Leadership, culture and true innovation pipeline are not in free data - read the filings.');

    var sel = $('rl-sec-sector'); if (sel) sel.onchange = function () { state.sectors.sector = sel.value; saveState(); renderSectors(host); };
    host.querySelectorAll('[data-rl-open]').forEach(function (el) { el.onclick = function () { openTicker(el.getAttribute('data-rl-open')); }; });
  }

  /* ==================================================== 9. PATTERN FINDER */
  function renderPatterns(host) {
    var st = state.patterns;
    var pat = S.data.patterns.stocks || {};
    var tickers = Object.keys(pat).filter(function (t) { return pat[t] && !pat[t].error; }).sort();
    if (!st.ticker || !pat[st.ticker]) st.ticker = tickers.indexOf('AAPL') >= 0 ? 'AAPL' : tickers[0];
    var p = pat[st.ticker];
    if (!p) { host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">No pattern data.</div>'; return; }
    var yearsBack = { '1y': 1, '3y': 3, '5y': 5, '10y': 10, 'max': 50 }[st.lookback] || 5;
    var cutoff = new Date(); cutoff.setFullYear(cutoff.getFullYear() - yearsBack);
    var cutIso = cutoff.toISOString().slice(0, 10);

    // seasonality from monthly_returns within lookback
    var mrets = (p.monthly_returns || []).filter(function (x) { return x.d >= cutIso; });
    var byMonth = {};
    mrets.forEach(function (x) { var m = parseInt(x.d.slice(5, 7), 10); (byMonth[m] = byMonth[m] || []).push(x.r); });
    var seasonRows = [];
    for (var m = 1; m <= 12; m++) {
      var arr = byMonth[m] || [];
      if (!arr.length) continue;
      var mean = arr.reduce(function (a, b) { return a + b; }, 0) / arr.length;
      var wr = arr.filter(function (v) { return v > 0; }).length / arr.length * 100;
      seasonRows.push({ month: m, mean: mean, wr: wr, n: arr.length });
    }
    var bestMo = seasonRows.slice().sort(function (a, b) { return b.mean - a.mean; })[0];
    var worstMo = seasonRows.slice().sort(function (a, b) { return a.mean - b.mean; })[0];
    var maxAbs = Math.max.apply(null, seasonRows.map(function (r) { return Math.abs(r.mean); }).concat([0.01]));
    var seasonHtml = seasonRows.map(function (r) {
      var w = Math.abs(r.mean) / maxAbs * 100;
      return '<div class="flex items-center gap-2 text-[11px] mb-1"><span class="w-8 text-gray-500">' + MONTHS[r.month - 1] + '</span>' +
        '<div class="flex-1 h-3 bg-[#0a0c0f] rounded overflow-hidden relative"><div class="absolute top-0 h-full ' + (r.mean >= 0 ? 'left-1/2 bg-emerald-500/60' : 'right-1/2 bg-red-500/60') + '" style="width:' + (w / 2) + '%"></div></div>' +
        '<span class="mono w-14 text-right ' + (r.mean >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + pf(r.mean, 2) + '</span>' +
        '<span class="mono w-10 text-right text-gray-500">' + nf(r.wr, 0) + '%</span></div>';
    }).join('');

    // weekday from weekday_by_year within lookback
    var wby = (p.weekday_by_year || []).filter(function (x) { return new Date(x.year, 11, 31) >= cutoff; });
    var wmap = {};
    wby.forEach(function (x) { var d = wmap[x.day] = wmap[x.day] || { mean: 0, n: 0, wins: 0 }; d.mean += x.mean_pct * x.n; d.n += x.n; d.wins += (x.win_rate_pct / 100) * x.n; });
    var wrows = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'].filter(function (k) { return wmap[k]; }).map(function (k) {
      var d = wmap[k];
      return { day: k, mean: d.n ? d.mean / d.n : 0, wr: d.n ? d.wins / d.n * 100 : 0, n: d.n };
    });
    var wHtml = wrows.map(function (r) {
      return '<div class="flex justify-between text-[11px]"><span class="text-gray-400">' + r.day + '</span><span class="mono ' + (r.mean >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + nf(r.mean, 3) + '%</span><span class="mono text-gray-500">' + nf(r.wr, 0) + '% win</span></div>';
    }).join('');

    // event reactions within lookback
    function eventStats(list) {
      var sel = (list || []).filter(function (x) { return x.date >= cutIso; });
      if (!sel.length) return null;
      var day = sel.map(function (x) { return x.day_pct; });
      var nxt = sel.map(function (x) { return x.next_pct; });
      return { n: sel.length, dayMean: day.reduce(function (a, b) { return a + b; }, 0) / day.length, dayWr: day.filter(function (v) { return v > 0; }).length / day.length * 100, nextMean: nxt.reduce(function (a, b) { return a + b; }, 0) / nxt.length, nextWr: nxt.filter(function (v) { return v > 0; }).length / nxt.length * 100 };
    }
    var f = eventStats(p.fomc_days), c = eventStats(p.cpi_days);

    // insider & short from snapshot (not lookback-dependent beyond 180d window)
    var ins = p.insider || {};
    var sh = p.short || {};
    var opt = p.options || {};
    var pead = (p.pead || []).filter(function (x) { return x.date >= cutIso; });
    var peadMean = pead.length ? pead.reduce(function (a, x) { return a + (x.day1_pct || 0); }, 0) / pead.length : null;

    // edge summary
    var edge = [];
    if (bestMo && r1(bestMo.mean) >= 1) edge.push({ label: 'Seasonal upside', stat: MONTHS[bestMo.month - 1] + ' averages ' + pf(bestMo.mean, 2) + ' (' + bestMo.n + ' obs, ' + nf(bestMo.wr, 0) + '% up)' });
    if (bestMo && worstMo && bestMo.mean - worstMo.mean >= 2) edge.push({ label: 'Seasonal spread', stat: 'Best month minus worst month = ' + nf(bestMo.mean - worstMo.mean, 2) + ' pp' });
    if (wrows.length) { var bw = wrows.slice().sort(function (a, b) { return b.mean - a.mean; })[0]; if (bw && r1(bw.mean * 100) !== 0) edge.push({ label: 'Day-of-week tilt', stat: bw.day + ' averages ' + nf(bw.mean * 100, 2) + ' bps/session (' + bw.n + ' sessions)' }); }
    if (c && Math.abs(c.dayMean) >= 0.1) edge.push({ label: 'CPI day', stat: 'mean ' + pf(c.dayMean, 2) + ', next day ' + pf(c.nextMean, 2) });
    if (f && Math.abs(f.dayMean) >= 0.1) edge.push({ label: 'FOMC day', stat: 'mean ' + pf(f.dayMean, 2) + ', next day ' + pf(f.nextMean, 2) });
    if (ins.net_value !== undefined && ins.net_value !== null) edge.push({ label: 'Insider flow (6m)', stat: (ins.buys) + ' buys vs ' + (ins.sells) + ' sells, net ' + cap(ins.net_value) });
    if (sh.short_pct_float !== null && sh.short_pct_float !== undefined) edge.push({ label: 'Short interest', stat: nf(sh.short_pct_float, 1) + '% of float, ' + nf(sh.days_to_cover, 1) + ' days to cover, squeeze score ' + nf(p.squeeze_score, 0) + '/100' });
    if (opt.vol_oi_ratio !== null && opt.vol_oi_ratio !== undefined) edge.push({ label: 'Options activity', stat: 'vol/OI ' + nf(opt.vol_oi_ratio, 2) + ', C/P ' + nf(opt.call_put_ratio, 2) + (opt.unusual ? ' — unusual' : ' — normal') });
    if (peadMean !== null) edge.push({ label: 'Post-earnings drift', stat: 'avg day-1 ' + pf(peadMean, 2) + ' over ' + pead.length + ' reports' });

    host.innerHTML =
      '<div class="card rounded-xl p-3 mb-3"><div class="grid grid-cols-1 sm:grid-cols-3 gap-2">' +
      '<label class="text-[10px] text-gray-500">Ticker' + select('rl-pat-ticker', tickers.map(function (x) { return [x, x]; }), st.ticker) + '</label>' +
      '<label class="text-[10px] text-gray-500">Lookback' + select('rl-pat-lookback', [['1y', '1 year'], ['3y', '3 years'], ['5y', '5 years'], ['10y', '10 years'], ['max', 'Max available']], st.lookback) + '</label>' +
      '<div class="text-[10px] text-gray-500">Observations<div class="mt-1 text-sm font-bold mono text-white">' + mrets.length + ' months · ' + (wby.reduce(function (a, x) { return a + x.n; }, 0)) + ' days</div></div>' +
      '</div></div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Monthly seasonality — ' + esc_(st.lookback) + '</div>' +
      '<div class="flex justify-between text-[10px] text-gray-500 mb-1"><span>Month</span><span>Mean return / win rate</span></div>' + (seasonHtml || '<div class="text-[11px] text-gray-500">Not enough data.</div>') + '</div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Day-of-week pattern</div>' + (wHtml || '<div class="text-[11px] text-gray-500">Not enough data.</div>') +
      '<div class="text-xs font-semibold text-gray-200 mt-3 mb-1">Post-earnings drift</div>' + (pead.length ? pead.map(function (x) { return '<div class="flex justify-between text-[11px]"><span class="mono text-gray-400">' + esc_(x.date) + '</span><span class="mono ' + (x.day1_pct >= 0 ? 'text-emerald-400' : 'text-red-400') + '">d1 ' + pf(x.day1_pct, 2) + '</span><span class="mono text-gray-500">d5 ' + pf(x.day5_pct, 2) + '</span></div>'; }).join('') : '<div class="text-[11px] text-gray-500">No earnings in lookback.</div>') + '</div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Reactions to macro events</div>' +
      '<div class="grid grid-cols-2 gap-2 text-center">' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">FOMC day (' + (f ? f.n : 0) + ')</div><div class="text-sm font-bold mono ' + (f && f.dayMean >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (f ? pf(f.dayMean, 2) : '-') + '</div><div class="text-[9px] text-gray-600">next day ' + (f ? pf(f.nextMean, 2) : '-') + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">CPI day (' + (c ? c.n : 0) + ')</div><div class="text-sm font-bold mono ' + (c && c.dayMean >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + (c ? pf(c.dayMean, 2) : '-') + '</div><div class="text-[9px] text-gray-600">next day ' + (c ? pf(c.nextMean, 2) : '-') + '</div></div>' +
      '</div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Insider activity (last 180 days)</div>' +
      '<div class="grid grid-cols-3 gap-2 text-center mb-2">' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Buys</div><div class="text-sm font-bold mono text-emerald-400">' + (ins.buys || 0) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Sells</div><div class="text-sm font-bold mono text-red-400">' + (ins.sells || 0) + '</div></div>' +
      '<div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Net value</div><div class="text-sm font-bold mono ' + ((ins.net_value || 0) >= 0 ? 'text-emerald-400' : 'text-red-400') + '">' + cap(ins.net_value || 0) + '</div></div>' +
      '</div>' + (ins.recent || []).slice(0, 4).map(function (r) { return '<div class="text-[10px] text-gray-400 flex justify-between"><span>' + esc_(r.date) + ' ' + esc_(r.kind) + '</span><span class="mono">' + cap(r.value || 0) + '</span></div>'; }).join('') + '</div>' +
      '</div>' +

      '<div class="grid grid-cols-1 xl:grid-cols-2 gap-3 mb-3">' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Short interest &amp; squeeze</div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Short % of float</span><span class="mono text-gray-200">' + nf(sh.short_pct_float, 2) + '%</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Days to cover</span><span class="mono text-gray-200">' + nf(sh.days_to_cover, 1) + '</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Month-over-month change</span><span class="mono ' + ((sh.shares_short_change_pct || 0) >= 0 ? 'text-red-400' : 'text-emerald-400') + '">' + pf(sh.shares_short_change_pct, 1) + '</span></div>' +
      '<div class="flex items-center gap-2 mt-2"><span class="text-[10px] text-gray-500">Squeeze score</span><div class="flex-1 h-2 bg-[#0a0c0f] rounded overflow-hidden"><div class="h-full bg-amber-500" style="width:' + clamp(p.squeeze_score || 0, 0, 100) + '%"></div></div><span class="mono text-gray-300">' + nf(p.squeeze_score, 0) + '/100</span></div></div>' +
      '<div class="card rounded-xl p-4"><div class="text-xs font-semibold text-gray-200 mb-2">Options activity &amp; sector rotation correlation</div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Volume / open interest</span><span class="mono text-gray-200">' + nf(opt.vol_oi_ratio, 2) + (opt.unusual ? ' <span class="text-amber-400">unusual</span>' : '') + '</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Call / put volume</span><span class="mono text-gray-200">' + nf(opt.call_put_ratio, 2) + '</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Correlation vs SPY</span><span class="mono text-gray-200">' + nf((p.correlations || {}).spy, 2) + '</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Correlation vs ' + esc_((p.correlations || {}).sector_etf_ticker || 'sector ETF') + '</span><span class="mono text-gray-200">' + nf((p.correlations || {}).sector_etf, 2) + '</span></div>' +
      '<div class="flex justify-between text-[11px]"><span class="text-gray-400">Correlation vs TLT</span><span class="mono text-gray-200">' + nf((p.correlations || {}).tlt, 2) + '</span></div></div>' +
      '</div>' +

      '<div class="card rounded-xl p-4 mb-3"><div class="text-xs font-semibold text-gray-200 mb-2">Statistical edge summary</div>' +
      (edge.length ? edge.map(function (e) { return '<div class="text-[11px] text-gray-300 mb-1"><span class="text-gray-500">' + esc_(e.label) + ':</span> ' + esc_(e.stat) + '</div>'; }).join('') : '<div class="text-[11px] text-gray-500">No edge stands out in this lookback window.</div>') +
      '<div class="text-[10px] text-gray-500 mt-2">Small samples and data-mining make most "patterns" disappear out of sample. Treat these as hypotheses to test, not signals to trade.</div></div>' +
      moduleNote('monthly seasonality, weekday returns, FOMC/CPI day reactions, insider transactions, short interest, options volume/OI, post-earnings drift, sector correlations.',
        'ticker and lookback only. All statistics are in-sample historical descriptions, not forecasts.');

    var ts = $('rl-pat-ticker'); if (ts) ts.onchange = function () { state.patterns.ticker = ts.value; saveState(); renderPatterns(host); };
    var lb = $('rl-pat-lookback'); if (lb) lb.onchange = function () { state.patterns.lookback = lb.value; saveState(); renderPatterns(host); };
  }

  /* ==================================================== SHELL */
  var RENDER = { screener: renderScreener, dcf: renderDcf, portfolio: renderPortfolio, earnings: renderEarnings, builder: renderBuilder, technical: renderTechnical, dividends: renderDividends, sectors: renderSectors, patterns: renderPatterns };

  function showModule(name) {
    S.tab = name;
    var host = $('rl-body');
    var nav = $('rl-nav');
    if (!host) return;
    if (!S.loaded) {
      host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-gray-500">Loading research data…</div>';
      if (!S.loading) S.loading = fetchAll().then(function () { S.loading = null; render(); }).catch(function (e) {
        S.loading = null;
        host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-red-400">Could not load research data: ' + esc_(e.message) +
          '<div class="mt-3"><button id="rl-retry" class="px-3 py-1.5 rounded-md text-[11px] font-medium bg-blue-600 border border-blue-500 text-white">Retry</button></div></div>';
        var rt = document.getElementById('rl-retry');
        if (rt) rt.onclick = function () { showModule(S.tab); };
      });
      return;
    }
    render();

    function render() {
      if (nav) nav.innerHTML = MODULES.map(function (m) {
        var on = S.tab === m[0];
        return '<button data-rl-mod="' + m[0] + '" class="px-2.5 py-1.5 rounded-md text-[11px] font-medium border transition ' + (on ? 'bg-blue-600 border-blue-500 text-white' : 'bg-[#15181d] border-[#262b33] text-gray-400 hover:text-gray-200') + '">' + esc_(m[1]) + '</button>';
      }).join('') + '<button id="rl-export" class="px-2.5 py-1.5 rounded-md text-[11px] border bg-[#15181d] border-[#262b33] text-gray-300 hover:text-white ml-auto">Export inputs</button>' +
      '<button id="rl-import" class="px-2.5 py-1.5 rounded-md text-[11px] border bg-[#15181d] border-[#262b33] text-gray-300 hover:text-white">Import</button>';
      if (nav) {
        nav.querySelectorAll('[data-rl-mod]').forEach(function (b) { b.onclick = function () { showModule(b.getAttribute('data-rl-mod')); }; });
        var ex = $('rl-export'); if (ex) ex.onclick = function () { exportState(); };
        var im = $('rl-import'); if (im) im.onclick = function () { importState(); };
      }
      var fn = RENDER[S.tab];
      if (!fn) return;
      try {
        fn(host);
      } catch (e) {
        /* One bad record should never blank the whole Research tab: show the
           error in the module and keep the nav usable. */
        host.innerHTML = '<div class="card rounded-xl p-8 text-center text-sm text-red-400">This module hit an error: ' + esc_(e && e.message ? e.message : e) +
          '<div class="mt-2 text-[11px] text-gray-500">The other modules are still available. Export your inputs, then reset them if the problem repeats.</div></div>';
      }
    }
  }

  function exportState() {
    var blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'research-inputs.json';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }

  function importState() {
    var inp = document.createElement('input');
    inp.type = 'file'; inp.accept = 'application/json';
    inp.onchange = function () {
      var f = inp.files && inp.files[0];
      if (!f) return;
      var rd = new FileReader();
      rd.onload = function () {
        try {
          var parsed = JSON.parse(rd.result);
          state = repairState(parsed);
          saveState();
          showModule(S.tab || 'screener');
        } catch (e) { alert('Could not read that JSON file.'); }
      };
      rd.readAsText(f);
    };
    inp.click();
  }

  /* Mount when the Research tab is opened. Exposed on window for index.html. */
  window.renderResearch = function () {
    if (!S.loaded) { showModule(S.tab); return; }
    showModule(S.tab);
  };
  window.addEventListener('DOMContentLoaded', function () {
    /* nothing until the tab is opened */
  });
})();
