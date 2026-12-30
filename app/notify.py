"""Annonces dans un salon Discord : un message par événement, jamais de rafale.

Le bot les poste s'il est branché : il retient chaque message, qui suit alors le raid s'il change de salon et quitte
le salon une fois le raid passé. Sans bot, un webhook suffit (DISCORD_WEBHOOK_URL), mais ses messages restent.
"""

import logging
import threading
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .config import get_settings
from .i18n import t
from .models import Raid, Signup

log = logging.getLogger("srplus.notify")
ALLOWED_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")
MAX_LENGTH = 1900


def webhook_enabled() -> bool:
    return get_settings().discord_webhook_url.startswith(ALLOWED_PREFIXES)


def enabled() -> bool:
    """Vrai si un salon reçoit les annonces : par webhook, ou par le bot."""
    from . import discord_bot
    return webhook_enabled() or discord_bot.can_announce()


def _post(payload: dict, channel: str = "") -> bool:
    """Envoie par le bot dans `channel` (vide = le salon par défaut) ; sans bot, par le webhook."""
    from . import discord_bot
    if discord_bot.can_announce():
        return discord_bot.post_channel(payload, channel)
    if not webhook_enabled():
        return False
    try:
        r = httpx.post(get_settings().discord_webhook_url, json=payload, timeout=10)
        if r.status_code >= 300:
            log.warning("webhook Discord : réponse %s", r.status_code)
        return r.status_code < 300
    except httpx.HTTPError as exc:
        log.warning("webhook Discord injoignable : %s", type(exc).__name__)
        return False


def payload(content: str, mention_ids: list[str] | None = None) -> dict:
    if len(content) > MAX_LENGTH:
        content = content[:MAX_LENGTH].rsplit("\n", 1)[0] + t("\n…")
    # Seuls les joueurs explicitement visés sont notifiés : ni @everyone, ni rôle, quel que soit le texte.
    return {"content": content, "allowed_mentions": {"parse": [], "users": (mention_ids or [])[:100]}}


def dispatch(message: dict, raid: Raid | None = None) -> None:
    """Envoie sans bloquer la requête en cours, dans le salon du raid s'il est donné. Ne fait rien si aucun salon
    ne reçoit les annonces."""
    from . import discord_bot
    if raid is not None and discord_bot.can_announce():
        discord_bot.later(discord_bot.post_note, raid.id, message, False)  # retenu : il suit le raid s'il change de salon
    elif enabled():
        threading.Thread(target=_post, args=(message,), daemon=True).start()


def dispatch_for(raid: Raid, message: dict) -> None:
    """Comme `dispatch`, pour un message qui ne vaut que jusqu'au raid : posté par le bot, il partira avec l'annonce."""
    from . import discord_bot
    if discord_bot.can_announce():
        discord_bot.later(discord_bot.post_note, raid.id, message)
    else:
        dispatch(message)


def raid_announced(raid: Raid) -> None:
    """Raid créé : annonce à boutons si le bot est là, simple message par webhook sinon."""
    from . import discord_bot
    if discord_bot.can_announce():
        discord_bot.publish_soon(raid.id)
    else:
        dispatch(raid_created(raid))


def raid_touched(raid: Raid) -> None:
    """Inscription, réserve ou statut changé : l'annonce du bot est remise à jour."""
    from . import discord_bot
    if discord_bot.can_announce() and raid.id:
        discord_bot.publish_soon(raid.id)


def send_reminder(raid: Raid) -> None:
    """Rappel avant la fermeture des réserves : en privé par le bot, sinon avec mentions dans le salon."""
    from . import discord_bot
    if discord_bot.ready():
        discord_bot.later(discord_bot.remind, raid.id)
    else:
        dispatch(raid_reminder(raid))


def send_maybe_reminder(raid: Raid) -> None:
    """Relance des « Peut-être » : en privé par le bot, sinon avec mentions dans le salon."""
    from . import discord_bot
    if discord_bot.ready():
        discord_bot.later(discord_bot.remind_maybe, raid.id)
    else:
        names, ids = _mentions(_maybe(raid))
        if names:
            dispatch(payload(t("❔ **{raid}** ({when}) : {names}, vous êtes en « Peut-être ». Dites si vous venez ou "
                               "non, sinon vous passez après les inscrits fermes.\n{url}", raid=_clean(raid.title),
                               when=_when(raid.starts_at), names=names, url=raid_url(raid)), ids))


