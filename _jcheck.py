import json, re
d = json.load(open("data/daily_signals.json", encoding="utf-8"))
print("coverage:", d["coverage"], "of", d["universe_size"])

# collect every reason string
all_reasons = []
for s in d["signals"]:
    for f in s["factors"]:
        all_reasons.append((s["ticker"], f["name"], f["reason"]))

jargon = [r for r in all_reasons if re.search(r"\b(RSI|MACD|ATR|SMA|EMA|RVOL|SPY)\b", r[2])]
print("reasons containing jargon:", len(jargon))
for j in jargon[:5]:
    print("  !", j[0], "|", j[2][:110])

print("\nsample reasons (plain):")
seen = set()
for t, name, reason in all_reasons:
    if name in seen: continue
    seen.add(name)
    print(f"  [{name}] {reason[:150]}")
