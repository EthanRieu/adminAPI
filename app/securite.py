"""Authentification par token Bearer : deux rôles, admin et lecteur."""

import os
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# auto_error=False : sinon HTTPBearer répond lui-même quand le header manque,
# pas forcément en 401. On lève nous-mêmes le 401.
_bearer = HTTPBearer(auto_error=False)


def _jetons():
    """Lus dans l'environnement, sans valeur par défaut : KeyError si une variable manque."""
    return {
        "admin": os.environ["API_TOKEN_ADMIN"],
        "lecteur": os.environ["API_TOKEN_READER"],
    }


# Échec immédiat au démarrage si une variable manque, plutôt qu'un 500 à la première requête.
_jetons()


def _non_authentifie():
    return HTTPException(
        status_code=401,
        detail="Token absent ou inconnu",
        headers={"WWW-Authenticate": "Bearer"},
    )


def exiger_token(
    identifiants: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> str:
    """Exige un token valide (admin ou lecteur) et renvoie le rôle associé."""
    if identifiants is None:
        raise _non_authentifie()
    recu = identifiants.credentials.encode()
    for role, jeton in _jetons().items():
        # compare_digest : comparaison en temps constant, pas de fuite par le chronométrage.
        if jeton and secrets.compare_digest(recu, jeton.encode()):
            return role
    raise _non_authentifie()


def exiger_admin(role: str = Depends(exiger_token)) -> str:
    """Exige le rôle admin : 403 pour un token lecteur valide."""
    if role != "admin":
        raise HTTPException(status_code=403, detail="Token valide mais rôle insuffisant")
    return role
