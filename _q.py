import json
d = json.load(open("data/quotes.json", encoding="utf-8"))
print("count", d["count"], "updated", d["updated"])
for k in ["NVDA", "AAPL", "SPY", "^VIX", "GLD"]:
    q = d["quotes"].get(k)
    if q:
        print(f"  {k:6} {q['price']:>9.2f}  {q['change_pct']:+.2f}%  prev {q['previous_close']}  vol {q['day_volume']}")
print("failed", d["failed"][:6])
