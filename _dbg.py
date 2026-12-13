import sys, traceback
sys.path.insert(0, "scripts")
import fetch_market_data as fm

h = fm.fetch_history("AAPL")
print("rows:", len(h) if h is not None else None)
try:
    sig = fm.build_equity_signal("AAPL", h, None, [], None)
    print("signal:", sig["signal"], sig["score"])
except Exception:
    traceback.print_exc()
