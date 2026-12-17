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
from .i18n import Labels, t

USER_AGENT = "lootwarden/1.0 (outil de guilde ; https://github.com/raukorim-bot/lootwarden)"
DISCORD_API = "https://discord.com/api/v10"
BLIZZARD_CLASS_IDS = {1: "warrior", 2: "paladin", 3: "hunter", 4: "rogue", 5: "priest", 7: "shaman",
                      8: "mage", 9: "warlock", 11: "druid"}


class ExternalError(Exception):
    pass


class UnknownReference(ExternalError):
    """ForeverDB répond, mais ne connaît pas ce numéro."""


class UnknownInstance(ExternalError):
    """ForeverDB ne connaît pas (encore) cette instance : pas une panne, on réessaiera."""


def _client(**kwargs) -> httpx.Client:
    return httpx.Client(timeout=15, headers={"User-Agent": USER_AGENT}, **kwargs)


# ---------- Discord ----------

def discord_authorize_url(state: str) -> str:
    s = get_settings()
    query = urlencode({
        "client_id": s.discord_client_id,
        "redirect_uri": s.public_url.rstrip("/") + "/auth/callback",
        "response_type": "code",
        "scope": t("identify guilds.members.read") if s.discord_guild_id else "identify",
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
            raise ExternalError(t("Discord a refusé la connexion."))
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
        raise ExternalError(t("Battle.net a refusé les identifiants de l'application."))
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
            raise ExternalError(t("Battle.net a répondu {status_code}.", status_code=r.status_code))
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
    name = _first(merged, "name", "itemName", "title", "nameEn")
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return None
    if not name:
        return None
    chance = _first(merged, "dropChancePercent", "chance", "dropChance", "drop_chance", "rate")
    quality = _first(merged, "qualityId", "quality", "rarity", default=4)
    source = str(merged.get("source") or "")
    icon = _first(merged, "icon", "iconUrl", "icon_url", default="")
    slot = _first(merged, "slot", "slotName", "inventoryType", "inventory_type", default="")
    slot = slot.get("name", "") if isinstance(slot, dict) else slot
    return {
        "id": item_id, "name": str(name), "boss": boss or str(_first(merged, "boss", "bossName", default="")),
        "quality": int(quality) if str(quality).isdigit() and int(quality) <= 5 else 4,
        "icon": str(icon), "slot": slot_label(None, slot) or str(slot),
        # « seen » : vu dans Forever ; « classic » ou « clue » : repris de Classic ou du client, non confirmé.
        "source": source if source in ("seen", "classic", "clue") else "seen",
        "classes": parse_classes(_first(merged, "classes", "allowableClasses", "requiredClasses", "classRestriction")),
        "chance": float(chance) if isinstance(chance, (int, float)) else None,
    }


TRASH = "Hors boss"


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
    flat = _first(data, "items", "drops", default=[])
    if not flat and isinstance(data.get("loot"), list):
        flat = data["loot"]
    for raw in flat or []:
        if isinstance(raw, dict) and (item := _item_from(raw, "")):
            items.append(item)
    for raw in data.get("trashLoot") or []:  # créatures de l'instance, hors boss
        if isinstance(raw, dict) and (item := _item_from(raw, t(TRASH))):
            items.append(item)
    return items


# Emplacements d'équipement : identifiant du jeu (inventoryTypeId) ou libellé anglais -> libellé affiché.
SLOTS = Labels({1: "Tête", 2: "Cou", 3: "Épaules", 4: "Chemise", 5: "Torse", 6: "Taille", 7: "Jambes", 8: "Pieds", 9: "Poignets",
         10: "Mains", 11: "Doigt", 12: "Bijou", 13: "Arme à une main", 14: "Bouclier", 15: "À distance", 16: "Dos",
         17: "Arme à deux mains", 19: "Tabard", 20: "Torse", 21: "Main droite", 22: "Main gauche",
         23: "Tenu en main gauche", 25: "Arme de jet", 26: "À distance", 28: "Relique"})
_SLOT_WORDS = {"head": 1, "neck": 2, "shoulder": 3, "shoulders": 3, "shirt": 4, "chest": 5, "waist": 6, "legs": 7,
               "feet": 8, "wrist": 9, "wrists": 9, "hands": 10, "finger": 11, "trinket": 12, "one-hand": 13,
               "shield": 14, "ranged": 15, "back": 16, "two-hand": 17, "tabard": 19, "robe": 20, "main hand": 21,
               "off hand": 22, "held in off-hand": 23, "thrown": 25, "relic": 28}


def slot_label(type_id, text: str = "") -> str:
    if isinstance(type_id, int) and type_id in SLOTS:
        return SLOTS[type_id]
    return SLOTS.get(_SLOT_WORDS.get(str(text or "").strip().lower(), 0), "")


def _foreverdb_get(path: str, params: dict | None = None) -> dict:
    """Un appel à l'API ForeverDB. Lève ExternalError avec un message lisible par un officier."""
    s = get_settings()
    if not s.foreverdb_api_key:
        raise ExternalError(t("Clé ForeverDB absente (FOREVERDB_API_KEY)."))
    query = dict(params or {})
    if s.foreverdb_lang:
        query["lang"] = s.foreverdb_lang
    with _client() as http:
        r = http.get(f"{s.foreverdb_base_url.rstrip('/')}{path}", params=query, headers={"X-API-Key": s.foreverdb_api_key})
    if r.status_code == 404:
        raise UnknownReference(t("ForeverDB ne connaît pas cette référence."))
    if r.status_code in (401, 403):
        raise ExternalError(t("ForeverDB refuse la clé (révoquée, ou site non vérifié)."))
    if r.status_code == 402:
        raise ExternalError(t("Quota gratuit ForeverDB dépassé pour aujourd'hui."))
    if r.status_code == 429:
        raise ExternalError(t("Quota ForeverDB atteint, nouvelle tentative au prochain passage."))
    if r.status_code != 200:
        raise ExternalError(t("ForeverDB a répondu {status_code}.", status_code=r.status_code))
    return r.json()


def _squash(text: str) -> str:
    """« Onyxia's Lair » et « onyxias-lair » se comparent sans ponctuation."""
    return re.sub(r"[^a-z0-9]", "", fold(text))


def _same_place(wanted: str, name: str) -> bool:
    """« barrow-deeps » désigne aussi « The Barrow Deeps » : l'article de tête ne compte pas."""
    def bare(text: str) -> str:
        return _squash(re.sub(r"^\s*the\s+", "", fold(text)))
    return bool(bare(name)) and bare(wanted) == bare(name)


def foreverdb_find_instance(name: str) -> dict | None:
    """Cherche une instance par son nom dans la liste de ForeverDB (les instances y portent un numéro)."""
    if not _squash(name):
        return None
    wanted = name.replace("-", " ").replace("_", " ")
    offset = 0
    for _ in range(5):
        payload = _foreverdb_get("/dungeons", {"limit": 100, "offset": offset})
        rows = payload.get("data") or []
        for row in rows:
            if isinstance(row, dict) and any(_same_place(wanted, str(row.get(key) or "")) for key in ("name", "nameEn")):
                return row
        offset += len(rows)
        if not rows or offset >= int((payload.get("meta") or {}).get("total") or 0):
            break
    return None


def foreverdb_dungeon(ref: str) -> dict:
    """Fiche d'une instance : numéro, nom, boss, objets publiés et compteurs de butin.

    `ref` est le numéro de l'instance chez ForeverDB, ou à défaut son nom (résolu par la liste des instances).
    Le butin complet (par boss, plus les créatures de l'instance) vient avec `loot=full`.
    """
    ref = ref.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref):
        raise ExternalError(t("Référence d'instance invalide (lettres, chiffres et tirets seulement)."))
    if not ref.isdigit():
        found = foreverdb_find_instance(ref)
        if not found:
            raise UnknownInstance(t("ForeverDB ne connaît pas encore l'instance « {ref} ».", ref=ref))
        ref = str(found["id"])
    payload = _foreverdb_get(f"/dungeons/{ref}", {"loot": "full"})
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise ExternalError(t("Réponse de ForeverDB illisible."))
    bosses = []
    for boss in data.get("bosses") or []:
        name = boss if isinstance(boss, str) else str(_first(boss, "name", "title", default="")) if isinstance(boss, dict) else ""
        if name and name not in bosses:
            bosses.append(name)
    counts = data.get("loot") if isinstance(data.get("loot"), dict) else {}
    return {
        "id": str(data.get("id") or ref), "name": str(data.get("name") or ""), "bosses": bosses,
        "items": parse_foreverdb_dungeon(payload),
        "seen": int(counts.get("seenInForever") or 0), "classic": int(counts.get("classicOnly") or 0),
    }


def item_summary(data: dict) -> dict:
    quality = data.get("qualityId")
    return {
        "id": int(data["id"]), "name": str(data.get("name") or ""),
        "quality": quality if isinstance(quality, int) and 0 <= quality <= 5 else None,
        "slot": slot_label(data.get("inventoryTypeId"), data.get("inventoryType") or data.get("slot") or ""),
        "icon": str(data.get("icon") or ""), "hidden": bool(data.get("hidden")),
    }


def foreverdb_item_data(item_id: int) -> dict:
    """La fiche complète d'un objet, telle que ForeverDB la publie."""
    data = _foreverdb_get(f"/items/{int(item_id)}").get("data")
    if not isinstance(data, dict) or "id" not in data:
        raise ExternalError(t("Réponse de ForeverDB illisible."))
    return data


def foreverdb_item(item_id: int) -> dict:
    """Nom, qualité, emplacement et icône d'un objet. Un objet encore caché par le jeu n'a pas de nom."""
    return item_summary(foreverdb_item_data(item_id))


def foreverdb_search(query: str, limit: int = 12) -> list[dict]:
    """Objets dont le nom contient `query` (dans la langue réglée, ou en anglais)."""
    rows = _foreverdb_get("/items", {"q": query.strip()[:60], "limit": max(1, min(limit, 25))}).get("data") or []
    return [item_summary(row) for row in rows if isinstance(row, dict) and "id" in row]
