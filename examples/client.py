"""Print the price and curve progress of a PumpFun token: python3 examples/client.py <MINT>"""
import json
import sys
import urllib.request

with urllib.request.urlopen(f"http://127.0.0.1:8080/tokens/{sys.argv[1]}") as r:
    t = json.load(r)
price = "no price" if t["price"] is None else f"{t['price']:.12f} {t['quote']['symbol'] or t['quote']['mint']}"
print(f"{t['symbol']}: {price}, {t['progress_pct']}% of the curve, {t['status']}")
