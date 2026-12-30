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
from . import external, notify, raid_types, services
from .config import get_settings
from .db import get_db, session_factory
from .deps import audit, now_local, to_timestamp
from .engine import character_bonuses
from .i18n import t
from .models import CLASSES, RAID_STATUS, ROLES, Character, Raid, Reserve, User
from .routes_core import loot_by_boss
from .rules import Rules, effective_rules, guild_rules, is_ms_os, signups_closed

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
    if data.get("type") in (2, 4) and isinstance(data.get("data"), dict):
        # Commande ou saisie assistée : on ramène les noms affichés par Discord à ceux que le code connaît.
        data["data"]["name"] = bot.canonical(str(data["data"].get("name") or ""))
        for option in data["data"].get("options") or []:
            option["name"] = bot.canonical(str(option.get("name") or ""))
    guild = get_settings().discord_guild_id
    if guild and str(data.get("guild_id") or "") != guild:
        return _say(t("Ce bot ne répond que sur le serveur Discord de la guilde."))
    user = _user(db, data)
    if data.get("type") == 4:
        return {"type": 8, "data": {"choices": _autocomplete(db, user, data) if user else []}}
    if not user:
        return _say(t("Ton compte a été bloqué par un officier."))
    reply = _answer(db, user, data)
    bot.vanish_later(data, reply)
    return reply


def _answer(db: Session, user: User, data: dict) -> dict:
    try:
        if data.get("type") == 2:
            return _command(db, user, data)
        if data.get("type") == 3:
            return _component(db, user, data)
        if data.get("type") == 5:
            return _modal(user, data)
    except Exception:
        bot.log.exception("interaction Discord")
        return _say(t("Une erreur est survenue. Réessaie, ou passe par le site."))
    return _say(t("Action inconnue."))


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


def _date_line(raid: Raid) -> str:
    """La date du raid sur sa propre ligne : le même nom revient chaque semaine, lui seul ne dit pas de quel raid
    on parle."""
    return f"\n📅 {_when(raid.starts_at)} (<t:{to_timestamp(raid.starts_at)}:R>)"


def _no_raid() -> dict:
    return _say(t("Aucun raid n'est ouvert pour l'instant."))


def _no_character(pid: str = "-", update: bool = False) -> dict:
    """Pas de personnage : un bouton ouvre la saisie du nom, puis l'action demandée reprend toute seule."""
    then = t(" Je t'inscris au raid juste après.") if pid != "-" else ""
    return _say(t("Tu n'as pas encore de personnage. Ajoute-le ici, son nom suffit.{then}", then=then),
                [_row(bot._button(t("Ajouter mon personnage"), f"pa:{pid}", 3),
                      bot._link(t("Sur le site"), f"{_site()}/personnages"))], update)


def _character_modal(pid: str) -> dict:
    field = {"type": 4, "custom_id": "nom", "label": t("Nom du personnage"), "style": 1, "min_length": 2, "max_length": 64,
             "required": True, "placeholder": t("Prénom-Nom, comme en jeu")}
    return {"type": 9, "data": {"custom_id": f"pn:{pid}", "title": t("Ajouter mon personnage"), "components": [_row(field)]}}


def _modal(user: User, data: dict) -> dict:
    """Nom saisi dans la fenêtre : l'armurerie peut être lente, la suite arrive après un « en cours… »."""
    custom = str((data.get("data") or {}).get("custom_id") or "")
    fields = {c.get("custom_id"): c.get("value") for row in (data.get("data") or {}).get("components", [])
              for c in row.get("components", [])}
    if not custom.startswith("pn:"):
        return _say(t("Action inconnue."))
    bot.later(_add_character, user.id, data.get("token", ""), str(fields.get("nom") or ""), "", "", custom[3:])
    return {"type": 5, "data": {"flags": 64}}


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
    if name == "aide":
        return _help(db)
    raid = _pick_raid(db, user, options.get("raid"))
    if not raid:
        return _no_raid()
    if name == "inscription":
        character = _own(user, options.get("personnage")) or services.usual_character(db, user)
        return _sign_up(db, raid, user, character, str(options.get("role") or ""))
    if name == "absent":
        return _decline(db, raid, user)
    if name in ("reserve", "mes-reserves") and is_ms_os(raid):
        return _no_reserve(raid)
    if name == "reserve":
        return _add_reserve(db, raid, user, str(options.get("objet") or ""))
    if name == "mes-reserves":
        return _my_reserves(db, raid, user)
    if name == "gestion":
        return _manage(db, raid, user)
    return _say(t("Commande inconnue."))


def _own(user: User, char_id) -> Character | None:
    return next((c for c in user.characters if str(c.id) == str(char_id)), None) if char_id else None


