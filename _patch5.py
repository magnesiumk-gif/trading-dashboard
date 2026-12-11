"""Patch 5: fix contribution bar scaling."""
import io

path = "index.html"
html = io.open(path, encoding="utf-8").read()

old = """      <div class="card rounded-lg p-3 mb-3">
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
      </div>"""

new = """      <div class="card rounded-lg p-3 mb-3">
        <div class="flex items-center justify-between text-xs mb-1.5">
          <span class="text-gray-400">Score composition</span>
          <span class="mono text-gray-300">${fmt(s.score, 2)} / ±5.00</span>
        </div>
        <div class="relative h-3 bg-[#0a0c0f] rounded overflow-hidden">
          <div class="absolute top-0 bottom-0 left-1/2 w-px bg-gray-600/60"></div>
          ${neg < 0 ? `<div class="absolute top-0 bottom-0 bg-red-500/70 rounded-sm"
            style="right:50%; width:${Math.min(50, Math.abs(neg) / 5 * 50)}%"></div>` : ''}
          ${pos > 0 ? `<div class="absolute top-0 bottom-0 bg-emerald-500/70 rounded-sm"
            style="left:50%; width:${Math.min(50, pos / 5 * 50)}%"></div>` : ''}
        </div>
        <div class="flex items-center justify-between text-[10px] mt-1 mono">
          <span class="text-red-400">−${fmt(Math.abs(neg), 2)}</span>
          <span class="text-gray-600">0</span>
          <span class="text-emerald-400">+${fmt(pos, 2)}</span>
        </div>
      </div>"""

assert old in html, "composition block not found"
html = html.replace(old, new, 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("contribution bar fixed")
