"""TerraRoute terrain analysis: elevation, routability and vegetation for a user-defined zone.

One run: fetch the elevation grid and the OpenStreetMap network for the requested bounding box,
compute one optimal route per requested transport profile (foot, bicycle, motorcycle, car, 4x4,
truck with a width limit), score the trafficability of every segment of those routes (surface,
tracktype, ford, slope, forest density), and render a 2D/3D map of the zone with the routes.

All network and heavy computation lives in activities; the workflow body only orchestrates.

Data sources (all public, fetched per zone at run time):
- Elevation: Mapzen/AWS "Terrarium" tiles (``elevation-tiles-prod`` open-data bucket), a ~30 m
  global DEM (the same class of data as DTED level 1/2; the Copernicus DEM 30 m distributed in
  DTED format is the European reference and uses the same grid semantics).
- Roads, tracks, forests: OpenStreetMap via the Overpass API (``highway``, ``tracktype``,
  ``surface``, ``smoothness``, ``width``/``maxwidth``, ``ford``, ``landuse=forest``, ...).
"""

import heapq
import math
from datetime import timedelta
from typing import Literal

from mistralai.workflows import activity, workflow
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Public models (the entrypoint's type hints are the API schema)
# ---------------------------------------------------------------------------

Mode = Literal["foot", "bicycle", "motorcycle", "car", "4x4", "truck"]


class LatLng(BaseModel):
    lat: float
    lon: float


class BBox(BaseModel):
    south: float
    west: float
    north: float
    east: float

    def span(self) -> tuple[float, float]:
        return self.north - self.south, self.east - self.west


class TransportProfile(BaseModel):
    mode: Mode
    max_width_m: float | None = Field(default=None, description="Vehicle width limit; narrower ways are excluded")
    max_height_m: float | None = None
    label: str | None = None


class AnalysisRequest(BaseModel):
    bbox: BBox
    point_a: LatLng
    point_b: LatLng
    profiles: list[TransportProfile] = Field(min_length=1, max_length=6)
    include_map: bool = True


class RouteSegment(BaseModel):
    way_id: int
    name: str
    highway: str
    surface: str | None
    tracktype: str | None
    smoothness: str | None
    width_m: float | None
    ford: bool
    length_m: float
    mean_slope_pct: float
    forest_density: float = Field(description="Share of the segment running through mapped forest, 0..1")
    trafficability: int = Field(description="0..100 score for the profile that used this segment")
    coords: list[LatLng]


class RouteResult(BaseModel):
    profile: TransportProfile
    found: bool
    distance_m: float = 0.0
    duration_s: float = 0.0
    polyline: list[LatLng] = []
    segments: list[RouteSegment] = []
    warnings: list[str] = []


class TerrainStats(BaseModel):
    min_elev_m: float
    max_elev_m: float
    relief_m: float
    mean_slope_pct: float
    max_slope_pct: float
    sources: list[str]


class AnalysisResult(BaseModel):
    bbox: BBox
    point_a: LatLng
    point_b: LatLng
    terrain: TerrainStats
    routes: list[RouteResult]
    map_png_base64: str | None = None


# ---------------------------------------------------------------------------
# Pure helpers (no I/O; safe anywhere)
# ---------------------------------------------------------------------------

_EARTH_R_M = 6371000.0


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_R_M * math.asin(math.sqrt(h))


def _deg2num(lat_deg: float, lon_deg: float, zoom: int) -> tuple[float, float]:
    lat_rad = math.radians(lat_deg)
    n = 2.0**zoom
    x = (lon_deg + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def _num2deg(x: float, y: float, zoom: int) -> tuple[float, float]:
    n = 2.0**zoom
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def _parse_float_tag(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value.strip().replace(",", ".").replace("m", "").strip())
    except ValueError:
        return None


def point_in_ring(lat: float, lon: float, ring: list[list[float]]) -> bool:
    """Ray casting; ring is a list of [lat, lon] pairs (not necessarily closed)."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        li, lo_i = ring[i]
        lj, lo_j = ring[j]
        if (lo_i > lon) != (lo_j > lon):
            lat_cross = (lj - li) * (lon - lo_i) / (lo_j - lo_i) + li
            if lat < lat_cross:
                inside = not inside
        j = i
    return inside


# Per-mode base speed in km/h on a good road.
_MODE_SPEED_KMH = {"foot": 5.0, "bicycle": 15.0, "motorcycle": 45.0, "car": 70.0, "4x4": 35.0, "truck": 55.0}
# Speed factor when the way is an unpaved track/path (highway=track/path/footway/cycleway).
_OFFROAD_SPEED_FACTOR = {"foot": 0.8, "bicycle": 0.65, "motorcycle": 0.45, "car": 0.25, "4x4": 0.6, "truck": 0.2}

_FORBIDDEN_HIGHWAY = {
    "foot": {"motorway", "motorway_link"},
    "bicycle": {"motorway", "motorway_link", "trunk", "trunk_link"},
    "motorcycle": {"footway", "pedestrian", "steps", "cycleway", "path"},
    "car": {"footway", "pedestrian", "steps", "cycleway", "path"},
    "truck": {"footway", "pedestrian", "steps", "cycleway", "path"},
    "4x4": {"motorway", "motorway_link"},
}

# Surface penalty multiplier by mode (1.0 = ideal). Higher = slower/rougher.
_SURFACE_PENALTY = {
    "paved": 1.0, "asphalt": 1.0, "concrete": 1.0, "concrete:plates": 1.05, "paving_stones": 1.1,
    "sett": 1.2, "cobblestone": 1.3, "metal": 1.1, "wood": 1.3,
    "gravel": 1.25, "fine_gravel": 1.15, "pebblestone": 1.3,
    "dirt": 1.6, "earth": 1.6, "ground": 1.6, "mud": 2.5, "sand": 2.5, "grass": 1.8,
    "unpaved": 1.5, "compacted": 1.2,
}
_TRACKTYPE_PENALTY = {"grade1": 1.1, "grade2": 1.4, "grade3": 1.8, "grade4": 2.5, "grade5": 3.5}
_SMOOTHNESS_PENALTY = {
    "excellent": 1.0, "good": 1.05, "intermediate": 1.2, "bad": 1.6,
    "very_bad": 2.2, "horrible": 3.0, "very_horrible": 4.0, "impassable": 99.0,
}


def _edge_penalty(tags: dict, mode: str) -> float:
    """Multiplier >= 1 for one way given a mode; huge values mean 'avoid', exclusions are separate."""
    highway = tags.get("highway", "")
    penalty = 1.0
    surface = tags.get("surface")
    if surface:
        penalty *= _SURFACE_PENALTY.get(surface, 1.5)
    tracktype = tags.get("tracktype")
    if tracktype:
        penalty *= _TRACKTYPE_PENALTY.get(tracktype, 1.5)
    smoothness = tags.get("smoothness")
    if smoothness:
        penalty *= _SMOOTHNESS_PENALTY.get(smoothness, 1.5)
    if highway in {"track", "path", "footway", "cycleway", "bridleway"}:
        penalty *= 1.4
    if tags.get("ford") in {"yes", "1"}:
        penalty *= 4.0 if mode == "4x4" else 99.0
    if tags.get("seasonal") in {"yes", "1"} or tags.get("intermittent") in {"yes", "1"}:
        penalty *= 1.8
    if tags.get("access") in {"private", "no", "destination"} and mode != "foot":
        penalty *= 3.0
    return penalty


def _edge_allowed(tags: dict, profile: TransportProfile) -> bool:
    """Hard exclusions for one way given a profile (width limit, mode bans, impassable)."""
    mode = profile.mode
    highway = tags.get("highway", "")
    if highway in _FORBIDDEN_HIGHWAY.get(mode, set()):
        return False
    if mode in {"car", "truck", "motorcycle"} and highway == "track":
        if tags.get("tracktype", "grade3") not in {"grade1", "grade2"}:
            return False
    if mode in {"car", "truck"} and tags.get("ford") in {"yes", "1"}:
        return False
    if tags.get("smoothness") == "impassable":
        return False
    if mode != "foot" and tags.get("access") in {"private", "no"}:
        return False
    if profile.max_width_m is not None:
        for key in ("maxwidth", "maxwidth:physical", "width", "maxwidth:legal"):
            w = _parse_float_tag(tags.get(key))
            if w is not None and w < profile.max_width_m:
                return False
    if profile.max_height_m is not None:
        h = _parse_float_tag(tags.get("maxheight")) or _parse_float_tag(tags.get("maxheight:physical"))
        if h is not None and h < profile.max_height_m:
            return False
    return True


def _edge_cost_seconds(length_m: float, tags: dict, slope_pct: float, profile: TransportProfile) -> float:
    mode = profile.mode
    speed_kmh = _MODE_SPEED_KMH[mode]
    if tags.get("highway") in {"track", "path", "footway", "cycleway", "bridleway"}:
        speed_kmh *= _OFFROAD_SPEED_FACTOR[mode]
    penalty = _edge_penalty(tags, mode)
    cost = length_m / (speed_kmh / 3.6) * penalty
    # Uphill costs time for everyone, downhill a little for wheeled modes.
    if slope_pct > 0:
        cost *= 1.0 + slope_pct / 25.0
    elif mode != "foot" and slope_pct < -8:
        cost *= 1.0 + abs(slope_pct) / 60.0
    return cost


# ---------------------------------------------------------------------------
# Activities: all network I/O and heavy computation happen here
# ---------------------------------------------------------------------------

_OVERPASS_MIRRORS = (
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)
_TERRARIUM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
_MAX_GRID_PX = 420


@activity(start_to_close_timeout=timedelta(minutes=10), name="terra_fetch_elevation")
async def fetch_elevation_grid(bbox: BBox) -> dict:
    """Download Terrarium tiles covering the bbox and assemble a downsampled elevation grid (meters)."""
    import io

    import httpx
    import numpy as np
    from PIL import Image

    span_lat, span_lon = bbox.span()
    span = max(span_lat, span_lon * math.cos(math.radians((bbox.south + bbox.north) / 2)), 1e-6)
    # Pick the highest zoom whose tile count per axis stays <= 8, capped to keep runs fast.
    zoom = 7
    while zoom < 14 and (2**zoom) * span / 360.0 <= 8:
        zoom += 1
    zoom -= 1
    x0f, y1f = _deg2num(bbox.north, bbox.west, zoom)
    x1f, y0f = _deg2num(bbox.south, bbox.east, zoom)
    x0, x1 = int(math.floor(x0f)), int(math.ceil(x1f))
    y0, y1 = int(math.floor(y1f)), int(math.ceil(y0f))
    nx, ny = x1 - x0 + 1, y1 - y0 + 1
    if nx * ny > 100:
        raise ValueError(f"zone trop grande pour le téléchargement de tuiles (zoom {zoom}, {nx}x{ny} tuiles)")

    canvas = np.full((ny * 256, nx * 256), np.nan, dtype=np.float32)
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                url = _TERRARIUM_URL.format(z=zoom, x=tx, y=ty)
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                img = Image.open(io.BytesIO(resp.content)).convert("RGB")
                arr = np.asarray(img, dtype=np.float32)
                elev = (arr[:, :, 0] * 256.0 * 256.0 + arr[:, :, 1] * 256.0 + arr[:, :, 2]) / 256.0 - 32768.0
                canvas[(ty - y0) * 256 : (ty - y0 + 1) * 256, (tx - x0) * 256 : (tx - x0 + 1) * 256] = elev

    # Downsample to at most _MAX_GRID_PX per axis, keeping the bbox extent.
    h, w = canvas.shape
    sy = max(1, math.ceil(h / _MAX_GRID_PX))
    sx = max(1, math.ceil(w / _MAX_GRID_PX))
    gh, gw = h // sy, w // sx
    grid = canvas[: gh * sy, : gw * sx].reshape(gh, sy, gw, sx)
    grid = np.nanmean(grid, axis=(1, 3))
    grid = np.nan_to_num(grid, nan=0.0).round().astype(int)

    top_lat, left_lon = _num2deg(x0, y0, zoom)
    return {
        "zoom": zoom,
        "grid": grid.tolist(),
        "top_lat": top_lat,
        "left_lon": left_lon,
        "res_lat": (bbox.north - bbox.south) / max(gh - 1, 1),
        "res_lon": (bbox.east - bbox.west) / max(gw - 1, 1),
        "source": "AWS elevation-tiles-prod (Terrarium, ~30 m, données de type DTED)",
    }


def _sample_elev(grid: dict, lat: float, lon: float) -> float:
    g = grid["grid"]
    gh, gw = len(g), len(g[0])
    fy = (grid["top_lat"] - lat) / grid["res_lat"]
    fx = (lon - grid["left_lon"]) / grid["res_lon"]
    fy = min(max(fy, 0.0), gh - 1.001)
    fx = min(max(fx, 0.0), gw - 1.001)
    y0, x0 = int(fy), int(fx)
    dy, dx = fy - y0, fx - x0
    return (
        g[y0][x0] * (1 - dy) * (1 - dx)
        + g[y0 + 1][x0] * dy * (1 - dx)
        + g[y0][x0 + 1] * (1 - dy) * dx
        + g[y0 + 1][x0 + 1] * dy * dx
    )


@activity(start_to_close_timeout=timedelta(minutes=10), name="terra_fetch_osm")
async def fetch_osm_data(bbox: BBox) -> dict:
    """Fetch drivable/walkable ways and forest polygons for the bbox from OpenStreetMap.

    Primary source: Overpass API mirrors. Fallback: the OSM main API ``map`` call, which serves
    small areas (up to 50k nodes) without a dedicated query service.
    """
    import httpx

    query = (
        "[out:json][timeout:120];"
        f"(way['highway']({bbox.south},{bbox.west},{bbox.north},{bbox.east});"
        f"way['landuse'='forest']({bbox.south},{bbox.west},{bbox.north},{bbox.east});"
        f"way['natural'='wood']({bbox.south},{bbox.west},{bbox.north},{bbox.east}););"
        "out body;>;out skel qt;"
    )
    headers = {"User-Agent": "TerraRoute/1.0 (terrain analysis app)", "Accept": "application/json"}
    data = None
    source = "OpenStreetMap (Overpass API)"
    async with httpx.AsyncClient(timeout=180.0, headers=headers) as client:
        last_error: Exception | None = None
        for mirror in _OVERPASS_MIRRORS:
            try:
                resp = await client.post(mirror, data={"data": query})
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception as exc:  # noqa: BLE001 - try the next Overpass mirror
                last_error = exc
        if data is None:
            # Fallback: the main OSM API serves a bbox directly (small areas only).
            try:
                resp = await client.get(
                    "https://api.openstreetmap.org/api/0.6/map",
                    params={"bbox": f"{bbox.west},{bbox.south},{bbox.east},{bbox.north}"},
                    headers={"User-Agent": "TerraRoute/1.0 (terrain analysis app)", "Accept": "application/xml"},
                )
                resp.raise_for_status()
                data = _osm_xml_to_overpass_json(resp.text)
                source = "OpenStreetMap (API principale, extrait de zone)"
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"Overpass indisponible ({last_error}) et l'API OSM a échoué ({exc}); "
                    "réduisez la zone demandée"
                ) from exc

    nodes: dict[int, list[float]] = {}
    ways: list[dict] = []
    forests: list[dict] = []
    for el in data.get("elements", []):
        if el["type"] == "node":
            nodes[el["id"]] = [el["lat"], el["lon"]]
        elif el["type"] == "way":
            tags = el.get("tags", {})
            ring = [nodes[n] for n in el.get("nodes", []) if n in nodes]
            if "highway" in tags:
                ways.append({"id": el["id"], "nodes": el.get("nodes", []), "tags": tags})
            elif tags.get("landuse") == "forest" or tags.get("natural") == "wood":
                if len(ring) >= 3:
                    forests.append({"id": el["id"], "ring": ring})
    return {"nodes": {str(k): v for k, v in nodes.items()}, "ways": ways, "forests": forests,
            "source": source}


def _osm_xml_to_overpass_json(xml_text: str) -> dict:
    """Convert an OSM XML ``map`` document to the Overpass JSON shape used above."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text)
    elements = []
    for node in root.findall("node"):
        elements.append({"type": "node", "id": int(node.get("id")),
                         "lat": float(node.get("lat")), "lon": float(node.get("lon"))})
    for way in root.findall("way"):
        tags = {t.get("k"): t.get("v") for t in way.findall("tag")}
        elements.append({"type": "way", "id": int(way.get("id")),
                         "nodes": [int(nd.get("ref")) for nd in way.findall("nd")], "tags": tags})
    return {"elements": elements}


@activity(start_to_close_timeout=timedelta(minutes=15), name="terra_compute_routes")
async def compute_routes(osm: dict, grid: dict, bbox: BBox, a: LatLng, b: LatLng,
                         profiles: list[TransportProfile]) -> list[dict]:
    """Build the OSM graph, snap A/B, and run one A* per profile with per-mode cost rules."""
    nodes = {int(k): tuple(v) for k, v in osm["nodes"].items()}
    adjacency: dict[int, list[tuple[int, float, dict, int]]] = {}
    for way in osm["ways"]:
        wtags = way["tags"]
        ids = way["nodes"]
        oneway = wtags.get("oneway", "no")
        for i in range(len(ids) - 1):
            n1, n2 = ids[i], ids[i + 1]
            if n1 not in nodes or n2 not in nodes:
                continue
            length = haversine_m(nodes[n1], nodes[n2])
            if oneway in {"yes", "1", "true"}:
                adjacency.setdefault(n1, []).append((n2, length, wtags, way["id"]))
            elif oneway == "-1":
                adjacency.setdefault(n2, []).append((n1, length, wtags, way["id"]))
            else:
                adjacency.setdefault(n1, []).append((n2, length, wtags, way["id"]))
                adjacency.setdefault(n2, []).append((n1, length, wtags, way["id"]))

    if not adjacency:
        return [{"profile": p.model_dump(), "found": False, "warnings": ["aucun réseau OSM dans la zone"]}
                for p in profiles]

    def nearest_node(pt: LatLng) -> int:
        return min(adjacency, key=lambda n: haversine_m(nodes[n], (pt.lat, pt.lon)))

    start, goal = nearest_node(a), nearest_node(b)
    forests = osm.get("forests", [])

    def forest_density(coords: list[tuple[float, float]]) -> float:
        if not forests or not coords:
            return 0.0
        hits = total = 0
        for i in range(len(coords) - 1):
            seg_len = haversine_m(coords[i], coords[i + 1])
            steps = max(int(seg_len / 20.0), 1)
            for s in range(steps + 1):
                t = s / steps
                lat = coords[i][0] + (coords[i + 1][0] - coords[i][0]) * t
                lon = coords[i][1] + (coords[i + 1][1] - coords[i][1]) * t
                total += 1
                for f in forests:
                    ring = f["ring"]
                    lats = [p[0] for p in ring]
                    lons = [p[1] for p in ring]
                    if min(lats) - 0.001 <= lat <= max(lats) + 0.001 and min(lons) - 0.001 <= lon <= max(lons) + 0.001:
                        if point_in_ring(lat, lon, ring):
                            hits += 1
                            break
        return round(hits / total, 3) if total else 0.0

    results: list[dict] = []
    for profile in profiles:
        # A* with an admissible heuristic (straight-line distance at the fastest plausible speed).
        max_speed_mps = 90.0 / 3.6
        open_heap: list[tuple[float, float, int]] = [(0.0, 0.0, start)]
        came: dict[int, tuple[int, float, dict, int]] = {}
        gscore: dict[int, float] = {start: 0.0}
        closed: set[int] = set()
        counter = 1
        found = False
        while open_heap:
            _, _, current = heapq.heappop(open_heap)
            if current in closed:
                continue
            closed.add(current)
            if current == goal:
                found = True
                break
            for nxt, length, wtags, way_id in adjacency.get(current, []):
                if not _edge_allowed(wtags, profile):
                    continue
                p1, p2 = nodes[current], nodes[nxt]
                slope = 0.0
                if length > 0:
                    e1, e2 = _sample_elev(grid, p1[0], p1[1]), _sample_elev(grid, p2[0], p2[1])
                    slope = (e2 - e1) / length * 100.0
                cost = _edge_cost_seconds(length, wtags, slope, profile)
                ng = gscore[current] + cost
                if ng < gscore.get(nxt, math.inf):
                    gscore[nxt] = ng
                    came[nxt] = (current, length, wtags, way_id)
                    h = haversine_m(nodes[nxt], nodes[goal]) / max_speed_mps
                    heapq.heappush(open_heap, (ng + h, counter, nxt))
                    counter += 1

        if not found:
            results.append({"profile": profile.model_dump(), "found": False,
                            "warnings": [f"itinéraire introuvable pour le profil {profile.mode} "
                                         f"(contraintes de gabarit ou réseau insuffisant)"]})
            continue

        # Reconstruct the node path, then group consecutive edges by way into segments.
        path = [goal]
        while path[-1] != start:
            path.append(came[path[-1]][0])
        path.reverse()
        polyline = [LatLng(lat=nodes[n][0], lon=nodes[n][1]) for n in path]
        segments: list[dict] = []
        total_len = 0.0
        total_time = 0.0
        i = 0
        while i < len(path) - 1:
            way_id = came[path[i + 1]][3]
            j = i
            seg_nodes = [path[i]]
            seg_len = 0.0
            while j < len(path) - 1 and came[path[j + 1]][3] == way_id:
                seg_len += came[path[j + 1]][1]
                seg_nodes.append(path[j + 1])
                j += 1
            tags = came[path[i + 1]][2]
            coords = [nodes[n] for n in seg_nodes]
            e1 = _sample_elev(grid, coords[0][0], coords[0][1])
            e2 = _sample_elev(grid, coords[-1][0], coords[-1][1])
            slope = (e2 - e1) / seg_len * 100.0 if seg_len > 0 else 0.0
            cost = _edge_cost_seconds(seg_len, tags, slope, profile)
            total_len += seg_len
            total_time += cost
            width = None
            for key in ("maxwidth", "maxwidth:physical", "width", "maxwidth:legal"):
                width = _parse_float_tag(tags.get(key))
                if width is not None:
                    break
            penalty = _edge_penalty(tags, profile.mode)
            trafficability = max(0, min(100, round(100 - (penalty - 1) * 40 - max(0, slope - 8) * 2)))
            segments.append(RouteSegment(
                way_id=way_id,
                name=tags.get("name", f"way/{way_id}"),
                highway=tags.get("highway", ""),
                surface=tags.get("surface"),
                tracktype=tags.get("tracktype"),
                smoothness=tags.get("smoothness"),
                width_m=width,
                ford=tags.get("ford") in {"yes", "1"},
                length_m=round(seg_len, 1),
                mean_slope_pct=round(slope, 1),
                forest_density=forest_density(coords),
                trafficability=trafficability,
                coords=[LatLng(lat=c[0], lon=c[1]) for c in coords],
            ).model_dump())
            i = j
        results.append({
            "profile": profile.model_dump(),
            "found": True,
            "distance_m": round(total_len, 1),
            "duration_s": round(total_time, 1),
            "polyline": [p.model_dump() for p in polyline],
            "segments": segments,
            "warnings": [],
        })
    return results


@activity(start_to_close_timeout=timedelta(minutes=10), name="terra_terrain_stats")
async def compute_terrain_stats(grid: dict) -> dict:
    import numpy as np

    g = np.asarray(grid["grid"], dtype=float)
    dlat_m = grid["res_lat"] * 111320.0
    dlon_m = grid["res_lon"] * 111320.0 * math.cos(math.radians(grid["top_lat"]))
    grad_y, grad_x = np.gradient(g, dlat_m, dlon_m)
    slope = np.sqrt(grad_x**2 + grad_y**2) * 100.0
    return {
        "min_elev_m": float(g.min()),
        "max_elev_m": float(g.max()),
        "relief_m": float(g.max() - g.min()),
        "mean_slope_pct": round(float(slope.mean()), 2),
        "max_slope_pct": round(float(slope.max()), 2),
        "sources": [grid["source"]],
    }


@activity(start_to_close_timeout=timedelta(minutes=10), name="terra_render_map")
async def render_map(grid: dict, bbox: BBox, routes: list[dict], a: LatLng, b: LatLng) -> str:
    """Render a 2D shaded-relief map with the routes plus a 3D view of the terrain; returns base64 PNG."""
    import base64
    import io

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    g = np.asarray(grid["grid"], dtype=float)
    gh, gw = g.shape
    lats = np.linspace(bbox.north, bbox.south, gh)
    lons = np.linspace(bbox.west, bbox.east, gw)

    fig = plt.figure(figsize=(14, 6.5))
    ax2d = fig.add_subplot(121)
    extent = (bbox.west, bbox.east, bbox.south, bbox.north)
    ax2d.imshow(g, extent=extent, origin="upper", cmap="terrain", aspect="auto")
    # Hillshade from gradients.
    dlat_m = grid["res_lat"] * 111320.0
    dlon_m = grid["res_lon"] * 111320.0 * math.cos(math.radians((bbox.south + bbox.north) / 2))
    gy, gx = np.gradient(g, dlat_m, dlon_m)
    hs = np.sqrt(1 - (gx + gy) / np.sqrt(1 + gx**2 + gy**2 + 1e-9) * 0.7)
    ax2d.imshow(hs, extent=extent, origin="upper", cmap="gray", alpha=0.35, aspect="auto")
    colors = {"foot": "blue", "bicycle": "green", "motorcycle": "orange", "car": "red", "4x4": "purple", "truck": "brown"}
    for r in routes:
        if not r.get("found") or not r.get("polyline"):
            continue
        xs = [p["lon"] for p in r["polyline"]]
        ys = [p["lat"] for p in r["polyline"]]
        ax2d.plot(xs, ys, color=colors.get(r["profile"]["mode"], "black"), lw=2,
                  label=r["profile"].get("label") or r["profile"]["mode"])
    ax2d.plot([a.lon], [a.lat], marker="o", color="lime", ms=10, ls="")
    ax2d.plot([b.lon], [b.lat], marker="x", color="black", ms=10, ls="")
    ax2d.legend(loc="lower left", fontsize=8)
    ax2d.set_title("Zone, relief et itinéraires")
    ax2d.set_xlabel("lon")
    ax2d.set_ylabel("lat")

    ax3d = fig.add_subplot(122, projection="3d")
    stride = max(1, max(gh, gw) // 120)
    z = g[::stride, ::stride]
    yy, xx = np.mgrid[0:z.shape[0], 0:z.shape[1]]
    ax3d.plot_surface(xx, yy, z, cmap="terrain", rstride=1, cstride=1, linewidth=0, antialiased=False)
    for r in routes:
        if not r.get("found") or not r.get("polyline"):
            continue
        pts = r["polyline"]
        px = [(p["lon"] - bbox.west) / (bbox.east - bbox.west) * (gw - 1) / stride for p in pts]
        py = [(bbox.north - p["lat"]) / (bbox.north - bbox.south) * (gh - 1) / stride for p in pts]
        pz = [_sample_elev(grid, p["lat"], p["lon"]) for p in pts]
        ax3d.plot(px, py, pz, color=colors.get(r["profile"]["mode"], "black"), lw=2)
    ax3d.set_title("Modélisation 3D du terrain")

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------


async def run_analysis(request: AnalysisRequest) -> AnalysisResult:
    """The whole TerraRoute pipeline: fetch data, compute routes, render the map.

    Awaits the activities directly, so it works both inside the workflow entrypoint (durable,
    managed worker) and in-process (local mode without any workflow engine).
    """
    grid = await fetch_elevation_grid(request.bbox)
    osm = await fetch_osm_data(request.bbox)
    terrain = await compute_terrain_stats(grid)
    routes = await compute_routes(osm, grid, request.bbox, request.point_a, request.point_b, request.profiles)
    map_png = None
    if request.include_map:
        map_png = await render_map(grid, request.bbox, routes, request.point_a, request.point_b)
    terrain = dict(terrain)
    sources = terrain.pop("sources", []) + [osm["source"]]
    return AnalysisResult(
        bbox=request.bbox,
        point_a=request.point_a,
        point_b=request.point_b,
        terrain=TerrainStats(**terrain, sources=sources),
        routes=[RouteResult(**r) for r in routes],
        map_png_base64=map_png,
    )


@workflow.define(name="terra_route_analysis")
class TerraRouteAnalysis:
    """Analyse TerraRoute d'une zone: relief DTED ~30 m, itinéraires multi-profils, trafiquabilité."""

    @workflow.entrypoint
    async def run(self, request: AnalysisRequest) -> AnalysisResult:
        return await run_analysis(request)
