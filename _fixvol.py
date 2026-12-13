"""Restore the point values accidentally dropped from the volume block."""
import io

p = "scripts/scoring.py"
s = io.open(p, encoding="utf-8").read()

fixes = [
    ('        p, reason = (f"Trading volume is {rvol:.2f} times its normal level while the "',
     '        p, reason = 0.5, (f"Trading volume is {rvol:.2f} times its normal level while the "'),
    ('        p, reason = (f"Trading volume is {rvol:.2f} times normal, but the two-week trend is "',
     '        p, reason = -0.5, (f"Trading volume is {rvol:.2f} times normal, but the two-week trend is "'),
    ('        p, reason = (f"Trading volume is only {rvol:.2f} times normal. Very little "',
     '        p, reason = -0.25, (f"Trading volume is only {rvol:.2f} times normal. Very little "'),
    ('        p, reason = (f"Trading volume is {rvol:.2f} times normal — unremarkable.")',
     '        p, reason = 0.0, (f"Trading volume is {rvol:.2f} times normal — unremarkable.")'),
]
for old, new in fixes:
    c = s.count(old)
    assert c == 1, f"count={c} for {old[:60]}"
    s = s.replace(old, new, 1)
    print("  ok:", new[:52].strip())

# high-ATR block also lost its point value? check
if 'p, reason = (f"This stock typically moves' in s:
    s = s.replace('p, reason = (f"This stock typically moves',
                  'p, reason = -0.5, (f"This stock typically moves', 1)
    print("  ok: restored -0.5 on high ATR")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("volume points restored")
