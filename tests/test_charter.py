"""Charte de raid : lisible sans compte, écrite par les officiers dans l'administration."""

from sqlalchemy import select

from app import charter
from app.models import AuditLog


def test_the_charter_is_public_and_starts_with_the_guild_text(browser):
    anonymous = browser(verified=False).http
    r = anonymous.get("/charte")
    assert r.status_code == 200 and "<h1>Charte de raid</h1>" in r.text
    assert "<h2>🛡️ Charte de Raid &amp; Règles de Loot — <code>&lt;LeRefuge&gt;</code></h2>" in r.text
    assert "<h3>3. Règles de Loot : <code>MS &gt; OS (+1)</code></h3>" in r.text
    assert "<li><strong>21h00</strong> : Premier pull.</li>" in r.text
    assert "<em>(départ en bloc à 20h50 pour éviter les embuscades PvP)</em>" in r.text
    assert r.text.count("<li>") == 12 and "Modifier la charte" not in r.text
    assert 'href="/charte"' in anonymous.get("/").text  # liée depuis le pied de chaque page
    assert "Allow: /charte$" in anonymous.get("/robots.txt").text


def test_an_officer_edits_it_and_everyone_sees_the_new_text(world, browser, session):
    page = world.admin.get("/admin/charte").text
    assert "Charte de raid" in page and "**zéro drama**" in page  # le texte de départ, prêt à modifier
    assert world.admin.post("/admin/charte", {"text": "## Nouvelle charte\n\n* **Ponctualité** : 20h30"}).status_code == 200
    public = browser(verified=False).http.get("/charte").text
    assert "<h2>Nouvelle charte</h2>" in public and "<li><strong>Ponctualité</strong> : 20h30</li>" in public
    assert "zéro drama" not in public and "Mise à jour le" in public
    assert session.scalar(select(AuditLog).where(AuditLog.action == "charte.modification")) is not None
    assert "Dernière modification par" in world.admin.get("/admin/charte").text
    # Un texte vide est refusé : la charte reste en ligne.
    assert "ne peut pas être vide" in world.admin.post("/admin/charte", {"text": "  "}).text
    assert "Nouvelle charte" in browser(verified=False).http.get("/charte").text


def test_only_officers_may_edit_it(world, browser):
    member = world.players["Alice"]
    assert member.get("/admin/charte").status_code == 403
    assert member.post("/admin/charte", {"text": "## Piratée"}).status_code == 403
    assert "Piratée" not in member.get("/charte").text
    assert "Modifier la charte" not in member.get("/charte").text
    assert 'href="/admin/charte"' in world.admin.get("/charte").text


def test_html_in_the_text_is_shown_never_run():
    html = str(charter.render('<script>alert(1)</script>\n* [piège](javascript:alert(1)) et [site](https://exemple.org)'))
    assert "<script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert 'href="javascript' not in html and '<a href="https://exemple.org" rel="noopener" target="_blank">site</a>' in html


def test_markdown_details():
    html = str(charter.render("# Titre\nligne un\nligne deux\n\n- a *b* **c** `d*e*`\n  suite de a\n- f\n\nfin"))
    assert html.split("\n") == [
        "<h2>Titre</h2>",
        "<p>ligne un<br>ligne deux</p>",
        "<ul><li>a <em>b</em> <strong>c</strong> <code>d*e*</code> suite de a</li><li>f</li></ul>",
        "<p>fin</p>",
    ]
