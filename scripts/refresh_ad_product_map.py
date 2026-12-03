"""Rebuild ad_product_map: the product each Meta ad sells, from its name.

    1. asset    the ad's asset (ad_asset_map) has ONE product in
                asset_product_map
    2. ad_name  the ad name holds ONE catalogue product code
    3. manual   ad_product_tag, only for ads 1 and 2 could not place
    else untagged, with the reason: nothing in the name, or several
    products (an asset or a name naming several is never split).

CPIS gives a placed ad's whole spend to its product; an untagged ad
keeps the landing-page rule. See product_for_ad in
app/services/gold/cpis.py.

asset_product_map is seeded here from the graphic register's own
product column, and never over a row loaded from a reference file.

Usage:
    .venv/bin/python scripts/refresh_ad_product_map.py                    # rebuild
    .venv/bin/python scripts/refresh_ad_product_map.py --assets ref.csv   # asset code, product code(s)
    .venv/bin/python scripts/refresh_ad_product_map.py --tags tags.csv    # ad id, product code
Both files: the first two columns are read, a header row is skipped, and
a rebuild follows the load.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.gold.cpis import AD_PRODUCT_DDL, product_codes, product_for_ad  # noqa: E402
from scripts.dbq import connect  # noqa: E402

CATALOGUE_SQL = "SELECT master_sku FROM cpis_sku_context UNION SELECT master_sku FROM sku_page_map"


def read_pairs(path: str, catalogue: set[str]) -> list[tuple[str, str]]:
    """(code, product) pairs from a CSV's first two columns. A product
    cell may list several codes; anything not in the catalogue is dropped
    and counted, so a typo never becomes a product."""
    pairs, unknown = [], Counter()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.reader(fh):
            if len(row) < 2 or not row[0].strip():
                continue
            for code in re.split(r"[^A-Za-z0-9]+", row[1].upper()):
                if code in catalogue:
                    pairs.append((row[0].strip(), code))
                elif code:
                    unknown[code] += 1
    if unknown:
        print(f"  not product codes, ignored: {dict(unknown.most_common(8))}")
    return pairs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--assets", help="CSV: asset code, product code(s)")
    ap.add_argument("--tags", help="CSV: ad id, product code")
    args = ap.parse_args()

    with connect(autocommit=False, statement_timeout="600s") as conn, conn.cursor() as cur:
        cur.execute(AD_PRODUCT_DDL)
        cur.execute(CATALOGUE_SQL)
        catalogue = {r[0] for r in cur.fetchall()}

        if args.assets:
            pairs = read_pairs(args.assets, catalogue)
            # A reference replaces whatever was known about its assets.
            cur.execute("DELETE FROM asset_product_map WHERE upper(asset_id) = ANY(%s)",
                        ([a.upper() for a, _ in pairs],))
            psycopg2.extras.execute_values(cur, """
                INSERT INTO asset_product_map (asset_id, master_sku, source)
                VALUES %s ON CONFLICT DO NOTHING""", [(a, s, "reference") for a, s in pairs])
            print(f"  asset reference: {len(pairs)} asset-product rows loaded")
        if args.tags:
            tags = dict(read_pairs(args.tags, catalogue))
            psycopg2.extras.execute_values(cur, """
                INSERT INTO ad_product_tag (ad_id, master_sku) VALUES %s
                ON CONFLICT (ad_id) DO UPDATE SET master_sku = EXCLUDED.master_sku, tagged_at = now()
            """, list(tags.items()))
            print(f"  manual tags: {len(tags)} ads tagged")

        # Seed from the graphic register where its product is one code.
        cur.execute("""
            INSERT INTO asset_product_map (asset_id, master_sku, source)
            SELECT g.requisition_id, upper(btrim(g.product)), 'graphic_register'
              FROM content_graphic_register g
             WHERE upper(btrim(g.product)) = ANY(%s)
               AND NOT EXISTS (SELECT 1 FROM asset_product_map a
                                WHERE upper(a.asset_id) = upper(g.requisition_id))
            ON CONFLICT DO NOTHING""", (sorted(catalogue),))

        cur.execute("SELECT upper(asset_id), master_sku FROM asset_product_map")
        asset_products: dict[str, set[str]] = defaultdict(set)
        for asset, sku in cur.fetchall():
            asset_products[asset].add(sku)
        cur.execute("SELECT ad_id, master_sku FROM ad_product_tag")
        tags = dict(cur.fetchall())
        cur.execute("""SELECT al.ad_id, al.ad_name, am.asset_id
                         FROM ad_lifecycle al LEFT JOIN ad_asset_map am USING (ad_id)""")
        rows, routes = [], Counter()
        for ad_id, name, asset in cur.fetchall():
            sku, route, reason = product_for_ad(
                asset_products.get((asset or "").upper()), product_codes(name, catalogue), tags.get(ad_id))
            rows.append((ad_id, sku, route, reason, asset))
            routes[route] += 1

        cur.execute("TRUNCATE ad_product_map")
        psycopg2.extras.execute_values(cur, """
            INSERT INTO ad_product_map (ad_id, master_sku, route, reason, asset_id) VALUES %s
        """, rows, page_size=2000)
        conn.commit()
    print(f"ad_product_map: {len(rows):,} ads -- " + ", ".join(f"{k} {v:,}" for k, v in routes.most_common()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
