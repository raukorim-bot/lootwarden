"""Bot Discord : annonce de raid avec boutons, commandes, messages privés.

Le bot n'est pas un programme à part : Discord envoie chaque clic et chaque commande à `/discord/interactions`
(voir `routes_discord.py`), et ce module parle à Discord par son API HTTP avec le jeton du bot.
Sans DISCORD_BOT_TOKEN et DISCORD_PUBLIC_KEY, rien de tout cela n'est actif.
"""

import logging
import threading
import time
from datetime import timedelta

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select

from .config import get_settings
from .i18n import language, t
from .models import CLASSES, ROLES, Raid

log = logging.getLogger("srplus.bot")
API = "https://discord.com/api/v10"
GOLD = 0xD9A441
ROLE_ICONS = {"tank": "🛡️", "heal": "💚", "melee": "⚔️", "ranged": "🏹"}
STATUS_MARKS = {"confirmed": " 👍", "bench": " 🪑", "signed": ""}
BLANK = {"name": "​", "value": "​", "inline": True}  # case vide de la grille
EMBED_BUDGET = 5800  # Discord refuse un embed de plus de 6 000 caractères : marge pour son propre décompte
NAME_WIDTH = 14  # au-delà, un nom passe à la ligne dans une colonne d'un tiers de largeur
_publish_lock = threading.Lock()
_queued: set[int] = set()  # raids dont une mise à jour d'annonce attend déjà son tour
_queued_lock = threading.Lock()
trouble: dict = {}  # dernier refus de Discord sur une annonce : {"at", "status"} ; vide quand tout va bien
RETRY_PAUSES = (1.0, 3.0, 8.0)  # secondes entre deux essais quand Discord freine (429), tombe (5xx) ou ne répond pas


# ---------- État ----------

def ready() -> bool:
    """Le bot peut recevoir des commandes et des clics."""
    s = get_settings()
    return bool(s.discord_bot_token and s.discord_public_key and s.discord_client_id)


def can_announce() -> bool:
    """Le bot peut publier l'annonce d'un raid dans un salon."""
    return ready() and bool(channels())


# ---------- Salons d'annonce ----------

# Réglage du site (table `settings`) : {"ids": [salons cochés], "default": salon, "clean": [salons gardés propres]}
CHANNELS_KEY = "discord_channels"
VIEW_CHANNEL, SEND_MESSAGES, EMBED_LINKS, ADMINISTRATOR = 0x400, 0x800, 0x4000, 0x8
MANAGE_MESSAGES, READ_HISTORY = 0x2000, 0x10000
_channel_cache: dict = {}  # {"at", "directory", "labels"} : ce que Discord dit des salons, gardé dix minutes


def _stored() -> dict:
    from .db import session_factory
    from .models import Setting
    with session_factory()() as db:
        row = db.get(Setting, CHANNELS_KEY)
        return dict(row.value) if row and isinstance(row.value, dict) else {}


def channels() -> list[str]:
    """Les salons d'annonce : ceux cochés par un officier dans les réglages du site ; tant que rien n'y est coché,
    ceux de DISCORD_CHANNEL_ID."""
    picked = [str(i) for i in _stored().get("ids") or [] if str(i).isdigit()]
    return picked or get_settings().channel_ids


def default_channel() -> str:
    """Le salon par défaut : celui choisi dans les réglages s'il est toujours un salon d'annonce, sinon le premier.
    Vide si le bot n'a aucun salon."""
    stored = _stored()
    known = [str(i) for i in stored.get("ids") or [] if str(i).isdigit()] or get_settings().channel_ids
    chosen = stored.get("default")
    return chosen if chosen in known else known[0] if known else ""


def channel_of(raid: Raid | None) -> str:
    """Le salon d'un raid : celui choisi pour lui (ou celui où son annonce vit déjà), sinon le salon par défaut."""
    own = raid.discord_channel_id if raid is not None else None
    if own and (raid.discord_message_id or raid.discord_notes or own in channels()):
        return own
    return default_channel()


def discover() -> dict[str, dict] | None:
    """Les salons textuels du serveur de la guilde, lus chez Discord dans l'ordre où il les affiche :
    identifiant -> {"id", "name", "category", "ok", "can_clean"}. `can_clean` : il peut aussi y supprimer les messages
    des autres. `ok` : le bot peut y voir le salon, écrire et intégrer des liens
    (vrai aussi quand ses rôles n'ont pas pu être lus : le message de test tranchera). None si la liste est illisible
    (pas de DISCORD_GUILD_ID, bot absent du serveur, Discord muet)."""
    s = get_settings()
    guild, me = s.discord_guild_id, s.discord_client_id  # (l'identifiant du bot est celui de l'application)
    if not ready() or not guild:
        return None

    def read(path: str):
        r = api("GET", path)
        return r.json() if r is not None and r.status_code < 300 else None

    listed = read(f"/guilds/{guild}/channels")
    if not isinstance(listed, list):
        return None
    roles, member = read(f"/guilds/{guild}/roles"), read(f"/guilds/{guild}/members/{me}")
    known = isinstance(roles, list) and isinstance(member, dict)
    mine, base = set(), 0
    if known:
        mine = {str(r) for r in member.get("roles") or []}
        rights = {str(r.get("id")): int(r.get("permissions") or 0) for r in roles}
        base = rights.get(guild, 0)  # le rôle @everyone porte l'identifiant du serveur
        for role in mine:
            base |= rights.get(role, 0)
    needed = VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS
    categories = {str(c.get("id")): c for c in listed if c.get("type") == 4}
    found = []
    for c in listed:
        if c.get("type") not in (0, 5):  # salons textuels et salons d'annonces
            continue
        ok = can_clean = True
        if known and not base & ADMINISTRATOR:
            # Exceptions du salon, dans l'ordre de Discord : @everyone, puis les rôles du bot, puis le bot lui-même.
            rules = {str(o.get("id")): (int(o.get("allow") or 0), int(o.get("deny") or 0))
                     for o in c.get("permission_overwrites") or []}
            allow, deny = rules.get(guild, (0, 0))
            rights_here = base & ~deny | allow
            allow = deny = 0
            for role in mine:
                allow |= rules.get(role, (0, 0))[0]
                deny |= rules.get(role, (0, 0))[1]
            rights_here = rights_here & ~deny | allow
            allow, deny = rules.get(me, (0, 0))
            rights_here = rights_here & ~deny | allow
            ok = rights_here & needed == needed
            can_clean = ok and rights_here & (MANAGE_MESSAGES | READ_HISTORY) == MANAGE_MESSAGES | READ_HISTORY
        category = categories.get(str(c.get("parent_id")), {})
        found.append(((category.get("position", -1), c.get("position", 0)),
                      {"id": str(c.get("id")), "name": str(c.get("name") or ""), "category": str(category.get("name") or ""),
                       "ok": ok, "can_clean": can_clean}))
    return {one["id"]: one for _, one in sorted(found, key=lambda pair: pair[0])}


