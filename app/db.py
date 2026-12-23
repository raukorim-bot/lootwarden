from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import get_settings
from .i18n import t
from .models import Base, Instance

_engine = None
_factory = None

# Raids de WoW: Forever à l'ouverture du 9 décembre 2026 (tables de butin à synchroniser ou saisir).
SEED_INSTANCES = [
    ("onyxias-lair", "Repaire d'Onyxia", 40),
    ("hyjal-summit", "Sommet d'Hyjal", 20),
    ("barrow-deeps", "Barrow Deeps", 10),
]


def init_engine(url: str | None = None):
    global _engine, _factory
    url = url or get_settings().database_url
    kwargs = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_pre_ping"] = True
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        # SQLite n'applique les clés étrangères que sur demande : même comportement que Postgres.
        event.listen(_engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    _factory = sessionmaker(_engine, expire_on_commit=False)
    Base.metadata.create_all(_engine)
    add_missing_columns(_engine)
    with _factory() as db:
        if not db.scalar(select(Instance.id).limit(1)):
            for slug, name, size in SEED_INSTANCES:
                db.add(Instance(slug=slug, name=t(name), size=size, source_ref=slug))
            db.commit()
        from .raid_types import ensure_types
        ensure_types(db)  # types de raid : le type par défaut existe, et chaque raid a le sien
    return _engine


def add_missing_columns(engine) -> list[str]:
    """Ajoute aux tables existantes les colonnes facultatives apparues depuis leur création.

    `create_all` ne touche pas une table déjà là. Seules les colonnes qui acceptent le vide sont ajoutées :
    c'est sans risque pour les lignes existantes, et cela évite une commande à passer à la main à chaque version.
    """
    added = []
    inspector = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not inspector.has_table(table.name):
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name not in present and column.nullable:
                    kind = column.type.compile(engine.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}'))
                    added.append(f"{table.name}.{column.name}")
    return added


def session_factory() -> sessionmaker[Session]:
    if _factory is None:
        init_engine()
    return _factory


def get_db():
    with session_factory()() as db:
        yield db
