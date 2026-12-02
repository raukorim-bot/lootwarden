"""Interactions Discord : commandes, boutons et menus du bot.

Discord appelle `/discord/interactions` à chaque commande ou clic, et attend la réponse en moins de trois
secondes. Toutes les réponses sont privées (visibles du seul joueur) ; seule l'annonce du raid est publique.
"""

import json
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import discord_bot as bot
from . import external, notify, services
from .config import get_settings
from .db import get_db, session_factory
from .deps import to_timestamp
from .engine import character_bonuses, standings
from .models import CLASSES, ROLES, Character, Instance, Raid, Reserve, User
from .routes_core import loot_by_boss
from .rules import Rules, effective_rules, guild_rules

router = APIRouter()
PAGE = 24


async def _raw_body(request: Request) -> bytes:
    return await request.body()


@router.post("/discord/interactions", include_in_schema=False)
def interactions(request: Request, body: bytes = Depends(_raw_body), db: Session = Depends(get_db)):
    if not bot.ready() or not bot.verify(request.headers.get("x-signature-ed25519", ""),
                                         request.headers.get("x-signature-timestamp", ""), body):
        return Response(status_code=401)
    data = json.loads(body)
    if data.get("type") == 1:
        return {"type": 1}
    guild = get_settings().discord_guild_id
    if guild and str(data.get("guild_id") or "") != guild:
        return _say("Ce bot ne répond que sur le serveur Discord de la guilde.")
    user = _user(db, data)
    if data.get("type") == 4:
        return {"type": 8, "data": {"choices": _autocomplete(db, user, data) if user else []}}
    if not user:
        return _say("Ton compte a été bloqué par un officier.")
    try:
        if data.get("type") == 2:
            return _command(db, user, data)
        if data.get("type") == 3:
            return _component(db, user, data)
    except Exception:
        bot.log.exception("interaction Discord")
        return _say("Une erreur est survenue. Réessaie, ou passe par le site.")
    return _say("Action inconnue.")


# ---------- Réponses ----------

def _say(content: str, components: list | None = None, update: bool = False) -> dict:
    """Réponse privée. `update` remplace le message privé d'où vient le clic au lieu d'en ajouter un."""
    data = {"content": content[:1900], "flags": 64, "allowed_mentions": {"parse": []}, "components": components or []}
    return {"type": 7 if update else 4, "data": data}


def _row(*components: dict) -> dict:
    return {"type": 1, "components": list(components)}


def _select(custom_id: str, placeholder: str, options: list[dict]) -> dict:
    return {"type": 3, "custom_id": custom_id, "placeholder": placeholder[:150], "options": options[:25]}


def _site() -> str:
    return get_settings().public_url.rstrip("/")


# ---------- Qui parle ----------

def _user(db: Session, data: dict) -> User | None:
    """Le compte du joueur qui a cliqué, créé à la volée. None s'il est bloqué."""
    member = data.get("member") or {}
    who = member.get("user") or data.get("user") or {}
    discord_id = str(who.get("id") or "")
    if not discord_id.isdigit():
        return None
    known = db.scalar(select(User).where(User.discord_id == discord_id))
    if known and known.role == "blocked":
        return None
    avatar = (f"https://cdn.discordapp.com/avatars/{discord_id}/{who['avatar']}.png?size=64" if who.get("avatar") else None)
    return services.upsert_user(db, {
        "id": discord_id, "avatar": avatar,
        "username": member.get("nick") or who.get("global_name") or who.get("username") or "Inconnu",
        "roles": {str(r) for r in member["roles"]} if "roles" in member else None,
    })


def _options(data: dict) -> dict:
    return {o["name"]: o.get("value") for o in (data.get("data") or {}).get("options", [])}


def _pick_raid(db: Session, user: User, pid: str | None) -> Raid | None:
    """Le raid demandé, sinon le prochain où le joueur est inscrit, sinon le prochain ouvert."""
    if pid:
        return services.load_raid(db, str(pid))
    raids = [r for r in services.open_raids(db)]
    mine = {c.id for c in user.characters}
    chosen = (next((r for r in raids if r.status == "open" and any(s.character_id in mine for s in r.signups)), None)
              or next((r for r in raids if r.status == "open"), None) or next(iter(raids), None))
    return services.load_raid(db, chosen.public_id) if chosen else None


