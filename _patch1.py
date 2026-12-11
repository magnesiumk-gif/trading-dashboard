"""Rebuild the dashboard body script with live quotes + justification panel."""
import io, re, sys

path = "index.html"
html = io.open(path, encoding="utf-8").read()

# ---------- 1. Insert the detail drawer markup before the modal ----------
drawer_markup = '''
<!-- Ticker detail drawer -->
<div id="detail" class="hidden fixed inset-0 z-50 bg-black/80 backdrop-blur-sm overflow-y-auto">
  <div class="max-w-3xl mx-auto my-6 px-3">
    <div class="card rounded-xl overflow-hidden">
      <div id="detail-head" class="p-4 border-b border-[#1f2328]"></div>
      <div id="detail-body" class="p-4 space-y-4"></div>
    </div>
  </div>
</div>
'''

html = html.replace('<!-- Add Position Modal -->', drawer_markup + '\n<!-- Add Position Modal -->', 1)

io.open(path, "w", encoding="utf-8", newline="\n").write(html)
print("drawer markup inserted:", 'id="detail"' in html)
