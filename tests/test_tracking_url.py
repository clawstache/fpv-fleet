from app.vault import tracking_url


def test_carriers():
    assert tracking_url("TBA312345678901").startswith("https://track.amazon.com/tracking/TBA")
    assert "ups.com" in tracking_url("1Z999AA10123456784")
    assert "usps.com" in tracking_url("9400 1000 0000 0000 0000 00")
    assert "fedex.com" in tracking_url("123456789012")
    assert tracking_url("") is None and tracking_url("whatever") is None


def test_inline_tracking_form(client):
    from app.vault import Vault
    ordered = [p for p in client.get("/api/parts?status=ordered").json()]
    pid = ordered[0]["id"]
    page = client.get(f"/parts/{pid}")
    assert 'name="tracking"' in page.text and "Save tracking" in page.text
    r = client.post(f"/parts/{pid}", data={"tracking": "TBA312345678901", "eta": "2026-12-01"}, follow_redirects=True)
    assert r.status_code == 200 and "track.amazon.com/tracking/TBA312345678901" in r.text and "2026-12-01" in r.text
    p = next(x for x in client.get("/api/parts").json() if x["id"] == pid)
    assert p["status"] == "ordered" and p["tracking"] == "TBA312345678901"
