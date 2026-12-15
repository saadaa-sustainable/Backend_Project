"""Load the discontinue list into public.sku_discontinue and re-tag daily_doq.

The list is the merchandising team's sheet, saved as CSV with these
columns (any order, extra columns ignored):

    Discontinue Type   'Product Discontinue' or 'Color Discontinue'
    PRODUCT CODE       master SKU, e.g. SDASP
    Varient Code       colour SKU, e.g. SDASPLI
    Primary Reason for Discontinue, Secondary Reason for Discontinue
    Final Approval of AK / MT    TRUE / FALSE

The CSV REPLACES the table: a SKU dropped from the sheet loses its tag.
The sheet itself stays out of this repo (it is public) -- keep it under
exports/, which is ignored.

Usage:
    ./.venv/bin/python scripts/load_sku_discontinue.py exports/sku_discontinue.csv
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.dbq import connect  # noqa: E402
from scripts.refresh_daily_doq import DDL, TAG  # noqa: E402

TYPES = {"Product Discontinue", "Color Discontinue"}


def read(path: str) -> list[tuple]:
    rows: dict[str, tuple] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
            kind, code, product = r.get("Discontinue Type", ""), r.get("Varient Code", ""), r.get("PRODUCT CODE", "")
            if not code:
                continue  # the sheet's blank filler rows
            if kind not in TYPES or not product or not code.startswith(product):
                raise SystemExit(f"bad row: type={kind!r} product={product!r} variant={code!r}")
            reason = " · ".join(x for x in (r.get("Primary Reason for Discontinue"), r.get("Secondary Reason for Discontinue")) if x)
            rows[code] = (code, product, kind, reason or None, r.get("Final Approval of AK / MT", "").upper() == "TRUE")
    return list(rows.values())


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    rows = read(sys.argv[1])
    assert rows, "no rows in the file -- refusing to empty the table"
    with connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(DDL)
        cur.execute("TRUNCATE public.sku_discontinue")
        psycopg2.extras.execute_values(
            cur, "INSERT INTO public.sku_discontinue (variant_code, product_code, discontinue_type, reason, approved) VALUES %s", rows)
        cur.execute(TAG)
        cur.execute("SELECT discontinue_type, discontinue_approved, COUNT(*), COUNT(DISTINCT colour_sku), COUNT(DISTINCT master_sku) "
                    "FROM public.daily_doq WHERE discontinue_type IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2")
        tagged = cur.fetchall()
        conn.commit()
    print(f"sku_discontinue: {len(rows)} colour SKUs loaded")
    for kind, ok, n, colours, masters in tagged:
        print(f"  daily_doq tagged {kind} (approved={ok}): {n} variants, {colours} colours, {masters} products")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
