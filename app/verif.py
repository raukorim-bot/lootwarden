"""Cookie de sécurité : distingue un navigateur d'un script.

`static/js/verif.js` demande un jeton signé par `POST /verif` ; le serveur le pose dans le cookie `sr_verif`.
Un programme qui lit les pages sans exécuter leur JavaScript n'a jamais ce cookie, et ne peut donc pas
entamer une connexion. Même mécanique que sur scrin.is.
"""

import hashlib
import hmac
import secrets
import time

from fastapi import Request

from .config import get_settings

COOKIE = "sr_verif"
MAX_AGE = 30 * 86400
# Sans secret configuré (développement), une clé propre au processus : un jeton ne survit pas à un redémarrage,
# ce qui ne coûte au visiteur qu'un rechargement de page.
_VOLATILE_KEY = secrets.token_bytes(32)


def _key() -> bytes:
    secret = get_settings().secret_key
    if not secret:
        return _VOLATILE_KEY
    return hmac.new(secret.encode("utf-8"), b"srplus-verif-v1", hashlib.sha256).digest()


def _signature(timestamp: str) -> str:
    return hmac.new(_key(), timestamp.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def new_token(now: float | None = None) -> str:
    """`<secondes>.<signature>` : l'horodatage reste lisible, `verif.js` y voit quand renouveler le jeton."""
    timestamp = str(int(time.time() if now is None else now))
    return f"{timestamp}.{_signature(timestamp)}"


def token_valid(token: str | None, now: float | None = None) -> bool:
    timestamp, _, signature = (token or "").strip().partition(".")
    if not timestamp.isdigit() or len(timestamp) > 12 or len(signature) != 32:
        return False
    age = (time.time() if now is None else now) - int(timestamp)
    return -300 <= age <= MAX_AGE and hmac.compare_digest(signature, _signature(timestamp))


def is_browser(request: Request) -> bool:
    """Vrai si la protection est coupée ou si le visiteur porte un jeton valable."""
    return not get_settings().antibot or token_valid(request.cookies.get(COOKIE))
