"""Landing links for ads that are spending but have none on file.

The Ads Manager export (scripts/import_landing_urls_csv.py) is loaded by
hand, so an ad launched after the last export has no link until the next
one. CPIS places an ad's spend by its landing page, and an ad with no
link falls into the fallback share. This closes the gap every hour:

  1. the ad's creative, read from Meta (two passes -- see
     scripts/backfill_ad_landing_urls.py for why they cannot be one);
  2. for what is left (boosted posts, partnership ads), the link inside
     Meta's rendered ad preview. Needs Playwright; skipped where it is
     not installed.

Found links go into ad_landing_map and are never overwritten, so an
export loaded later still fills only what is missing. A link off the
store (a creator's Instagram profile) is stored too: it is the ad's real
destination, and storing it stops the ad being looked up every hour.

Usage:
    .venv/bin/python scripts/fill_ad_landing_map.py            # dry run
    .venv/bin/python scripts/fill_ad_landing_map.py --write
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.backfill_ad_landing_urls import (  # noqa: E402
    CREATIVE_FIELDS_A, CREATIVE_FIELDS_B, landing_url,
)
from scripts.dbq import connect  # noqa: E402

BATCH = 25
#: Ads with spend in the window and no link in either place CPIS looks.
WORK_SQL = """
SELECT i.ad_id
  FROM public.insights_daily_by_ad i
  LEFT JOIN public.ad_landing_map lm USING (ad_id)
  LEFT JOIN public.ad_media m USING (ad_id)
 WHERE i.day >= CURRENT_DATE - %(days)s AND i.spend > 0
   AND lm.ad_id IS NULL AND NULLIF(btrim(m.landing_page_url), '') IS NULL
 GROUP BY 1 ORDER BY SUM(i.spend) DESC
"""


async def creative_links(client: httpx.AsyncClient, base: str, token: str,
                         ads: list[str]) -> dict[str, str]:
    async def get(chunk: list[str], fields: str) -> dict:
        r = await client.get(base + "/", params={
            "access_token": token, "ids": ",".join(chunk), "fields": fields})
        if r.status_code == 200:
            return r.json()
        # One bad ad fails the whole batch: halve until it is alone.
        # shortcut: no rate-limit backoff, fine for tens of ads an hour;
        # add the Throttle from the backfill script if this ever runs wide.
        if len(chunk) == 1:
            return {}
        mid = len(chunk) // 2
        return {**await get(chunk[:mid], fields), **await get(chunk[mid:], fields)}

    creatives: dict[str, dict] = {}
    for fields in (CREATIVE_FIELDS_A, CREATIVE_FIELDS_B):
        for i in range(0, len(ads), BATCH):
            got = await get(ads[i:i + BATCH], f"creative{{{fields}}}")
            for ad, body in got.items():
                creatives.setdefault(ad, {}).update(body.get("creative") or {})
    return {ad: url for ad, c in creatives.items() if (url := landing_url(c)[0])}


async def preview_links(client: httpx.AsyncClient, base: str, token: str,
                        ads: list[str]) -> dict[str, str]:
    try:
        from playwright.async_api import async_playwright
        import scripts.backfill_landing_urls_from_preview as P
    except ImportError:
        print(f"  preview pass skipped (Playwright not installed): {len(ads)} ads left")
        return {}
    found: dict[str, str] = {}
    throttle = P.Throttle()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for ad in ads:
            src = await P.preview_src(client, throttle, token, base, ad)
            if not src:
                continue
            page = await browser.new_page()
            try:
                await page.goto(src, wait_until="networkidle", timeout=P.NAV_TIMEOUT)
                await page.wait_for_timeout(P.SETTLE_MS)
                hrefs = await page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
            except Exception:  # noqa: BLE001 -- one stuck preview must not end the run
                hrefs = []
            finally:
                await page.close()
            if url := P.destination(hrefs):
                found[ad] = url
        await browser.close()
    return found


async def find(ads: list[str], token: str, base: str) -> list[tuple[str, str, str]]:
    async with httpx.AsyncClient(timeout=90) as client:
        from_creative = await creative_links(client, base, token, ads)
        rest = [ad for ad in ads if ad not in from_creative]
        from_preview = await preview_links(client, base, token, rest) if rest else {}
    return ([(ad, url, "meta_creative") for ad, url in from_creative.items()]
            + [(ad, url, "ad_preview") for ad, url in from_preview.items()])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7, help="ads that spent in the last N days")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    token = os.environ.get("META_ACCESS_TOKEN")
    if not token:
        print("META_ACCESS_TOKEN is not set.", file=sys.stderr)
        return 1
    base = f"https://graph.facebook.com/{os.environ.get('META_API_VERSION', 'v21.0')}"

    with connect(statement_timeout="300s") as conn, conn.cursor() as cur:
        cur.execute(WORK_SQL, {"days": args.days})
        ads = [r[0] for r in cur.fetchall()]
    print(f"{len(ads)} spending ads have no landing link")
    if not ads:
        return 0
    rows = asyncio.run(find(ads, token, base))
    print(f"  found {len(rows)}: "
          f"{sum(r[2] == 'meta_creative' for r in rows)} from the creative, "
          f"{sum(r[2] == 'ad_preview' for r in rows)} from the preview; "
          f"{len(ads) - len(rows)} still without one")
    if not args.write:
        print("dry run: pass --write to apply")
        return 0
    if rows:
        import psycopg2.extras
        with connect(autocommit=False, statement_timeout="300s") as conn, conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO public.ad_landing_map (ad_id, landing_page_url, source)
                VALUES %s ON CONFLICT (ad_id) DO NOTHING
            """, rows)
            conn.commit()
    print(f"  wrote {len(rows)} links to ad_landing_map")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
