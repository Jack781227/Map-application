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

## Développement local

```bash
mistral apps install
mistral apps dev        # API + worker + web + Postgres
```

Ouvrir ensuite `/terraroute`.
