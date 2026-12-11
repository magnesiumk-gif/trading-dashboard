"""Patch index.html: live quotes + justification drawer."""
import io

path = "index.html"
html = io.open(path, encoding="utf-8").read()

# ---- A. add quotes to state + load it ----
old_state = "const state = { overview: null, signals: null, options: null, news: null, positions: [], filter: 'ALL', selected: null };"
new_state = "const state = { overview: null, signals: null, options: null, news: null, quotes: null, positions: [], filter: 'ALL', selected: null, detail: null };"
assert old_state in html
html = html.replace(old_state, new_state, 1)

old_load = """    getJSON('data/news_feed.json'),
  ]);"""
new_load = """    getJSON('data/news_feed.json'),
    getJSON('data/quotes.json'),
  ]);"""
assert old_load in html
html = html.replace(old_load, new_load, 1)

old_assign = """  const [ov, sg, op, nw] = results;
  if (ov.status === 'fulfilled') state.overview = ov.value;
  if (sg.status === 'fulfilled') state.signals = sg.value;
  if (op.status === 'fulfilled') state.options = op.value;
  if (nw.status === 'fulfilled') state.news = nw.value;"""
new_assign = """  const [ov, sg, op, nw, qt] = results;
  if (ov.status === 'fulfilled') state.overview = ov.value;
  if (sg.status === 'fulfilled') state.signals = sg.value;
  if (op.status === 'fulfilled') state.options = op.value;
  if (nw.status === 'fulfilled') state.news = nw.value;
  if (qt.status === 'fulfilled') state.quotes = qt.value;"""
assert old_assign in html
html = html.replace(old_assign, new_assign, 1)

# ---- B. live quote helper, inserted before sparkline ----
old_spark = "function sparkline(values, w = 96, h = 26) {"
new_spark = '''function liveQuote(ticker) {
  return (state.quotes && state.quotes.quotes) ? state.quotes.quotes[ticker] : null;
}

function quoteAge() {
  if (!state.quotes || !state.quotes.updated) return null;
  const ms = Date.now() - new Date(state.quotes.updated).getTime();
  return Math.round(ms / 1000);
}

function ageLabel() {
  const a = quoteAge();
  if (a === null) return '—';
  if (a < 60) return a + 's ago';
  const m = Math.round(a / 60);
  if (m < 60) return m + 'm ago';
  return Math.round(m / 60) + 'h ago';
}

function sparkline(values, w = 96, h = 26) {'''
assert old_spark in html
html = html.replace(old_spark, new_spark, 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("state/load/helper patched")
