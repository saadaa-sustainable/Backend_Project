"""Which product an ad sells: asset, then ad name, then a manual tag."""
from app.services.gold.cpis import key_products, product_codes, product_for_ad, spend_key

CATALOGUE = {"SMCP", "SDCP", "SDVPL", "SDPL"}


def test_product_codes_are_whole_words_from_the_catalogue():
    assert product_codes("CLP-SMCP+MU+NA+IHP+SMCP_USP_GAD-Jan-710", CATALOGUE) == ["SMCP"]
    assert product_codes("clp-sdvpl+mu+SDPL_VRP_916", CATALOGUE) == ["SDPL", "SDVPL"]
    # SDCPX is not SDCP, and words are not codes.
    assert product_codes("brand_cotton_pants_SDCPX_reel", CATALOGUE) == []
    assert product_codes(None, CATALOGUE) == []


def test_asset_beats_the_name_and_the_name_beats_a_tag():
    assert product_for_ad({"SDCP"}, ["SMCP"], "SDVPL") == ("SDCP", "asset", None)
    assert product_for_ad(None, ["SMCP"], "SDVPL") == ("SMCP", "ad_name", None)


def test_a_tag_is_only_used_when_nothing_else_places_the_ad():
    assert product_for_ad(None, [], "SDVPL") == ("SDVPL", "manual", None)
    assert product_for_ad(None, [], None) == (None, "untagged", "no asset or product code in the ad name")


def test_several_products_are_never_split_they_go_to_tagging():
    # An asset with several products goes to hand even if the name has one code.
    assert product_for_ad({"SDCP", "SMCP"}, ["SMCP"], None) == (None, "untagged", "asset has several products")
    assert product_for_ad(None, ["SDPL", "SDVPL"], None) == (None, "untagged", "ad name has several product codes")
    assert product_for_ad({"SDCP", "SMCP"}, [], "SDCP") == ("SDCP", "manual", None)


def test_a_placed_ad_pools_under_its_product_not_its_page():
    assert spend_key("sku:SMCP") == "sku:SMCP"
    assert spend_key("https://saadaa.in/collections/men-cotton-pant?x=1") == "/collections/men-cotton-pant"
    assert key_products({"/p": "SDCP"}, ["sku:SMCP", "/", None]) == {"/p": "SDCP", "sku:SMCP": "SMCP"}