def _when(value: datetime) -> str:
    return f"<t:{to_timestamp(value)}:F>"


def _no_raid() -> dict:
    return _say("Aucun raid n'est ouvert pour l'instant.")


def _no_character() -> dict:
    return _say("Tu n'as pas encore de personnage. Ajoute-le avec la commande `/personnage`, "
                f"ou sur {_site()}/personnages")


# ---------- Saisie assistée ----------

def _autocomplete(db: Session, user: User, data: dict) -> list[dict]:
    options = (data.get("data") or {}).get("options", [])
    focused = next((o for o in options if o.get("focused")), None)
    if not focused:
        return []
    query = external.fold(str(focused.get("value") or ""))
    if focused["name"] == "raid":
        return [{"name": f"{r.title} — {notify._when(r.starts_at)}"[:100], "value": r.public_id}
                for r in services.open_raids(db) if query in external.fold(r.title)][:25]
    if focused["name"] == "personnage":
        return [{"name": f"{c.name} ({CLASSES.get(c.wow_class, '')})"[:100], "value": str(c.id)}
                for c in user.characters if query in external.fold(c.name)][:25]
    if focused["name"] == "objet":
        raid = _pick_raid(db, user, _options(data).get("raid"))
        if not raid:
            return []
        rules = effective_rules(db, raid)
        signup = services.active_signup(raid, user)
        character = signup.character if signup else services.main_character(user)
        bonus = {i: b.bonus for i, b in character_bonuses(db, raid, character, rules).items()} if character else {}
        choices = []
        for boss, item in _reservable(db, raid, character, rules):
            if query in external.fold(f"{item.name} {boss}"):
                extra = f" (+{bonus[item.id]})" if bonus.get(item.id) else ""
                choices.append({"name": f"{item.name} — {boss}{extra}"[:100], "value": str(item.id)})
        return choices[:25]
    return []


def _reservable(db: Session, raid: Raid, character: Character | None, rules: Rules) -> list[tuple[str, object]]:
    """(boss, objet) que ce personnage peut réserver dans ce raid."""
    hard = {h.item_id for h in raid.hard_reserves}
    rows = []
    for boss, loot in loot_by_boss(db, raid.instance):
        for li in loot:
            item = li.item
            if item.id in hard:
                continue
            if rules.class_restriction and character and item.class_keys and character.wow_class not in item.class_keys:
                continue
            rows.append((boss, item))
    return rows


# ---------- Commandes ----------

def _command(db: Session, user: User, data: dict) -> dict:
    name = (data.get("data") or {}).get("name")
    options = _options(data)
    if name == "raids":
        return _cmd_raids(db, user)
    if name == "bonus":
        return _cmd_bonus(db, user)
    if name == "personnage":
        bot.later(_add_character, user.id, data.get("token", ""), str(options.get("nom") or ""),
                  str(options.get("classe") or ""), str(options.get("role") or ""))
        return {"type": 5, "data": {"flags": 64}}
    raid = _pick_raid(db, user, options.get("raid"))
    if not raid:
        return _no_raid()
    if name == "inscription":
        character = _own(user, options.get("personnage")) or services.main_character(user)
        return _sign_up(db, raid, user, character, str(options.get("role") or ""))
    if name == "absent":
        return _decline(db, raid, user)
    if name == "reserve":
        return _add_reserve(db, raid, user, str(options.get("objet") or ""))
    if name == "mes-reserves":
        return _my_reserves(db, raid, user)
    return _say("Commande inconnue.")


def _own(user: User, char_id) -> Character | None:
    return next((c for c in user.characters if str(c.id) == str(char_id)), None) if char_id else None


def _cmd_raids(db: Session, user: User) -> dict:
    raids = services.open_raids(db)
    if not raids:
        return _no_raid()
    mine = {c.id: c for c in user.characters}
    lines = []
    for r in raids[:10]:
        signed = next((s for s in r.signups if s.character_id in mine and s.status != "declined"), None)
        present = sum(1 for s in r.signups if s.status != "declined")
        state = "" if r.status == "open" else " 🔒"
        lines.append(f"**{notify._clean(r.title)}**{state} — {_when(r.starts_at)} — {present} inscrit(s)")
        if signed:
            tokens = sum(1 for x in r.reserves if x.character_id == signed.character_id)
            lines.append(f"　✅ inscrit avec {mine[signed.character_id].name}, {tokens} jeton(s) posé(s)")
        else:
            lines.append(f"　pas encore inscrit — {_site()}/raids/{r.public_id}")
    return _say("\n".join(lines))


