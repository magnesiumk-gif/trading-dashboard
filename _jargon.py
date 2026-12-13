import asyncio, sys, io, re
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width":1440,"height":1000})
        await pg.goto("https://magnesiumk-gif.github.io/trading-dashboard/?v=j1",
                      wait_until="networkidle", timeout=60000)
        await pg.wait_for_timeout(3000)
        await pg.locator("#signals-grid > div").first.click()
        await pg.wait_for_timeout(1000)
        body = await pg.locator("#detail-body").inner_text()
        print("=== lines mentioning RSI / MACD / ATR ===")
        for line in body.split("\n"):
            if re.search(r"\b(RSI|MACD|ATR)\b", line):
                print(" -", line.strip())
        await b.close()

asyncio.run(main())