def _cmd_raids(db: Session, user: User) -> dict:
    raids = services.open_raids(db)
    if not raids:
        return _no_raid()
    if len(raids) == 1:
        return _raid_panel(db, services.load_raid(db, raids[0].public_id), user)
    mine = {c.id: c for c in user.characters}
    lines, options = [], []
    for r in raids[:10]:
        signed = next((s for s in r.signups if s.character_id in mine and s.status != "declined"), None)
        present = sum(1 for s in r.signups if s.status != "declined")
        state = "" if r.status == "open" else " 🔒"
        lines.append(f"**{notify._clean(r.title)}**{state} — {_when(r.starts_at)} — {present} inscrit(s)")
        if signed and is_ms_os(r):
            lines.append(t("　✅ inscrit avec {character_id} (butin en MS > OS +1)",
                           character_id=mine[signed.character_id].name))
        elif signed:
            tokens = sum(1 for x in r.reserves if x.character_id == signed.character_id)
            lines.append(t("　✅ inscrit avec {character_id}, {tokens} jeton(s) posé(s)",
                           character_id=mine[signed.character_id].name, tokens=tokens))
        else:
            lines.append(t("　pas encore inscrit"))
        options.append({"label": r.title[:100], "value": r.public_id, "description": notify._when(r.starts_at)[:100]})
    return _say("\n".join(lines), [_row(_select("rp:-", t("Ouvrir un raid : s'inscrire, réserver…"), options))])


def _answers(raid: Raid, status: str) -> dict:
    """Les trois réponses, vues par le joueur : la sienne est en couleur et le dit, les autres servent à changer."""
    pid, shut = raid.public_id, signups_closed(raid)
    maybe, declined = status == "tentative", status == "declined"
    signed = not maybe and not declined
    decided = status in ("confirmed", "bench", "out")  # décision d'un officier : « Peut-être » ne la défait pas
    come = t("✅ Tu es inscrit") if signed else t("Finalement, je viens") if declined else t("Je viens")
    return _row(
        bot._button(come, f"su:{pid}", 3 if signed else 2, signed or (shut if declined else bool(raid.roster_at))),
        bot._button(t("❔ Tu es en peut-être") if maybe else t("Peut-être"), f"pe:{pid}", 1 if maybe else 2,
                    maybe or decided or (declined and shut)),
        bot._button(t("👋 Tu es absent") if declined else t("Absent"), f"ab:{pid}", 4 if declined else 2,
                    declined or raid.status == "done"))


def _raid_panel(db: Session, raid: Raid | None, user: User, update: bool = False) -> dict:
    """Un raid vu par le joueur : où il en est, et le bouton de sa prochaine étape."""
    if not raid:
        return _say(t("Ce raid n'existe plus."), update=update)
    state = services.player_state(db, raid, user)
    pid, step, entry = raid.public_id, state["step"], state["signup"]
    shut = signups_closed(raid)
    lines = [f"**{notify._clean(raid.title)}** — {_when(raid.starts_at)} — {RAID_STATUS[raid.status].lower()}"]
    buttons, answers = [], []
    if step == "character":
        lines.append(t("Tu n'as pas encore de personnage : ajoute-le, je t'inscris dans la foulée."))
        buttons = [bot._button(t("Ajouter mon personnage"), f"pa:{pid}", 3)]
    elif step == "signup":
        lines.append(t("Le roster est bouclé : demande une place à un officier.") if raid.roster_at
                     else t("Les inscriptions sont fermées : demande une place à un officier.") if shut
                     else t("Tu n'es pas encore inscrit."))
        buttons = [bot._button(t("S'inscrire"), f"su:{pid}", 3, shut),
                   bot._button(t("Peut-être"), f"pe:{pid}", 2, shut), bot._button(t("Absent"), f"ab:{pid}", 4)]
    elif step == "declined":
        lines.append(t("Tu es noté absent."))
        answers = [_answers(raid, "declined")]
    elif step == "done":
        lines.append(t("Ce raid est terminé.") if is_ms_os(raid) else t("Ce raid est terminé. Tes bonus : commande `/bonus`."))
    else:
        ms = is_ms_os(raid)
        verdict = {"confirmed": "✅ Pris", "bench": t("🪑 Remplaçant"), "tentative": t("❔ Peut-être"),
                   "out": t("Non pris cette fois") if ms else t("Non pris cette fois (ton bonus ne bouge pas)")}
        tail = t("butin en **MS > OS +1**, rien à réserver") if ms else t("jetons posés : **{tokens}/{allowed}**",
                                                                         tokens=state['tokens'], allowed=state['allowed'])
        lines.append(f"{verdict.get(entry.status, '✅ Inscrit')} avec **{entry.character.name}** ({ROLES[entry.role]}) — {tail}")
        if entry.status == "tentative":
            lines.append(t("Tu passes après les inscrits fermes tant que tu n'as pas confirmé."))
        if step == "reserve":
            lines.append(t("Il te reste des réserves à poser."))
        answers = [_answers(raid, entry.status)]
        buttons = [] if ms else [bot._button(t("Réserver"), f"rv:{pid}", 3 if step == "reserve" else 2, step != "reserve"),
                                  bot._button(t("Mes réserves"), f"mr:{pid}")]
    if user.is_officer:
        buttons.append(bot._button(t("Gestion"), f"gs:{pid}"))
    buttons.append(bot._link(t("Sur le site"), f"{_site()}/raids/{pid}"))
    rows = [_row(*buttons[:5])] + ([_row(*buttons[5:])] if buttons[5:] else [])  # cinq boutons au plus par rangée
    return _say("\n".join(lines), answers + rows, update)


