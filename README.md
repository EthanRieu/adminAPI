# adminapi : micro-API d'administration de conteneurs

API REST (FastAPI) qui pilote les conteneurs Docker portant le label
`adminapi.managed=true` et tient leur inventaire à jour dans NetBox
(une machine virtuelle par conteneur, dans le cluster `docker-local`).
Tout autre conteneur de la machine est invisible pour elle (404).

## Lancer

```bash
cp .env.example .env        # puis remplir les valeurs (voir ci-dessous)
docker compose up -d        # API Docker, NetBox et l'API sur 127.0.0.1:8000
```

Toute la configuration vient de variables d'environnement, sans valeur par défaut :

| Variable | Contenu |
|---|---|
| `DOCKER_API_URL` | adresse de l'API Docker Engine |
| `NETBOX_URL` | adresse de NetBox |
| `NETBOX_TOKEN` | token NetBox |
| `API_TOKEN_ADMIN` | token du rôle admin |
| `API_TOKEN_READER` | token du rôle lecteur |
| `WEBHOOK_SECRET` | secret partagé avec l'émetteur d'alertes |

Générer un secret : `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Après une modification du `.env` : `docker compose up -d api`.

## Routes

| Route | Accès | Rôle |
|---|---|---|
| `GET /health` | ouvert | l'API répond |
| `GET /metrics` | ouvert | métriques Prometheus |
| `GET /containers`, `GET /containers/{id}` | token lecteur ou admin | lecture |
| `POST /containers` | token admin | crée et démarre (`nginx:alpine`, `redis:alpine`, `httpd:alpine`) |
| `POST /containers/{id}/stop`, `/start` | token admin | arrête, démarre |
| `DELETE /containers/{id}` | token admin | supprime, même s'il tourne |
| `POST /webhooks/alerts` | header `X-Webhook-Secret` | redémarre un conteneur tombé |

Documentation interactive : <http://127.0.0.1:8000/docs>.
L'API répond **502** quand Docker ou NetBox ne répond pas.

## Tester

```bash
set -a; source .env; set +a
curl -s http://127.0.0.1:8000/containers -H "Authorization: Bearer $API_TOKEN_READER"
python verifier.py              # tous les blocs du contrat
python surveillant.py           # émetteur d'alertes : un « docker stop » est remédié
```
