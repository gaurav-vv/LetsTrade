import httpx

from backend.data.logos import fetch_logos

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 200


def test_fetch_logos_wikidata_then_website(tmp_path):
    csv = tmp_path / "c.csv"
    csv.write_text("Company Name,Industry,Symbol,Series,ISIN Code\nA Ltd,X,AAA,EQ,INE1\nB Ltd,X,BBB,EQ,INE2\n"
                   "C Ltd,X,CCC,EQ,INE3\nD Ltd,X,DDD,EQ,INE4\n", encoding="utf-8")
    out = tmp_path / "logos"
    out.mkdir()
    (out / "DDD.svg").write_text("<svg/>")  # user-provided file is kept

    def handler(req: httpx.Request):
        u = str(req.url)
        if "sparql" in u:
            return httpx.Response(200, json={"results": {"bindings": [
                {"isin": {"value": "INE1"}, "logo": {"value": "http://commons.wikimedia.org/wiki/Special:FilePath/A%20logo.svg"}},
                {"isin": {"value": "INE2"}, "site": {"value": "https://b.example/"}}]}})
        if "commons.wikimedia.org" in u:
            return httpx.Response(200, content=PNG)
        if u == "https://b.example/favicon.ico":
            return httpx.Response(200, content=b"\x00\x00\x01\x00" + b"0" * 200)
        return httpx.Response(404, content=b"<html>not found</html>")

    stats = fetch_logos(csv, out, client=httpx.Client(transport=httpx.MockTransport(handler)), pause_s=0, name_search=False)
    assert stats == {"existing": 1, "wikidata": 1, "website": 1, "missing": 1}
    assert (out / "AAA.png").read_bytes() == PNG and (out / "BBB.ico").exists() and (out / "DDD.svg").read_text() == "<svg/>"