def _cmd_bonus(db: Session, user: User) -> dict:
    if not user.characters:
        return _no_character()
    rules = guild_rules(db)
    mine = {c.id for c in user.characters}
    lines = []
    for instance in db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)):
        rows = [(c, item_id, b) for c, item_id, b in standings(db, instance, rules) if c.user_id == user.id or c.id in mine]
        if rows:
            names = {li.item_id: li.item.name for _, loot in loot_by_boss(db, instance) for li in loot}
            lines.append(f"**{instance.name}**")
            lines += [f"• {names.get(item_id, f'objet {item_id}')} : **+{b.bonus}** ({b.attempts} tentative(s)) — {c.name}"
                      for c, item_id, b in rows[:15]]
    if not lines:
        return _say("Tu n'as aucun bonus en cours. Il grandit chaque fois que tu réserves un objet sans l'obtenir.")
    return _say("\n".join(lines))


def _add_character(user_id: int, token: str, name: str, wow_class: str, role: str) -> None:
    """Après la réponse « en cours… » : l'armurerie peut mettre plus de trois secondes."""
    with session_factory()() as db:
        user = db.get(User, user_id)
        result = services.create_character(db, user, name, wow_class, role)
        text = ("✅ " if result.ok else "❌ ") + result.message
        if result.ok:
            text += "\nTu peux maintenant t'inscrire aux raids (`/inscription`, ou le bouton sous l'annonce)."
        elif "classe" in result.message:
            text += "\nRelance la commande en remplissant l'option `classe`."
        bot.followup(token, text)


# ---------- Inscription ----------

def _sign_up(db: Session, raid: Raid, user: User, character: Character | None, role: str = "",
             update: bool = False) -> dict:
    if not character:
        return _no_character()
    result = services.sign_up(db, raid, character, user, role=role)
    if not result.ok:
        return _say(f"❌ {result.message}", update=update)
    raid = services.load_raid(db, raid.public_id)
    entry = next(s for s in raid.signups if s.character_id == character.id)
    text = (f"✅ **{character.name}** est inscrit à **{notify._clean(raid.title)}** en {ROLES[entry.role]}."
            if entry.status != "bench" else f"🪑 **{character.name}** reste sur le banc (décision d'un officier).")
    pid = raid.public_id
    roles = _row(*[bot._button(label, f"ro:{pid}:{character.id}:{key}", 1 if key == entry.role else 2)
                   for key, label in ROLES.items()])
    actions = _row(bot._button("Réserver", f"rv:{pid}", 3, raid.status != "open"),
                   bot._button("Mes réserves", f"mr:{pid}"))
    return _say(text + "\nChange de rôle ci-dessous si besoin.", [roles, actions], update)


def _decline(db: Session, raid: Raid, user: User, update: bool = False) -> dict:
    mine = {c.id for c in user.characters}
    entry = next((s for s in raid.signups if s.character_id in mine), None)
    character = entry.character if entry else services.main_character(user)
    if not character:
        return _no_character()
    result = services.sign_up(db, raid, character, user, status="declined")
    if not result.ok:
        return _say(f"❌ {result.message}", update=update)
    return _say(f"👋 **{character.name}** est noté absent pour **{notify._clean(raid.title)}**. "
                "Tu peux te réinscrire à tout moment.", update=update)


# ---------- Réserves ----------

def _signed_character(db: Session, raid: Raid, user: User) -> tuple[Character | None, str]:
    """Le personnage inscrit du joueur ; l'inscrit avec son personnage principal s'il ne l'était pas."""
    signup = services.active_signup(raid, user)
    if signup:
        return signup.character, ""
    character = services.main_character(user)
    if not character:
        return None, ""
    result = services.sign_up(db, raid, character, user)
    if not result.ok:
        return None, result.message
    return character, f"Tu n'étais pas inscrit : **{character.name}** vient de l'être.\n"


