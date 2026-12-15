# Map-application — TerraRoute

Application de cartographie d'analyse de terrain pour l'Europe : pour une zone définie par
l'utilisateur, elle calcule les itinéraires les plus adaptés entre un point A et un point B selon
le mode de transport (à pied, vélo, moto, voiture, 4x4, camion avec gabarit de largeur imposé),
évalue la trafiquabilité de chaque axe (surface, piste, gué, pente, densité de végétation) et
génère une modélisation 2D/3D de la zone ainsi qu'un rapport téléchargeable (PDF, GPX, KML, JSON).

## Sources de données (récupérées à la demande par zone)

- **Relief** : tuiles Terrarium ~30 m (bucket AWS open data `elevation-tiles-prod`), la même
  classe de données que le DTED (le Copernicus DEM 30 m européen est distribué au format DTED).
- **Réseau routier, pistes, forêts** : OpenStreetMap via l'API Overpass (miroirs avec repli),
  avec repli sur l'API principale OSM pour les petites zones.
- **Densité de végétation** : polygones `landuse=forest` / `natural=wood` d'OSM.

## Architecture (Mistral App)

- `apps/web` : interface carte (Leaflet) — zone en 2 clics, points A/B, profils de transport.
- `apps/api` : routes `/api/v1/terraroute/analyses` (démarrer, suivre, télécharger le rapport).
- `apps/worker` : workflow `terra_route_analysis` — téléchargement des données, calcul des
  itinéraires (A* multi-profils avec contraintes de gabarit), trafiquabilité, rendu 3D.

## Développement local — 100 % local, sans Mistral Cloud, sans coût

Le pipeline TerraRoute n'utilise aucun modèle de langage : c'est du traitement de données pur.
Un mode local exécute toute l'analyse **dans le processus API**, sans moteur de workflows ni
déploiement cloud.

```bash
git clone https://github.com/Jack781227/Map-application.git && cd Map-application
mistral login                       # une fois, pour l'authentification locale du gateway
mistral apps install                # installe les dépendances (bun, uv)
TERRAROUTE_EXECUTION_MODE=local mistral apps dev --filter web,api
```

- App : http://localhost:3001/terraroute (via le gateway local : http://localhost:8080)
- API : http://localhost:3000/api (health) et `/api/v1/terraroute/analyses`
- Aucun Docker requis (la base Postgres n'est pas utilisée par TerraRoute).
- Les résultats du mode local sont gardés en mémoire : perdus au redémarrage de l'API.

Sans `TERRAROUTE_EXECUTION_MODE=local`, l'API passe par le workflow durable
`terra_route_analysis` (worker local ou déploiement managé Mistral Cloud, qui lui nécessite
le pay-as-you-go).
