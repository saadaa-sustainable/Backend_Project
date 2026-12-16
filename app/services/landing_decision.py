"""Which landing page a product's ads should go to: the page key and the decision.

The rules are the proposed v1 defaults of the "Meta landing page
performance by product code" brief (16 Dec 2026). They are constants
here so Growth can change a number in one place.
"""
from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit

#: A page needs this much evidence before it is compared at all.
MIN_LPV = 500
MIN_PURCHASES = 30
#: Share of the product's spend that must sit on known website pages.
MIN_COVERAGE = 0.95
#: The leader's CPA must be this much lower than the runner-up's ...
MIN_CPA_LEAD = 0.15
#: ... while keeping at least this share of the runner-up's ROAS.
MIN_ROAS_SHARE = 0.90

#: Query parameters that only track the click. Anything else can change
#: what the shopper sees (a filter, a variant, an offer) and is kept.
_TRACKING = ("utm_", "fbclid", "gclid", "gad_", "gbraid", "wbraid", "msclkid", "igshid", "mc_", "ref", "campaign_id", "ad_id", "adset_id")
_SITE = ("saadaa.in", "www.saadaa.in")


def page_key(url: str | None) -> str | None:
    """The canonical page a destination URL lands on, or None when it is not a page of the site.

    Tracking parameters and a trailing slash do not make a different page;
    a filter or variant parameter does.
    """
    if not url:
        return None
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or parts.netloc.lower() not in _SITE:
        return None
    keep = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                  if not any(k.lower() == t or k.lower().startswith(t) for t in _TRACKING))
    path = parts.path.rstrip("/") or "/"
    return path + ("?" + urlencode(keep) if keep else "")


def _cpa(p: dict) -> float | None:
    return p["spend"] / p["purchases"] if p["purchases"] else None


def _roas(p: dict) -> float | None:
    return p["value"] / p["spend"] if p["spend"] else None


def is_eligible(p: dict) -> bool:
    return (p["lpv"] or 0) >= MIN_LPV and (p["purchases"] or 0) >= MIN_PURCHASES and _cpa(p) is not None and bool(_roas(p))


def decide(pages: list[dict], coverage: float | None) -> dict:
    """The recommendation for one product.

    `pages`: one dict per page with spend, lpv, purchases, value and page.
    `coverage`: the share of the product's spend on known website pages.
    Returns status, page, runner_up, cpa_lead and a one-sentence reason.
    """
    out = {"status": "Insufficient data", "page": None, "runner_up": None, "cpa_lead": None}
    if not pages:
        return {**out, "reason": "None of this product's ads has a known website landing page in the period."}
    if coverage is None or coverage < MIN_COVERAGE:
        return {**out, "reason": f"Only {100 * (coverage or 0):.0f}% of this product's spend sits on a known page; "
                                 f"{100 * MIN_COVERAGE:.0f}% is needed before pages are compared."}
    eligible = sorted((p for p in pages if is_eligible(p)), key=_cpa)
    if len(pages) == 1:
        return {**out, "status": "One destination", "page": pages[0]["page"],
                "reason": "Every ad of this product goes to this one page, so there is nothing to compare it with."}
    if len(eligible) < 2:
        return {**out, "reason": f"{len(eligible)} of {len(pages)} pages reached {MIN_LPV} landing page views and "
                                 f"{MIN_PURCHASES} purchases; two are needed to compare."}
    leader, runner = eligible[0], eligible[1]
    lead = 1 - _cpa(leader) / _cpa(runner)
    out = {**out, "page": leader["page"], "runner_up": runner["page"], "cpa_lead": lead}
    if lead < MIN_CPA_LEAD:
        return {**out, "status": "No clear winner", "page": None,
                "reason": f"The best page's cost per purchase is only {100 * lead:.0f}% lower than the next; "
                          f"{100 * MIN_CPA_LEAD:.0f}% is needed to call it."}
    if _roas(leader) < MIN_ROAS_SHARE * _roas(runner):
        return {**out, "status": "No clear winner", "page": None,
                "reason": f"The cheapest page per purchase returns {_roas(leader):.2f}x against {_roas(runner):.2f}x for the next, "
                          f"below the {100 * MIN_ROAS_SHARE:.0f}% it must keep."}
    return {**out, "status": "Recommended",
            "reason": f"Cost per purchase is {100 * lead:.0f}% lower than the next page, at {_roas(leader):.2f}x ROAS "
                      f"against {_roas(runner):.2f}x."}
