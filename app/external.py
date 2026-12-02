"""Clients des services externes : Discord (connexion), Battle.net (personnages), ForeverDB (butin).

L'API Battle.net de WoW: Forever n'est pas documentée par Blizzard et la forme exacte des réponses de
ForeverDB ne l'est pas non plus : les lectures ci-dessous sont tolérantes et tout échec retombe sur la
saisie manuelle.
"""

import re
import time
import unicodedata
from urllib.parse import quote, urlencode

import httpx

from .config import get_settings

USER_AGENT = "raid-srplus/1.0 (outil de guilde ; https://github.com/raukorim-bot/raid-srplus)"
DISCORD_API = "https://discord.com/api/v10"
BLIZZARD_CLASS_IDS = {1: "warrior", 2: "paladin", 3: "hunter", 4: "rogue", 5: "priest", 7: "shaman",
                      8: "mage", 9: "warlock", 11: "druid"}


class ExternalError(Exception):
    pass


def _client(**kwargs) -> httpx.Client:
    return httpx.Client(timeout=15, headers={"User-Agent": USER_AGENT}, **kwargs)


# ---------- Discord ----------

def discord_authorize_url(state: str) -> str:
    s = get_settings()
    query = urlencode({
        "client_id": s.discord_client_id,
        "redirect_uri": s.public_url.rstrip("/") + "/auth/callback",
        "response_type": "code",
        "scope": "identify guilds.members.read" if s.discord_guild_id else "identify",
        "state": state,
        "prompt": "none",
    })
    return f"https://discord.com/oauth2/authorize?{query}"


def discord_identity(code: str) -> dict:
    """Échange le code contre l'identité : id, nom, avatar, rôles dans le serveur de la guilde."""
    s = get_settings()
    with _client() as http:
        token = http.post(f"{DISCORD_API}/oauth2/token", data={
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": s.public_url.rstrip("/") + "/auth/callback",
        }, auth=(s.discord_client_id, s.discord_client_secret))
        if token.status_code != 200:
            raise ExternalError("Discord a refusé la connexion.")
        headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
        me = http.get(f"{DISCORD_API}/users/@me", headers=headers).json()
        identity = {
            "id": str(me["id"]),
            "username": me.get("global_name") or me.get("username") or "Inconnu",
            "avatar": (f"https://cdn.discordapp.com/avatars/{me['id']}/{me['avatar']}.png?size=64"
                       if me.get("avatar") else ""),
            "roles": set(), "in_guild": True,
        }
        if s.discord_guild_id:
            member = http.get(f"{DISCORD_API}/users/@me/guilds/{s.discord_guild_id}/member", headers=headers)
            if member.status_code != 200:
                identity["in_guild"] = False
            else:
                data = member.json()
                identity["roles"] = {str(r) for r in data.get("roles", [])}
                identity["username"] = data.get("nick") or identity["username"]
        return identity


# ---------- Battle.net ----------

_blizzard_token: tuple[str, float] | None = None


def character_slug(name: str) -> str:
    """« Jean Dupont » ou « Jean-Dupont » -> « jean-dupont » (prénom-nom, minuscules)."""
    # Lettres et chiffres seulement : le nom part dans une adresse (armurerie), rien d'autre ne doit s'y glisser.
    return "-".join(p for p in re.split(r"[^\w]+", name.strip().lower().replace("_", " ")) if p)


def _blizzard_access_token(http: httpx.Client) -> str:
    global _blizzard_token
    if _blizzard_token and _blizzard_token[1] > time.time() + 60:
        return _blizzard_token[0]
    s = get_settings()
    r = http.post("https://oauth.battle.net/token", data={"grant_type": "client_credentials"},
                  auth=(s.blizzard_client_id, s.blizzard_client_secret))
    if r.status_code != 200:
        raise ExternalError("Battle.net a refusé les identifiants de l'application.")
    data = r.json()
    _blizzard_token = (data["access_token"], time.time() + data.get("expires_in", 3600))
    return _blizzard_token[0]


def blizzard_character(name: str) -> dict | None:
    """Fiche d'un personnage, ou None s'il est introuvable (niveau < 10, jamais déconnecté…)."""
    s = get_settings()
    if not s.blizzard_ready:
        return None
    with _client() as http:
        headers = {"Authorization": f"Bearer {_blizzard_access_token(http)}"}
        slug = quote(character_slug(name), safe="-")
        url = f"https://{s.blizzard_region}.api.blizzard.com/profile/wow/character/{slug}"
        r = http.get(url, params={"namespace": s.blizzard_namespace, "locale": s.blizzard_locale}, headers=headers)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ExternalError(f"Battle.net a répondu {r.status_code}.")
        data = r.json()
    class_id = (data.get("character_class") or {}).get("id")
    full_name = data.get("name") or name
    if data.get("surname") and data["surname"].lower() not in full_name.lower():
        full_name = f"{full_name}-{data['surname']}"
    return {
        "name": full_name,
        "wow_class": BLIZZARD_CLASS_IDS.get(class_id, ""),
        "level": int(data.get("level") or 0),
        "item_level": int(data.get("equipped_item_level") or data.get("average_item_level") or 0),
    }


