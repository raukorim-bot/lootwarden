"""Bot Discord : annonce de raid avec boutons, commandes, messages privés.

Le bot n'est pas un programme à part : Discord envoie chaque clic et chaque commande à `/discord/interactions`
(voir `routes_discord.py`), et ce module parle à Discord par son API HTTP avec le jeton du bot.
Sans DISCORD_BOT_TOKEN et DISCORD_PUBLIC_KEY, rien de tout cela n'est actif.
"""

import logging
import threading
import time

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .config import get_settings
from .models import CLASSES, ROLES, Raid

log = logging.getLogger("srplus.bot")
API = "https://discord.com/api/v10"
GOLD = 0xD9A441
ROLE_ICONS = {"tank": "🛡️", "heal": "💚", "melee": "⚔️", "ranged": "🏹"}
STATUS_MARKS = {"confirmed": " 👍", "bench": " 🪑", "signed": ""}
_publish_lock = threading.Lock()


# ---------- État ----------

def ready() -> bool:
    """Le bot peut recevoir des commandes et des clics."""
    s = get_settings()
    return bool(s.discord_bot_token and s.discord_public_key and s.discord_client_id)


def can_announce() -> bool:
    """Le bot peut publier l'annonce d'un raid dans le salon."""
    return ready() and get_settings().discord_channel_id.isdigit()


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


def followup(token: str, content: str, components: list | None = None) -> None:
    """Remplace la réponse « en cours… » d'une commande différée (ou le message d'où vient un clic différé)."""
    try:
        httpx.patch(f"{API}/webhooks/{get_settings().discord_client_id}/{token}/messages/@original", timeout=10,
                    json={"content": content[:1900], "allowed_mentions": {"parse": []}, "components": components or []})
    except httpx.HTTPError as exc:
        log.warning("Discord injoignable : %s", type(exc).__name__)


def dm(discord_id: str, content: str, components: list | None = None) -> bool:
    """Message privé à un joueur. Faux s'il a fermé ses messages privés."""
    channel = api("POST", "/users/@me/channels", {"recipient_id": discord_id})
    if channel is None or channel.status_code >= 300:
        return False
    sent = api("POST", f"/channels/{channel.json()['id']}/messages",
               {"content": content[:1900], "allowed_mentions": {"parse": []}, "components": components or []})
    return sent is not None and sent.status_code < 300


def post_channel(payload: dict) -> bool:
    r = api("POST", f"/channels/{get_settings().discord_channel_id}/messages", payload)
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


def commands() -> list[dict]:
    raid = _option("raid", "Le raid (par défaut : le prochain où tu es inscrit)", autocomplete=True)
    character = _option("personnage", "Le personnage (par défaut : ton personnage principal)", autocomplete=True)
    return [
        {"name": "raids", "description": "Les prochains raids de la guilde", "type": 1},
        {"name": "inscription", "description": "S'inscrire à un raid", "type": 1,
         "options": [raid, character, _option("role", "Ton rôle dans ce raid", choices=ROLES)]},
        {"name": "absent", "description": "Se déclarer absent d'un raid", "type": 1, "options": [raid]},
        {"name": "reserve", "description": "Poser un jeton de réserve sur un objet", "type": 1,
         "options": [_option("objet", "Tape quelques lettres du nom de l'objet ou du boss", required=True,
                             autocomplete=True), raid]},
        {"name": "mes-reserves", "description": "Voir ou retirer tes réserves", "type": 1, "options": [raid]},
        {"name": "bonus", "description": "Tes bonus de chance en cours", "type": 1},
        {"name": "gestion", "description": "Officiers : état d'un raid, verrouillage, rappel", "type": 1, "options": [raid]},
        {"name": "aide", "description": "Comment marchent les raids et les réserves", "type": 1},
        {"name": "personnage", "description": "Ajouter un personnage", "type": 1,
         "options": [_option("nom", "Prénom-Nom du personnage", required=True),
                     _option("classe", "Sa classe (inutile s'il est dans l'armurerie)", choices=CLASSES),
                     _option("role", "Son rôle habituel", choices=ROLES)]},
    ]


