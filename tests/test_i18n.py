"""Traduction : le catalogue anglais est complet, et le site comme le bot parlent anglais quand LANGUAGE=en."""

import json
import re
import sys
from pathlib import Path

import pytest

from app import discord_bot, i18n, notify
from app.config import get_settings

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import i18n_check  # noqa: E402

PLACEHOLDER = re.compile(r"\{[^{}]*\}")
# Mots courants de l'interface française qui n'existent pas en anglais : un seul dans une page anglaise trahit un oubli.
FRENCH = re.compile(
    r"\b(les|des|une|est|sont|pas|vous|votre|vos|avec|dans|pour|sur|aucun|aucune|réserve|réserves|jeton|jetons|inscription|"
    r"inscrit|inscrits|butin|objet|objets|joueur|joueurs|raideur|verrouillé|verrouiller|terminé|personnage|personnages|"
    r"officier|officiers|absent du|ajouter|enregistrer|supprimer|modifier|retour|règles|charte|souhaits|bilan)\b", re.I)


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setattr(get_settings(), "language", "en")


def _templates() -> list[Path]:
    return sorted((ROOT / "app" / "templates").glob("*.html"))


# ---------- Le catalogue ----------

def test_every_text_of_the_templates_and_of_the_code_has_an_english_translation():
    english = i18n.catalog("en")
    wanted = set(i18n_check.python_msgids())
    for path in _templates():
        wanted |= set(i18n_check.msgids(path.read_text(encoding="utf-8")))
    missing = sorted(text for text in wanted if text not in english)
    assert missing == [], f"{len(missing)} texte(s) sans traduction anglaise, dont : {missing[:5]}"
    assert len(wanted) > 1000  # (garde-fou : l'extraction trouve bien les textes)


def test_no_visible_text_is_left_outside_the_translation_function():
    known = {"Le Refuge", "sr_verif", "srplus"}  # un nom propre et deux noms de cookie
    left = [(path.name, text) for path in _templates() for text in i18n_check.leftovers(path.read_text(encoding="utf-8"))
            if text not in known]
    assert left == []


def test_translations_keep_the_placeholders_of_their_source():
    for path in sorted((ROOT / "app" / "locales" / "en").glob("*.json")):
        for source, translation in json.loads(path.read_text(encoding="utf-8")).items():
            assert translation.strip(), (path.name, source)
            assert sorted(PLACEHOLDER.findall(source)) == sorted(PLACEHOLDER.findall(translation)), (path.name, source)
            assert source.count(chr(10)) >= translation.count(chr(10)) or "<" in source, (path.name, source)


def test_a_text_without_translation_falls_back_to_french(english):
    assert i18n.t("Ce texte n'existe dans aucun catalogue : {n}", n=3) == "Ce texte n'existe dans aucun catalogue : 3"
    assert i18n.t("Verrouillé") == "Locked" and str(i18n.th("Verrouillé")) == "Locked"


def test_french_is_the_default_and_an_unknown_language_falls_back_to_it(monkeypatch):
    assert i18n.language() == "fr" and i18n.t("Verrouillé") == "Verrouillé" and i18n.js_strings() == {}
    monkeypatch.setattr(get_settings(), "language", "xx")
    assert i18n.language() == "fr"


# ---------- Le site en anglais ----------

