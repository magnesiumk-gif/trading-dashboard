"""Patch 4: live refresh loop + header quote age."""
import io

path = "index.html"
html = io.open(path, encoding="utf-8").read()

# ---- header: add quote age next to last-updated ----
old_hdr = """        <div class="text-right hidden sm:block">
          <div class="text-[10px] uppercase tracking-wide text-gray-500">Updated</div>
          <div id="last-updated" class="text-xs mono text-gray-300">—</div>
        </div>"""
new_hdr = """        <div class="text-right hidden sm:block">
          <div class="text-[10px] uppercase tracking-wide text-gray-500">Prices</div>
          <div id="quote-age" class="text-xs mono text-gray-300">—</div>
        </div>"""
assert old_hdr in html
html = html.replace(old_hdr, new_hdr, 1)

# ---- renderHeader: set quote age too ----
old_ru = """  document.getElementById('last-updated').textContent = new Date(ov.last_updated).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });"""
new_ru = """  const lu = document.getElementById('last-updated');
  if (lu) lu.textContent = new Date(ov.last_updated).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  const qa = document.getElementById('quote-age');
  if (qa) qa.textContent = state.quotes ? ageLabel() : 'no quote file';"""
assert old_ru in html
html = html.replace(old_ru, new_ru, 1)

# ---- add a live refresh function before the boot section ----
old_boot = "/* ---------- Boot ---------- */"
new_boot = '''/* ---------- Live quote refresh ---------- */
async function refreshQuotes() {
  try {
    const q = await getJSON('data/quotes.json');
    state.quotes = q;
    const qa = document.getElementById('quote-age');
    if (qa) qa.textContent = ageLabel();
    renderSignals();
    if (state.detail) openDetail(state.detail);
  } catch (e) {
    console.warn('quote refresh failed:', e.message);
  }
}

/* ---------- Boot ---------- */'''
assert old_boot in html
html = html.replace(old_boot, new_boot, 1)

# ---- in boot(): start timers ----
old_setint = """    setInterval(renderMarketStatus, 60000);"""
new_setint = """    setInterval(renderMarketStatus, 60000);
    // Live prices: poll the quote file (written by the fast refresher).
    // 60s cadence is honest about what this actually is.
    setInterval(refreshQuotes, 60000);
    setInterval(() => {
      const qa = document.getElementById('quote-age');
      if (qa && state.quotes) qa.textContent = ageLabel();
    }, 15000);"""
assert old_setint in html
html = html.replace(old_setint, new_setint, 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("live refresh wired")
