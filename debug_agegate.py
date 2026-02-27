import time
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup
import re

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"

def detect_last_page(html):
    soup = BeautifulSoup(html, "lxml")
    max_page = 0
    for tag in soup.find_all("a", href=True):
        m = re.search(r"[?&]page=(\d+)", tag["href"])
        if m:
            max_page = max(max_page, int(m.group(1)))
    return max_page

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=False)
    ctx = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 720})
    bpage = ctx.new_page()

    # Auth
    bpage.goto("https://www.justice.gov/epstein/files/DataSet%201/EFTA00000001.pdf",
               wait_until="domcontentloaded", timeout=30000)
    robot_btn = bpage.locator("input[value='I am not a robot']")
    if robot_btn.count() > 0:
        robot_btn.click()
        try:
            bpage.wait_for_url("**/age-verify**", timeout=8000)
        except Exception:
            pass
    try:
        yes = bpage.get_by_role("link", name="Yes").or_(
              bpage.get_by_role("button", name="Yes"))
        yes.first.click(timeout=6000)
        bpage.wait_for_load_state("domcontentloaded", timeout=10000)
        time.sleep(2)
    except Exception:
        pass
    print("Auth done. Cookies:", [c["name"] for c in ctx.cookies()])

    api = ctx.request
    headers = {
        "Referer": "https://www.justice.gov/epstein/doj-disclosures",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
    }

    for ds in [1, 2, 3, 4, 5]:
        url = f"https://www.justice.gov/epstein/doj-disclosures/data-set-{ds}-files?page=0"
        resp = api.get(url, timeout=30000, headers=headers)
        html = resp.text()
        last = detect_last_page(html)
        pdfs = [a["href"] for a in BeautifulSoup(html, "lxml").find_all("a", href=True)
                if a["href"].endswith(".pdf")]
        print(f"DS{ds}: status={resp.status}, pages=0-{last} ({last+1} total), pdfs_on_p0={len(pdfs)}")
        time.sleep(2)

    browser.close()