def _help(db: Session) -> dict:
    per_drop = guild_rules(db).trigger == "per_drop"
    return _say("\n".join([
        t("**Comment ça marche**"),
        t("1. **Inscris-toi** au raid : bouton « S'inscrire » sous l'annonce, ou `/inscription`."),
        t("2. **Réserve** les objets que tu veux : bouton « Réserver », ou `/reserve` suivi de quelques lettres du nom."),
        t("3. Si l'objet tombe, les joueurs qui l'ont réservé lancent les dés entre eux."),
        t("4. Tu ne l'as pas eu ? Garde ta réserve : ton **bonus** au jet grandit chaque fois que l'objet tombe et "
          "part à un autre (`/bonus`).") if per_drop else
        t("4. Tu ne l'as pas eu ? Garde ta réserve : ton **bonus** au jet grandit à chaque raid (`/bonus`)."),
        "",
        t("`/raids` : les prochains raids et où tu en es · `/mes-reserves` : voir ou retirer tes jetons · `/absent` : "
          "prévenir que tu ne viens pas · `/personnage` : ajouter un personnage."),
    ]), [_row(bot._link(t("Ouvrir le site"), _site()))])


# ---------- Officiers ----------

def _manage(db: Session, raid: Raid, user: User, update: bool = False, head: str = "") -> dict:
    """L'état du raid pour un officier, avec les deux gestes qui pressent : verrouiller et relancer."""
    if not user.is_officer:
        return _say(t("Cette commande est réservée aux officiers."), update=update)
    present = [s for s in raid.signups if s.status not in ("declined", "out", "tentative")]
    maybe = len(notify._maybe(raid))
    by_role = " · ".join(f"{bot.ROLE_ICONS[key]} {sum(1 for s in present if s.role == key)}" for key in ROLES)
    missing = sorted(notify._clean(s.character.name) for s in notify._missing(raid))
    lines = [f"{head}**{notify._clean(raid.title)}** — {_when(raid.starts_at)} — {RAID_STATUS[raid.status].lower()}",
             f"Inscrits : **{len(present)}/{raid.instance.size}** ({by_role})"
             + (t(" · ❔ {maybe} peut-être", maybe=maybe) if maybe else "")
             + (t(" — butin en MS > OS +1") if is_ms_os(raid) else t(" — jetons posés : **{reserves}**",
                                                                    reserves=len(raid.reserves)))]
    if raid.status == "open" and raid.lock_at:
        lines.append(t("Verrouillage automatique : {lock_at}", lock_at=_when(raid.lock_at)))
    tally = {key: sum(1 for s in raid.signups if s.status == key) for key in ("signed", "confirmed", "bench", "out")}
    lines.append(f"Roster {t("bouclé") if raid.roster_at else 'ouvert'} : {tally['confirmed']} pris, "
                 f"{tally['bench']} remplaçant(s), {tally['out']} non pris, {tally['signed']} à classer")
    if missing and raid.status != "done":
        lines.append(t("Sans réserve ({missing}) : {missing2}", missing=len(missing), missing2=', '.join(missing[:40])))
    elif present and raid.status != "done" and not is_ms_os(raid):
        lines.append(t("Tous les inscrits ont réservé."))
    pid = raid.public_id
    actions = []
    if raid.status == "open" and is_ms_os(raid):
        actions = [bot._button(t("Verrouiller le raid"), f"gl:{pid}:locked", 1)]
    elif raid.status == "open":
        actions = [bot._button(t("Verrouiller les réserves"), f"gl:{pid}:locked", 1),
                   bot._button(t("Rappel aux sans-réserve"), f"gr:{pid}", 2, not missing)]
    elif raid.status == "locked":
        actions = [bot._button(t("Rouvrir le raid") if is_ms_os(raid) else t("Rouvrir les réserves"), f"gl:{pid}:open")]
    actions.append(bot._button("Actualiser", f"gs:{pid}"))
    links = _row(bot._link(t("Roster et présences"), f"{_site()}/raids/{pid}#gestion"),
                 bot._link("Export Gargul", f"{_site()}/raids/{pid}/gargul"),
                 bot._link(t("Raid en direct"), f"{_site()}/raids/{pid}/direct"))
    return _say("\n".join(lines), [_row(*actions), links], update)