def directory(refresh: bool = False) -> dict[str, dict]:
    """`discover()`, gardé dix minutes. Vide quand la liste des salons n'a pas pu être lue."""
    if refresh or "directory" not in _channel_cache or time.time() - _channel_cache.get("at", 0) > 600:
        _channel_cache.clear()
        _channel_cache.update(at=time.time(), directory=discover() or {}, labels={})
    return _channel_cache["directory"]


def _lookup(channel_id: str) -> tuple[str, bool]:
    """Le nom d'un salon (« #raids ») et s'il est visible du bot. Un salon invisible garde son numéro."""
    listed = directory().get(channel_id)
    if listed:
        return f"#{listed['name']}", listed["ok"]
    labels = _channel_cache["labels"]
    if channel_id not in labels:  # hors de la liste du serveur (ou liste illisible) : on demande ce salon-là
        r = api("GET", f"/channels/{channel_id}")
        data = r.json() if r is not None and r.status_code < 300 else {}
        name = data.get("name") if isinstance(data, dict) else None
        labels[channel_id] = (f"#{name}", True) if name else (t("Salon {id} (invisible pour le bot)", id=channel_id), False)
    return labels[channel_id]


def channel_label(channel_id: str) -> str:
    return _lookup(channel_id)[0]


def channel_choices() -> dict[str, str]:
    """Les salons proposés à la création d'un raid : identifiant -> « #nom ». Vide s'il n'y a pas de choix à faire
    (un seul salon d'annonce, ou bot absent)."""
    ids = channels() if ready() else []
    return {one: channel_label(one) for one in ids} if len(ids) > 1 else {}


def channel_rows(refresh: bool = False) -> list[dict]:
    """Ce que la page des réglages propose de cocher : les salons du serveur où le bot peut écrire, et ceux déjà
    retenus (même devenus inaccessibles). Chaque ligne : {"id", "label", "category", "ok", "picked"}."""
    listed, picked = directory(refresh), channels()
    rows = [{"id": c["id"], "label": f"#{c['name']}", "category": c["category"], "ok": c["ok"], "picked": c["id"] in picked}
            for c in listed.values() if c["ok"] or c["id"] in picked]
    for one in picked:
        if one not in listed:
            label, ok = _lookup(one)
            rows.append({"id": one, "label": label, "category": "", "ok": ok, "picked": True})
    return rows


def save_channels(db, ids: list[str], default: str) -> list[str]:
    """Retient les salons d'annonce cochés et celui par défaut (sans valider la transaction). Seuls passent les
    salons du serveur où le bot peut écrire, et ceux déjà retenus ou déclarés dans DISCORD_CHANNEL_ID. Rend les salons retenus ;
    aucun = retour à DISCORD_CHANNEL_ID."""
    from .models import Setting
    allowed = [*(one for one, c in directory().items() if c["ok"]), *channels(), *get_settings().channel_ids]
    kept = [one for one in dict.fromkeys(allowed) if one in ids]
    row = db.get(Setting, CHANNELS_KEY)
    clean = [one for one in (row.value.get("clean") or [] if row else []) if one in kept]
    value = {"ids": kept, "default": default if default in kept else "", "clean": clean}
    if row:
        row.value = value
    else:
        db.add(Setting(key=CHANNELS_KEY, value=value))
    return kept


def clean_channels() -> list[str]:
    """Les salons d'annonce qu'un officier a demandé de garder propres (aucun par défaut)."""
    asked = _stored().get("clean") or []
    return [one for one in channels() if one in asked]


def clean_rows() -> list[dict]:
    """Ce que la page Discord propose de garder propre : les salons d'annonce, et si le bot en a le droit."""
    asked = clean_channels()
    return [{"id": one, "label": channel_label(one), "on": one in asked,
             "can_clean": directory().get(one, {}).get("can_clean", True)} for one in channels()]


def save_clean(db, ids: list[str]) -> list[str]:
    """Retient les salons à garder propres, parmi les salons d'annonce (sans valider la transaction)."""
    from .models import Setting
    kept = [one for one in channels() if one in ids]
    row = db.get(Setting, CHANNELS_KEY)
    if row:
        row.value = {**row.value, "clean": kept}
    else:
        db.add(Setting(key=CHANNELS_KEY, value={"ids": [], "default": "", "clean": kept}))
    return kept


def verify(signature: str, timestamp: str, body: bytes) -> bool:
    """Signature Ed25519 posée par Discord sur chaque interaction : sans elle, la requête est ignorée."""
    try:
        if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 600:
            return False
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(get_settings().discord_public_key))
        key.verify(bytes.fromhex(signature), timestamp.encode("ascii") + body)
        return True
    except (InvalidSignature, ValueError):
        return False


# ---------- API ----------

def api(method: str, path: str, payload: dict | list | None = None) -> httpx.Response | None:
    """Appel à l'API Discord avec le jeton du bot. None si Discord est injoignable."""
    try:
        r = httpx.request(method, API + path, json=payload, timeout=10,
                          headers={"Authorization": f"Bot {get_settings().discord_bot_token}"})
        if r.status_code >= 300:
            log.warning("Discord %s %s : réponse %s", method, path.split("?")[0], r.status_code)
        return r
    except httpx.HTTPError as exc:
        log.warning("Discord injoignable : %s", type(exc).__name__)
        return None


def later(function, *args) -> None:
    """Lance un appel à Discord sans faire attendre la requête en cours."""
    threading.Thread(target=_guarded, args=(function, *args), daemon=True).start()


def _guarded(function, *args) -> None:
    try:
        function(*args)
    except Exception:
        log.exception("tâche Discord")


def api_retry(method: str, path: str, payload: dict | list | None = None) -> httpx.Response | None:
    """Comme `api`, mais insiste quand l'échec est passager : limite de débit, panne de Discord, réseau.

    Réservé aux tâches de fond : l'attente peut durer plusieurs secondes."""
    r = api(method, path, payload)
    for pause in RETRY_PAUSES:
        if r is not None and r.status_code != 429 and r.status_code < 500:
            break
        if r is not None and r.status_code == 429:
            try:
                pause = max(pause, min(float(r.json().get("retry_after") or 0), 30.0))
            except (ValueError, TypeError, AttributeError):
                pass
        time.sleep(pause)
        r = api(method, path, payload)
    return r


