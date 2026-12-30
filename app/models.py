from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .i18n import Labels, t

# Clés de classe : celles que Gargul attend (anglais, minuscules).
CLASSES = Labels({
    "warrior": "Guerrier",
    "paladin": "Paladin",
    "hunter": "Chasseur",
    "rogue": "Voleur",
    "priest": "Prêtre",
    "shaman": "Chaman",
    "mage": "Mage",
    "warlock": "Démoniste",
    "druid": "Druide",
})
ROLES = Labels({"tank": "Tank", "heal": "Soigneur", "melee": "DPS mêlée", "ranged": "DPS distance"})
SIGNUP_STATUS = Labels({"signed": "Inscrit", "tentative": "Peut-être", "confirmed": "Pris", "bench": "Remplaçant",
                        "out": "Non pris", "declined": "Absent"})
RAID_STATUS = Labels({"open": "Ouvert", "locked": "Verrouillé", "done": "Terminé"})
# Spécialisations par classe : clé -> (nom affiché, rôle qu'elle tient en raid).
SPECS: dict[str, dict[str, tuple[str, str]]] = {
    "warrior": {"arms": ("Armes", "melee"), "fury": ("Fureur", "melee"), "protection": ("Protection", "tank")},
    "paladin": {"holy": ("Sacré", "heal"), "protection": ("Protection", "tank"), "retribution": ("Vindicte", "melee")},
    "hunter": {"beast": ("Maîtrise des bêtes", "ranged"), "marksmanship": ("Précision", "ranged"),
               "survival": ("Survie", "ranged")},
    "rogue": {"assassination": ("Assassinat", "melee"), "combat": ("Combat", "melee"), "subtlety": ("Finesse", "melee")},
    "priest": {"discipline": ("Discipline", "heal"), "holy": ("Sacré", "heal"), "shadow": ("Ombre", "ranged")},
    "shaman": {"elemental": ("Élémentaire", "ranged"), "enhancement": ("Amélioration", "melee"),
               "restoration": ("Restauration", "heal")},
    "mage": {"arcane": ("Arcanes", "ranged"), "fire": ("Feu", "ranged"), "frost": ("Givre", "ranged")},
    "warlock": {"affliction": ("Affliction", "ranged"), "demonology": ("Démonologie", "ranged"),
                "destruction": ("Destruction", "ranged")},
    "druid": {"balance": ("Équilibre", "ranged"), "feral": ("Farouche", "melee"), "guardian": ("Farouche (tank)", "tank"),
              "restoration": ("Restauration", "heal")},
}


def spec_label(character) -> str:
    """Nom de la spécialisation du personnage, ou vide si elle n'est pas renseignée (ou plus valable pour sa classe)."""
    label = SPECS.get(character.wow_class, {}).get(character.spec or "", ("", ""))[0]
    return t(label) if label else ""


AWARD_KINDS = Labels({"sr": "Réserve", "ms": "Spé principale", "os": "Spé secondaire", "free": "Libre"})
USER_ROLES = Labels({"member": "Membre", "officer": "Officier", "admin": "Administrateur", "blocked": "Bloqué"})


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    discord_id: Mapped[str] = mapped_column(String(32), unique=True)
    username: Mapped[str] = mapped_column(String(100))
    avatar: Mapped[str] = mapped_column(String(300), default="")
    role: Mapped[str] = mapped_column(String(16), default="member")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Clé secrète de son flux d'agenda (/calendrier.ics) : créée à la demande, remplaçable.
    calendar_token: Mapped[str | None] = mapped_column(String(48), nullable=True, unique=True)
    # A-t-il un rôle de raideur sur le Discord de la guilde ? None : ses rôles n'ont pas encore été lus.
    raider: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Message privé du bot quand un officier décide (pris, remplaçant, non pris). Vide = oui ; le joueur peut le couper.
    dm_roster: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    characters: Mapped[list["Character"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    @property
    def is_officer(self) -> bool:
        return self.role in ("officer", "admin")

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class Character(Base):
    __tablename__ = "characters"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(64))
    name_key: Mapped[str] = mapped_column(String(64), unique=True)
    wow_class: Mapped[str] = mapped_column(String(16))
    role: Mapped[str] = mapped_column(String(16), default="melee")
    # Spécialisation (clé de SPECS pour sa classe), facultative.
    spec: Mapped[str | None] = mapped_column(String(24), nullable=True)
    level: Mapped[int] = mapped_column(Integer, default=0)
    item_level: Mapped[int] = mapped_column(Integer, default=0)
    is_main: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(16), default="manual")
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user: Mapped[User] = relationship(back_populates="characters")


class Instance(Base):
    __tablename__ = "instances"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer, default=40)
    source_ref: Mapped[str] = mapped_column(String(64), default="")
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_status: Mapped[str] = mapped_column(Text, default="")
    # Noms des boss lus sur ForeverDB, un par ligne : proposés à la saisie d'un objet.
    bosses: Mapped[str | None] = mapped_column(Text, nullable=True)
    loot: Mapped[list["InstanceItem"]] = relationship(back_populates="instance", cascade="all, delete-orphan")

    @property
    def boss_names(self) -> list[str]:
        return [b for b in (self.bosses or "").splitlines() if b]