def _manage_status(db: Session, raid: Raid, user: User, status: str) -> dict:
    if not user.is_officer:
        return _say(t("Cette action est réservée aux officiers."), update=True)
    if status not in ("open", "locked") or raid.status == "done":
        return _manage(db, raid, user, True, t("❌ Un raid se termine ou se rouvre depuis le site.\n"))
    if status == "open" and raid.lock_at and now_local() >= raid.lock_at:
        raid.lock_at = None  # sinon le raid se reverrouillerait aussitôt
    changed = services.set_status(db, raid, status)
    audit(db, user, "raid.statut", f"{raid.title} : {RAID_STATUS[status]} (depuis Discord)")
    db.commit()
    if changed:
        services.status_changed(raid)
    raid = services.load_raid(db, raid.public_id)
    if is_ms_os(raid):
        head = t("✅ Raid verrouillé.\n") if status == "locked" else t("✅ Raid rouvert.\n")
    else:
        head = t("✅ Réserves verrouillées.\n") if status == "locked" else t("✅ Réserves rouvertes.\n")
    return _manage(db, raid, user, True, head)


def _manage_remind(db: Session, raid: Raid, user: User) -> dict:
    if not user.is_officer:
        return _say(t("Cette action est réservée aux officiers."), update=True)
    if raid.status != "open":
        return _manage(db, raid, user, True, t("❌ Les réserves ne sont plus ouvertes.\n"))
    count = len(notify._missing(raid))
    raid.reminded_at = now_local()
    audit(db, user, "raid.rappel", f"{raid.title} (depuis Discord)")
    db.commit()
    notify.send_reminder(raid)
    return _manage(db, raid, user, True, t("✅ Rappel envoyé en privé à {count} inscrit(s) sans réserve.\n", count=count))


def _cmd_bonus(db: Session, user: User) -> dict:
    if not user.characters:
        return _no_character()
    lines, instance = [], None
    several = len(user.characters) > 1
    per_drop = guild_rules(db).trigger == "per_drop"
    for b in services.user_bonuses(db, user)[:30]:
        if (b["type"], b["instance"]) != instance:  # un titre par instance, et par type de raid s'il n'est pas le défaut
            instance = (b["type"], b["instance"])
            kind = "" if b["type"].is_default else f" · {raid_types.label(b['type'])}"
            lines.append(f"**{b['instance'].name}**{kind}")
        name = b["item"].name if b["item"] else t("objet inconnu")
        after = t("plafond atteint") if b["capped"] else t("+{next} si tu le rates encore", next=b['next'])
        missed = (t("tombé {n} fois sans l'obtenir", n=b['attempts']) if per_drop
                  else t("{n} raid(s) sans l'obtenir", n=b['attempts']))
        lines.append(f"• {name} : **+{b['bonus']}** ({missed}) → {after}"
                     + (f" — {b['character'].name}" if several else ""))
    if not lines:
        if per_drop:
            return _say(t("Tu n'as aucun bonus en cours. Il naît quand un objet que tu as réservé tombe et part à un "
                          "autre, et grandit chaque fois que cela se reproduit. Un raid où l'objet ne tombe pas ne "
                          "change rien."))
        return _say(t("Tu n'as aucun bonus en cours. Il naît quand tu réserves un objet sans l'obtenir, et grandit à "
                      "chaque raid où tu le réserves de nouveau."))
    lines.append(t("Le bonus s'ajoute à ton jet quand l'objet tombe. Réserve le même objet à chaque raid pour le "
                   "garder."))
    return _say("\n".join(lines))


