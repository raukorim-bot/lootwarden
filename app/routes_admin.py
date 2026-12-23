"""Administration : vue d'ensemble, diagnostics des connexions, bonus, joueurs invités, journal."""

import secrets
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from . import charter, discord_bot, external, loot, notify, raid_types
from .config import get_settings
from .db import get_db
from .deps import admin, audit, back, flash, now_local, officer, render
from .engine import standings
from .i18n import t
from .models import (
    CLASSES,
    ROLES,
    Adjustment,
    AuditLog,
    Award,
    Character,
    Instance,
    InstanceItem,
    Item,
    Raid,
    Signup,
    User,
)
from .rules import bonus_for, type_rules

router = APIRouter()


@router.get("/admin")
def admin_home(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    settings = get_settings()
    count = lambda model, *where: db.scalar(select(func.count()).select_from(model).where(*where))  # noqa: E731
    stats = {
        "Joueurs": count(User), "Personnages": count(Character),
        "Raids à venir": count(Raid, Raid.status != "done"), "Raids terminés": count(Raid, Raid.status == "done"),
        "Objets attribués": count(Award),
    }
    checks = [
        ("Connexion Discord", settings.discord_ready, "DISCORD_CLIENT_ID et DISCORD_CLIENT_SECRET"),
        (t("Serveur Discord de la guilde"), bool(settings.discord_guild_id),
         t("DISCORD_GUILD_ID — sans lui, tout compte Discord peut se connecter")),
        (t("Rôles d'officier Discord"), bool(settings.officer_role_ids),
         t("DISCORD_OFFICER_ROLE_IDS — sans eux, les rangs se donnent à la main")),
        (t("Rôles de raideur Discord"), bool(settings.raider_role_ids),
         t("DISCORD_RAIDER_ROLE_IDS — sans eux, tout membre du serveur peut s'inscrire aux raids")),
        (t("Administrateurs désignés"), bool(settings.admin_ids), "ADMIN_DISCORD_IDS"),
        ("Armurerie Battle.net", settings.blizzard_ready, "BLIZZARD_CLIENT_ID et BLIZZARD_CLIENT_SECRET"),
        (t("Tables de butin ForeverDB"), bool(settings.foreverdb_api_key), "FOREVERDB_API_KEY"),
        ("Annonces Discord", notify.enabled(),
         t("DISCORD_WEBHOOK_URL (simple message), ou le bot avec un salon d'annonce coché dans Règles, ou donné par "
           "DISCORD_CHANNEL_ID (annonce à boutons)")),
        ("Bot Discord (commandes et boutons)", discord_bot.ready(),
         t("DISCORD_BOT_TOKEN et DISCORD_PUBLIC_KEY, puis l'adresse des interactions à déclarer chez Discord")),
        (t("Cookies réservés au HTTPS"), settings.cookie_secure, t("COOKIE_SECURE=true en production")),
        (t("Connexion de test coupée"), not settings.dev_login, t("DEV_LOGIN=false en production")),
    ]
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    loot_counts = dict(db.execute(
        select(InstanceItem.instance_id, func.count()).where(InstanceItem.hidden.isnot(True))
        .group_by(InstanceItem.instance_id)).tuples().all())
    journal = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(40)).all()
    return render(request, "admin.html", user, bot_trouble=discord_bot.trouble_text(),
                  stats=stats, checks=checks, instances=instances,
                  loot_counts=loot_counts, journal=journal)


@router.post("/admin/test/armurerie")
def test_armory(request: Request, name: str = Form(...), user: User = Depends(admin)):
    if not get_settings().blizzard_ready:
        flash(request, t("Armurerie : les clés Battle.net ne sont pas renseignées."), "err")
        return back("/admin#diagnostic")
    try:
        found = external.blizzard_character(name)
    except Exception as exc:
        flash(request, t("Armurerie : échec — {exc}", exc=exc or type(exc).__name__), "err")
        return back("/admin#diagnostic")
    if not found:
        flash(request, t("Armurerie : connexion réussie, mais « {name} » est introuvable.", name=name), "warn")
    else:
        label = CLASSES.get(found["wow_class"], t("classe non reconnue"))
        flash(request, f"Armurerie : {found['name']}, {label}, niveau {found['level']}.")
    return back("/admin#diagnostic")


@router.post("/admin/test/discord")
def test_webhook(request: Request, user: User = Depends(admin)):
    if not notify.enabled():
        flash(request, t("Discord : DISCORD_WEBHOOK_URL est vide ou n'est pas une adresse de webhook Discord."), "err")
    elif not notify.webhook_enabled() and len(discord_bot.channels()) > 1:
        # Plusieurs salons : un message de test dans chacun, et le nom de ceux où le bot n'a pas pu écrire.
        message = notify.payload(t("✅ Les annonces de {site_name} arrivent bien dans ce salon.",
                                   site_name=get_settings().site_name))
        names = discord_bot.channel_choices()
        refused = [names.get(one, one) for one in discord_bot.channels() if not discord_bot.post_channel(message, one)]
        if refused:
            flash(request, t("Discord : le bot n'a pas pu écrire dans : {channels}. Donnez-lui accès à ces salons.",
                             channels=", ".join(refused)), "err")
        else:
            flash(request, t("Discord : message de test envoyé dans les {n} salons.", n=len(names)))
    elif notify._post(notify.payload(t("✅ Les annonces de {site_name} arrivent bien dans ce salon.",
                                       site_name=get_settings().site_name))):
        flash(request, t("Discord : message de test envoyé."))
    else:
        flash(request, t("Discord : le webhook a refusé le message (adresse révoquée ou salon supprimé ?)."), "err")
    return back("/admin#diagnostic")


