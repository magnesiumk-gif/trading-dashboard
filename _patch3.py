"""Patch 3: live-price cards + justification drawer renderer."""
import io

path = "index.html"
html = io.open(path, encoding="utf-8").read()

# ---------- Replace renderSignals body ----------
start = html.index("function renderSignals() {")
end = html.index("/* ---------- Options ---------- */")
new_block = '''function renderSignals() {
  renderSignalSummary();
  const sigs = state.signals?.signals || [];
  const list = state.filter === 'ALL' ? sigs : sigs.filter(s => s.signal === state.filter);
  const grid = document.getElementById('signals-grid');

  if (!list.length) {
    grid.innerHTML = `<div class="card rounded-xl p-8 text-center text-sm text-gray-500 col-span-full">No tickers in this bucket.</div>`;
    return;
  }

  grid.innerHTML = list.map(s => {
    const st = sStyle(s.signal);
    const q = liveQuote(s.ticker);
    const price = q ? q.price : s.price;
    const chg = q ? q.change_pct : s.performance_1w;
    const up = chg >= 0;
    const live = !!q;
    return `<div class="card rounded-xl p-4 fade-in flex flex-col cursor-pointer hover:ring-1 hover:ring-blue-500/40" data-open="${esc(s.ticker)}">
      <div class="flex items-start justify-between gap-2">
        <div>
          <div class="flex items-center gap-2">
            <span class="text-lg font-bold text-white">${esc(s.ticker)}</span>
            <span class="px-2 py-0.5 rounded text-[10px] font-bold ${st.bg} ${st.fg}">${esc(s.signal)}</span>
            ${live ? '<span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" title="Live quote"></span>' : ''}
          </div>
          <div class="text-xs text-gray-500 mt-0.5">${esc(s.trend)}</div>
        </div>
        <div class="text-right shrink-0">
          <div class="text-base font-bold mono ${up ? 'text-emerald-400' : 'text-red-400'}">${fmt(price)}</div>
          <div class="text-[11px] mono ${up ? 'text-emerald-400' : 'text-red-400'}">${live ? '' : '1W '}${pct(chg)}</div>
        </div>
      </div>

      <div class="flex items-center justify-between mt-2">
        <div class="text-[11px] text-gray-500">60-session</div>
        ${sparkline(s.sparkline)}
      </div>

      <div class="grid grid-cols-4 gap-1.5 mt-2 text-center">
        <div class="bg-[#0a0c0f] rounded p-1.5">
          <div class="text-[9px] uppercase text-gray-500">RSI</div>
          <div class="text-xs font-semibold mono ${s.rsi > 70 ? 'text-orange-400' : s.rsi < 30 ? 'text-red-400' : 'text-gray-200'}">${fmt(s.rsi, 1)}</div>
        </div>
        <div class="bg-[#0a0c0f] rounded p-1.5">
          <div class="text-[9px] uppercase text-gray-500">ATR%</div>
          <div class="text-xs font-semibold mono text-gray-200">${fmt(s.atr_percent, 1)}</div>
        </div>
        <div class="bg-[#0a0c0f] rounded p-1.5">
          <div class="text-[9px] uppercase text-gray-500">RVOL</div>
          <div class="text-xs font-semibold mono ${s.rvol >= 1.3 ? 'text-emerald-400' : 'text-gray-200'}">${fmt(s.rvol, 2)}</div>
        </div>
        <div class="bg-[#0a0c0f] rounded p-1.5">
          <div class="text-[9px] uppercase text-gray-500">vs SPY</div>
          <div class="text-xs font-semibold mono ${s.relative_strength_1m >= 0 ? 'text-emerald-400' : 'text-red-400'}">${pct(s.relative_strength_1m, 1)}</div>
        </div>
      </div>

      <div class="mt-auto pt-2 flex items-center justify-between text-[10px] text-gray-500">
        <span class="mono">Score ${fmt(s.score, 2)}</span>
        <span class="text-blue-400/70">Why? →</span>
      </div>
    </div>`;
  }).join('');

  grid.querySelectorAll('[data-open]').forEach(el => {
    el.onclick = () => openDetail(el.dataset.open);
  });
}

/* ---------- Detail drawer with full justification ---------- */
function openDetail(ticker) {
  const s = (state.signals?.signals || []).find(x => x.ticker === ticker);
  if (!s) return;
  state.detail = ticker;

  const st = sStyle(s.signal);
  const q = liveQuote(ticker);
  const price = q ? q.price : s.price;
  const chg = q ? q.change_pct : s.performance_1w;
  const up = chg >= 0;
  const bd = s.score_breakdown || {};
  const factors = s.factors || [];
  const pos = factors.filter(f => f.points > 0).reduce((a, f) => a + f.points, 0);
  const neg = factors.filter(f => f.points < 0).reduce((a, f) => a + f.points, 0);

  const head = document.getElementById('detail-head');
  head.innerHTML = `
    <div class="flex items-start justify-between gap-3">
      <div>
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-2xl font-bold text-white">${esc(s.ticker)}</span>
          <span class="px-2.5 py-1 rounded text-[11px] font-bold ${st.bg} ${st.fg}">${esc(s.signal)}</span>
          ${q ? '<span class="text-[10px] text-emerald-400 flex items-center gap-1"><span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>live</span>' : ''}
        </div>
        <div class="text-sm text-gray-400 mt-1">${esc(s.trend)}</div>
      </div>
      <button id="detail-close" class="text-gray-500 hover:text-white text-2xl leading-none px-2">×</button>
    </div>

    <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-3">
      <div class="bg-[#0a0c0f] rounded p-2">
        <div class="text-[9px] uppercase text-gray-500">Price</div>
        <div class="text-lg font-bold mono ${up ? 'text-emerald-400' : 'text-red-400'}">${fmt(price)}</div>
        <div class="text-[10px] mono ${up ? 'text-emerald-400' : 'text-red-400'}">${pct(chg)} today</div>
      </div>
      <div class="bg-[#0a0c0f] rounded p-2">
        <div class="text-[9px] uppercase text-gray-500">Score</div>
        <div class="text-lg font-bold mono ${s.score >= 0 ? 'text-emerald-400' : 'text-red-400'}">${fmt(s.score, 2)}</div>
        <div class="text-[10px] text-gray-500">of ±5.00</div>
      </div>
      <div class="bg-[#0a0c0f] rounded p-2">
        <div class="text-[9px] uppercase text-gray-500">1M vs SPY</div>
        <div class="text-lg font-bold mono ${s.relative_strength_1m >= 0 ? 'text-emerald-400' : 'text-red-400'}">${pct(s.relative_strength_1m, 1)}</div>
      </div>
      <div class="bg-[#0a0c0f] rounded p-2">
        <div class="text-[9px] uppercase text-gray-500">Quote age</div>
        <div class="text-lg font-bold mono text-gray-300">${ageLabel()}</div>
      </div>
    </div>

    ${q ? `<div class="flex flex-wrap gap-x-4 gap-y-1 mt-2 text-[10px] text-gray-500 mono">
      <span>Prev ${fmt(q.previous_close)}</span>
      <span>Day ${fmt(q.day_low)} – ${fmt(q.day_high)}</span>
      <span>Vol ${q.day_volume ? (q.day_volume / 1e6).toFixed(1) + 'M' : '—'}</span>
    </div>` : ''}
  `;

  const body = document.getElementById('detail-body');
  body.innerHTML = `
    <div>
      <h4 class="text-sm font-semibold text-white mb-2">Why this is a ${esc(s.signal)}</h4>
      <div class="card rounded-lg p-3 mb-3">
        <div class="flex items-center justify-between text-xs mb-1">
          <span class="text-gray-400">Positive contribution</span>
          <span class="mono text-emerald-400">${fmt(pos, 2)}</span>
        </div>
        <div class="h-2 bg-[#0a0c0f] rounded overflow-hidden flex">
          <div class="h-full bg-red-500/70" style="width:${Math.min(100, Math.abs(neg) / 5 * 100)}%"></div>
          <div class="h-full bg-emerald-500/70" style="width:${Math.min(100, pos / 5 * 100)}%"></div>
        </div>
        <div class="flex items-center justify-between text-xs mt-1">
          <span class="mono text-red-400">${fmt(neg, 2)}</span>
          <span class="text-gray-500">Negative contribution</span>
        </div>
      </div>

      <div class="space-y-2">
        ${factors.map(f => {
          const fpos = f.points > 0;
          const fneg = f.points < 0;
          const tone = fpos ? 'text-emerald-400' : fneg ? 'text-red-400' : 'text-gray-500';
          const sign = fpos ? '+' : '';
          return `<div class="card rounded-lg p-3">
            <div class="flex items-start justify-between gap-2 mb-1">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="text-xs font-semibold text-gray-200">${esc(f.name)}</span>
                <span class="text-[10px] mono px-1.5 py-0.5 rounded bg-[#0a0c0f] text-gray-400">${esc(f.threshold)}</span>
              </div>
              <span class="text-sm font-bold mono ${tone} shrink-0">${sign}${fmt(f.points, 2)}</span>
            </div>
            <div class="text-[10px] text-gray-500 mono mb-1">measured: ${esc(String(f.value))}</div>
            <div class="text-[11px] text-gray-400 leading-relaxed">${esc(f.reason)}</div>
          </div>`;
        }).join('')}
      </div>
    </div>

    ${s.entry_zone && s.entry_zone.low > 0 ? `
    <div>
      <h4 class="text-sm font-semibold text-white mb-2">Trade plan</h4>
      <div class="grid grid-cols-3 gap-2 text-center">
        <div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Entry zone</div><div class="text-xs mono text-gray-200">${fmt(s.entry_zone.low)} – ${fmt(s.entry_zone.high)}</div></div>
        <div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Stop</div><div class="text-xs mono text-red-400">${fmt(s.stop_loss)}</div></div>
        <div class="bg-[#0a0c0f] rounded p-2"><div class="text-[9px] uppercase text-gray-500">Target</div><div class="text-xs mono text-emerald-400">${fmt(s.target)}</div></div>
      </div>
      <div class="text-[10px] text-gray-500 mt-1">Derived from ATR: entry ±0.5/0.2 ATR, stop 2 ATR, target 3 ATR.</div>
    </div>` : ''}

    <div>
      <h4 class="text-sm font-semibold text-white mb-2">Raw measurements</h4>
      <div class="grid grid-cols-2 sm:grid-cols-3 gap-1.5 text-[10px]">
        ${[
          ['SMA 20', fmt(s.sma_20)], ['SMA 50', fmt(s.sma_50)], ['SMA 200', fmt(s.sma_200)],
          ['RSI-14', fmt(s.rsi, 1)], ['MACD hist', fmt(s.macd_histogram, 3)], ['ATR', fmt(s.atr)],
          ['ATR %', fmt(s.atr_percent, 2) + '%'], ['RVOL', fmt(s.rvol, 2) + 'x'], ['Slope 14d', fmt(s.slope_14, 3)],
          ['Perf 1W', pct(s.performance_1w)], ['Perf 1M', pct(s.performance_1m)], ['Perf 3M', pct(s.performance_3m)],
        ].map(([k, v]) => `<div class="bg-[#0a0c0f] rounded px-2 py-1 flex justify-between"><span class="text-gray-500">${k}</span><span class="mono text-gray-300">${v}</span></div>`).join('')}
      </div>
    </div>

    <div class="text-[10px] text-gray-500 leading-relaxed border-t border-[#1f2328] pt-2">
      Every point above is computed from this ticker's own price, volume, and volatility
      series. No analyst ratings, price targets, or third-party opinions are used anywhere
      in the scoring.
    </div>
  `;

  document.getElementById('detail-close').onclick = closeDetail;
  document.getElementById('detail').classList.remove('hidden');
}

function closeDetail() {
  document.getElementById('detail').classList.add('hidden');
  state.detail = null;
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && state.detail) closeDetail();
});

'''
html = html[:start] + new_block + html[end:]

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("renderSignals + openDetail replaced")