def _add_character(user_id: int, token: str, name: str, wow_class: str, role: str, pid: str = "-") -> None:
    """Après la réponse « en cours… » : l'armurerie peut mettre plus de trois secondes.

    `pid` : le raid d'où le joueur est parti ; une fois le personnage créé, il y est inscrit dans la foulée.
    """
    with session_factory()() as db:
        user = db.get(User, user_id)
        result = services.create_character(db, user, name, wow_class, role)
        if not result.ok:
            if not wow_class and result.need_class:
                # Armurerie muette : on demande la classe ici même, sans faire retaper le nom.
                name = " ".join(name.split())[:64]
                options = [{"label": label, "value": key} for key, label in CLASSES.items()]
                bot.followup(token, t("**{name}** n'est pas (encore) dans l'armurerie. Quelle est sa classe ?",
                                      name=notify._clean(name)),
                             [_row(_select(f"pc:{pid}:{name}", t("Choisir la classe"), options))])
            else:
                bot.followup(token, f"❌ {result.message}")
            return
        raid = services.load_raid(db, pid) if pid != "-" else None
        if raid and raid.status != "done":
            reply = _sign_up(db, raid, user, result.character)["data"]
            bot.followup(token, f"✅ {result.message}\n{reply['content']}", reply["components"])
            return
        raids = services.open_raids(db)
        rows = [_row(*[bot._button(f"S'inscrire : {r.title}"[:80], f"su:{r.public_id}", 3) for r in raids[:3]])] if raids else []
        bot.followup(token, f"✅ {result.message}" + (t("\nInscris-toi au prochain raid :") if raids else ""), rows)


# ---------- Inscription ----------

def _sign_up(db: Session, raid: Raid, user: User, character: Character | None, role: str = "",
             update: bool = False, status: str = "") -> dict:
    if not character:
        return _no_character(raid.public_id, update)
    if not status:  # un changement de rôle ou de spé garde la réponse donnée (« Peut-être » compris)
        known = next((s for s in raid.signups if s.character_id == character.id), None)
        status = "tentative" if known and known.status == "tentative" else "signed"
    result = services.sign_up(db, raid, character, user, role=role, status=status)
    if not result.ok:
        return _say(f"❌ {result.message}", update=update)
    raid = services.load_raid(db, raid.public_id)
    entry = next(s for s in raid.signups if s.character_id == character.id)
    if entry.status == "bench":
        text = t("🪑 **{character}** reste sur le banc (décision d'un officier).", character=character.name)
    elif entry.status == "tentative":
        text = t("❔ **Peut-être noté : pense à revenir confirmer**\n**{character}** est noté « Peut-être » pour **{raid}** "
                 "en {role}. Confirme dès que tu sais : sans réponse ferme, tu passes après les inscrits fermes.",
                 character=character.name, raid=notify._clean(raid.title), role=ROLES[entry.role])
    else:
        text = t("✅ **Inscription confirmée**\n**{character}** est inscrit à **{raid}** en {role}.",
                 character=character.name, raid=notify._clean(raid.title), role=ROLES[entry.role])
    text += _date_line(raid)
    pid = raid.public_id
    roles = _row(*[bot._button(label, f"ro:{pid}:{character.id}:{key}", 1 if key == entry.role else 2)
                   for key, label in ROLES.items()])
    ms = is_ms_os(raid)
    memo = {"rows": [], "suggest": None} if ms else services.memory(db, raid, character)
    actions = [] if ms else [bot._button(t("Réserver"), f"rv:{pid}", 2 if memo["suggest"] else 3, raid.status != "open"),
                             bot._button(t("Mes réserves"), f"mr:{pid}")]
    from .models import SPECS
    specs = SPECS.get(character.wow_class, {})
    rows = [_answers(raid, entry.status), roles]
    if specs:
        options = [{"label": t(label), "value": key, "description": t("Rôle : {role}", role=ROLES[role]),
                    "default": character.spec == key} for key, (label, role) in specs.items()]
        rows.append(_row(_select(f"sp:{pid}:{character.id}", t("Ta spécialisation"), options)))
    text += (t("\nChange de rôle ci-dessous si besoin.") if character.spec or not specs
             else t("\nChoisis ta **spécialisation** ci-dessous : elle s'affiche dans l'annonce et règle ton rôle."))
    if memo["rows"] and raid.status == "open":
        text += t("\nTes bonus ici : ") + ", ".join(f"{r['item'].name} **+{r['bonus']}**" for r in memo["rows"][:5])
    if memo["suggest"]:
        names = ", ".join(item.name for item, won in memo["last"]["items"] if item.id in memo["suggest"])
        text += t("\nLa dernière fois tu avais réservé : {names}.", names=names)
        actions.insert(0, bot._button(t("Reprendre mes réserves"), f"rl:{pid}", 3))
    if ms:
        text += t("\nButin en **MS > OS +1** : rien à réserver, ta spé principale passe avant ta spé secondaire.")
    return _say(text, [*rows, _row(*actions)] if actions else rows, update)


def _no_reserve(raid: Raid, update: bool = False) -> dict:
    return _say(t("**{raid}** se joue en **MS > OS +1** : pas de réserve à poser. Le butin va d'abord à la spé "
                  "principale, puis au plus petit compteur +1 de la soirée.",
                  raid=notify._clean(raid.title)),
                [_row(bot._link(t("Règles du raid"), f"{_site()}/raids/{raid.public_id}/regles"))], update)