def followup(token: str, content: str, components: list | None = None) -> None:
    """Remplace la réponse « en cours… » d'une commande différée (ou le message d'où vient un clic différé)."""
    try:
        httpx.patch(f"{API}/webhooks/{get_settings().discord_client_id}/{token}/messages/@original", timeout=10,
                    json={"content": content[:1900], "allowed_mentions": {"parse": []}, "components": components or []})
    except httpx.HTTPError as exc:
        log.warning("Discord injoignable : %s", type(exc).__name__)


# ---------- Réponses privées qui s'effacent ----------

PRIVATE_KEY = "discord_private"  # réglage du site (table `settings`) : {"vanish": bool}
VANISH_AFTER = 600  # secondes sans clic ; le jeton qui permet de supprimer ne vaut que quinze minutes
_vanishing: dict[str, tuple[float, str]] = {}  # interaction d'origine du message -> (échéance, dernier jeton)
_vanishing_lock = threading.Lock()
_vanishing_thread: list[threading.Thread] = []


def vanish_enabled() -> bool:
    """Vrai si les réponses privées du bot s'effacent seules (le cas tant qu'un officier ne l'a pas coupé)."""
    from .db import session_factory
    from .models import Setting
    with session_factory()() as db:
        row = db.get(Setting, PRIVATE_KEY)
        return bool(row.value.get("vanish", True)) if row and isinstance(row.value, dict) else True


def save_vanish(db, on: bool) -> None:
    """Active ou coupe l'effacement des réponses privées (sans valider la transaction)."""
    from .models import Setting
    row = db.get(Setting, PRIVATE_KEY)
    if row:
        row.value = {"vanish": on}
    else:
        db.add(Setting(key=PRIVATE_KEY, value={"vanish": on}))


def vanish_later(interaction: dict, reply: dict) -> None:
    """Programme l'effacement de la réponse privée qu'on vient de donner ; un nouveau clic dessus repousse l'échéance.

    Seul un message privé est concerné : une réponse nouvelle (types 4 et 5) l'est toujours ; une mise à jour (6 et 7)
    vise le message cliqué, qui doit porter le drapeau « privé », sinon ce serait l'annonce du raid."""
    token, kind = str(interaction.get("token") or ""), reply.get("type")
    message = interaction.get("message") or {}
    if kind in (4, 5) and (reply.get("data") or {}).get("flags") == 64:
        key = str(interaction.get("id") or "")
    elif kind in (6, 7) and int(message.get("flags") or 0) & 64:
        origin = message.get("interaction_metadata") or message.get("interaction") or {}
        key = str(origin.get("id") or message.get("id") or "")
    else:
        return
    if not token or not key:
        return
    with _vanishing_lock:
        _vanishing[key] = (time.time() + VANISH_AFTER, token)
        if not _vanishing_thread:
            _vanishing_thread.append(threading.Thread(target=_vanish_loop, name="discord-vanish", daemon=True))
            _vanishing_thread[0].start()


def _vanish_loop() -> None:
    while True:
        time.sleep(15)
        _guarded(vanish_due)
        with _vanishing_lock:
            if not _vanishing:
                _vanishing_thread.clear()
                return


def vanish_due() -> int:
    """Efface les réponses privées restées dix minutes sans clic. Rend le nombre de suppressions demandées."""
    with _vanishing_lock:
        due = [key for key, (at, _) in _vanishing.items() if at <= time.time()]
        tokens = [_vanishing.pop(key)[1] for key in due]
    if not tokens or not vanish_enabled():
        return 0
    for token in tokens:
        try:
            httpx.delete(f"{API}/webhooks/{get_settings().discord_client_id}/{token}/messages/@original", timeout=10)
        except httpx.HTTPError as exc:  # déjà rejeté par le joueur, ou Discord muet : rien à rattraper
            log.warning("Discord injoignable : %s", type(exc).__name__)
    return len(tokens)


def dm(discord_id: str, content: str, components: list | None = None) -> bool:
    """Message privé à un joueur. Faux s'il a fermé ses messages privés."""
    channel = api("POST", "/users/@me/channels", {"recipient_id": discord_id})
    if channel is None or channel.status_code >= 300:
        return False
    sent = api("POST", f"/channels/{channel.json()['id']}/messages",
               {"content": content[:1900], "allowed_mentions": {"parse": []}, "components": components or []})
    return sent is not None and sent.status_code < 300


def post_channel(payload: dict, channel_id: str = "") -> bool:
    """Poste dans un salon d'annonce ; sans précision, dans le salon par défaut."""
    r = api("POST", f"/channels/{channel_id or channel_of(None)}/messages", payload)
    return r is not None and r.status_code < 300


# ---------- Commandes ----------

def _option(name: str, description: str, kind: int = 3, required: bool = False, autocomplete: bool = False,
            choices: dict | None = None) -> dict:
    option = {"name": name, "description": description, "type": kind, "required": required}
    if autocomplete:
        option["autocomplete"] = True
    if choices:
        option["choices"] = [{"name": label, "value": key} for key, label in choices.items()]
    return option


# Noms des commandes et de leurs options, par langue. Le code ne connaît que les noms d'écriture (français) :
# `localised()` les traduit à la déclaration, `canonical()` les ramène à l'arrivée d'une interaction.
COMMAND_NAMES = {
    "en": {"raids": "raids", "inscription": "signup", "absent": "absent", "reserve": "reserve", "mes-reserves": "my-reserves",
           "bonus": "bonus", "gestion": "manage", "aide": "help", "personnage": "character",
           "raid": "raid", "objet": "item", "nom": "name", "classe": "class", "role": "role"},
}


def localised(name: str) -> str:
    return COMMAND_NAMES.get(language(), {}).get(name, name)


def canonical(name: str) -> str:
    """Le nom d'écriture d'une commande ou d'une option reçue de Discord."""
    back = {shown: source for source, shown in COMMAND_NAMES.get(language(), {}).items()}
    return back.get(name, name)


def commands() -> list[dict]:
    """Les commandes telles que Discord les affiche, dans la langue de l'installation."""
    declared = _commands()
    for command in declared:
        command["name"] = localised(command["name"])
        for option in command.get("options", []):
            option["name"] = localised(option["name"])
    return declared


