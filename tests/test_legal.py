"""Information sur les cookies : lisible sans compte, liée depuis chaque page."""

from app.config import get_settings


def test_privacy_page_is_public_and_names_both_cookies(browser, monkeypatch):
    b = browser(verified=False)
    r = b.http.get("/confidentialite")
    assert r.status_code == 200
    assert "<code>sr_verif</code>" in r.text and "<code>srplus</code>" in r.text
    assert "30 jours" in r.text and f"{get_settings().session_days} jours" in r.text
    assert "dispensés de recueil du consentement" in r.text
    assert "aux officiers de la" in r.text and "Hébergement" not in r.text
    monkeypatch.setattr(get_settings(), "legal_contact", "contact@exemple.org")
    monkeypatch.setattr(get_settings(), "legal_host", "Hébergeur Exemple")
    page = b.http.get("/confidentialite").text
    assert "contact@exemple.org" in page and "Hébergeur Exemple" in page and "aux officiers de la" not in page


def test_every_page_links_to_it_and_robots_may_read_it(browser, world):
    anonymous = browser(verified=False).http
    for page in (anonymous.get("/").text, world.admin.get("/raids").text):
        assert 'href="/confidentialite"' in page and 'href="https://lerefuge.raukorim.fr"' in page
    assert "Allow: /confidentialite$" in anonymous.get("/robots.txt").text


def test_foreverdb_proof_is_published_only_when_configured(browser, monkeypatch):
    anonymous = browser(verified=False).http
    assert anonymous.get("/.well-known/foreverdb.txt").status_code == 404
    assert "foreverdb-verify" not in anonymous.get("/").text
    monkeypatch.setattr(get_settings(), "foreverdb_developer_id", "dev-0450")
    proof = anonymous.get("/.well-known/foreverdb.txt")
    assert proof.status_code == 200 and proof.text == "dev-0450" + chr(10)
    assert proof.headers["content-type"].startswith("text/plain")
    assert '<meta name="foreverdb-verify" content="dev-0450">' in anonymous.get("/").text
    monkeypatch.setattr(get_settings(), "foreverdb_developer_id", "<script>")
    assert anonymous.get("/.well-known/foreverdb.txt").status_code == 404