def _decline(db: Session, raid: Raid, user: User, update: bool = False) -> dict:
    mine = {c.id for c in user.characters}
    entry = next((s for s in raid.signups if s.character_id in mine), None)
    character = entry.character if entry else services.main_character(user)
    if not character:
        return _say(t("C'est noté : tu n'as pas de personnage, donc pas d'inscription à annuler."), update=update)
    result = services.sign_up(db, raid, character, user, status="declined")
    if not result.ok:
        return _say(f"❌ {result.message}", update=update)
    return _say(t("👋 **Absence confirmée**\n**{character}** est noté absent pour **{raid}**.",
                  character=character.name, raid=notify._clean(raid.title)) + _date_line(raid),
                [_answers(raid, "declined")], update)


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
    return character, t("Tu n'étais pas inscrit : **{character}** vient de l'être.\n", character=character.name)


def _add_reserve(db: Session, raid: Raid, user: User, item_id: str, update: bool = False) -> dict:
    if raid.status != "open":
        return _say(t("❌ Les réserves de ce raid sont verrouillées."), update=update)
    if not item_id.isdigit():
        return _say(t("❌ Choisis l'objet dans la liste que Discord propose pendant la saisie."), update=update)
    character, note = _signed_character(db, raid, user)
    if not character:
        return _say(f"❌ {note}", update=update) if note else _no_character(raid.public_id, update)
    raid = services.load_raid(db, raid.public_id)
    current = [r.item_id for r in sorted(raid.reserves, key=lambda r: r.id) if r.character_id == character.id]
    rules = effective_rules(db, raid)
    if len(current) >= rules.tokens_per_raid:
        return _reserves_view(db, raid, character, t("❌ Tes {tokens_per_raid} jeton(s) sont déjà posés : retires-en un "
                                                     "avant d'en poser un autre.\n",
                                                     tokens_per_raid=rules.tokens_per_raid), update)
    result = services.save_reserves(db, raid, character, user, current + [int(item_id)])
    raid = services.load_raid(db, raid.public_id)
    head = note + (t("✅ Jeton posé.\n") if result.ok else f"❌ {result.message}\n")
    return _reserves_view(db, raid, character, head, update)


def _my_reserves(db: Session, raid: Raid, user: User, update: bool = False) -> dict:
    signup = services.active_signup(raid, user)
    if not signup:
        return _say(t("Tu n'es pas inscrit à **{raid}**. Inscris-toi avec `/inscription` ou le bouton sous l'annonce.",
                      raid=notify._clean(raid.title)) + _date_line(raid), update=update)
    return _reserves_view(db, raid, signup.character, "", update)


def _reserves_view(db: Session, raid: Raid, character: Character, head: str = "", update: bool = False) -> dict:
    """Les jetons du personnage dans ce raid, avec un bouton pour retirer chacun."""
    rules = effective_rules(db, raid)
    mine = sorted((r for r in raid.reserves if r.character_id == character.id), key=lambda r: r.id)
    memo = services.memory(db, raid, character)
    bonus = {r["item"].id: r for r in memo["rows"]}
    lines = [f"{head}**{notify._clean(raid.title)}** — {character.name} — jetons : **{len(mine)}/{rules.tokens_per_raid}**"
             + _date_line(raid)]
    for r in mine:
        b = bonus.get(r.item_id)
        more = "" if not b else (f" — bonus **+{b['bonus']}**"
                                 + ("" if b["capped"] or raid.status == "done" else t(" (+{next} si tu le rates encore)",
                                                                                      next=b['next'])))
        lines.append(f"• {r.item.name}{more}")
    if not mine:
        lines.append(t("Aucune réserve pour l'instant."))
    if memo["forgotten"]:
        lost = (t("repart de zéro si tu viens sans le réserver") if rules.on_change == "reset"
                else t("reste en banque sans grandir"))
        lines.append(t("⚠️ Bonus non repris : ") + ", ".join(f"{r['item'].name} (+{r['bonus']})" for r in memo["forgotten"][:5])
                     + f". Un bonus {lost}.")
    opened = raid.status == "open"
    if not opened:
        lines.append(t("🔒 Les réserves sont verrouillées."))
    pid = raid.public_id
    rows = []
    if mine and opened:
        rows.append(_row(*[bot._button(f"Retirer {r.item.name}", f"rm:{pid}:{r.id}", 4) for r in mine[:5]]))
    if memo["suggest"]:
        rows.append(_row(bot._button(t("Reprendre mes réserves du dernier raid"), f"rl:{pid}", 3)))
    rows.append(_row(bot._button(t("Ajouter une réserve"), f"rv:{pid}", 3, not opened or len(mine) >= rules.tokens_per_raid),
                     bot._link(t("Table de butin complète"), f"{_site()}/raids/{pid}#reserves")))
    return _say("\n".join(lines), rows, update)


