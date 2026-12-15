"""Micro-API d'administration des conteneurs Docker étiquetés adminapi.managed=true.

Cohérence Docker / NetBox (TP6) : chaque écriture touche deux API sans transaction commune.
Attitude retenue :
  - création : on COMPENSE. Si NetBox échoue, le conteneur qu'on vient de créer est
    supprimé et on répond 502 : pas de conteneur géré sans fiche d'inventaire ;
  - arrêt, démarrage, suppression : on SIGNALE. Docker fait foi (l'action demandée a eu
    lieu, la défaire serait pire), on journalise l'écart et on répond 502 pour que
    l'appelant sache que l'inventaire n'est pas à jour. Les fonctions NetBox sont
    idempotentes : rejouer l'action, ou un changement d'état ultérieur, corrige l'écart.
"""

import logging

from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app import docker_client, netbox_client
from app.docker_client import DejaDansCetEtat, DockerIndisponible, NomPris
from app.netbox_client import NetboxIndisponible
from app.securite import exiger_admin, exiger_secret_webhook, exiger_token

journal = logging.getLogger("uvicorn.error")

# Redémarrages déclenchés par le webhook depuis le lancement de l'API (counter Prometheus).
remediations = 0

app = FastAPI(
    title="API d'administration de conteneurs",
    description="Pilote les conteneurs Docker étiquetés adminapi.managed=true "
    "et répercute leur état dans NetBox.",
    version="1.0.0",
)


class Conteneur(BaseModel):
    id: str
    name: str
    image: str
    state: str


# Motif des noms : une minuscule puis 1 à 30 minuscules, chiffres ou tirets.
MOTIF_NOM = r"^[a-z][a-z0-9-]{1,30}$"


class ConteneurACreer(BaseModel):
    name: str = Field(pattern=MOTIF_NOM, examples=["web1"])
    # Allowlist : toute autre image est refusée en 422 avant d'atteindre Docker.
    image: Literal["nginx:alpine", "redis:alpine", "httpd:alpine"]


class Alerte(BaseModel):
    alert: Literal["container_down"]
    container: str = Field(pattern=MOTIF_NOM)


INCONNU = "Conteneur inconnu ou non géré par l'API"
CONFLIT = "Conflit avec l'état actuel"

# Codes d'authentification documentés sur chaque route protégée.
# 502 : notre API va bien, c'est Docker ou NetBox (en amont) qui ne répond pas.
AMONT = {502: {"description": "Docker ou NetBox injoignable ou en erreur"}}
LECTURE = {401: {"description": "Token absent ou inconnu"}, **AMONT}
ECRITURE = {**LECTURE, 403: {"description": "Token valide mais rôle insuffisant"}}


@app.exception_handler(DockerIndisponible)
def docker_indisponible(request: Request, exc: DockerIndisponible):
    # 502 Bad Gateway : notre API va bien, c'est le service en amont qui ne répond pas.
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(NetboxIndisponible)
def netbox_indisponible(request: Request, exc: NetboxIndisponible):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


def inventorier(nom, action):
    """Répercute un changement dans NetBox ; en cas d'échec, journalise puis remonte (502)."""
    try:
        action()
    except NetboxIndisponible as e:
        journal.error("Incohérence Docker/NetBox pour %s : %s", nom, e)
        raise


@app.get("/health", summary="Vérifie que l'API répond", tags=["supervision"])
def sante():
    return {"status": "ok"}


@app.get(
    "/metrics",
    summary="Métriques au format Prometheus",
    tags=["supervision"],
    response_class=PlainTextResponse,
    responses=AMONT,
)
def metriques():
    # La gauge est recalculée à chaque appel à partir de l'état réel dans Docker.
    par_etat = {"running": 0, "exited": 0}
    for conteneur in docker_client.lister_geres():
        par_etat[conteneur["state"]] = par_etat.get(conteneur["state"], 0) + 1
    lignes = [
        "# HELP adminapi_containers Nombre de conteneurs gérés, par état.",
        "# TYPE adminapi_containers gauge",
        *(f'adminapi_containers{{state="{etat}"}} {n}' for etat, n in sorted(par_etat.items())),
        "# HELP adminapi_remediations_total Redémarrages déclenchés par une alerte.",
        "# TYPE adminapi_remediations_total counter",
        f"adminapi_remediations_total {remediations}",
    ]
    return "\n".join(lignes) + "\n"


@app.get(
    "/containers",
    summary="Liste les conteneurs gérés",
    tags=["conteneurs"],
    response_model=list[Conteneur],
    dependencies=[Depends(exiger_token)],
    responses=LECTURE,
)
def lister():
    return docker_client.lister_geres()