def _maybe(raid: Raid) -> list[Signup]:
    return [s for s in raid.signups if s.status == "tentative"]


def raid_url(raid: Raid) -> str:
    return f"{get_settings().public_url.rstrip('/')}/raids/{raid.public_id}"


def _when(value) -> str:
    days = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
    return t("{weekday} {date} à {time}", weekday=t(days[value.weekday()]), date=f"{value:%d/%m}", time=f"{value:%H:%M}")


def _clean(text: str) -> str:
    """Neutralise la mise en forme et les mentions dans un nom saisi par un joueur."""
    return "".join(c for c in text if c not in "*_`~|@<>\\").strip()


def _missing(raid: Raid) -> list[Signup]:
    """Inscrits sans aucune réserve."""
    from .rules import is_ms_os
    if is_ms_os(raid):
        return []  # raid sans réserve : personne n'est en retard
    reserved = {r.character_id for r in raid.reserves}
    return [s for s in raid.signups if s.status in ("signed", "confirmed") and s.character_id not in reserved]


def _mentions(signups: list[Signup]) -> tuple[str, list[str]]:
    """Mentionne les joueurs qui ont un vrai compte Discord, nomme les autres."""
    parts, ids = [], []
    for s in signups:
        discord_id = s.character.user.discord_id
        if discord_id.isdigit():
            parts.append(f"<@{discord_id}>")
            ids.append(discord_id)
        else:
            parts.append(_clean(s.character.name))
    return ", ".join(parts), ids


def raid_created(raid: Raid) -> dict:
    from .rules import is_ms_os
    ms = is_ms_os(raid)
    lines = [t("📅 **Nouveau raid : {raid}** — {instance}, {starts_at}.",
               raid=_clean(raid.title), instance=_clean(raid.instance.name), starts_at=_when(raid.starts_at))]
    if raid.lock_at and not ms:
        lines.append(t("Réserves ouvertes jusqu'au {lock_at}.", lock_at=_when(raid.lock_at)))
    lines.append(t("Inscription : {raid}", raid=raid_url(raid)) if ms
                 else t("Inscription et réserves : {raid}", raid=raid_url(raid)))
    return payload("\n".join(lines))


def raid_reminder(raid: Raid) -> dict:
    deadline = raid.lock_at or raid.starts_at
    lines = [t("⏰ **{raid}** : les réserves ferment {deadline}.", raid=_clean(raid.title), deadline=_when(deadline))]
    names, ids = _mentions(_missing(raid))
    if names:
        lines.append(t("Il manque celles de : {names}", names=names))
    lines.append(raid_url(raid))
    return payload("\n".join(lines), ids)


def raid_locked(raid: Raid) -> dict:
    present = [s for s in raid.signups if s.status in ("signed", "confirmed")]
    lines = [t("🔒 **{raid}** : réserves verrouillées. {present} inscrit(s), {reserves} jeton(s) posé(s).",
               raid=_clean(raid.title), present=len(present), reserves=len(raid.reserves))]
    missing = ", ".join(_clean(s.character.name) for s in _missing(raid))
    if missing:
        lines.append(t("Sans réserve : {missing}", missing=missing))
    lines.append(raid_url(raid))
    return payload("\n".join(lines))


def roster_locked(raid: Raid) -> dict:
    """Le roster arrêté : pris, remplaçants, non pris. Les joueurs concernés sont mentionnés."""
    from .rules import is_ms_os
    lines, ids = [t("📋 **{raid}** ({starts_at}) : le roster est bouclé.",
                    raid=_clean(raid.title), starts_at=_when(raid.starts_at))], []
    for key, label in (("confirmed", "✅ Pris"), ("bench", t("🪑 Remplaçants")), ("out", t("Non pris"))):
        rows = sorted((s for s in raid.signups if s.status == key), key=lambda s: s.character.name)
        if rows:
            names, mentioned = _mentions(rows)
            ids += mentioned
            lines.append(f"{label} ({len(rows)}) : {names}")
    lines.append(("" if is_ms_os(raid) else t("Un non pris garde son bonus tel quel. ")) + raid_url(raid))
    return payload("\n".join(lines)[:1900], ids)


