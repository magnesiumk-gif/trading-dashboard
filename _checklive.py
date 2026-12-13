import asyncio, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
from playwright.async_api import async_playwright

BASE = "https://magnesiumk-gif.github.io/trading-dashboard/"

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(viewport={"width":1440,"height":1000}, device_scale_factor=2)
        pg = await ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append("CONSOLE: " + m.text) if m.type == "error" else None)
        await pg.goto(BASE + "?v=verify1", wait_until="networkidle", timeout=60000)
        await pg.wait_for_timeout(3500)

        print("TITLE:", await pg.title())
        print("H1:", (await pg.locator("h1").inner_text()).replace("\n", " "))
        print("CARDS:", await pg.locator("#signals-grid > div").count())
        print("COVERAGE:", await pg.locator("#coverage-line").inner_text())
        print("HEADER COUNT:", await pg.locator("#hdr-count").inner_text())

        tabs = await pg.evaluate("()=>[...document.querySelectorAll('.tab')].map(t=>t.innerText.trim().replace(/\\n/g,'|'))")
        print("TABS:", tabs)

        first = await pg.locator("#signals-grid > div").first.inner_text()
        print("FIRST CARD:", " | ".join(first.split("\n")[:5]))

        # jargon sweep on the landing view
        txt = await pg.evaluate("()=>document.body.innerText")
        jargon = [j for j in ["RSI", "MACD", "RVOL", "ATR", "Swing & Options", "Equity Signals", "Options Setups", "vs SPY"] if j in txt]
        print("JARGON ON LANDING:", jargon if jargon else "none")

        await pg.locator("#signals-grid > div").first.click()
        await pg.wait_for_timeout(1100)
        head = await pg.locator("#detail-head").inner_text()
        body = await pg.locator("#detail-body").inner_text()
        print("\nDRAWER HEAD:", " | ".join(head.split("\n")[:5]))
        print("DRAWER has rating gloss:", "Scoring strongly positive" in body)
        dj = [j for j in ["RSI","MACD","ATR","RVOL"] if j in body]
        print("DRAWER jargon:", dj if dj else "none")
        print("DRAWER factor names:", await pg.evaluate("""()=>[...document.querySelectorAll('#detail-body .card')]
            .map(c=>{const n=c.querySelector('.font-semibold');return n?n.textContent.trim():null}).filter(Boolean).slice(0,7)"""))

        await pg.screenshot(path="v_main.png", clip={"x":0,"y":0,"width":1440,"height":1000})
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(400)

        # mobile
        ctx2 = await b.new_context(viewport={"width":375,"height":667}, device_scale_factor=2, is_mobile=True, has_touch=True)
        pg2 = await ctx2.new_page()
        e2 = []
        pg2.on("pageerror", lambda e: e2.append(str(e)))
        await pg2.goto(BASE + "?v=verify2", wait_until="networkidle", timeout=60000)
        await pg2.wait_for_timeout(3000)
        ov = await pg2.evaluate("()=>document.documentElement.scrollWidth-document.documentElement.clientWidth")
        small = await pg2.evaluate("""()=>{let n=0;document.querySelectorAll('button,[data-open],input').forEach(el=>{
            const r=el.getBoundingClientRect(); if(r.width>0&&r.height>0&&(r.height<40||r.width<40))n++;});return n;}""")
        tabsok = await pg2.evaluate("""()=>{let n=0;document.querySelectorAll('.tab').forEach(t=>{
            const r=t.getBoundingClientRect(); if(r.left>=0&&r.right<=window.innerWidth)n++;});return n;}""")
        print(f"\nMOBILE: overflow={ov}px sub40={small} tabs={tabsok}/5")
        print("MOBILE H1:", (await pg2.locator("h1").inner_text()).replace("\n"," "))
        print("MOBILE errors:", e2[:3] if e2 else "none")

        print("\nERRORS:", errs[:5] if errs else "none")
        await b.close()

asyncio.run(main())