@app.get(
    "/containers/{identifiant}",
    summary="Détail d'un conteneur géré",
    tags=["conteneurs"],
    response_model=Conteneur,
    dependencies=[Depends(exiger_token)],
    responses={**LECTURE, 404: {"description": INCONNU}},
)
def lire(identifiant: str):
    conteneur = docker_client.lire_gere(identifiant)
    if conteneur is None:
        raise HTTPException(status_code=404, detail=INCONNU)
    return conteneur


def gere_ou_404(identifiant):
    """Relit le conteneur et vérifie son label avant toute action. Appelée partout."""
    conteneur = docker_client.lire_gere(identifiant)
    if conteneur is None:
        raise HTTPException(status_code=404, detail=INCONNU)
    return conteneur


@app.post(
    "/containers",
    summary="Crée et démarre un conteneur",
    tags=["conteneurs"],
    status_code=201,
    response_model=Conteneur,
    dependencies=[Depends(exiger_admin)],
    responses={**ECRITURE, 409: {"description": CONFLIT}},
)
def creer(demande: ConteneurACreer):
    try:
        conteneur = docker_client.creer(demande.name, demande.image)
    except NomPris:
        raise HTTPException(status_code=409, detail=f"Le nom {demande.name} est déjà pris")
    try:
        netbox_client.declarer(conteneur["name"], "active")
    except NetboxIndisponible as e:
        # Compensation : on défait la création Docker.
        journal.error("NetBox en échec, création de %s annulée : %s", conteneur["name"], e)
        docker_client.supprimer(conteneur["id"])
        raise
    return conteneur


@app.post(
    "/containers/{identifiant}/stop",
    summary="Arrête un conteneur",
    tags=["conteneurs"],
    response_model=Conteneur,
    dependencies=[Depends(exiger_admin)],
    responses={**ECRITURE, 404: {"description": INCONNU}, 409: {"description": CONFLIT}},
)
def arreter(identifiant: str):
    conteneur = gere_ou_404(identifiant)
    try:
        docker_client.arreter(conteneur["id"])
    except DejaDansCetEtat:
        raise HTTPException(status_code=409, detail="Le conteneur est déjà arrêté")
    inventorier(conteneur["name"], lambda: netbox_client.declarer(conteneur["name"], "offline"))
    return docker_client.lire_gere(conteneur["id"])


@app.post(
    "/containers/{identifiant}/start",
    summary="Démarre un conteneur arrêté",
    tags=["conteneurs"],
    response_model=Conteneur,
    dependencies=[Depends(exiger_admin)],
    responses={**ECRITURE, 404: {"description": INCONNU}, 409: {"description": CONFLIT}},
)
def demarrer(identifiant: str):
    conteneur = gere_ou_404(identifiant)
    try:
        docker_client.demarrer(conteneur["id"])
    except DejaDansCetEtat:
        raise HTTPException(status_code=409, detail="Le conteneur tourne déjà")
    inventorier(conteneur["name"], lambda: netbox_client.declarer(conteneur["name"], "active"))
    return docker_client.lire_gere(conteneur["id"])


@app.delete(
    "/containers/{identifiant}",
    summary="Supprime un conteneur",
    tags=["conteneurs"],
    status_code=204,
    response_class=Response,
    dependencies=[Depends(exiger_admin)],
    responses={**ECRITURE, 404: {"description": INCONNU}},
)
def supprimer(identifiant: str):
    conteneur = gere_ou_404(identifiant)
    docker_client.supprimer(conteneur["id"])
    inventorier(conteneur["name"], lambda: netbox_client.retirer(conteneur["name"]))
    return Response(status_code=204)


@app.post(
    "/webhooks/alerts",
    summary="Reçoit une alerte et redémarre le conteneur visé",
    tags=["webhooks"],
    status_code=202,
    dependencies=[Depends(exiger_secret_webhook)],
    responses={
        401: {"description": "Secret de webhook absent ou faux"},
        404: {"description": INCONNU},
        **AMONT,
    },
)
def recevoir_alerte(alerte: Alerte):
    # Le secret est vérifié (dépendance) avant tout accès à Docker : un appelant
    # non authentifié n'apprend même pas si le conteneur existe.
    conteneur = gere_ou_404(alerte.container)
    if conteneur["state"] == "running":
        # Idempotent : l'alerte rejouée par le surveillant ne déclenche rien.
        return {"detail": f"{conteneur['name']} tourne déjà, rien à faire"}
    try:
        docker_client.demarrer(conteneur["id"])
    except DejaDansCetEtat:
        # Redémarré entre la lecture et l'action (deux alertes simultanées) : rien à faire.
        return {"detail": f"{conteneur['name']} tourne déjà, rien à faire"}
    global remediations
    remediations += 1  # seulement quand un redémarrage a réellement eu lieu
    journal.info("Auto-remédiation : %s redémarré", conteneur["name"])
    inventorier(conteneur["name"], lambda: netbox_client.declarer(conteneur["name"], "active"))
    return {"detail": f"{conteneur['name']} redémarré"}