def _commands() -> list[dict]:
    raid = _option("raid", t("Le raid (par défaut : le prochain où tu es inscrit)"), autocomplete=True)
    character = _option("personnage", t("Le personnage (par défaut : ton personnage principal)"), autocomplete=True)
    return [
        {"name": "raids", "description": t("Les prochains raids de la guilde"), "type": 1},
        {"name": "inscription", "description": t("S'inscrire à un raid"), "type": 1,
         "options": [raid, character, _option("role", t("Ton rôle dans ce raid"), choices=ROLES)]},
        {"name": "absent", "description": t("Se déclarer absent d'un raid"), "type": 1, "options": [raid]},
        {"name": "reserve", "description": t("Poser un jeton de réserve sur un objet"), "type": 1,
         "options": [_option("objet", t("Tape quelques lettres du nom de l'objet ou du boss"), required=True,
                             autocomplete=True), raid]},
        {"name": "mes-reserves", "description": t("Voir ou retirer tes réserves"), "type": 1, "options": [raid]},
        {"name": "bonus", "description": t("Tes bonus de chance en cours"), "type": 1},
        {"name": "gestion", "description": t("Officiers : état d'un raid, verrouillage, rappel"), "type": 1, "options": [raid]},
        {"name": "aide", "description": t("Comment marchent les raids et les réserves"), "type": 1},
        {"name": "personnage", "description": t("Ajouter un personnage"), "type": 1,
         "options": [_option("nom", t("Prénom-Nom du personnage"), required=True),
                     _option("classe", t("Sa classe (inutile s'il est dans l'armurerie)"), choices=CLASSES),
                     _option("role", t("Son rôle habituel"), choices=ROLES)]},
    ]


def register_commands() -> tuple[bool, str]:
    """Déclare les commandes auprès de Discord (sur le serveur de la guilde : visibles tout de suite)."""
    s = get_settings()
    if not ready():
        return False, t("Le bot n'est pas configuré (DISCORD_BOT_TOKEN, DISCORD_PUBLIC_KEY).")
    scope = f"/guilds/{s.discord_guild_id}" if s.discord_guild_id else ""
    r = api("PUT", f"/applications/{s.discord_client_id}{scope}/commands", commands())
    if r is None:
        return False, t("Discord ne répond pas.")
    if r.status_code in (401, 403):
        return False, t("Discord refuse : jeton du bot faux, ou bot pas encore invité sur le serveur avec les "
                        "commandes.")
    if r.status_code >= 300:
        return False, t("Discord a répondu {status_code}.", status_code=r.status_code)
    count = sync_icons()
    return True, t("{commands} commandes enregistrées, {count} icônes de classe et de spécialisation prêtes.",
                   commands=len(commands()), count=count)


# ---------- Icônes de classe et de spécialisation ----------

_icons: dict[str, str] = {}  # nom d'émoji -> « <:srp_c_mage:123> », rempli par sync_icons()


def sync_icons() -> int:
    """Téléverse les icônes manquantes comme émojis de l'application, et retient leurs identifiants."""
    from . import badges
    base = f"/applications/{get_settings().discord_client_id}/emojis"
    r = api("GET", base)
    data = r.json() if r is not None and r.status_code < 300 else {}
    known = {e.get("name"): e.get("id") for e in (data.get("items") or [] if isinstance(data, dict) else [])}
    for name, icon in badges.emoji_names().items():
        if name not in known:
            image = badges.official(icon)
            if not image and name.startswith("srp_c_"):
                image = badges.disc(name[6:])  # serveur d'images muet : pastille à la couleur de la classe
            made = api("POST", base, {"name": name, "image": image}) if image else None
            if made is not None and made.status_code < 300:
                known[name] = made.json().get("id")
        if known.get(name):
            _icons[name] = f"<:{name}:{known[name]}>"
    return len(_icons)


def class_icon(wow_class: str) -> str:
    return _icons.get(f"srp_c_{wow_class}", "")


def spec_icon(character) -> str:
    """L'icône de la spécialisation du personnage ; à défaut, celle de sa classe."""
    return _icons.get(f"srp_s_{character.wow_class}_{character.spec}", "") or class_icon(character.wow_class)


# ---------- Annonce d'un raid ----------

def _button(label: str, custom_id: str, style: int = 2, disabled: bool = False) -> dict:
    return {"type": 2, "style": style, "label": label[:80], "custom_id": custom_id, "disabled": disabled}


def _link(label: str, url: str) -> dict:
    return {"type": 2, "style": 5, "label": label, "url": url}


def _short(name: str) -> str:
    from .notify import _clean
    name = _clean(name)
    return name if len(name) <= NAME_WIDTH else name[:NAME_WIDTH - 1].rstrip() + t("…")


def _size(embed: dict) -> int:
    return (len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"])
            + sum(len(f["name"]) + len(f["value"]) for f in embed["fields"]))


def _fit(embed: dict, note: str) -> None:
    """Tient l'embed sous la limite de Discord (sinon il refuse l'annonce, qui ne se met plus à jour) :
    on abrège d'abord les non pris et les absents, puis la note, puis les remplaçants ; jamais le roster."""
    if len(embed["fields"]) > 25:
        embed["fields"] = [f for f in embed["fields"] if f != BLANK][:25]

    def shorten(text: str, excess: int) -> str:
        return text[:max(0, len(text) - excess - 1)].rstrip(" ,") + t("…")

    for target in (t("Non pris"), "Absents", "note", t("❔ Peut-être"), t("🪑 Remplaçants")):
        excess = _size(embed) - EMBED_BUDGET
        if excess <= 0:
            return
        if target == "note":
            if note:
                embed["description"] = embed["description"].replace(note, shorten(note, excess), 1)
            continue
        for field in embed["fields"]:
            if field["name"].startswith(target + " ("):
                field["value"] = shorten(field["value"], excess)


