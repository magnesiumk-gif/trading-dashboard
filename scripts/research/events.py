"""
Macro event calendar parser: FOMC decision dates and CPI release dates.

Sources (public, no API key):
  * federalreserve.gov/monetarypolicy/fomccalendars.htm - one page lists every
    year's meeting dates. The decision lands on the last day of each meeting.
  * bls.gov/schedule/YYYY/MM_sched.htm - the BLS monthly release schedule.

Both parsers are defensive: if the page is unreachable or the layout changes,
the function returns an empty list and the caller surfaces "calendar
unavailable" instead of inventing dates.
"""

import logging
import re
from datetime import date
from typing import Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
TIMEOUT = 20

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}
MONTH_PAT = r"January|February|March|April|May|June|July|August|September|October|November|December"


def _text(html: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html)
    t = re.sub(r"&nbsp;", " ", t)
    t = re.sub(r"&amp;", "&", t)
    return re.sub(r"\s+", " ", t).strip()


def fetch_fomc_dates() -> List[str]:
    """Every FOMC decision date on the Fed's calendar page, ascending ISO."""
    try:
        r = requests.get(
            "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
            headers=HEADERS, timeout=TIMEOUT,
        )
        if r.status_code != 200:
            logger.warning(f"fomc page status {r.status_code}")
            return []
        txt = _text(r.text)
    except Exception as e:
        logger.warning(f"fomc fetch failed: {type(e).__name__}")
        return []

    out = set()
    # year blocks: "2026 FOMC Meetings ..." up to the next year header
    for m in re.finditer(r"(20\d\d)\s+FOMC\s+Meetings", txt):
        year = int(m.group(1))
        start = m.end()
        nxt = re.search(r"20\d\d\s+FOMC\s+Meetings", txt[start:])
        block = txt[start:start + (nxt.start() if nxt else 30000)]
        for mm in re.finditer(
            rf"({MONTH_PAT})\s+(\d{{1,2}})(?:\s*[-/]\s*(\d{{1,2}}))?\*?\s+Statement",
            block,
        ):
            mon = MONTHS[mm.group(1).lower()]
            end_day = int(mm.group(3) or mm.group(2))
            try:
                d = date(year, mon, end_day)
            except ValueError:
                continue
            out.add(d.isoformat())
    return sorted(out)


def _bls_month_dates(year: int, month: int) -> Dict[str, List[str]]:
    """CPI / PPI / Employment Situation dates from one BLS monthly schedule page."""
    result: Dict[str, List[str]] = {"cpi": [], "ppi": [], "jobs": []}
    url = f"https://www.bls.gov/schedule/{year}/{month:02d}_sched.htm"
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        if r.status_code != 200:
            return result
        html = r.text
    except Exception:
        return result

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
    for row in rows:
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
        for cell in cells:
            ctext = _text(cell).strip()
            m = re.match(r"^(\d{1,2})\b", ctext)
            if not m:
                continue
            day = int(m.group(1))
            try:
                d = date(year, month, day).isoformat()
            except ValueError:
                continue
            low = ctext.lower()
            if "consumer price index" in low:
                result["cpi"].append(d)
            if "producer price index" in low:
                result["ppi"].append(d)
            if "employment situation" in low:
                result["jobs"].append(d)
    return result


def fetch_cpi_dates(years: List[int]) -> List[str]:
    out = set()
    for y in years:
        for mo in range(1, 13):
            res = _bls_month_dates(y, mo)
            for d in res.get("cpi", []):
                out.add(d)
    return sorted(out)


def fetch_macro_events(years: List[int]) -> Dict:
    """FOMC decisions + CPI release dates for the requested calendar years."""
    fomc = fetch_fomc_dates()
    cpi = fetch_cpi_dates(years)
    years_int = set(years)
    fomc = [d for d in fomc if int(d[:4]) in years_int] if fomc else []
    return {
        "fomc": fomc,
        "cpi": cpi,
        "sources": ["federalreserve.gov/monetarypolicy/fomccalendars.htm",
                    "bls.gov/schedule"],
        "complete": bool(fomc) and bool(cpi),
    }
