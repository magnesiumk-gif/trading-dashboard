"""Plain volume reasons + trade plan footnote."""
import io

# --- scoring.py volume block ---
p = "scripts/scoring.py"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, label, count=1, target=None):
    global s
    assert old in s, f"NOT FOUND: {label}"
    c = s.count(old)
    assert c == count, f"COUNT {c} != {count}: {label}"
    s = s.replace(old, new, count)
    print(f"  ok: {label}")

sub(
'''        p, reason = 0.5, (f"Volume is {rvol:.2f}x its 20-session average while the 14-session "
                          f"regression slope is positive. Rising price on expanding volume is "
                          f"participatory, not drift.")''',
'''        p, reason = (f"Trading volume is {rvol:.2f} times its normal level while the "
                     f"two-week trend is up. Rising price on heavy volume means real buyers "
                     f"are showing up, not just drift.")''',
"vol confirmed"
)

sub(
'''        p, reason = -0.5, (f"Volume is {rvol:.2f}x average but the 14-session slope is negative. "
                           f"Heavy volume into falling prices is distribution.")''',
'''        p, reason = (f"Trading volume is {rvol:.2f} times normal, but the two-week trend is "
                     f"down. Heavy volume into falling prices usually means large holders "
                     f"are selling out.")''',
"vol distribution"
)

sub(
'''        p, reason = -0.25, (f"Volume is only {rvol:.2f}x average — no conviction behind "
                            f"the current move.")''',
'''        p, reason = (f"Trading volume is only {rvol:.2f} times normal. Very little "
                     f"conviction behind the current move.")''',
"vol dry"
)

sub(
'''        p, reason = 0.0, (f"Volume {rvol:.2f}x average, unremarkable.")''',
'''        p, reason = (f"Trading volume is {rvol:.2f} times normal — unremarkable.")''',
"vol neutral"
)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("scoring volume rewritten")

# --- index.html trade plan footnote ---
p2 = "index.html"
h = io.open(p2, encoding="utf-8").read()
old = """      <div class="text-[10px] text-gray-500 mt-1">Derived from ATR: entry ±0.5/0.2 ATR, stop 2 ATR, target 3 ATR.</div>"""
new = """      <div class="text-[10px] text-gray-500 mt-1">
        Built from how much this stock typically moves in a day: entry near the current
        price, stop two daily ranges below, target three daily ranges above.
      </div>"""
assert h.count(old) == 1, h.count(old)
h = h.replace(old, new, 1)
io.open(p2, "w", encoding="utf-8", newline="\n").write(h)
print("  ok: trade plan footnote")
