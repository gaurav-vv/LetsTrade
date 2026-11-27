from datetime import date

from backend.data.providers import ipo

HTML = """<table><tr><th>Company</th><th>GMP*</th><th>Trend</th><th>Price Band</th><th>Est. Gain</th><th>Date</th></tr>
<tr><td>M.K.Sons Fine Jewels Upcoming</td><td>₹8</td><td>x</td><td>₹162</td><td>₹170 (4.94%)</td><td>28-30 Oct</td></tr></table>
<table><tr><th>Company</th><th>GMP*</th><th>Trend</th><th>Price Band</th><th>Est. Gain</th><th>Date</th></tr>
<tr><td>Antala Industries Open</td><td>₹-2</td><td>x</td><td>₹67</td><td>₹65</td><td>29-2 Nov</td></tr></table>"""


class FakeNSE:
    def get(self, path):
        if path.startswith("ipo-current"):
            return []
        if path.startswith("all-upcoming"):
            return [{"companyName": "M. K. Sons Fine Jewels Limited", "issueStartDate": "28-Oct-2026", "issueEndDate": "30-Oct-2026",
                     "issuePrice": "Rs.153 to Rs.162", "issueSize": "17000000", "series": "EQ", "symbol": "MKSONS"}]
        return [{"company": "Tonbo Imaging India Limited", "ipoStartDate": "15-OCT-2026", "ipoEndDate": "19-OCT-2026", "issuePrice": " 700",
                 "listingDate": "23-OCT-2026", "priceRange": "Rs.665 to Rs.700", "securityType": "EQ", "symbol": "TONBO"}]


def test_parse_gmp_tables_and_boards():
    g = ipo.parse_gmp(HTML)
    assert g[0]["name"] == "M.K.Sons Fine Jewels" and g[0]["gmp"] == 8 and g[0]["board"] == "Mainboard" and g[0]["status_hint"] == "Upcoming"
    assert g[1]["board"] == "SME" and g[1]["gmp"] == -2


def test_list_and_merge():
    items = ipo.list_ipos(FakeNSE(), today=date(2026, 10, 25))
    by = {i["symbol"]: i for i in items}
    assert by["MKSONS"]["status"] == "upcoming" and by["MKSONS"]["price_hi"] == 162
    assert by["TONBO"]["status"] == "listed" and by["TONBO"]["listing"] == "2026-10-23"
    ipo.merge_gmp(items, ipo.parse_gmp(HTML))
    assert by["MKSONS"]["gmp"] == 8 and by["MKSONS"]["est_listing"] == 170


def test_allotment_links_pick_registrar():
    links = ipo.allotment_links("Bigshare Services Private Limited")
    assert "bigshare" in links[0]["url"] and any("bseindia" in x["url"] for x in links)
    assert ipo.allotment_links("")[0]["url"] == ipo.BSE_ALLOTMENT