def announcement(raid: Raid) -> dict:
    """L'annonce du raid : roster par rôle, et les boutons pour s'inscrire et réserver."""
    from .deps import to_timestamp
    from .notify import _clean, raid_url
    from .raid_types import HEX
    from .rules import is_ms_os, signups_closed
    ms = is_ms_os(raid)  # MS > OS +1 : aucune réserve, ni bouton ni mention
    lines = [f"**{_clean(raid.instance.name)}** — <t:{to_timestamp(raid.starts_at)}:F> (<t:{to_timestamp(raid.starts_at)}:R>)"]
    kind = raid.type if raid.type and not raid.type.is_default else None  # le type par défaut ne se signale pas
    if kind:
        lines.insert(0, f"{kind.emoji} **{_clean(kind.name)}**".strip())
    if raid.status == "open" and raid.lock_at:
        lines.append(f"{t("Inscriptions ouvertes") if ms else t("Réserves ouvertes")} jusqu'à <t:{to_timestamp(raid.lock_at)}:F>")
    elif raid.status == "locked":
        if not ms:
            lines.append(t("🔒 Réserves verrouillées"))
        elif not raid.roster_at:  # roster bouclé : la ligne suivante le dit déjà
            lines.append(t("🔒 Inscriptions fermées : pour une place, voir un officier"))
    elif raid.status == "done":
        lines.append(t("🏆 Raid terminé"))
    if raid.roster_at and raid.status != "done":
        lines.append(t("📋 Roster bouclé : pour une place, voir un officier"))
    note = _clean(raid.note)[:600] if raid.note else ""
    if note:
        lines.append("")
        lines.append(note)
    from .models import CLASSES, spec_label
    reserved = {r.character_id for r in raid.reserves}
    # Tableau des inscrits, à la façon de Raid-Helper : les tanks, puis les soigneurs, puis les DPS par classe ;
    # devant chaque nom, l'icône de sa classe ou de sa spécialisation et son numéro d'ordre d'inscription.
    active = sorted((s for s in raid.signups if s.status in ("signed", "confirmed")), key=lambda s: (s.created_at, s.id))
    order = {s.id: n for n, s in enumerate(active, 1)}

    def line(s, in_role_column: bool) -> str:
        # Une seule marque à côté d'un nom, la décision des officiers (👍 : pris). Les réserves se lisent en total
        # au-dessus : une coche ou une croix par joueur se confondait avec « pris / non pris ».
        mark = STATUS_MARKS.get(s.status, "")
        c = s.character
        cls_icon = class_icon(c.wow_class)
        own = _icons.get(f"srp_s_{c.wow_class}_{c.spec}", "")
        if cls_icon:
            # Tanks et soigneurs : la classe, puis la spé ; dans une colonne de classe, la classe est dans le titre.
            icons = [cls_icon, own] if in_role_column else [own]
            kind = ""
        else:
            icons = [own] if own else []
            kind = " ".join(filter(None, [CLASSES.get(c.wow_class, "") if in_role_column or not own else "",
                                          "" if own else spec_label(c)]))
        head = "".join(i + " " for i in icons if i) + f"`{order.get(s.id, 0):02d}` {_short(c.name)}"
        return f"{head}{' · ' + kind if kind else ''}{mark}"

    def table(title: str, texts: list[str]) -> list[dict]:
        """Un champ par tranche de 1 024 caractères : une longue liste déborde sur un champ « suite »."""
        chunks, current = [], ""
        for text in texts:
            if current and len(current) + len(text) + 1 > 1024:
                chunks.append(current)
                current = ""
            current += ("\n" if current else "") + text
        chunks.append(current)
        return [{"name": title if i == 0 else f"{title.split(' (')[0]} (suite)", "value": chunk, "inline": True}
                for i, chunk in enumerate(chunks)]

    def padded(row: list[dict]) -> list[dict]:
        """Complète la rangée à un multiple de trois colonnes : Discord étire sinon la dernière sur toute la largeur."""
        return row + [dict(BLANK) for _ in range(-len(row) % 3)]

    by_role = {"tank": [], "heal": []}
    for s in active:
        if s.role in by_role:
            by_role[s.role].append(s)
    roles_row = []
    for key, title in (("tank", "Tanks"), ("heal", "Soigneurs")):
        if by_role[key]:
            roles_row += table(f"{ROLE_ICONS[key]} {title} ({len(by_role[key])})", [line(s, True) for s in by_role[key]])
    classes_row = []
    for key, label in CLASSES.items():
        rows = [s for s in active if s.role not in by_role and s.character.wow_class == key]
        if rows:
            icon = class_icon(key)
            classes_row += table(f"{icon + ' ' if icon else ''}{label} ({len(rows)})", [line(s, False) for s in rows])
    fields = padded(roles_row) + padded(classes_row)
    if active:
        counts = {key: sum(1 for s in active if s.role == key) for key in ROLES}
        lines += ["", f"👥 **{len(active)}/{raid.instance.size}**",
                  " · ".join(f"{ROLE_ICONS[key]} {ROLES[key]} **{counts[key]}**" for key in ROLES)]
        per_class = [(key, sum(1 for s in active if s.character.wow_class == key)) for key in CLASSES]
        lines.append(" · ".join(
            f"{class_icon(key) or CLASSES[key]} **{n}**" for key, n in per_class if n))
        if not ms:
            lines.append(t("🎟️ Réserves posées : **{ready}/{total}** joueurs", total=len(active),
                           ready=sum(1 for s in active if s.character_id in reserved)))
    def benched(s) -> str:
        icon = class_icon(s.character.wow_class)
        who = f"{icon} {_short(s.character.name)}" if icon else \
            f"{_short(s.character.name)} ({CLASSES.get(s.character.wow_class, '?')}"
        return f"{who} {ROLE_ICONS[s.role]}" + ("" if icon else ")")

    maybe = sorted((s for s in raid.signups if s.status == "tentative"), key=lambda s: (s.created_at, s.id))
    if maybe:  # pas comptés dans le roster : ils passent après les inscrits fermes
        fields.append({"name": t("❔ Peut-être ({maybe})", maybe=len(maybe)), "value": ", ".join(map(benched, maybe))[:1024],
                       "inline": False})
    bench = sorted((s for s in raid.signups if s.status == "bench"), key=lambda s: s.character.name)
    if bench:
        fields.append({"name": t("🪑 Remplaçants ({bench})", bench=len(bench)), "value": ", ".join(map(benched, bench))[:1024],
                       "inline": False})
    declined = sorted(_clean(s.character.name) for s in raid.signups if s.status == "declined")
    if declined:
        fields.append({"name": f"Absents ({len(declined)})", "value": ", ".join(declined)[:1024], "inline": False})
    left_out = sorted(_clean(s.character.name) for s in raid.signups if s.status == "out")
    if left_out:
        fields.append({"name": t("Non pris ({left_out})", left_out=len(left_out)), "value": ", ".join(left_out)[:1024],
                       "inline": False})
    present = sum(1 for s in raid.signups if s.status not in ("declined", "out", "tentative"))  # un « Peut-être » à part
    embed = {
        "title": _clean(raid.title)[:250], "url": raid_url(raid), "description": "\n".join(lines)[:4000],
        "color": HEX.get(kind.color, GOLD) if kind else GOLD,
        "fields": fields,
        "footer": {"text": t("{present} inscrit(s) · {reserves} jeton(s) posé(s) · 👍 pris",
                             present=present, reserves=len(raid.reserves))
                           + ("" if raid.status == "done" else t(" · Première fois ? Clique sur S'inscrire, le bot te "
                                                                 "guide."))},
    }
    if ms:
        embed["description"] += t("\nButin en **MS > OS +1** : pas de réserve à poser.")
        hint = "" if raid.status == "done" else t(" · Clique sur S'inscrire, le bot te guide.")
        embed["footer"]["text"] = f"{present} inscrit(s){hint}"
    _fit(embed, note)
    pid, done, closed = raid.public_id, raid.status == "done", raid.status != "open"
    shut = done or signups_closed(raid)
    # Ces boutons sont les mêmes pour tout le monde (Discord ne sait pas les personnaliser) : le nombre de réponses
    # montre que le clic a compté ; la réponse privée du bot dit à chacun où il en est.
    def counted(label: str, n: int) -> str:
        return f"{label} ({n})" if n else label

    answers = [_button(counted(t("S'inscrire"), present), f"su:{pid}", 3, shut),
               _button(counted(t("Peut-être"), len(maybe)), f"pe:{pid}", 2, shut),
               _button(counted(t("Absent"), len(declined)), f"ab:{pid}", 4, done)]
    tools = [] if ms else [_button(t("Réserver"), f"rv:{pid}", 1, closed), _button(t("Mes réserves"), f"mr:{pid}", 2, done)]
    tools.append(_link(t("Ouvrir sur le site"), raid_url(raid)))
    # Discord limite une rangée à cinq boutons : les réponses d'abord, les réserves et le site en dessous.
    rows = [answers + tools] if len(answers + tools) <= 5 else [answers, tools]
    return {"embeds": [embed], "components": [{"type": 1, "components": row} for row in rows],
            "allowed_mentions": {"parse": []}}


