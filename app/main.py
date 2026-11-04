"""Micro-API d'administration des conteneurs Docker étiquetés adminapi.managed=true."""

from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import docker_client
from app.docker_client import DejaDansCetEtat, DockerIndisponible, NomPris
from app.securite import exiger_admin, exiger_token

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


INCONNU = "Conteneur inconnu ou non géré par l'API"
CONFLIT = "Conflit avec l'état actuel"

# Codes d'authentification documentés sur chaque route protégée.
LECTURE = {401: {"description": "Token absent ou inconnu"}}
ECRITURE = {**LECTURE, 403: {"description": "Token valide mais rôle insuffisant"}}


@app.exception_handler(DockerIndisponible)
def docker_indisponible(request: Request, exc: DockerIndisponible):
    # 502 Bad Gateway : notre API va bien, c'est le service en amont qui ne répond pas.
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.get("/health", summary="Vérifie que l'API répond", tags=["supervision"])
def sante():
    return {"status": "ok"}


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
        return docker_client.creer(demande.name, demande.image)
    except NomPris:
        raise HTTPException(status_code=409, detail=f"Le nom {demande.name} est déjà pris")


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
    return Response(status_code=204)