def register_commands() -> tuple[bool, str]:
    """Déclare les commandes auprès de Discord (sur le serveur de la guilde : visibles tout de suite)."""
    s = get_settings()
    if not ready():
        return False, "Le bot n'est pas configuré (DISCORD_BOT_TOKEN, DISCORD_PUBLIC_KEY)."
    scope = f"/guilds/{s.discord_guild_id}" if s.discord_guild_id else ""
    r = api("PUT", f"/applications/{s.discord_client_id}{scope}/commands", commands())
    if r is None:
        return False, "Discord ne répond pas."
    if r.status_code in (401, 403):
        return False, "Discord refuse : jeton du bot faux, ou bot pas encore invité sur le serveur avec les commandes."
    if r.status_code >= 300:
        return False, f"Discord a répondu {r.status_code}."
    count = sync_icons()
    return True, f"{len(commands())} commandes enregistrées, {count} icônes de classe et de spécialisation prêtes."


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


def announcement(raid: Raid) -> dict:
    """L'annonce du raid : roster par rôle, et les boutons pour s'inscrire et réserver."""
    from .deps import to_timestamp
    from .notify import _clean, raid_url

    lines = [f"**{_clean(raid.instance.name)}** — <t:{to_timestamp(raid.starts_at)}:F> (<t:{to_timestamp(raid.starts_at)}:R>)"]
    if raid.status == "open" and raid.lock_at:
        lines.append(f"Réserves ouvertes jusqu'à <t:{to_timestamp(raid.lock_at)}:F>")
    elif raid.status == "locked":
        lines.append("🔒 Réserves verrouillées")
    elif raid.status == "done":
        lines.append("🏆 Raid terminé")
    if raid.roster_at and raid.status != "done":
        lines.append("📋 Roster bouclé : pour une place, voir un officier")
    if raid.note:
        lines.append("")
        lines.append(_clean(raid.note)[:600])
    from .models import CLASSES, spec_label
    from .rules import is_ms_os
    ms = is_ms_os(raid)
    reserved = {r.character_id for r in raid.reserves}
    # Tableau des inscrits, à la façon de Raid-Helper : les tanks ensemble, puis un groupe par classe ;
    # devant chaque nom, l'icône de sa spécialisation et son numéro d'ordre d'inscription.
    active = sorted((s for s in raid.signups if s.status in ("signed", "confirmed")), key=lambda s: (s.created_at, s.id))
    order = {s.id: n for n, s in enumerate(active, 1)}

    def line(s, with_class: bool = False) -> str:
        # ✅ / ❌ : ses réserves sont posées ou non (sans objet en MS > OS +1) ; 👍 : pris par un officier.
        mark = ("" if ms else " ✅" if s.character_id in reserved else " ❌") + STATUS_MARKS.get(s.status, "")
        icon = spec_icon(s.character)
        kind = " ".join(filter(None, [CLASSES.get(s.character.wow_class, "") if with_class or not icon else "",
                                      "" if icon else spec_label(s.character)]))
        head = f"{icon + ' ' if icon else ''}`{order.get(s.id, 0):02d}` {_clean(s.character.name)}"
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

    fields = []
    tanks = [s for s in active if s.role == "tank"]
    if tanks:
        fields += table(f"{ROLE_ICONS['tank']} Tanks ({len(tanks)})", [line(s, with_class=True) for s in tanks])
    for key, label in CLASSES.items():
        rows = [s for s in active if s.role != "tank" and s.character.wow_class == key]
        if rows:
            icon = class_icon(key)
            fields += table(f"{icon + ' ' if icon else ''}{label} ({len(rows)})", [line(s) for s in rows])
    if active:
        counts = {key: sum(1 for s in active if s.role == key) for key in ROLES}
        lines += ["", f"👥 **{len(active)}/{raid.instance.size}**",
                  " · ".join(f"{ROLE_ICONS[key]} {ROLES[key]} **{counts[key]}**" for key in ROLES)]
    bench = sorted((s for s in raid.signups if s.status == "bench"), key=lambda s: s.character.name)
    if bench:
        names = ", ".join(f"{_clean(s.character.name)} ({ROLES[s.role]})" for s in bench)
        fields.append({"name": f"🪑 Remplaçants ({len(bench)})", "value": names[:1024], "inline": False})
    declined = sorted(_clean(s.character.name) for s in raid.signups if s.status == "declined")
    if declined:
        fields.append({"name": f"Absents ({len(declined)})", "value": ", ".join(declined)[:1024], "inline": False})
    left_out = sorted(_clean(s.character.name) for s in raid.signups if s.status == "out")
    if left_out:
        fields.append({"name": f"Non pris ({len(left_out)})", "value": ", ".join(left_out)[:1024], "inline": False})
    present = sum(1 for s in raid.signups if s.status not in ("declined", "out"))
    legend = "👍 pris" if ms else "✅ réserves posées · ❌ pas encore de réserve · 👍 pris"
    embed = {
        "title": _clean(raid.title)[:250], "url": raid_url(raid), "description": "\n".join(lines)[:4000], "color": GOLD,
        "fields": fields[:25],
        "footer": {"text": f"{present} inscrit(s) · {len(raid.reserves)} jeton(s) posé(s) · {legend}"
                           + ("" if raid.status == "done" else " · Première fois ? Clique sur S'inscrire, le bot te guide.")},
    }
    if ms:
        embed["description"] += "\nButin en **MS > OS +1** : pas de réserve à poser."
        hint = "" if raid.status == "done" else " · Clique sur S'inscrire, le bot te guide."
        embed["footer"]["text"] = f"{present} inscrit(s){hint}"
    pid, done, closed = raid.public_id, raid.status == "done", raid.status != "open" or ms
    buttons = [
        _button("S'inscrire", f"su:{pid}", 3, done or bool(raid.roster_at)), _button("Absent", f"ab:{pid}", 4, done),
        _button("Réserver", f"rv:{pid}", 1, closed), _button("Mes réserves", f"mr:{pid}", 2, done),
        _link("Ouvrir sur le site", raid_url(raid)),
    ]
    return {"embeds": [embed], "components": [{"type": 1, "components": buttons}], "allowed_mentions": {"parse": []}}