def publish(raid_id: int) -> None:
    """Publie l'annonce du raid, ou met à jour celle qui existe déjà."""
    from . import services
    from .db import session_factory

    if not can_announce():
        _queued.discard(raid_id)
        return
    with _publish_lock, session_factory()() as db:
        # À partir d'ici l'annonce est relue en base : un changement qui arrive après redemande une mise à jour.
        _queued.discard(raid_id)
        pid = db.get(Raid, raid_id)
        raid = services.load_raid(db, pid.public_id) if pid else None
        if not raid or expired(raid):
            return  # raid passé : son annonce est retirée (ou va l'être), on ne la remet pas dans le salon
        message = announcement(raid)
        if raid.discord_message_id:
            r = api_retry("PATCH", f"/channels/{raid.discord_channel_id}/messages/{raid.discord_message_id}", message)
            if r is not None and r.status_code < 300:
                _check_echo(db, raid, message, r)
            if r is None or r.status_code != 404:
                _note_trouble(r)
                if r is None or r.status_code >= 300:
                    log.error("Annonce du raid %s non mise à jour (%s)", raid.public_id,
                              r.status_code if r is not None else "réseau")
                return
            raid.discord_message_id = None  # annonce supprimée à la main : on la repose dans le salon du raid
        channel = channel_of(raid)
        r = api_retry("POST", f"/channels/{channel}/messages", message)
        _note_trouble(r)
        if r is not None and r.status_code < 300:
            raid.discord_channel_id = channel
            raid.discord_message_id = str(r.json()["id"])
            db.commit()


def _check_echo(db, raid: Raid, sent: dict, r: httpx.Response) -> None:
    """Journal de diagnostic d'une mise à jour d'annonce : ce qui est parti, ce que Discord a gardé, ce que dit la base.

    Discord renvoie le message tel qu'il l'a enregistré ; le nombre d'inscrits est recompté par une requête à part,
    sans passer par le raid chargé. Un écart entre les trois sort en avertissement."""
    from sqlalchemy import func

    from .models import Signup
    want = sent["embeds"][0]
    loaded = sum(1 for s in raid.signups if s.status not in ("declined", "out", "tentative"))
    counted = db.scalar(select(func.count()).select_from(Signup).where(
        Signup.raid_id == raid.id, Signup.status.not_in(("declined", "out", "tentative"))))
    try:
        kept = ((r.json() or {}).get("embeds") or [None])[0]
    except (ValueError, AttributeError, TypeError):
        kept = None
    sent_view = (want.get("description", "").strip(), want["footer"]["text"].strip())
    kept_view = (((kept or {}).get("description") or "").strip(), (((kept or {}).get("footer") or {}).get("text") or "").strip())
    head = want["footer"]["text"][:40]
    if kept is not None and kept_view != sent_view:
        log.warning("Annonce %s : Discord garde un autre contenu que celui envoyé (envoyé « %s », gardé « %s »)",
                    raid.public_id, head, kept_view[1][:40])
    elif loaded != counted:
        log.warning("Annonce %s : raid chargé périmé (%s présents chargés, %s en base) ; pied envoyé « %s »",
                    raid.public_id, loaded, counted, head)
    else:
        log.info("Annonce %s mise à jour : « %s » (%s présents en base, statut %s)",
                 raid.public_id, head, counted, raid.status)


def _note_trouble(r: httpx.Response | None) -> None:
    """Retient le dernier échec d'une annonce, pour le dire aux officiers ; l'oublie dès qu'un envoi passe."""
    from .deps import now_local
    if r is not None and r.status_code < 300:
        trouble.clear()
    elif not trouble or trouble.get("status") != (r.status_code if r is not None else 0):
        trouble.update(at=now_local(), status=r.status_code if r is not None else 0)


def trouble_text() -> str:
    """La phrase à montrer aux officiers quand l'annonce ne se met plus à jour ; vide si tout va bien."""
    if not trouble:
        return ""
    since = trouble["at"].strftime("%d/%m %H:%M")
    if trouble["status"] == 403:
        return t("Le bot Discord n'a plus accès au salon des annonces depuis le {since} : les annonces de raid ne se mettent "
                 "plus à jour. Rendez-lui, dans ce salon : voir le salon, envoyer des messages, intégrer des liens, voir les "
                 "anciens messages.", since=since)
    return t("Depuis le {since}, Discord refuse la mise à jour des annonces de raid (réponse {status}). Les inscriptions "
             "restent enregistrées sur le site.", since=since, status=trouble["status"] or t("aucune"))


def publish_soon(raid_id: int) -> None:
    """Demande la mise à jour de l'annonce en tâche de fond. Dix clics d'affilée ne font pas dix envois à Discord
    (qui en refuserait une partie) : une mise à jour déjà en attente relira de toute façon le dernier état."""
    with _queued_lock:
        if raid_id in _queued:
            return
        _queued.add(raid_id)
    later(_publish_queued, raid_id)


def _publish_queued(raid_id: int) -> None:
    try:
        publish(raid_id)
    finally:
        _queued.discard(raid_id)  # même si tout a échoué : la prochaine demande doit pouvoir repartir


def unpublish(channel_id: str | None, message_id: str | None, notes: str | None = None, others: tuple = ()) -> None:
    """Retire de Discord l'annonce d'un raid, ses anciens messages de roster (`notes`) et ses autres messages
    (`others` : couples salon, message)."""
    for one in [message_id, *(notes or "").split(",")]:
        if one and channel_id:
            api("DELETE", f"/channels/{channel_id}/messages/{one}")
    for channel, one in others:
        api_retry("DELETE", f"/channels/{channel}/messages/{one}")


