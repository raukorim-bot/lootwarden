"""Icônes de classe et de spécialisation pour l'annonce Discord.

Discord n'affiche une image dans un texte que sous forme d'émoji. Les icônes officielles sont lues sur le serveur
d'images de Blizzard au moment de la mise en place, puis téléversées comme émojis de l'application Discord de la
guilde : aucune image du jeu n'est stockée dans ce dépôt. Si ce serveur ne répond pas, une classe reçoit une
pastille à sa couleur, dessinée ici.
"""

import base64
import struct
import zlib

import httpx

RENDER = "https://render.worldofwarcraft.com/us/icons/56/{}.jpg"

CLASS_ICONS = {key: f"classicon_{key}" for key in
               ("warrior", "paladin", "hunter", "rogue", "priest", "shaman", "mage", "warlock", "druid")}
SPEC_ICONS = {
    ("warrior", "arms"): "ability_warrior_savageblow", ("warrior", "fury"): "ability_warrior_innerrage",
    ("warrior", "protection"): "ability_warrior_defensivestance",
    ("paladin", "holy"): "spell_holy_holybolt", ("paladin", "protection"): "spell_holy_devotionaura",
    ("paladin", "retribution"): "spell_holy_auraoflight",
    ("hunter", "beast"): "ability_hunter_beasttaming", ("hunter", "marksmanship"): "ability_marksmanship",
    ("hunter", "survival"): "ability_hunter_swiftstrike",
    ("rogue", "assassination"): "ability_rogue_eviscerate", ("rogue", "combat"): "ability_backstab",
    ("rogue", "subtlety"): "ability_stealth",
    ("priest", "discipline"): "spell_holy_wordfortitude", ("priest", "holy"): "spell_holy_guardianspirit",
    ("priest", "shadow"): "spell_shadow_shadowwordpain",
    ("shaman", "elemental"): "spell_nature_lightning", ("shaman", "enhancement"): "spell_nature_lightningshield",
    ("shaman", "restoration"): "spell_nature_magicimmunity",
    ("mage", "arcane"): "spell_holy_magicalsentry", ("mage", "fire"): "spell_fire_firebolt02",
    ("mage", "frost"): "spell_frost_frostbolt02",
    ("warlock", "affliction"): "spell_shadow_deathcoil", ("warlock", "demonology"): "spell_shadow_metamorphosis",
    ("warlock", "destruction"): "spell_shadow_rainoffire",
    ("druid", "balance"): "spell_nature_starfall", ("druid", "feral"): "ability_druid_catform",
    ("druid", "guardian"): "ability_racial_bearform", ("druid", "restoration"): "spell_nature_healingtouch",
}

# Les couleurs de classe du site (app.css), pour la pastille de repli.
COLORS = {"warrior": "c79c6e", "paladin": "f58cba", "hunter": "abd473", "rogue": "fff569", "priest": "ffffff",
          "shaman": "2f8fff", "mage": "69ccf0", "warlock": "a48ae0", "druid": "ff7d0a"}
SIZE = 64


def emoji_names() -> dict[str, str]:
    """Nom de chaque émoji -> icône officielle : `srp_c_mage`, `srp_s_mage_frost`…"""
    names = {f"srp_c_{key}": icon for key, icon in CLASS_ICONS.items()}
    names.update({f"srp_s_{cls}_{spec}": icon for (cls, spec), icon in SPEC_ICONS.items()})
    return names


def official(icon: str) -> str | None:
    """L'icône officielle, prête à téléverser (data URI), ou None si le serveur d'images ne la donne pas."""
    try:
        r = httpx.get(RENDER.format(icon), timeout=10)
    except httpx.HTTPError:
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > 200_000:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(r.content).decode()


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def disc(wow_class: str) -> str:
    """Pastille de repli : un disque à la couleur de la classe, liseré sombre, sur fond transparent (PNG, data URI)."""
    color = COLORS[wow_class]
    r, g, b = (int(color[i:i + 2], 16) for i in (0, 2, 4))
    centre, radius, rim = (SIZE - 1) / 2, SIZE / 2 - 4, 4
    rows = bytearray()
    for y in range(SIZE):
        rows.append(0)
        for x in range(SIZE):
            distance = ((x - centre) ** 2 + (y - centre) ** 2) ** 0.5
            alpha = max(0.0, min(1.0, radius - distance + 0.5))
            shade = 0.55 if distance > radius - rim else 1.0
            rows += bytes((int(r * shade), int(g * shade), int(b * shade), int(255 * alpha)))
    signature = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    image = signature + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(image).decode()
