"""Accès à l'API NetBox : une machine virtuelle par conteneur géré, dans le cluster docker-local.

main.py ne connaît aucune URL NetBox : tout passe par ici.
"""

import os

import requests

CLUSTER = "docker-local"
TIMEOUT = 10

_session = requests.Session()
_session.headers["Accept"] = "application/json"


class NetboxIndisponible(Exception):
    """NetBox est injoignable ou a répondu en erreur."""


def _base():
    # Lus à chaque appel, sans valeur par défaut : toute la configuration vient de l'environnement.
    return os.environ["NETBOX_URL"].rstrip("/") + "/api/virtualization"


def _appel(methode, chemin, **kwargs):
    # Les URL NetBox finissent par « / » : sans lui, NetBox répond 404.
    entetes = {"Authorization": f"Bearer {os.environ['NETBOX_TOKEN']}"}
    try:
        reponse = _session.request(
            methode, _base() + chemin, headers=entetes, timeout=TIMEOUT, **kwargs
        )
    except requests.RequestException as e:
        raise NetboxIndisponible(f"NetBox injoignable : {type(e).__name__}") from e
    if reponse.status_code >= 400:
        raise NetboxIndisponible(f"NetBox a répondu {reponse.status_code}")
    return reponse


def id_cluster():
    """L'identifiant du cluster docker-local."""
    resultats = _appel("GET", "/clusters/", params={"name": CLUSTER}).json()["results"]
    if not resultats:
        raise NetboxIndisponible(f"le cluster {CLUSTER} n'existe pas dans NetBox")
    return resultats[0]["id"]


def _trouver(nom, cluster):
    """La machine virtuelle de ce nom dans le cluster, ou None."""
    resultats = _appel(
        "GET", "/virtual-machines/", params={"name": nom, "cluster_id": cluster}
    ).json()["results"]
    return resultats[0] if resultats else None


def declarer(nom, statut):
    """Crée la machine virtuelle, ou met à jour son statut si elle existe déjà.

    Idempotent : rejouer l'appel ne crée pas de doublon. Un conteneur géré lancé sans
    passer par l'API (donc sans fiche) en reçoit une au premier changement d'état.
    """
    cluster = id_cluster()
    machine = _trouver(nom, cluster)
    if machine is None:
        _appel("POST", "/virtual-machines/", json={"name": nom, "cluster": cluster, "status": statut})
    elif machine["status"]["value"] != statut:
        # PATCH : seul le champ envoyé change.
        _appel("PATCH", f"/virtual-machines/{machine['id']}/", json={"status": statut})


def retirer(nom):
    """Supprime la machine virtuelle si elle existe."""
    machine = _trouver(nom, id_cluster())
    if machine is not None:
        _appel("DELETE", f"/virtual-machines/{machine['id']}/")