def _add_reserve(db: Session, raid: Raid, user: User, item_id: str, update: bool = False) -> dict:
    if raid.status != "open":
        return _say("❌ Les réserves de ce raid sont verrouillées.", update=update)
    if not item_id.isdigit():
        return _say("❌ Choisis l'objet dans la liste que Discord propose pendant la saisie.", update=update)
    character, note = _signed_character(db, raid, user)
    if not character:
        return _say(f"❌ {note}", update=update) if note else _no_character()
    raid = services.load_raid(db, raid.public_id)
    current = [r.item_id for r in sorted(raid.reserves, key=lambda r: r.id) if r.character_id == character.id]
    rules = effective_rules(db, raid)
    if len(current) >= rules.tokens_per_raid:
        return _reserves_view(db, raid, character, f"❌ Tes {rules.tokens_per_raid} jeton(s) sont déjà posés : "
                              "retires-en un avant d'en poser un autre.\n", update)
    result = services.save_reserves(db, raid, character, user, current + [int(item_id)])
    raid = services.load_raid(db, raid.public_id)
    head = note + ("✅ Jeton posé.\n" if result.ok else f"❌ {result.message}\n")
    return _reserves_view(db, raid, character, head, update)


def _my_reserves(db: Session, raid: Raid, user: User, update: bool = False) -> dict:
    signup = services.active_signup(raid, user)
    if not signup:
        return _say(f"Tu n'es pas inscrit à **{notify._clean(raid.title)}**. Inscris-toi avec `/inscription` "
                    "ou le bouton sous l'annonce.", update=update)
    return _reserves_view(db, raid, signup.character, "", update)


def _reserves_view(db: Session, raid: Raid, character: Character, head: str = "", update: bool = False) -> dict:
    """Les jetons du personnage dans ce raid, avec un bouton pour retirer chacun."""
    rules = effective_rules(db, raid)
    mine = sorted((r for r in raid.reserves if r.character_id == character.id), key=lambda r: r.id)
    bonus = {i: b.bonus for i, b in character_bonuses(db, raid, character, rules).items()}
    lines = [f"{head}**{notify._clean(raid.title)}** — {character.name} — jetons : **{len(mine)}/{rules.tokens_per_raid}**"]
    for r in mine:
        lines.append(f"• {r.item.name}" + (f" — bonus **+{bonus[r.item_id]}**" if bonus.get(r.item_id) else ""))
    if not mine:
        lines.append("Aucune réserve pour l'instant.")
    opened = raid.status == "open"
    if not opened:
        lines.append("🔒 Les réserves sont verrouillées.")
    pid = raid.public_id
    rows = []
    if mine and opened:
        rows.append(_row(*[bot._button(f"Retirer {r.item.name}", f"rm:{pid}:{r.id}", 4) for r in mine[:5]]))
    rows.append(_row(bot._button("Ajouter une réserve", f"rv:{pid}", 3, not opened or len(mine) >= rules.tokens_per_raid),
                     bot._link("Table de butin complète", f"{_site()}/raids/{pid}#reserves")))
    return _say("\n".join(lines), rows, update)


def _boss_menu(db: Session, raid: Raid, user: User, update: bool) -> dict:
    if raid.status != "open":
        return _say("❌ Les réserves de ce raid sont verrouillées.", update=update)
    character, note = _signed_character(db, raid, user)
    if not character:
        return _say(f"❌ {note}", update=update) if note else _no_character()
    rules = effective_rules(db, raid)
    bosses = []
    for boss, _ in _reservable(db, raid, character, rules):
        if boss not in bosses:
            bosses.append(boss)
    if not bosses:
        return _say(f"{note}La table de butin de ce raid est vide pour l'instant. Regarde sur {_site()}/raids/{raid.public_id}",
                    update=update)
    options = [{"label": (boss or "Autres")[:100], "value": str(i)} for i, boss in enumerate(bosses)]
    return _say(f"{note}**{notify._clean(raid.title)}** — {character.name}\nSur quel boss tombe l'objet ? "
                "(ou tape `/reserve` et quelques lettres du nom)",
                [_row(_select(f"rvb:{raid.public_id}", "Choisir un boss", options))], update)