def move(raid_id: int, old_channel: str | None, old_message: str | None, old_notes: str | None = None) -> None:
    """Le raid a changé de salon : tout ce que le bot a posté pour lui quitte l'ancien et reparaît dans le nouveau,
    l'annonce d'abord, puis ses messages dans l'ordre où ils étaient partis. Reposté, un message ne notifie plus
    personne : les joueurs l'ont déjà reçu une fois."""
    from .db import session_factory
    unpublish(old_channel, old_message, old_notes)
    publish(raid_id)
    with session_factory()() as db:
        raid = db.get(Raid, raid_id)
        if not raid:
            return
        channel = channel_of(raid)
        for message in list(raid.messages):
            if message.channel_id == channel:
                continue
            api_retry("DELETE", f"/channels/{message.channel_id}/messages/{message.message_id}")
            quiet = {**message.payload, "allowed_mentions": {"parse": []}}
            r = api_retry("POST", f"/channels/{channel}/messages", quiet)
            if r is not None and r.status_code < 300:
                message.channel_id, message.message_id = channel, str(r.json()["id"])
            else:
                db.delete(message)  # refusé par le nouveau salon : on ne garde pas la trace d'un message disparu
            db.commit()


def expired(raid: Raid) -> bool:
    """Vrai quand le raid est assez loin derrière nous pour que son annonce quitte le salon."""
    from .deps import now_local
    hours = get_settings().announcement_keep_hours
    return hours > 0 and raid.starts_at + timedelta(hours=hours) <= now_local()


def post_note(raid_id: int, payload: dict, tidy: bool = True) -> None:
    """Poste dans le salon du raid un message lié à lui et le retient, pour qu'il suive le raid s'il change de
    salon. `tidy` : le message part avec l'annonce, le lendemain du raid."""
    from .db import session_factory
    from .models import RaidMessage
    with session_factory()() as db:
        raid = db.get(Raid, raid_id)
        if not raid:
            return
        channel = channel_of(raid)
        r = api("POST", f"/channels/{channel}/messages", payload)
        if r is not None and r.status_code < 300:
            raid.discord_channel_id = channel
            db.add(RaidMessage(raid_id=raid.id, channel_id=channel, message_id=str(r.json()["id"]), payload=payload,
                               tidy=tidy))
            db.commit()


def say(raid_id: int, payload: dict) -> None:
    """Un mot dans le salon à propos d'un raid (rappel, relance) : par le bot, qui le retire une fois le raid passé ;
    à défaut de salon pour le bot, par le webhook."""
    from . import notify
    if can_announce():
        post_note(raid_id, payload)
    else:
        notify._post(payload)


def tidy() -> int:
    """Retire du salon les annonces des raids passés, avec leurs rappels, relances, verrouillage et roster. Seul le
    bilan reste. Rend le nombre de raids rangés.

    Un message déjà supprimé à la main (404) est oublié ; tout autre échec sera retenté au passage suivant."""
    from .db import session_factory
    from .models import RaidMessage
    if not ready() or get_settings().announcement_keep_hours <= 0:
        return 0
    done = 0

    def gone(channel: str, one: str) -> bool:
        r = api_retry("DELETE", f"/channels/{channel}/messages/{one}")
        return r is not None and (r.status_code < 300 or r.status_code == 404)

    with session_factory()() as db:
        noted = select(RaidMessage.raid_id).where(RaidMessage.tidy.is_(True))
        posted = db.scalars(select(Raid).where(Raid.discord_message_id.isnot(None) | Raid.discord_notes.isnot(None)
                                               | Raid.id.in_(noted))).all()
        for raid in posted:
            tidied = [m for m in raid.messages if m.tidy]
            if not expired(raid) or not (raid.discord_channel_id or tidied):
                continue
            left = []
            if raid.discord_channel_id:
                for one in filter(None, [raid.discord_message_id, *(raid.discord_notes or "").split(",")]):
                    if not gone(raid.discord_channel_id, one):
                        left.append(one)
                if raid.discord_message_id not in left:
                    raid.discord_message_id = None
                raid.discord_notes = ",".join(i for i in left if i != raid.discord_message_id) or None
            for message in tidied:
                if gone(message.channel_id, message.message_id):
                    db.delete(message)
                else:
                    left.append(message.message_id)
            db.commit()
            done += not left
    return done


SWEEP_PAGES, SWEEP_SINGLES = 5, 25  # par salon et par passage : le reste attend le passage suivant
BULK_MAX_AGE = 13 * 86400  # Discord refuse la suppression groupée au-delà de quatorze jours


def _age(message_id: str) -> float:
    """L'âge d'un message en secondes : sa date est inscrite dans son identifiant."""
    return time.time() - ((int(message_id) >> 22) + 1420070400000) / 1000


def sweep() -> int:
    """Garde propres les salons choisis par un officier : tout message y est supprimé (joueurs, webhook, bilans)
    passé le délai de ANNOUNCEMENT_KEEP_HOURS (24 h s'il vaut 0), sauf ceux des raids actifs et les messages épinglés.
    Rend le nombre de messages supprimés."""
    from .db import session_factory
    from .models import RaidMessage
    wanted = clean_channels() if ready() else []
    if not wanted:
        return 0
    grace = (get_settings().announcement_keep_hours or 24) * 3600
    removed: list[str] = []
    with session_factory()() as db:
        keep: set[str] = set()
        for raid in db.scalars(select(Raid)):
            if not expired(raid):
                keep.update(filter(None, [raid.discord_message_id, *(raid.discord_notes or "").split(",")]))
                keep.update(m.message_id for m in raid.messages)
    for channel in wanted:
        recent, old, before = [], [], ""
        for _ in range(SWEEP_PAGES):
            r = api("GET", f"/channels/{channel}/messages?limit=100{before}")
            page = r.json() if r is not None and r.status_code < 300 else []
            for m in page:
                if m["id"] not in keep and not m.get("pinned") and _age(m["id"]) > grace:
                    (recent if _age(m["id"]) < BULK_MAX_AGE else old).append(m["id"])
            if len(page) < 100:
                break
            before = f"&before={page[-1]['id']}"
        while len(recent) > 1:
            batch, recent = recent[:100], recent[100:]
            r = api_retry("POST", f"/channels/{channel}/messages/bulk-delete", {"messages": batch})
            if r is None or r.status_code >= 300:
                break  # droit « Gérer les messages » manquant, ou panne : on réessaiera
            removed += batch
        for one in (recent[:1] + old)[:SWEEP_SINGLES]:
            r = api_retry("DELETE", f"/channels/{channel}/messages/{one}")
            if r is not None and (r.status_code < 300 or r.status_code == 404):
                removed.append(one)
    if removed:
        with session_factory()() as db:
            for start in range(0, len(removed), 500):
                for row in db.scalars(select(RaidMessage).where(RaidMessage.message_id.in_(removed[start:start + 500]))):
                    db.delete(row)
            db.commit()
        log.info("Salons d'annonce nettoyés : %s message(s) supprimé(s)", len(removed))
    return len(removed)


