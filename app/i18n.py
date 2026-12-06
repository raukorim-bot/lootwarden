"""Traduction de l'interface. Le français est la langue d'écriture : un texte s'écrit en français dans le code,
entouré de `t("…")` (ou `_("…")` dans un gabarit), et les autres langues le remplacent par son équivalent.

- `LANGUAGE` (réglage) choisit la langue de toute l'installation : site, annonces Discord, bot.
- Un catalogue par langue : tous les fichiers `locales/<langue>/*.json`, de la forme {"texte français": "traduction"}.
- Un texte sans traduction s'affiche en français : rien ne casse, et `tests/test_i18n.py` signale l'oubli.
- Les variables s'écrivent `{nom}` : `t("Bonjour, {name}", name=…)`.

Ajouter une langue : créer `locales/<code>/`, y copier les fichiers de `locales/en/` et traduire les valeurs,
puis déclarer le code dans `LANGS`.
"""

import json
from functools import lru_cache
from pathlib import Path

from markupsafe import Markup

from .config import get_settings

LANGS = {"fr": "Français", "en": "English"}
SOURCE = "fr"
ROOT = Path(__file__).parent / "locales"


@lru_cache
def catalog(lang: str) -> dict[str, str]:
    merged: dict[str, str] = {}
    for path in sorted((ROOT / lang).glob("*.json")):
        merged.update(json.loads(path.read_text(encoding="utf-8")))
    return merged


def language() -> str:
    lang = (get_settings().language or SOURCE).lower()[:2]
    return lang if lang in LANGS else SOURCE


def t(text: str, /, **values) -> str:
    """Le texte dans la langue de l'installation. `values` remplit ses `{variables}`."""
    lang = language()
    if lang != SOURCE:
        text = catalog(lang).get(text) or text
    return text.format(**values) if values else text


def th(text: str, /, **values) -> Markup:
    """Comme `t`, pour un texte qui contient du HTML écrit par nous : les valeurs, elles, sont échappées."""
    lang = language()
    if lang != SOURCE:
        text = catalog(lang).get(text) or text
    return Markup(text).format(**values) if values else Markup(text)


class Labels(dict):
    """Dictionnaire de libellés (classes, rôles, statuts…) qui se lit dans la langue de l'installation.

    Les clés ne changent pas ; seules les valeurs lues sont traduites. `raw()` rend les libellés d'écriture.
    """

    def __getitem__(self, key):
        return t(super().__getitem__(key))

    def get(self, key, default=None):
        return t(super().__getitem__(key)) if key in self else default

    def items(self):
        return [(key, t(value)) for key, value in super().items()]

    def values(self):
        return [t(value) for value in super().values()]

    def raw(self) -> dict:
        return dict(super().items())


class Words(list):
    """Liste de mots (jours, mois) lue dans la langue de l'installation."""

    def __getitem__(self, index):
        return t(super().__getitem__(index))

    def __iter__(self):
        return (t(word) for word in super().__iter__())


def js_strings() -> dict[str, str]:
    """Traductions dont `app.js` a besoin (vide en français) : posées sur la page, lues par le script."""
    lang = language()
    if lang == SOURCE:
        return {}
    known = catalog(lang)
    return {text: known[text] for text in JS_STRINGS if text in known}


# Textes affichés par app.js (tenir cette liste à jour avec le script).
JS_STRINGS: list[str] = [
    "Fermer le message",
    "{d} j",
    "1 j {h} h",
    "{h} h {m}",
    "{m} min",
    "il y a {delay}",
    "dans {delay}",
    "Annuler",
    "Confirmer",
    "Choisissez une ligne de la liste.",
    "Aucun résultat",
    "Aucun objet trouvé : saisissez son numéro ci-dessous.",
    "Recherche indisponible : saisissez l'objet à la main.",
    "Copié ✓",
    "Objet {id}",
    "Retirer cette réserve",
    "Retirer {name}",
    "Jeton {n} non utilisé",
    "Jeton {n} libre",
    "Bonus non repris : {names}. ",
    "✓ Retirer",
    "Réserver",
    "Tous vos jetons sont posés : retirez-en un d'abord.",
    "+ Encore un jeton",
    "{n} raids",
    "1 raid",
]