@router.post("/admin/discord/commandes")
def register_bot_commands(request: Request, user: User = Depends(admin), db: Session = Depends(get_db)):
    ok, message = discord_bot.register_commands()
    discord_bot._channel_cache.clear()  # (un salon renommé ou rendu au bot : son nom est relu tout de suite)
    if ok:
        audit(db, user, "discord.commandes", message)
        db.commit()
    flash(request, f"Bot Discord : {message}", "ok" if ok else "err")
    return back("/admin#diagnostic")


@router.post("/admin/test/foreverdb")
def test_foreverdb(request: Request, ref: str = Form(...), user: User = Depends(admin)):
    try:
        sheet = external.foreverdb_dungeon(ref.strip())
    except Exception as exc:
        flash(request, t("ForeverDB : échec — {exc}", exc=exc or type(exc).__name__), "err")
        return back("/admin#diagnostic")
    flash(request, t("ForeverDB : « {ref} » (n° {id}), {bosses} boss, {items} objets publiés par l'API ({seen} vus "
                     "dans Forever, {classic} connus de Classic). Rien n'a été enregistré.",
                     ref=sheet['name'] or ref, id=sheet['id'], bosses=len(sheet['bosses']), items=len(sheet['items']),
                     seen=sheet['seen'], classic=sheet['classic']))
    return back("/admin#diagnostic")


@router.post("/admin/synchroniser")
def sync_everything(request: Request, tasks: BackgroundTasks, user: User = Depends(officer),
                    db: Session = Depends(get_db)):
    if not get_settings().foreverdb_api_key:
        flash(request, t("Clé ForeverDB absente : rien à synchroniser."), "err")
        return back("/admin")
    audit(db, user, "butin.synchronisation", t("toutes les instances"))
    db.commit()
    tasks.add_task(loot.sync_all)
    flash(request, t("Synchronisation de toutes les instances lancée."))
    return back("/admin")


# ---------- Bonus : état et corrections ----------

def _bonus_url(instance: str, type_id: int | str = "") -> str:
    url = "/admin/bonus?instance=" + quote(external.slugify(instance)[:64])
    return url + (f"&type={int(type_id)}" if str(type_id).isdigit() else "")