def remind_maybe(raid_id: int) -> None:
    """Relance des « Peut-être » avant le raid : en privé à chacun, puis un mot dans le salon pour ceux qu'on n'a pas
    pu joindre."""
    from . import notify, services
    from .db import session_factory

    with session_factory()() as db:
        row = db.get(Raid, raid_id)
        if not row:
            return
        raid = services.load_raid(db, row.public_id)
        text = t("❔ **{raid}** ({when}) : tu es en « Peut-être ». Dis-nous si tu viens ou non : sans réponse, tu passes "
                 "après les inscrits fermes pour le roster.", raid=notify._clean(raid.title), when=notify._when(raid.starts_at))
        # En message privé, les boutons du bot ne marchent pas : des liens vers le site et vers l'annonce.
        links = [_link(t("Répondre sur le site"), notify.raid_url(raid))]
        guild = get_settings().discord_guild_id
        if guild and raid.discord_message_id:
            links.append(_link(t("Répondre dans Discord"),
                               f"https://discord.com/channels/{guild}/{raid.discord_channel_id}/{raid.discord_message_id}"))
        links = [{"type": 1, "components": links}]
        reached, unreached = 0, []
        for s in notify._maybe(raid):
            discord_id = s.character.user.discord_id
            if discord_id.isdigit() and dm(discord_id, text, links):
                reached += 1
            else:
                unreached.append(s)
        names, ids = notify._mentions(unreached)
        if names:
            say(raid.id, notify.payload(t("❔ **{raid}** ({when}) : {names}, vous êtes en « Peut-être ». Dites si vous "
                                          "venez ou non, sinon vous passez après les inscrits fermes.\n{url}",
                                          raid=notify._clean(raid.title), when=notify._when(raid.starts_at), names=names,
                                          url=notify.raid_url(raid)), ids))


DECISIONS = ("confirmed", "bench", "out")


def decision_text(status: str, raid_title: str, when: str, character: str, role: str, ms: bool = False) -> str:
    """Le message privé qui dit à un joueur ce qui a été décidé pour lui. `ms` : raid sans réserve, donc sans bonus."""
    values = {"raid": raid_title, "when": when, "character": character, "role": role}
    text = {
        "confirmed": t("✅ **Tu es pris** pour **{raid}** ({when}), avec {character} en {role}. À l'heure, et bon raid !",
                       **values),
        "bench": t("🪑 **Tu es remplaçant** pour **{raid}** ({when}), avec {character}. Reste joignable : on "
                   "t'appelle si une place se libère.", **values),
        "out": t("**Tu n'es pas pris cette fois** pour **{raid}** ({when}), avec {character}. Ton bonus ne bouge "
                 "pas, et on en tient compte pour le prochain roster.", **values),
    }[status]
    if ms and status == "out":
        text = t("**Tu n'es pas pris cette fois** pour **{raid}** ({when}), avec {character}. On en tient compte pour "
                 "le prochain roster.", **values)
    site = get_settings().public_url.rstrip("/")
    return text + t("\n-# Ne plus recevoir ces messages : {url}", url=f"{site}/moi#notifications")


def tell_decisions(raid_id: int) -> None:
    """Roster bouclé : dit en privé à chaque joueur ce qui a été décidé pour lui (pris, remplaçant, non pris).
    Une décision déjà dite n'est pas répétée si le roster est rouvert puis bouclé de nouveau sans qu'elle change.
    Rien pour qui a coupé ces messages dans ses réglages, ni pour qui a fermé ses messages privés."""
    from . import notify, services
    from .db import session_factory
    from .rules import is_ms_os

    if not ready():
        return
    with session_factory()() as db:
        row = db.get(Raid, raid_id)
        raid = services.load_raid(db, row.public_id) if row else None
        if not raid or raid.status == "done":
            return
        links = [{"type": 1, "components": [_link(t("Voir le raid"), notify.raid_url(raid))]}]
        for s in raid.signups:
            user = s.character.user
            if s.status not in DECISIONS or s.told == s.status:
                continue
            s.told = s.status  # noté même sans envoi : qui a coupé ces messages n'en reçoit pas un vieux plus tard
            if user.dm_roster is False or not user.discord_id.isdigit():
                continue
            dm(user.discord_id, decision_text(s.status, notify._clean(raid.title), notify._when(raid.starts_at),
                                              notify._clean(s.character.name), ROLES[s.role], is_ms_os(raid)), links)
        db.commit()


def remind(raid_id: int) -> None:
    """Rappel avant la fermeture des réserves : en privé à chaque inscrit sans réserve, puis un mot dans le salon."""
    from . import notify
    from .db import session_factory

    with session_factory()() as db:
        row = db.get(Raid, raid_id)
        if not row:
            return
        from . import services
        raid = services.load_raid(db, row.public_id)
        deadline = raid.lock_at or raid.starts_at
        text = (t("⏰ **{raid}** : les réserves ferment {deadline} et tu n'as encore rien réservé.",
                  raid=notify._clean(raid.title), deadline=notify._when(deadline)))
        # En message privé, ni les commandes ni les boutons du bot ne marchent : deux liens, vers le site et vers l'annonce.
        links = [_link(t("Réserver sur le site"), f"{notify.raid_url(raid)}#butin")]
        guild = get_settings().discord_guild_id
        if guild and raid.discord_message_id:
            links.append(_link(t("Réserver dans Discord"),
                               f"https://discord.com/channels/{guild}/{raid.discord_channel_id}/{raid.discord_message_id}"))
        links = [{"type": 1, "components": links}]
        missing = notify._missing(raid)
        reached, unreached = 0, []
        for s in missing:
            discord_id = s.character.user.discord_id
            if discord_id.isdigit() and dm(discord_id, text, links):
                reached += 1
            else:
                unreached.append(s)
        lines = [t("⏰ **{raid}** : les réserves ferment {deadline}.",
                   raid=notify._clean(raid.title), deadline=notify._when(deadline))]
        if reached:
            lines.append(t("Rappel envoyé en privé à {reached} inscrit(s) sans réserve.", reached=reached))
        names, ids = notify._mentions(unreached)
        if names:
            lines.append(t("Il manque aussi celles de : {names}", names=names))
        lines.append(notify.raid_url(raid))
        say(raid.id, notify.payload("\n".join(lines), ids))
