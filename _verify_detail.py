import asyncio, sys, io, json
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
from playwright.async_api import async_playwright

URL = "http://127.0.0.1:8766/index.html"

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width":1480,"height":1150}, device_scale_factor=2)
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append("console:" + m.text) if m.type == "error" else None)
        await pg.goto(URL, wait_until="networkidle")
        await pg.wait_for_timeout(2500)

        print("quote-age header:", await pg.locator("#quote-age").inner_text())
        print("cards:", await pg.locator("#signals-grid > div").count())

        # live price check: first card price should match quotes.json
        raw = json.load(open("data/quotes.json", encoding="utf-8"))
        first_ticker = await pg.locator("#signals-grid > div").first.get_attribute("data-open")
        card_txt = await pg.locator("#signals-grid > div").first.inner_text()
        print("first card ticker:", first_ticker)
        print("card text head:", " | ".join(card_txt.split("\n")[:5]))
        q = raw["quotes"].get(first_ticker)
        if q:
            print("quotes.json price:", q["price"], "in card:", str(q["price"]) in card_txt)

        # open detail drawer
        await pg.locator("#signals-grid > div").first.click()
        await pg.wait_for_timeout(900)
        vis = await pg.locator("#detail").is_visible()
        print("detail visible:", vis)
        head = await pg.locator("#detail-head").inner_text()
        print("detail head:", " | ".join(head.split("\n")[:6]))
        body = await pg.locator("#detail-body").inner_text()
        print("factor cards:", await pg.locator("#detail-body .card").count())
        print("body mentions 'Why this is a':", "Why this is a" in body)
        print("body mentions analyst clause:", "No analyst ratings" in body)
        print("body sample:", " ".join(body.split("\n")[2:6])[:220])

        # verify no analyst language
        for bad in ["analyst", "price target", "consensus", "rating"]:
            if bad in body.lower():
                print(f"  !! contains '{bad}'")

        await pg.screenshot(path="d1.png", clip={"x":0,"y":0,"width":1480,"height":1150})
        await pg.locator("#detail-body").scroll_into_view_if_needed()
        await pg.wait_for_timeout(400)
        await pg.screenshot(path="d2.png", clip={"x":0,"y":0,"width":1480,"height":1150})

        # escape closes
        await pg.keyboard.press("Escape")
        await pg.wait_for_timeout(400)
        print("detail after Esc:", await pg.locator("#detail").is_visible())

        print("ERRORS:", errs[:6] if errs else "none")
        await b.close()

asyncio.run(main())
