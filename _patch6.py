"""Patch 6: cosmetic -0.00 fix + measured value formatting."""
import io

path = "index.html"
html = io.open(path, encoding="utf-8").read()

old = """          <span class="text-red-400">−${fmt(Math.abs(neg), 2)}</span>"""
new = """          <span class="text-red-400">${neg < 0 ? '−' + fmt(Math.abs(neg), 2) : '0.00'}</span>"""
assert old in html
html = html.replace(old, new, 1)

old2 = """          <span class="text-emerald-400">+${fmt(pos, 2)}</span>"""
new2 = """          <span class="text-emerald-400">${pos > 0 ? '+' + fmt(pos, 2) : '0.00'}</span>"""
assert old2 in html
html = html.replace(old2, new2, 1)

# measured value: format numbers with 2dp
old3 = """<div class="text-[10px] text-gray-500 mono mb-1">measured: ${esc(String(f.value))}</div>"""
new3 = """<div class="text-[10px] text-gray-500 mono mb-1">measured: ${typeof f.value === 'number' ? fmt(f.value, 2) : esc(String(f.value))}</div>"""
assert old3 in html
html = html.replace(old3, new3, 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("cosmetics fixed")