class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(200))
    quality: Mapped[int] = mapped_column(Integer, default=4)
    slot: Mapped[str] = mapped_column(String(64), default="")
    icon: Mapped[str] = mapped_column(String(300), default="")
    classes: Mapped[str] = mapped_column(String(200), default="")
    sheet: Mapped[str | None] = mapped_column(Text, nullable=True)  # caractéristiques (JSON), voir `items.py`
    sheet_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def class_keys(self) -> set[str]:
        return {c for c in self.classes.split(",") if c}


class InstanceItem(Base):
    __tablename__ = "instance_items"
    __table_args__ = (UniqueConstraint("instance_id", "item_id", "boss"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    boss: Mapped[str] = mapped_column(String(100), default="")
    chance: Mapped[float | None] = mapped_column(Float, nullable=True)
    manual: Mapped[bool] = mapped_column(Boolean, default=False)
    # Retiré par un officier : la ligne reste, pour que la synchronisation ne la rajoute pas.
    hidden: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    instance: Mapped[Instance] = relationship(back_populates="loot")
    item: Mapped[Item] = relationship()


class RaidType(Base):
    """Un type de raid : son nom, ses règles de butin et son suivi.

    Les bonus SR+, les absences et les corrections se comptent dans un seul type : un raid d'un autre type n'y touche
    pas. Un type « ponctuel » ne garde rien d'un raid à l'autre et ne compte pas dans les présences. Il y a toujours
    exactement un type par défaut, jamais archivé : il reçoit les raids créés sans type (voir `raid_types`).
    """

    __tablename__ = "raid_types"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    emoji: Mapped[str] = mapped_column(String(16), default="")
    color: Mapped[str] = mapped_column(String(16), default="gold")
    tracking: Mapped[str] = mapped_column(String(16), default="regular")  # regular | oneoff
    rules: Mapped[dict] = mapped_column(JSON, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # MS > OS +1 cumulé : seuls comptent les objets reçus depuis cette date (remise à zéro par un officier).
    plus_one_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    @property
    def regular(self) -> bool:
        return self.tracking == "regular"


class RaidSchedule(Base):
    """Planning automatique : un raid de ce type, ces jours-là, créé et annoncé tout seul quelques jours avant.

    Chaque date traitée (raid créé, ou date sautée) est notée dans `ScheduleDate`, une fois pour toutes : un raid
    supprimé à la main n'est pas recréé, et deux passages ne créent jamais deux raids pour la même date."""

    __tablename__ = "raid_schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    type_id: Mapped[int] = mapped_column(ForeignKey("raid_types.id"))
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id"))
    title: Mapped[str] = mapped_column(String(120), default="")
    weekdays: Mapped[str] = mapped_column(String(20), default="")  # « 2,6 » : lundi = 0 … dimanche = 6
    start_time: Mapped[str] = mapped_column(String(5), default="21:00")  # HH:MM, heure locale de la guilde
    lock_hours: Mapped[float | None] = mapped_column(Float, nullable=True)  # fin des inscriptions, en heures avant
    open_days: Mapped[int] = mapped_column(Integer, default=7)  # le raid est créé et annoncé N jours avant
    channel_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    type: Mapped[RaidType] = relationship()
    instance: Mapped[Instance] = relationship()
    dates: Mapped[list["ScheduleDate"]] = relationship(back_populates="schedule", cascade="all, delete-orphan")

    @property
    def days(self) -> list[int]:
        return sorted({int(d) for d in self.weekdays.split(",") if d.strip().isdigit() and 0 <= int(d) <= 6})


class ScheduleDate(Base):
    """Une date d'un planning déjà traitée : son raid a été créé (`raid_id`, vidé si le raid est supprimé),
    ou un officier l'a sautée."""

    __tablename__ = "schedule_dates"
    __table_args__ = (UniqueConstraint("schedule_id", "day"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey("raid_schedules.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    raid_id: Mapped[int | None] = mapped_column(ForeignKey("raids.id", ondelete="SET NULL"), nullable=True)
    schedule: Mapped[RaidSchedule] = relationship(back_populates="dates")
    raid: Mapped["Raid | None"] = relationship()


class Raid(Base):
    __tablename__ = "raids"
    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(16), unique=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id"))
    # Type du raid ; vide seulement dans une base d'avant les types, le temps que le démarrage la range.
    type_id: Mapped[int | None] = mapped_column(ForeignKey("raid_types.id"), nullable=True)
    # Planning qui a créé ce raid tout seul ; vide pour un raid créé à la main.
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("raid_schedules.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(120))
    starts_at: Mapped[datetime] = mapped_column(DateTime)
    lock_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")
    note: Mapped[str] = mapped_column(Text, default="")
    # Règles propres au raid (None = règles de la guilde, figées au verrouillage).
    rules: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Vrai si un officier a donné à ce raid des règles différentes de celles de la guilde.
    custom_rules: Mapped[bool] = mapped_column(Boolean, default=False)
    # Date du rappel Discord déjà envoyé pour ce raid (un seul par raid).
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Date du rappel envoyé aux « Peut-être » pour qu'ils tranchent (un seul par raid).
    maybe_reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Roster bouclé par un officier : pris, remplaçants et non pris sont arrêtés, plus d'inscription libre.
    roster_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Annonce du raid publiée par le bot Discord (mise à jour à chaque inscription). Le salon est celui choisi
    # pour ce raid ; vide tant que rien n'est publié = le premier salon de DISCORD_CHANNEL_ID.
    discord_channel_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    discord_message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Ancienne trace des messages de roster (identifiants séparés par des virgules) : voir `RaidMessage` depuis.
    discord_notes: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    instance: Mapped[Instance] = relationship()
    type: Mapped[RaidType | None] = relationship(lazy="joined")
    signups: Mapped[list["Signup"]] = relationship(back_populates="raid", cascade="all, delete-orphan")
    reserves: Mapped[list["Reserve"]] = relationship(back_populates="raid", cascade="all, delete-orphan")
    awards: Mapped[list["Award"]] = relationship(back_populates="raid", cascade="all, delete-orphan")
    hard_reserves: Mapped[list["HardReserve"]] = relationship(back_populates="raid", cascade="all, delete-orphan")
    messages: Mapped[list["RaidMessage"]] = relationship(back_populates="raid", cascade="all, delete-orphan",
                                                         order_by="RaidMessage.id")


class RaidMessage(Base):
    """Un message que le bot a posté dans le salon d'un raid, hors l'annonce : rappel, verrouillage, roster, bilan.
    Retenu avec son contenu, pour suivre le raid s'il change de salon."""

    __tablename__ = "raid_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    channel_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON)
    # Vrai : retiré du salon avec l'annonce, le lendemain du raid (rappel, verrouillage, roster).
    # Faux : il reste (le bilan).
    tidy: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    raid: Mapped["Raid"] = relationship(back_populates="messages")


class Signup(Base):
    __tablename__ = "signups"
    __table_args__ = (UniqueConstraint("raid_id", "character_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    role: Mapped[str] = mapped_column(String(16), default="melee")
    status: Mapped[str] = mapped_column(String(16), default="signed")
    present: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    told: Mapped[str | None] = mapped_column(String(16), nullable=True)  # dernière décision dite en privé au joueur
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    raid: Mapped[Raid] = relationship(back_populates="signups")
    character: Mapped[Character] = relationship()


class Reserve(Base):
    """Un jeton posé sur un objet. Deux jetons sur le même objet = deux lignes."""

    __tablename__ = "reserves"
    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    raid: Mapped[Raid] = relationship(back_populates="reserves")
    character: Mapped[Character] = relationship()
    item: Mapped[Item] = relationship()


class HardReserve(Base):
    __tablename__ = "hard_reserves"
    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    for_name: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(200), default="")
    raid: Mapped[Raid] = relationship(back_populates="hard_reserves")
    item: Mapped[Item] = relationship()


class Award(Base):
    __tablename__ = "awards"
    id: Mapped[int] = mapped_column(primary_key=True)
    raid_id: Mapped[int] = mapped_column(ForeignKey("raids.id"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    kind: Mapped[str] = mapped_column(String(8), default="sr")
    roll: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bonus: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Lue dans un export Gargul : sa ligne d'origine, pour reconnaître l'attribution même corrigée depuis.
    gargul_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    gargul_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raid: Mapped[Raid] = relationship(back_populates="awards")
    item: Mapped[Item] = relationship()
    character: Mapped[Character] = relationship()


class Absence(Base):
    """Une période où un joueur prévient qu'il ne sera pas là (vacances, travail…), tous personnages confondus."""

    __tablename__ = "absences"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    user: Mapped["User"] = relationship()


class Wish(Base):
    """Un objet qu'un personnage vise, au-delà des réserves du prochain raid."""

    __tablename__ = "wishes"
    __table_args__ = (UniqueConstraint("character_id", "item_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    character: Mapped["Character"] = relationship()
    item: Mapped["Item"] = relationship()


class Adjustment(Base):
    """Correction manuelle : fixe le nombre de tentatives d'un personnage sur un objet à une date donnée."""

    __tablename__ = "adjustments"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"))
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    attempts: Mapped[int] = mapped_column(Integer)
    # Type de raid dont le bonus est corrigé ; vide seulement dans une base d'avant les types (rangé au démarrage).
    type_id: Mapped[int | None] = mapped_column(ForeignKey("raid_types.id"), nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    character: Mapped[Character] = relationship()
    item: Mapped[Item] = relationship()


class AuditLog(Base):
    """Journal des actions d'administration."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime)
    username: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str] = mapped_column(Text, default="")


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
