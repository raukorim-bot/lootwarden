"""Types de raid : un type par défaut, et pour chaque type ses règles et son propre suivi."""

from datetime import date, datetime, time

from sqlalchemy import select

from app import insights, raid_types, services
from app.models import Adjustment, AuditLog, Raid, RaidType, Setting, User
from app.rules import Rules, default_type

W1, W2, W3, W4 = "2026-12-09T21:00", "2026-12-16T21:00", "2026-12-23T21:00", "2026-12-30T21:00"


def new_type(world, name, tracking="regular", emoji="🎲", color="green", **rules):
    """Crée un type par la page d'administration ; rend son identifiant."""
    values = Rules(**rules).model_dump()
    form = {k: ("on" if v is True else str(v)) for k, v in values.items() if v is not False}
    form.update(name=name, emoji=emoji, color=color, tracking=tracking)
    world.admin.post("/admin/types/nouveau", form)
    world.session.expire_all()
    return world.session.scalar(select(RaidType.id).where(RaidType.name == name))


def raid_of(world, start, type_id=None, **extra):
    """Un raid du type donné (le type par défaut sinon), créé par le formulaire du site."""
    form = {"instance_id": 1, "title": f"Ony {start}", "starts_at": start, **extra}
    if type_id:
        form["type_id"] = type_id
    world.admin.post("/raids/nouveau", form)
    world.session.expire_all()
    return world.session.scalars(select(Raid).order_by(Raid.id.desc())).first().public_id


def defaults(session):
    session.expire_all()
    return session.scalars(select(RaidType).where(RaidType.is_default.is_(True))).all()


# ---------- Le type par défaut ----------

def test_a_fresh_guild_has_one_default_type_and_sees_no_type_anywhere(world):
    [kind] = defaults(world.session)
    assert (kind.name, kind.tracking, kind.archived) == ("Raid de guilde", "regular", False)
    page = world.admin.get("/raids/nouveau").text
    assert "Quel type de raid ?" not in page and 'name="type_id"' in page
    pid = raid_of(world, W1)
    assert world.raid(pid).type_id == kind.id
    assert "rtype" not in world.admin.get("/raids").text and "rtype" not in world.admin.get(f"/raids/{pid}").text


def test_an_old_database_is_sorted_into_the_default_type_once(session):
    """Base d'avant les types : ses règles de guilde deviennent celles du type par défaut, qui reçoit tout."""
    for one in session.scalars(select(RaidType)):
        session.delete(one)
    session.flush()
    session.merge(Setting(key="rules", value=Rules(tokens_per_raid=3, cap=40).model_dump()))
    session.add(Raid(public_id="vieux", instance_id=1, title="Ancien", starts_at=datetime(2026, 1, 1, 21)))
    session.flush()
    session.execute(Raid.__table__.update().values(type_id=None))
    session.commit()
    raid_types.ensure_types(session)
    [kind] = defaults(session)
    assert kind.name == "Raid de guilde" and Rules(**kind.rules).tokens_per_raid == 3 and Rules(**kind.rules).cap == 40
    assert session.scalar(select(Raid).where(Raid.public_id == "vieux")).type_id == kind.id
    raid_types.ensure_types(session)  # sans effet la seconde fois
    assert len(session.scalars(select(RaidType)).all()) == 1


def test_there_is_always_exactly_one_default_type_never_archived(world, session):
    first = default_type(session)
    other = new_type(world, "Reroll")
    world.admin.post(f"/admin/types/{other}/defaut", {})
    assert [k.id for k in defaults(session)] == [other]
    assert "ne s&#39;archive pas" in world.admin.post(f"/admin/types/{other}/archiver", {}).text
    assert "archivez-le plutôt" in world.admin.post(f"/admin/types/{other}/supprimer", {}).text
    assert [k.id for k in defaults(session)] == [other] and not session.get(RaidType, other).archived
    # Une base abîmée (deux types par défaut, ou un défaut archivé) est réparée au démarrage.
    session.execute(RaidType.__table__.update().values(is_default=True))
    session.commit()
    raid_types.ensure_types(session)
    assert [k.id for k in defaults(session)] == [first.id]
    session.execute(RaidType.__table__.update().where(RaidType.id == first.id).values(archived=True))
    session.commit()
    raid_types.ensure_types(session)
    assert [(k.id, k.archived) for k in defaults(session)] == [(first.id, False)]