def _item_menu(db: Session, raid: Raid, user: User, boss_index: int, page: int) -> dict:
    signup = services.active_signup(raid, user)
    character = signup.character if signup else services.main_character(user)
    rules = effective_rules(db, raid)
    reservable = _reservable(db, raid, character, rules)
    bosses = []
    for boss, _ in reservable:
        if boss not in bosses:
            bosses.append(boss)
    if boss_index >= len(bosses):
        return _boss_menu(db, raid, user, True)
    boss = bosses[boss_index]
    items = [item for b, item in reservable if b == boss]
    bonus = {i: b.bonus for i, b in character_bonuses(db, raid, character, rules).items()} if character else {}
    chunk = items[page * PAGE:(page + 1) * PAGE]
    options = [{"label": (item.name + (f" (+{bonus[item.id]})" if bonus.get(item.id) else ""))[:100],
                "value": str(item.id), "description": (item.slot or "")[:100] or None} for item in chunk]
    options = [{k: v for k, v in o.items() if v is not None} for o in options]
    if len(items) > (page + 1) * PAGE:
        options.append({"label": "Suite de la liste…", "value": f"p{page + 1}"})
    pid = raid.public_id
    return _say(f"**{boss or 'Autres'}** — quel objet réserver ?",
                [_row(_select(f"rvi:{pid}:{boss_index}:{page}", "Choisir un objet", options)),
                 _row(bot._button("← Changer de boss", f"rv:{pid}"), bot._button("Mes réserves", f"mr:{pid}"))], True)


def _remove_reserve(db: Session, raid: Raid, user: User, reserve_id: str) -> dict:
    entry = db.get(Reserve, int(reserve_id)) if reserve_id.isdigit() else None
    mine = {c.id for c in user.characters}
    if not entry or entry.raid_id != raid.id or entry.character_id not in mine:
        return _my_reserves(db, raid, user, True)
    character = entry.character
    if raid.status != "open":
        return _reserves_view(db, raid, character, "❌ Les réserves sont verrouillées.\n", True)
    db.delete(entry)
    db.commit()
    notify.raid_touched(raid)
    raid = services.load_raid(db, raid.public_id)
    return _reserves_view(db, raid, character, "🗑️ Jeton retiré.\n", True)


# ---------- Boutons et menus ----------

def _component(db: Session, user: User, data: dict) -> dict:
    custom = str((data.get("data") or {}).get("custom_id") or "")
    values = (data.get("data") or {}).get("values") or []
    # Un clic sous l'annonce publique ouvre une réponse privée ; un clic dans une réponse privée la remplace.
    update = bool(int((data.get("message") or {}).get("flags") or 0) & 64)
    action, _, rest = custom.partition(":")
    parts = rest.split(":")
    raid = services.load_raid(db, parts[0]) if parts and parts[0] else None
    if not raid:
        return _say("Ce raid n'existe plus.", update=update)
    if action == "su":
        if not user.characters:
            return _no_character()
        if len(user.characters) == 1 or services.active_signup(raid, user):
            signup = services.active_signup(raid, user)
            return _sign_up(db, raid, user, signup.character if signup else user.characters[0], update=update)
        options = [{"label": c.name[:100], "value": str(c.id), "description": CLASSES.get(c.wow_class, "")[:100],
                    "default": c.is_main} for c in user.characters[:25]]
        return _say(f"Avec quel personnage t'inscrire à **{notify._clean(raid.title)}** ?",
                    [_row(_select(f"suc:{raid.public_id}", "Choisir un personnage", options))], update)
    if action == "suc":
        return _sign_up(db, raid, user, _own(user, values[0] if values else None), update=True)
    if action == "ro" and len(parts) == 3:
        character = _own(user, parts[1])
        return _sign_up(db, raid, user, character, parts[2], update=True) if character else _no_character()
    if action == "ab":
        return _decline(db, raid, user, update)
    if action == "rv":
        return _boss_menu(db, raid, user, update)
    if action == "rvb":
        return _item_menu(db, raid, user, int(values[0]) if values and values[0].isdigit() else 0, 0)
    if action == "rvi" and len(parts) == 3:
        value = values[0] if values else ""
        if value.startswith("p") and value[1:].isdigit():
            return _item_menu(db, raid, user, int(parts[1]) if parts[1].isdigit() else 0, int(value[1:]))
        return _add_reserve(db, raid, user, value, update=True)
    if action == "mr":
        return _my_reserves(db, raid, user, update)
    if action == "rm" and len(parts) == 2:
        return _remove_reserve(db, raid, user, parts[1])
    return _say("Action inconnue.", update=update)
