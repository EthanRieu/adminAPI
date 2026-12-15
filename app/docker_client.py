"""Accès à l'API Docker Engine. main.py ne connaît aucune URL Docker : tout passe par ici."""

import json
import os
from urllib.parse import quote

import requests

ETIQUETTE = "adminapi.managed"
TIMEOUT = 5

_session = requests.Session()


class DockerIndisponible(Exception):
    """L'API Docker est injoignable ou a répondu en erreur."""


def _url(chemin):
    # Lu à chaque appel : la variable peut changer entre le développement et le conteneur.
    # Sans valeur par défaut : aucune adresse en dur, tout vient de l'environnement.
    base = os.environ["DOCKER_API_URL"].rstrip("/")
    return base + chemin


def _get(chemin, **kwargs):
    try:
        return _session.get(_url(chemin), timeout=TIMEOUT, **kwargs)
    except requests.RequestException as e:
        raise DockerIndisponible(f"API Docker injoignable : {type(e).__name__}") from e


def lister_geres():
    """Les conteneurs portant le label adminapi.managed=true, démarrés ou non."""
    filtres = json.dumps({"label": [f"{ETIQUETTE}=true"]})
    reponse = _get("/containers/json", params={"all": "true", "filters": filtres})
    if reponse.status_code != 200:
        raise DockerIndisponible(f"l'API Docker a répondu {reponse.status_code}")
    return [
        {
            "id": c["Id"],
            "name": c["Names"][0].lstrip("/"),
            "image": c["Image"],
            "state": c["State"],
        }
        for c in reponse.json()
    ]


def lire_gere(identifiant):
    """Le conteneur s'il existe et porte le label, sinon None."""
    # quote(safe="") : l'identifiant ne peut pas sortir de /containers/{...}/json.
    reponse = _get(f"/containers/{quote(identifiant, safe='')}/json")
    if reponse.status_code == 404:
        return None
    if reponse.status_code != 200:
        raise DockerIndisponible(f"l'API Docker a répondu {reponse.status_code}")

    detail = reponse.json()
    labels = detail["Config"]["Labels"] or {}  # peut valoir None
    if labels.get(ETIQUETTE) != "true":
        return None
    return {
        "id": detail["Id"],
        "name": detail["Name"].lstrip("/"),
        "image": detail["Config"]["Image"],
        "state": detail["State"]["Status"],
    }


# ---- Écriture (TP4) ---------------------------------------------------------------

LENT = 30  # stop/restart/delete : Docker peut attendre l'arrêt du processus


class NomPris(Exception):
    """Un conteneur porte déjà ce nom."""


class DejaDansCetEtat(Exception):
    """Docker a répondu 304 : le conteneur est déjà démarré (ou déjà arrêté)."""


def _appel(methode, chemin, timeout=TIMEOUT, **kwargs):
    try:
        return _session.request(methode, _url(chemin), timeout=timeout, **kwargs)
    except requests.RequestException as e:
        raise DockerIndisponible(f"API Docker injoignable : {type(e).__name__}") from e


def _echec(reponse):
    return DockerIndisponible(f"l'API Docker a répondu {reponse.status_code}")


def creer(nom, image):
    """Crée le conteneur avec le label, le démarre et renvoie sa représentation."""
    corps = {"Image": image, "Labels": {ETIQUETTE: "true"}}
    reponse = _appel("POST", "/containers/create", params={"name": nom}, json=corps)
    if reponse.status_code == 409:
        raise NomPris(nom)
    if reponse.status_code == 404:
        raise DockerIndisponible(f"image {image} absente de la machine")
    if reponse.status_code != 201:
        raise _echec(reponse)
    identifiant = reponse.json()["Id"]
    # create ne démarre pas le conteneur : on enchaîne avec start.
    demarrer(identifiant)
    # On relit après le démarrage, sinon state vaudrait encore "created".
    return lire_gere(identifiant)


def _changer_etat(identifiant, action):
    params = {"t": 2} if action == "stop" else None
    reponse = _appel(
        "POST", f"/containers/{quote(identifiant, safe='')}/{action}", timeout=LENT, params=params
    )
    # raise_for_status() ne lève rien sur un 304 : on le teste explicitement.
    if reponse.status_code == 304:
        raise DejaDansCetEtat(identifiant)
    if reponse.status_code != 204:
        raise _echec(reponse)


def demarrer(identifiant):
    _changer_etat(identifiant, "start")


def arreter(identifiant):
    _changer_etat(identifiant, "stop")


def supprimer(identifiant):
    """Supprime le conteneur, même s'il tourne."""
    reponse = _appel(
        "DELETE", f"/containers/{quote(identifiant, safe='')}", timeout=LENT, params={"force": "true"}
    )
    if reponse.status_code not in (204, 404):
        raise _echec(reponse)