def test_a_raid_written_without_a_type_gets_the_default_one(world, session):
    session.add(Raid(public_id="sans", instance_id=1, title="Sans type", starts_at=datetime(2026, 12, 9, 21)))
    session.commit()
    assert session.scalar(select(Raid).where(Raid.public_id == "sans")).type_id == default_type(session).id
    chef = session.scalar(select(User).where(User.username == "Chef"))
    created, _ = services.create_raids(session, chef, [date(2027, 1, 6)], world.raid("sans").instance, time(21), 3)
    assert created[0].type_id == default_type(session).id


# ---------- Création et fiche d'un type ----------

def test_a_type_starts_from_a_model_and_keeps_what_was_typed_after_an_error(world, session):
    page = world.admin.get("/admin/types/nouveau?depart=ms_os").text
    assert 'value="ms_os" selected' in page and 'value="oneoff" checked' in page
    form = {**{k: str(v) for k, v in Rules(loot_mode="ms_os").model_dump().items() if v is not False and v is not True},
            "name": "  raid  de   GUILDE ", "emoji": "<b>", "color": "rose", "tracking": "oneoff"}
    reply = world.admin.post("/admin/types/nouveau", form)
    assert reply.status_code == 400 and "s&#39;appelle déjà « raid de GUILDE »" in reply.text
    form["name"] = "Reroll du mardi"
    world.admin.post("/admin/types/nouveau", form)
    kind = session.scalar(select(RaidType).where(RaidType.name == "Reroll du mardi"))
    assert (kind.emoji, kind.color, kind.tracking, kind.is_default) == ("", "gold", "oneoff", False)
    assert Rules(**kind.rules).loot_mode == "ms_os"
    reply = world.admin.post(f"/admin/types/{kind.id}", {**form, "name": "Reroll", "tokens_per_raid": "99"})
    assert reply.status_code == 400 and 'value="Reroll"' in reply.text  # ce qui a été tapé est gardé
    session.expire_all()
    assert session.get(RaidType, kind.id).name == "Reroll du mardi"  # et rien n'est enregistré
    assert world.admin.get("/reglages").url.path == "/admin/types"  # ancienne adresse des règles


def test_an_unused_type_is_deleted_a_used_one_is_archived(world, session):
    spare, used = new_type(world, "Essai"), new_type(world, "Reroll")
    raid_of(world, W1, used)
    page = world.admin.get("/admin/types").text
    assert f'action="/admin/types/{spare}/supprimer"' in page and f'action="/admin/types/{used}/archiver"' in page
    assert f'action="/admin/types/{used}/supprimer"' not in page
    world.admin.post(f"/admin/types/{spare}/supprimer", {})
    assert "archivez-le plutôt" in world.admin.post(f"/admin/types/{used}/supprimer", {}).text
    world.admin.post(f"/admin/types/{used}/archiver", {})
    session.expire_all()
    assert session.get(RaidType, spare) is None and session.get(RaidType, used).archived
    assert "Reroll" not in world.admin.get("/raids/nouveau").text  # un type archivé n'est plus proposé
    actions = session.scalars(select(AuditLog.action)).all()
    assert {"type.creation", "type.suppression", "type.archive"} <= set(actions)


# ---------- Créer un raid d'un type ----------

def test_with_two_types_the_creation_page_asks_which_one(world, session):
    reroll = new_type(world, "Reroll", loot_mode="ms_os")
    page = world.admin.get("/raids/nouveau").text
    assert "Quel type de raid ?" in page and f'href="/raids/nouveau?type={reroll}"' in page
    assert "Fermeture des inscriptions" not in page  # type par défaut en SR+ : on parle de réserves
    assert "Fermeture des inscriptions" in world.admin.get(f"/raids/nouveau?type={reroll}").text
    pid = raid_of(world, W1, reroll)
    raid = world.raid(pid)
    assert raid.type_id == reroll
    assert "🎲 Reroll" in world.admin.get("/raids").text and "rt-green" in world.admin.get(f"/raids/{pid}").text
    world.admin.post(f"/admin/types/{reroll}/archiver", {})
    assert world.raid(raid_of(world, W2, reroll)).type_id == default_type(session).id  # archivé : le type par défaut
    # La copie d'un raid garde son type ; le calendrier propose le type.
    world.admin.post(f"/admin/types/{reroll}/restaurer", {})
    world.admin.post(f"/raids/{pid}/dupliquer", {"days": 7})
    session.expire_all()
    assert session.scalars(select(Raid).order_by(Raid.id.desc())).first().type_id == reroll
    assert 'name="type_id"' in world.admin.get("/calendrier?choisir=1").text