def raid_done(raid: Raid, report: dict | None = None) -> dict:
    """Le bilan du soir : butin, bonus qui montent, prochain raid. `report` vient de `insights.raid_report`."""
    lines = [t("🏆 **{raid}** terminé.", raid=_clean(raid.title))]
    if report:
        lines[0] += f" {len(report['groups']['taken'])} joueur(s), {len(raid.awards)} objet(s)."
    for a in sorted(raid.awards, key=lambda a: a.id):
        bonus = f" (bonus +{a.bonus})" if a.bonus else ""
        lines.append(f"• {_clean(a.item.name)} → {_clean(a.character.name)}{bonus}")
    if not raid.awards:
        lines.append(t("Aucun objet attribué."))
    rises = [c for c in (report or {}).get("changes", []) if c["after"] > c["before"]]
    if rises:
        lines.append(t("📈 **Bonus en hausse**"))
        for c in rises[:12]:
            lines.append(f"• {_clean(c['character'].name)} : {_clean(c['item'].name)} +{c['before']} → **+{c['after']}**")
        if len(rises) > 12:
            lines.append(t("… et {rises} autre(s)", rises=len(rises) - 12))
    if report and report.get("next"):
        lines.append(t("📅 Prochain raid : {next}, {starts_at}",
                       next=_clean(report['next'].title), starts_at=_when(report['next'].starts_at)))
    lines.append(t("Bilan complet : {raid}/bilan", raid=raid_url(raid)))
    return payload("\n".join(lines)[:1950])


def send_due_reminders(db: Session, now) -> int:
    """Un rappel, une seule fois par raid, dans les heures qui précèdent la fermeture des réserves."""
    hours = get_settings().reminder_hours
    from . import discord_bot
    from .rules import is_ms_os
    if hours <= 0 or not (enabled() or discord_bot.ready()):
        return send_due_maybe_reminders(db, now)
    sent = 0
    raids = db.scalars(
        select(Raid).where(Raid.status == "open", Raid.reminded_at.is_(None))
        .options(selectinload(Raid.signups).selectinload(Signup.character), selectinload(Raid.reserves),
                 selectinload(Raid.instance))
    ).all()
    for raid in raids:
        if is_ms_os(raid):
            continue  # MS > OS +1 : aucune réserve ne ferme, rien à rappeler
        deadline = raid.lock_at or raid.starts_at
        if deadline - timedelta(hours=hours) <= now < deadline:
            raid.reminded_at = now  # marqué avant l'envoi : au pire un rappel manque, jamais deux
            db.commit()
            send_reminder(raid)
            sent += 1
    return sent + send_due_maybe_reminders(db, now)


def send_due_maybe_reminders(db: Session, now) -> int:
    """Une relance, une seule fois par raid, aux « Peut-être » : dans les heures qui précèdent le début du raid."""
    hours = get_settings().maybe_reminder_hours
    from . import discord_bot
    if hours <= 0 or not (enabled() or discord_bot.ready()):
        return 0
    sent = 0
    raids = db.scalars(
        select(Raid).where(Raid.status != "done", Raid.maybe_reminded_at.is_(None))
        .options(selectinload(Raid.signups).selectinload(Signup.character), selectinload(Raid.instance))
    ).all()
    for raid in raids:
        if raid.starts_at - timedelta(hours=hours) <= now < raid.starts_at and _maybe(raid):
            raid.maybe_reminded_at = now  # marqué avant l'envoi : au pire une relance manque, jamais deux
            db.commit()
            send_maybe_reminder(raid)
            sent += 1
    return sent


def close_due_signups(db: Session, now) -> int:
    """Verrouille à l'heure dite les raids MS > OS +1 : l'annonce grise ses boutons sans attendre une visite du site."""
    from . import services
    from .rules import is_ms_os
    due = [r.public_id for r in db.scalars(select(Raid).where(Raid.status == "open", Raid.lock_at <= now)) if is_ms_os(r)]
    for pid in due:
        services.load_raid(db, pid)  # la lecture verrouille le raid échu et met son annonce à jour
    return len(due)


def start_reminder_loop(stop: threading.Event) -> threading.Thread | None:
    from . import discord_bot
    if not (enabled() or discord_bot.ready()):
        return None
    from .db import session_factory
    from .deps import now_local

    def loop():
        while not stop.wait(300):
            try:
                with session_factory()() as db:
                    close_due_signups(db, now_local())
                    send_due_reminders(db, now_local())
                discord_bot.tidy()
                discord_bot.sweep()
            except Exception:
                log.exception("rappels Discord")

    thread = threading.Thread(target=loop, name="discord-reminders", daemon=True)
    thread.start()
    return thread