def publish(raid_id: int) -> None:
    """Publie l'annonce du raid, ou met à jour celle qui existe déjà."""
    from . import services
    from .db import session_factory

    if not can_announce():
        return
    with _publish_lock, session_factory()() as db:
        pid = db.get(Raid, raid_id)
        raid = services.load_raid(db, pid.public_id) if pid else None
        if not raid:
            return
        message = announcement(raid)
        if raid.discord_message_id:
            r = api("PATCH", f"/channels/{raid.discord_channel_id}/messages/{raid.discord_message_id}", message)
            if r is None or r.status_code != 404:
                return
        r = api("POST", f"/channels/{get_settings().discord_channel_id}/messages", message)
        if r is not None and r.status_code < 300:
            raid.discord_channel_id = get_settings().discord_channel_id
            raid.discord_message_id = str(r.json()["id"])
            db.commit()


def unpublish(channel_id: str, message_id: str) -> None:
    api("DELETE", f"/channels/{channel_id}/messages/{message_id}")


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
        text = (f"⏰ **{notify._clean(raid.title)}** : les réserves ferment {notify._when(deadline)} et tu n'as encore "
                "rien réservé.")
        # En message privé, ni les commandes ni les boutons du bot ne marchent : deux liens, vers le site et vers l'annonce.
        links = [_link("Réserver sur le site", f"{notify.raid_url(raid)}#butin")]
        guild = get_settings().discord_guild_id
        if guild and raid.discord_message_id:
            links.append(_link("Réserver dans Discord",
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
        lines = [f"⏰ **{notify._clean(raid.title)}** : les réserves ferment {notify._when(deadline)}."]
        if reached:
            lines.append(f"Rappel envoyé en privé à {reached} inscrit(s) sans réserve.")
        names, ids = notify._mentions(unreached)
        if names:
            lines.append(f"Il manque aussi celles de : {names}")
        lines.append(notify.raid_url(raid))
        notify._post(notify.payload("\n".join(lines), ids))
