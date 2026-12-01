import xml.etree.ElementTree as ET


def test_qr_svg_is_standalone_renderable(client):
    r = client.get("/qr/drone/demo-5in.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    root = ET.fromstring(r.content)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"   # namespace present -> <img> renders
    assert root.get("width") and root.get("height")