def _visible(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    html = re.sub(r'<tr><td class="muted small nowrap">.*?</tr>', " ", html, flags=re.S)  # journal : écrit avant la bascule
    html = re.sub(r"\sdata-i18n='[^']*'", " ", html)  # (le dictionnaire du script porte les textes français en clés)
    attributes = " ".join(m[1] for m in re.findall(r'\b(title|placeholder|aria-label|data-confirm|alt)="([^"]*)"', html))
    text = re.sub(r"<[^>]*>", " ", html) + " " + attributes
    text = re.sub(r"/[a-z/-]+", " ", text)                    # adresses citées dans une phrase (/charte)
    return re.sub(r"[a-z]+\.[a-z_]+", " ", text)          # codes du journal des officiers (butin.import)


def test_the_whole_site_speaks_english(world, english):
    first = world.new_raid("2026-01-07T21:00")
    for name in ("Alice", "Bob"):
        world.reserve(first, name, [1])
    world.finish(first, winners={"Alice": 1})
    pid = world.new_raid("2026-01-14T21:00")
    world.reserve(pid, "Alice", [3])
    officer = ["/", "/raids", f"/raids/{pid}", f"/raids/{first}", f"/raids/{first}/bilan", f"/raids/{pid}/direct?objet=1",
               f"/raids/{pid}/gargul", f"/raids/{pid}/import-gargul", f"/raids/{pid}/regles", f"/raids/{pid}?proposer=1",
               "/raids/nouveau", "/calendrier", "/absences", "/butin", "/butin/onyxias-lair", "/historique", "/moi",
               "/personnages", "/membres", "/admin", "/admin/tableau", "/admin/bonus?instance=onyxias-lair", "/admin/types",
               "/admin/types/1", "/admin/types/nouveau?depart=ms_os", "/admin/discord",
               "/charte", "/admin/charte", "/confidentialite"]
    player = ["/", "/raids", f"/raids/{pid}", f"/raids/{first}/bilan", "/calendrier", "/absences", "/butin/onyxias-lair",
              "/moi", "/personnages", "/charte"]
    french = []
    for who, client, urls in (("officer", world.admin, officer), ("player", world.players["Alice"], player)):
        for url in urls:
            page = client.get(url)
            assert page.status_code == 200, (who, url)
            text = _visible(page.text).replace("Repaire d'Onyxia", "")  # (instance semée en français avant la bascule)
            french += [(who, url, word) for word in sorted(set(m.group(0).lower() for m in FRENCH.finditer(text)))]
    assert french == []
    page = world.players["Alice"].get(f"/raids/{pid}").text
    assert '<html lang="en" data-i18n=' in page and "Sign-up" in page and "Loot table" in page
    assert "Mage" in page and "Melee DPS" in page  # les libellés de classe et de rôle suivent
    assert world.players["Alice"].get("/introuvable").status_code == 404


def test_messages_and_dates_are_english_too(world, english):
    pid = world.new_raid("2026-01-14T21:00")
    cid = world.char("Alice").id
    page = world.players["Alice"].post(f"/raids/{pid}/reserves", {"character_id": cid, "item_ids": [1]}).text
    assert not FRENCH.search(_visible(page).replace("Repaire d'Onyxia", ""))
    assert "Wed 14/01/2026 at 21:00" in page
    assert notify._when(world.raid(pid).starts_at) == "Wednesday 14/01 at 21:00"


# ---------- Le bot en anglais ----------

def test_bot_commands_are_declared_in_english_and_understood_back(english):
    declared = discord_bot.commands()
    assert [c["name"] for c in declared] == ["raids", "signup", "absent", "reserve", "my-reserves", "bonus", "manage", "help",
                                             "character"]
    signup = next(c for c in declared if c["name"] == "signup")
    assert [o["name"] for o in signup["options"]] == ["raid", "character", "role"]
    assert [c["name"] for c in signup["options"][2]["choices"]] == ["Tank", "Healer", "Melee DPS", "Ranged DPS"]
    assert not any(FRENCH.search(c["description"]) for c in declared)
    assert all(re.fullmatch(r"[a-z-]{1,32}", c["name"]) for c in declared)
    assert discord_bot.canonical("signup") == "inscription" and discord_bot.canonical("my-reserves") == "mes-reserves"
    assert discord_bot.canonical("item") == "objet" and discord_bot.canonical("raids") == "raids"


def test_bot_commands_keep_their_french_names_in_french():
    assert [c["name"] for c in discord_bot.commands()][:2] == ["raids", "inscription"]
    assert discord_bot.canonical("inscription") == "inscription"


def test_the_raid_announcement_is_english(world, english, monkeypatch):
    monkeypatch.setattr(discord_bot, "_icons", {})
    pid = world.new_raid("2026-01-14T21:00")
    world.reserve(pid, "Alice", [1])
    message = discord_bot.announcement(world.raid(pid))
    embed = message["embeds"][0]
    text = " ".join([embed["description"], embed["footer"]["text"]] + [f["name"] + " " + f["value"] for f in embed["fields"]]
                    + [b.get("label", "") for row in message["components"] for b in row["components"]])
    assert not FRENCH.search(text.replace("Repaire d'Onyxia", "")), text
    assert "Sign up" in text and "Mage" in text