def _boss_menu(db: Session, raid: Raid, user: User, update: bool) -> dict:
    if raid.status != "open":
        return _say(t("❌ Les réserves de ce raid sont verrouillées."), update=update)
    character, note = _signed_character(db, raid, user)
    if not character:
        return _say(f"❌ {note}", update=update) if note else _no_character(raid.public_id, update)
    rules = effective_rules(db, raid)
    bosses = []
    for boss, _ in _reservable(db, raid, character, rules):
        if boss not in bosses:
            bosses.append(boss)
    if not bosses:
        return _say(t("{note}La table de butin de ce raid est vide pour l'instant. Regarde sur {site}/raids/{public_id}",
                      note=note, site=_site(), public_id=raid.public_id),
                    update=update)
    options = [{"label": (boss or "Autres")[:100], "value": str(i)} for i, boss in enumerate(bosses)]
    starred = {r["item"].id for r in services.memory(db, raid, character)["forgotten"]}
    if starred:
        options = [{"label": t("⭐ Mes objets à bonus"), "value": "b",
                    "description": t("Ceux où ta chance a déjà grandi")}] + options[:24]
    return _say(t("{note}**{raid}** — {character}\nSur quel boss tombe l'objet ? (ou tape `/reserve` et quelques "
                  "lettres du nom)", note=note, raid=notify._clean(raid.title), character=character.name) + _date_line(raid),
                [_row(_select(f"rvb:{raid.public_id}", t("Choisir un boss"), options))], update)


def _item_menu(db: Session, raid: Raid, user: User, boss_index: int | str, page: int) -> dict:
    signup = services.active_signup(raid, user)
    character = signup.character if signup else services.main_character(user)
    rules = effective_rules(db, raid)
    reservable = _reservable(db, raid, character, rules)
    bosses = []
    for boss, _ in reservable:
        if boss not in bosses:
            bosses.append(boss)
    bonus = {i: b.bonus for i, b in character_bonuses(db, raid, character, rules).items()} if character else {}
    if boss_index == "b":
        boss = t("⭐ Mes objets à bonus")
        items = sorted({item.id: item for _, item in reservable if bonus.get(item.id)}.values(), key=lambda i: -bonus[i.id])
    elif boss_index >= len(bosses):
        return _boss_menu(db, raid, user, True)
    else:
        boss = bosses[boss_index]
        items = [item for b, item in reservable if b == boss]
    if not items:
        return _boss_menu(db, raid, user, True)
    chunk = items[page * PAGE:(page + 1) * PAGE]
    options = [{"label": (item.name + (f" (+{bonus[item.id]})" if bonus.get(item.id) else ""))[:100],
                "value": str(item.id), "description": (item.slot or "")[:100] or None} for item in chunk]
    options = [{k: v for k, v in o.items() if v is not None} for o in options]
    if len(items) > (page + 1) * PAGE:
        options.append({"label": t("Suite de la liste…"), "value": f"p{page + 1}"})
    pid = raid.public_id
    return _say(t("**{autres}** — quel objet réserver ?", autres=boss or 'Autres'),
                [_row(_select(f"rvi:{pid}:{boss_index}:{page}", t("Choisir un objet"), options)),
                 _row(bot._button(t("← Changer de boss"), f"rv:{pid}"), bot._button(t("Mes réserves"), f"mr:{pid}"))], True)


def _boss_ref(value: str) -> int | str:
    return "b" if value == "b" else int(value) if value.isdigit() else 0


def _retake(db: Session, raid: Raid, user: User, update: bool) -> dict:
    """« Reprendre mes réserves » : les objets du dernier raid, moins ceux déjà obtenus."""
    signup = services.active_signup(raid, user)
    if not signup:
        return _my_reserves(db, raid, user, update)
    suggest = services.memory(db, raid, signup.character)["suggest"]
    if not suggest:
        return _reserves_view(db, raid, signup.character, t("Rien à reprendre : tes réserves sont déjà posées.\n"), update)
    result = services.save_reserves(db, raid, signup.character, user, suggest)
    raid = services.load_raid(db, raid.public_id)
    head = t("✅ Réserves du dernier raid reprises.\n") if result.ok else f"❌ {result.message}\n"
    return _reserves_view(db, raid, signup.character, head, update)