# ---------- ForeverDB ----------

_CLASS_WORDS = {
    "warrior": "warrior", "guerrier": "warrior", "paladin": "paladin", "hunter": "hunter", "chasseur": "hunter",
    "rogue": "rogue", "voleur": "rogue", "priest": "priest", "pretre": "priest", "shaman": "shaman",
    "chaman": "shaman", "mage": "mage", "warlock": "warlock", "demoniste": "warlock", "druid": "druid",
    "druide": "druid",
}


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")


def slugify(text: str) -> str:
    """Nom court pour une adresse : minuscules sans accent, chiffres et tirets."""
    folded = fold(text.replace("œ", "oe").replace("Œ", "oe").replace("æ", "ae").replace("Æ", "ae"))
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")


def parse_classes(value) -> str:
    """Rend les clés de classe (séparées par des virgules) lues dans une liste ou un texte libre."""
    if not value:
        return ""
    parts = value if isinstance(value, list) else re.split(r"[,/;|]+", str(value))
    keys = []
    for part in parts:
        label = part.get("name", "") if isinstance(part, dict) else str(part)
        key = _CLASS_WORDS.get(fold(label).strip())
        if key and key not in keys:
            keys.append(key)
    return ",".join(keys)


def _first(d: dict, *keys, default=None):
    for key in keys:
        if d.get(key) not in (None, ""):
            return d[key]
    return default


def _item_from(raw: dict, boss: str) -> dict | None:
    inner = raw.get("item") if isinstance(raw.get("item"), dict) else {}
    merged = {**inner, **{k: v for k, v in raw.items() if k != "item"}}
    item_id = _first(merged, "itemId", "item_id", "id", "entry")
    name = _first(merged, "name", "itemName", "title")
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return None
    if not name:
        return None
    chance = _first(merged, "chance", "dropChance", "drop_chance", "rate")
    icon = _first(merged, "icon", "iconUrl", "icon_url", default="")
    slot = _first(merged, "slot", "slotName", "inventoryType", "inventory_type", default="")
    return {
        "id": item_id, "name": str(name), "boss": boss or str(_first(merged, "boss", "bossName", "source", default="")),
        "quality": int(_first(merged, "quality", "rarity", default=4)) if str(
            _first(merged, "quality", "rarity", default=4)).isdigit() else 4,
        "icon": str(icon), "slot": str(slot.get("name", "") if isinstance(slot, dict) else slot),
        "classes": parse_classes(_first(merged, "classes", "allowableClasses", "requiredClasses", "classRestriction")),
        "chance": float(chance) if isinstance(chance, (int, float)) else None,
    }


def parse_foreverdb_dungeon(payload: dict) -> list[dict]:
    """Extrait les objets (avec leur boss) d'une réponse /dungeons/{id}, quelle que soit sa forme proche."""
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return []
    items: list[dict] = []
    for boss in data.get("bosses") or data.get("encounters") or []:
        if not isinstance(boss, dict):
            continue
        boss_name = str(_first(boss, "name", "title", default=""))
        for raw in _first(boss, "loot", "items", "drops", default=[]) or []:
            if isinstance(raw, dict) and (item := _item_from(raw, boss_name)):
                items.append(item)
    for raw in _first(data, "loot", "items", "drops", "notableLoot", default=[]) or []:
        if isinstance(raw, dict) and (item := _item_from(raw, "")):
            items.append(item)
    return items


def foreverdb_dungeon(ref: str) -> list[dict]:
    s = get_settings()
    if not s.foreverdb_api_key:
        raise ExternalError("Clé ForeverDB absente (FOREVERDB_API_KEY).")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref):
        raise ExternalError("Référence d'instance invalide (lettres, chiffres et tirets seulement).")
    with _client() as http:
        r = http.get(f"{s.foreverdb_base_url.rstrip('/')}/dungeons/{ref}", headers={"X-API-Key": s.foreverdb_api_key})
    if r.status_code == 404:
        raise ExternalError(f"ForeverDB ne connaît pas l'instance « {ref} » (vérifier la référence).")
    if r.status_code == 429:
        raise ExternalError("Quota ForeverDB atteint, nouvelle tentative au prochain passage.")
    if r.status_code != 200:
        raise ExternalError(f"ForeverDB a répondu {r.status_code}.")
    payload = r.json()
    items = parse_foreverdb_dungeon(payload)
    if not items:
        data = payload.get("data", payload)
        keys = ", ".join(sorted(data)) if isinstance(data, dict) else type(data).__name__
        raise ExternalError(f"Aucun objet lu dans la réponse de ForeverDB (champs reçus : {keys}).")
    return items
