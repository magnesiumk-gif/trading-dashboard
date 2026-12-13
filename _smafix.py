"""Remove the last two jargon strings."""
import io

# --- index.html: breadth line ---
p = "index.html"
h = io.open(p, encoding="utf-8").read()
old = 'above SMA50 · avg score'
new = 'above their 50-day average · avg score'
assert h.count(old) == 1, h.count(old)
h = h.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(h)
print("  ok: breadth line")

# --- scoring.py: threshold chip ---
p2 = "scripts/scoring.py"
s = io.open(p2, encoding="utf-8").read()
old2 = '_factor("Trend", trend, "ordered SMA stack", trend_points, reason)'
new2 = '_factor("Trend", trend, "20 > 50 > 200 day averages", trend_points, reason)'
assert s.count(old2) == 1, s.count(old2)
s = s.replace(old2, new2, 1)
io.open(p2, "w", encoding="utf-8", newline="\n").write(s)
print("  ok: trend threshold")