def test_the_type_of_a_raid_changes_only_while_it_is_open(world):
    reroll = new_type(world, "Reroll", loot_mode="ms_os")
    pid = world.new_raid(W1)
    assert f'<option value="{reroll}"' in world.admin.get(f"/raids/{pid}/regles").text
    world.admin.post(f"/raids/{pid}/type", {"type_id": reroll})
    assert world.raid(pid).type_id == reroll
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert world.raid(pid).rules["loot_mode"] == "ms_os"  # règles figées : celles du type
    first = default_type(world.session).id
    assert "ne change plus" in world.admin.post(f"/raids/{pid}/type", {"type_id": first}).text
    assert world.raid(pid).type_id == reroll


# ---------- Chaque type a son propre suivi ----------

def test_bonuses_are_counted_within_one_type(world):
    second = new_type(world, "Deuxième groupe")  # mêmes règles, bonus à part
    for start in (W1, W2):
        pid = world.new_raid(start)
        world.reserve(pid, "Alice", [1])
        world.finish(pid)
    other = raid_of(world, W3, second)
    world.reserve(other, "Alice", [1])
    assert world.bonuses(other)["Alice"][1] == 0  # rien hérité du type par défaut
    world.finish(other)
    last = world.new_raid(W4)
    world.reserve(last, "Alice", [1])
    assert world.bonuses(last)["Alice"][1] == 10  # le raid de l'autre type n'a rien changé
    rows = {(b["type"].name, b["item"].id): b["bonus"] for b in services.user_bonuses(world.session, world.char("Alice").user)}
    assert rows == {("Raid de guilde", 1): 10, ("Deuxième groupe", 1): 5}


def test_a_one_off_type_keeps_nothing_and_does_not_count_as_an_absence(world):
    world.set_rules(absences_tolerated=0)
    simple = new_type(world, "SR simple", tracking="oneoff", tokens_per_raid=1)
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.finish(pid)
    for start in (W2, W3):
        one = raid_of(world, start, simple)
        world.reserve(one, "Alice", [1])
        assert world.bonuses(one)["Alice"][1] == 0  # pas de bonus dans un type ponctuel
        world.finish(one, absent=["Alice"])
    last = world.new_raid(W4)
    world.reserve(last, "Alice", [1])
    assert world.bonuses(last)["Alice"][1] == 5  # ses absences aux raids ponctuels ne lui ont rien fait perdre
    record = insights.player_record(world.session, world.char("Alice").user)
    assert (record["taken"], record["absent"], len(record["nights"])) == (1, 0, 3)
    assert services.participation(world.session)[world.char("Alice").user_id]["taken"] == 1


def test_bonus_corrections_belong_to_one_type(world, session):
    second = new_type(world, "Deuxième groupe")
    alice = world.char("Alice").id
    page = world.admin.get("/admin/bonus").text
    assert f'<option value="{second}"' in page
    world.admin.post("/admin/bonus", {"character_id": alice, "item_id": 1, "attempts": 3, "type": second})
    session.expire_all()
    assert session.scalar(select(Adjustment.type_id)) == second
    assert "+20" in world.admin.get(f"/admin/bonus?type={second}").text
    assert "+20" not in world.admin.get("/admin/bonus").text  # le type par défaut n'en a pas
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    assert world.bonuses(pid)["Alice"][1] == 0


def test_the_discord_announcement_names_and_colours_a_non_default_type(world, monkeypatch):
    from app import discord_bot
    monkeypatch.setattr(discord_bot, "_icons", {})
    reroll = new_type(world, "Reroll", emoji="🎲", color="green", loot_mode="ms_os")
    plain = discord_bot.announcement(world.raid(world.new_raid(W1)))["embeds"][0]
    typed = discord_bot.announcement(world.raid(raid_of(world, W2, reroll)))["embeds"][0]
    assert plain["color"] == discord_bot.GOLD and not plain["description"].startswith("🎲")
    assert typed["color"] == raid_types.HEX["green"] and typed["description"].startswith("🎲 **Reroll**")