@router.get("/admin/charte")
def charter_edit(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    page = charter.load(db)
    return render(request, "admin_charter.html", user, page=page, preview=charter.render(page["text"]),
                  max_length=charter.MAX_LENGTH)


@router.post("/admin/charte")
def charter_save(request: Request, text: str = Form(""), user: User = Depends(officer), db: Session = Depends(get_db)):
    if not text.strip():
        flash(request, t("La charte ne peut pas être vide."), "err")
        return back("/admin/charte")
    if len(text) > charter.MAX_LENGTH:
        flash(request, t("La charte dépasse {max_length} caractères.", max_length=charter.MAX_LENGTH), "err")
        return back("/admin/charte")
    charter.save(db, text, user.username, now_local())
    audit(db, user, "charte.modification", t("{text} caractères", text=len(text)))
    db.commit()
    flash(request, t("Charte enregistrée : elle est en ligne sur /charte."))
    return back("/admin/charte")


@router.get("/admin/bonus")
def bonus_page(request: Request, instance: str = "", type: str = "", user: User = Depends(officer),
               db: Session = Depends(get_db)):
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    current = next((i for i in instances if i.slug == instance), instances[0] if instances else None)
    types = raid_types.bonus_types(db)
    kind = raid_types.pick(db, type, types)  # chaque type a ses propres bonus
    rows, items, adjustments = [], {}, []
    if current and kind:
        items = {li.item_id: li.item for li in db.scalars(
            select(InstanceItem).where(InstanceItem.instance_id == current.id).options(selectinload(InstanceItem.item)))}
        rows = [(c, items[i], b) for c, i, b in standings(db, current, type_rules(kind), kind) if i in items]
        adjustments = db.scalars(
            select(Adjustment).where(Adjustment.item_id.in_(items or {0}), Adjustment.type_id == kind.id)
            .order_by(Adjustment.id.desc()).limit(50)
            .options(selectinload(Adjustment.character), selectinload(Adjustment.item))).all()
    characters = db.scalars(select(Character).order_by(Character.name)).all()
    return render(request, "admin_bonus.html", user, instances=instances, current=current, rows=rows, types=types,
                  kind=kind, items=sorted(items.values(), key=lambda i: i.name), adjustments=adjustments,
                  characters=characters)


@router.post("/admin/bonus")
def bonus_adjust(request: Request, character_id: int = Form(...), item_id: int = Form(...), attempts: int = Form(...),
                 note: str = Form(""), instance: str = Form(""), type: str = Form(""), user: User = Depends(officer),
                 db: Session = Depends(get_db)):
    character, item = db.get(Character, character_id), db.get(Item, item_id)
    kind = raid_types.pick(db, type, raid_types.bonus_types(db))
    if not character or not item or not kind or not 0 <= attempts <= 50:
        flash(request, t("Personnage, objet ou nombre de tentatives invalide (0 à 50)."), "err")
        return back(_bonus_url(instance, type))
    db.add(Adjustment(character_id=character.id, item_id=item.id, attempts=attempts, note=note.strip()[:200],
                      created_at=now_local(), by_user_id=user.id, type_id=kind.id))
    bonus = bonus_for(attempts, type_rules(kind))
    audit(db, user, "bonus.correction",
          f"{character.name} sur {item.name} ({kind.name}) : {attempts} tentative(s), bonus {bonus}")
    db.commit()
    flash(request, t("{character} : {attempts} tentative(s) sur {item}, soit un bonus de +{bonus}.",
                     character=character.name, attempts=attempts, item=item.name, bonus=bonus))
    return back(_bonus_url(instance, kind.id))


@router.post("/admin/bonus/{adj_id}/supprimer")
def bonus_adjust_delete(request: Request, adj_id: int, instance: str = Form(""), type: str = Form(""),
                        user: User = Depends(officer), db: Session = Depends(get_db)):
    adj = db.get(Adjustment, adj_id)
    if adj:
        audit(db, user, "bonus.correction_retiree", f"{adj.character.name} sur {adj.item.name}")
        db.delete(adj)
        db.commit()
        flash(request, t("Correction retirée : le bonus revient à ce que donne l'historique."))
    return back(_bonus_url(instance, type))


# ---------- Joueurs invités, transferts, suppression ----------

@router.post("/membres/invite")
def add_guest(request: Request, name: str = Form(""), wow_class: str = Form(""), role: str = Form("melee"),
              user: User = Depends(officer), db: Session = Depends(get_db)):
    """Crée un personnage pour un joueur qui ne s'est pas encore connecté avec Discord."""
    name = " ".join(name.split())[:64]
    key = external.character_slug(name)
    if not key or wow_class not in CLASSES:
        flash(request, t("Nom ou classe invalide."), "err")
        return back("/membres")
    if db.scalar(select(Character.id).where(Character.name_key == key)):
        flash(request, t("Ce personnage est déjà enregistré."), "err")
        return back("/membres")
    guest = User(discord_id=f"guest-{secrets.token_hex(6)}", username=t("{name} (invité)", name=name))
    db.add(guest)
    db.flush()
    db.add(Character(user_id=guest.id, name=name, name_key=key, wow_class=wow_class,
                     role=role if role in ROLES else "melee", is_main=True))
    audit(db, user, "membres.invite", name)
    db.commit()
    flash(request, t("{name} ajouté comme invité : inscrivez-le depuis le roster d'un raid.", name=name))
    return back("/membres")


@router.post("/membres/personnage/{char_id}/transferer")
def transfer_character(request: Request, char_id: int, user_id: int = Form(...), user: User = Depends(admin),
                       db: Session = Depends(get_db)):
    character, target = db.get(Character, char_id), db.get(User, user_id)
    if not character or not target:
        raise HTTPException(404)
    source = character.user
    character.user_id = target.id
    character.is_main = not target.characters
    audit(db, user, "membres.transfert", f"{character.name} : {source.username} -> {target.username}")
    db.commit()
    flash(request, t("{character} appartient maintenant à {username}.",
                     character=character.name, username=target.username))
    return back("/membres")


@router.post("/membres/{user_id}/supprimer")
def delete_user(request: Request, user_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if not target or target.id == user.id:
        raise HTTPException(404)
    if target.characters:
        flash(request, t("Ce compte a encore des personnages : transférez-les ou supprimez-les d'abord, ou passez le "
                         "compte en « Bloqué »."), "err")
        return back("/membres")
    for model, column in ((Raid, Raid.created_by), (Award, Award.by_user_id), (Adjustment, Adjustment.by_user_id)):
        db.execute(update(model).where(column == target.id).values({column.key: None}))
    audit(db, user, "membres.suppression", target.username)
    db.delete(target)
    db.commit()
    flash(request, t("Compte supprimé."))
    return back("/membres")


@router.post("/membres/personnage/{char_id}/supprimer")
def delete_member_character(request: Request, char_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    character = db.get(Character, char_id)
    if not character:
        raise HTTPException(404)
    used = db.scalar(select(func.count()).select_from(Signup).where(Signup.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Award).where(Award.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Adjustment).where(Adjustment.character_id == character.id))
    if used:
        flash(request, t("{character} a un historique de raid : il ne peut plus être supprimé.", character=character.name), "err")
        return back("/membres")
    audit(db, user, "membres.personnage_supprime", character.name)
    db.delete(character)
    db.commit()
    flash(request, t("Personnage supprimé."))
    return back("/membres")