def _remove_reserve(db: Session, raid: Raid, user: User, reserve_id: str) -> dict:
    entry = db.get(Reserve, int(reserve_id)) if reserve_id.isdigit() else None
    mine = {c.id for c in user.characters}
    if not entry or entry.raid_id != raid.id or entry.character_id not in mine:
        return _my_reserves(db, raid, user, True)
    character = entry.character
    if raid.status != "open":
        return _reserves_view(db, raid, character, t("❌ Les réserves sont verrouillées.\n"), True)
    db.delete(entry)
    db.commit()
    notify.raid_touched(raid)
    raid = services.load_raid(db, raid.public_id)
    return _reserves_view(db, raid, character, t("🗑️ Jeton retiré.\n"), True)


# ---------- Boutons et menus ----------

def _component(db: Session, user: User, data: dict) -> dict:
    custom = str((data.get("data") or {}).get("custom_id") or "")
    values = (data.get("data") or {}).get("values") or []
    # Un clic sous l'annonce publique ouvre une réponse privée ; un clic dans une réponse privée la remplace.
    update = bool(int((data.get("message") or {}).get("flags") or 0) & 64)
    action, _, rest = custom.partition(":")
    parts = rest.split(":")
    if action == "pa":  # « Ajouter mon personnage » : la fenêtre de saisie du nom
        return _character_modal(parts[0] or "-")
    if action == "pc":  # classe choisie pour un personnage absent de l'armurerie
        pid, _, name = rest.partition(":")
        bot.later(_add_character, user.id, data.get("token", ""), name, values[0] if values else "", "", pid or "-")
        return {"type": 6}
    if action == "rp":  # raid choisi dans la liste de /raids
        return _raid_panel(db, services.load_raid(db, values[0]) if values else None, user, update)
    raid = services.load_raid(db, parts[0]) if parts and parts[0] else None
    if not raid:
        return _say(t("Ce raid n'existe plus."), update=update)
    if action == "su":
        if not user.characters:
            return _character_modal(raid.public_id)  # première fois : le nom du personnage, puis l'inscription suit
        if len(user.characters) == 1 or services.active_signup(raid, user):
            signup = services.active_signup(raid, user)
            return _sign_up(db, raid, user, signup.character if signup else user.characters[0], update=update,
                            status="signed")
        usual = services.usual_character(db, user)  # présélectionné : celui de la dernière inscription
        options = [{"label": c.name[:100], "value": str(c.id), "description": CLASSES.get(c.wow_class, "")[:100],
                    "default": c.id == usual.id} for c in user.characters[:25]]
        return _say(t("Avec quel personnage t'inscrire à **{raid}** ?", raid=notify._clean(raid.title)) + _date_line(raid),
                    [_row(_select(f"suc:{raid.public_id}", t("Choisir un personnage"), options))], update)
    if action == "suc":
        return _sign_up(db, raid, user, _own(user, values[0] if values else None), update=True, status="signed")
    if action == "pe":  # « Peut-être » : avec le personnage déjà inscrit, sinon celui de sa dernière inscription
        if not user.characters:
            return _character_modal(raid.public_id)
        signup = services.active_signup(raid, user)
        character = signup.character if signup else services.usual_character(db, user)
        return _sign_up(db, raid, user, character, update=update, status="tentative")
    if action == "ro" and len(parts) == 3:
        character = _own(user, parts[1])
        return _sign_up(db, raid, user, character, parts[2], update=True) if character else _no_character(raid.public_id, True)
    if action == "sp" and len(parts) == 2:  # spécialisation choisie : elle règle aussi le rôle de l'inscription
        character = _own(user, parts[1])
        if not character:
            return _no_character(raid.public_id, True)
        services.set_spec(db, character, values[0] if values else "", raid)
        return _sign_up(db, raid, user, character, update=True)
    if action == "ab":
        return _decline(db, raid, user, update)
    if action in ("rv", "rvb", "rvi", "mr", "rl", "rm") and is_ms_os(raid):
        return _no_reserve(raid, update)  # un vieux bouton d'avant le passage en MS > OS +1
    if action == "rv":
        return _boss_menu(db, raid, user, update)
    if action == "rvb":
        return _item_menu(db, raid, user, _boss_ref(values[0] if values else "0"), 0)
    if action == "rvi" and len(parts) == 3:
        value = values[0] if values else ""
        if value.startswith("p") and value[1:].isdigit():
            return _item_menu(db, raid, user, _boss_ref(parts[1]), int(value[1:]))
        return _add_reserve(db, raid, user, value, update=True)
    if action == "mr":
        return _my_reserves(db, raid, user, update)
    if action == "rl":
        return _retake(db, raid, user, update)
    if action == "rm" and len(parts) == 2:
        return _remove_reserve(db, raid, user, parts[1])
    if action == "gs":
        return _manage(db, raid, user, update)
    if action == "gl" and len(parts) == 2:
        return _manage_status(db, raid, user, parts[1])
    if action == "gr":
        return _manage_remind(db, raid, user)
    return _say(t("Action inconnue."), update=update)
