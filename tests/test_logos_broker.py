from backend.data import logos


class _R:
    def __init__(self, code, content=b""):
        self.status_code, self.content, self.headers = code, content, {"content-type": "image/png"}


class _C:
    def __init__(self, ok_url):
        self.ok, self.seen = ok_url, []

    def get(self, url, **_):
        self.seen.append(url)
        return _R(200, b"\x89PNG" + b"0" * 1000) if self.ok in url else _R(404)


def test_broker_logo_tries_sources_in_order():
    c = _C("dhan.co")
    img = logos.broker_logo(c, "ABC", "INE000A01010")
    assert img and img.startswith(b"\x89PNG")
    assert "INE000A01010" in c.seen[0] and "ABC.webp" in c.seen[1] and "dhan" in c.seen[2]


def test_broker_logo_missing():
    assert logos.broker_logo(_C("nowhere"), "ABC", "") is None
