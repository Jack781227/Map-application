import { createFileRoute, Link } from "@tanstack/react-router";
import { useCallback, useRef, useState } from "react";
import { MapContainer, Marker, Polyline, Popup, Rectangle, TileLayer, useMapEvents } from "react-leaflet";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

// Leaflet's default marker icons break under bundlers; rebuild them from the package assets.
L.Icon.Default.mergeOptions({
  iconRetinaUrl: new URL("leaflet/dist/images/marker-icon-2x.png", import.meta.url).href,
  iconUrl: new URL("leaflet/dist/images/marker-icon.png", import.meta.url).href,
  shadowUrl: new URL("leaflet/dist/images/marker-shadow.png", import.meta.url).href,
});

type LatLng = { lat: number; lon: number };
type BBox = { south: number; west: number; north: number; east: number };
type Mode = "foot" | "bicycle" | "motorcycle" | "car" | "4x4" | "truck";

type Profile = { mode: Mode; max_width_m: number | null; label: string };

type RouteResult = {
  profile: Profile;
  found: boolean;
  distance_m: number;
  duration_s: number;
  polyline: LatLng[];
  segments: {
    name: string; highway: string; surface: string | null; tracktype: string | null;
    width_m: number | null; ford: boolean; length_m: number; mean_slope_pct: number;
    forest_density: number; trafficability: number;
  }[];
  warnings: string[];
};

type AnalysisResult = {
  terrain: { min_elev_m: number; max_elev_m: number; relief_m: number; mean_slope_pct: number; max_slope_pct: number; sources: string[] };
  routes: RouteResult[];
  map_png_base64: string | null;
};

const MODE_LABELS: Record<Mode, string> = {
  foot: "À pied", bicycle: "Vélo", motorcycle: "Moto", car: "Voiture", "4x4": "4x4", truck: "Camion",
};

const ROUTE_COLORS: Record<Mode, string> = {
  foot: "#2563eb", bicycle: "#16a34a", motorcycle: "#ea580c", car: "#dc2626", "4x4": "#9333ea", truck: "#92400e",
};

const ClickHandler = ({ onPick }: { onPick: (p: LatLng) => void }) => {
  useMapEvents({
    click(e) {
      onPick({ lat: e.latlng.lat, lon: e.latlng.lng });
    },
  });
  return null;
};

export const Route = createFileRoute("/terraroute")({
  component: TerraRoutePage,
});

function TerraRoutePage() {
  const [pickMode, setPickMode] = useState<"zone1" | "zone2" | "A" | "B" | "done">("zone1");
  const [corner1, setCorner1] = useState<LatLng | null>(null);
  const [corner2, setCorner2] = useState<LatLng | null>(null);
  const [pointA, setPointA] = useState<LatLng | null>(null);
  const [pointB, setPointB] = useState<LatLng | null>(null);
  const [profiles, setProfiles] = useState<Profile[]>([
    { mode: "foot", max_width_m: null, label: "Hommes à pied" },
    { mode: "4x4", max_width_m: 2.5, label: "4x4 (2,50 m)" },
  ]);
  const [executionId, setExecutionId] = useState<string | null>(null);
  const [status, setStatus] = useState<string>("");
  const [result, setResult] = useState<AnalysisResult | null>(null);
  const [error, setError] = useState<string>("");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const bbox: BBox | null =
    corner1 && corner2
      ? {
          south: Math.min(corner1.lat, corner2.lat),
          north: Math.max(corner1.lat, corner2.lat),
          west: Math.min(corner1.lon, corner2.lon),
          east: Math.max(corner1.lon, corner2.lon),
        }
      : null;

  const onMapClick = useCallback(
    (p: LatLng) => {
      if (pickMode === "zone1") {
        setCorner1(p);
        setPickMode("zone2");
      } else if (pickMode === "zone2") {
        setCorner2(p);
        setPickMode("A");
      } else if (pickMode === "A") {
        setPointA(p);
        setPickMode("B");
      } else if (pickMode === "B") {
        setPointB(p);
        setPickMode("done");
      }
    },
    [pickMode],
  );

  const startAnalysis = async () => {
    setError("");
    setResult(null);
    if (!bbox || !pointA || !pointB) {
      setError("Définis la zone, le point A et le point B.");
      return;
    }
    try {
      const resp = await fetch("/api/v1/terraroute/analyses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bbox,
          point_a: pointA,
          point_b: pointB,
          profiles: profiles.map((p) => ({ ...p, max_width_m: p.max_width_m ?? undefined })),
          include_map: true,
        }),
      });
      if (!resp.ok) throw new Error((await resp.json()).detail ?? `HTTP ${resp.status}`);
      const data = await resp.json();
      setExecutionId(data.execution_id);
      setStatus("RUNNING");
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(async () => {
        const r = await fetch(`/api/v1/terraroute/analyses/${data.execution_id}`);
        const s = await r.json();
        setStatus(s.status);
        if (s.status === "COMPLETED" || s.status === "FAILED") {
          if (pollRef.current) clearInterval(pollRef.current);
          if (s.status === "COMPLETED") setResult(s.result);
          else setError("L'analyse a échoué.");
        }
      }, 4000);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const toggleProfile = (mode: Mode) => {
    setProfiles((prev) =>
      prev.some((p) => p.mode === mode)
        ? prev.filter((p) => p.mode !== mode)
        : [...prev, { mode, max_width_m: mode === "truck" || mode === "4x4" ? 2.5 : null, label: MODE_LABELS[mode] }],
    );
  };

  const setWidth = (mode: Mode, value: string) => {
    const w = value.trim() === "" ? null : Number(value.replace(",", "."));
    setProfiles((prev) => prev.map((p) => (p.mode === mode ? { ...p, max_width_m: w } : p)));
  };

  return (
    <main className="flex min-h-full flex-col gap-4 p-4">
      <header className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">TerraRoute — analyse de terrain</h1>
        <Link to="/" className="text-sm text-blue-600 underline">Accueil</Link>
      </header>

      <section className="flex flex-wrap items-center gap-2 rounded border p-3 text-sm">
        <span className="font-medium">Prochain clic sur la carte :</span>
        {(["zone1", "zone2", "A", "B"] as const).map((m) => (
          <button
            key={m}
            className={`rounded border px-2 py-1 ${pickMode === m ? "bg-blue-100" : ""}`}
            onClick={() => setPickMode(m)}
            disabled={(m === "zone2" && !corner1) || (m === "A" && !bbox) || (m === "B" && !pointA)}
          >
            {m === "zone1" ? "Coin zone 1" : m === "zone2" ? "Coin zone 2" : m === "A" ? "Point A" : "Point B"}
          </button>
        ))}
        {pickMode === "done" && <span className="text-green-700">Zone, A et B définis ✔</span>}
        <span className="ml-4 font-medium">Modes de transport :</span>
        {(Object.keys(MODE_LABELS) as Mode[]).map((mode) => (
          <label key={mode} className="flex items-center gap-1">
            <input
              type="checkbox"
              checked={profiles.some((p) => p.mode === mode)}
              onChange={() => toggleProfile(mode)}
            />
            {MODE_LABELS[mode]}
            {profiles.some((p) => p.mode === mode) && (mode === "truck" || mode === "4x4" || mode === "car") && (
              <input
                className="w-16 rounded border px-1"
                placeholder="larg. m"
                value={profiles.find((p) => p.mode === mode)?.max_width_m ?? ""}
                onChange={(e) => setWidth(mode, e.target.value)}
              />
            )}
          </label>
        ))}
        <button
          className="ml-auto rounded bg-blue-600 px-4 py-1 font-medium text-white disabled:opacity-50"
          onClick={startAnalysis}
          disabled={!bbox || !pointA || !pointB || profiles.length === 0}
        >
          Lancer l'analyse
        </button>
      </section>

      {error && <p className="rounded border border-red-300 bg-red-50 p-2 text-sm text-red-700">{error}</p>}
      {executionId && (
        <p className="text-sm text-gray-600">
          Analyse <code>{executionId}</code> — statut : <strong>{status}</strong>
        </p>
      )}

      <div className="h-[55vh] w-full overflow-hidden rounded border">
        <MapContainer center={[46.6, 2.5]} zoom={6} className="h-full w-full">
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
            url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          <ClickHandler onPick={onMapClick} />
          {bbox && <Rectangle bounds={[[bbox.south, bbox.west], [bbox.north, bbox.east]]} pathOptions={{ color: "#2563eb" }} />}
          {pointA && <Marker position={[pointA.lat, pointA.lon]}><Popup>Point A</Popup></Marker>}
          {pointB && <Marker position={[pointB.lat, pointB.lon]}><Popup>Point B</Popup></Marker>}
          {result?.routes.filter((r) => r.found).map((r, i) => (
            <Polyline
              key={i}
              positions={r.polyline.map((p) => [p.lat, p.lon] as [number, number])}
              pathOptions={{ color: ROUTE_COLORS[r.profile.mode], weight: 4, opacity: 0.85 }}
            >
              <Popup>
                {r.profile.label ?? r.profile.mode} — {(r.distance_m / 1000).toFixed(2)} km,{" "}
                {(r.duration_s / 3600).toFixed(2)} h
              </Popup>
            </Polyline>
          ))}
        </MapContainer>
      </div>

      {result && (
        <section className="flex flex-col gap-3 rounded border p-3 text-sm">
          <h2 className="text-lg font-semibold">Résultats</h2>
          <p>
            Relief : {result.terrain.min_elev_m.toFixed(0)}–{result.terrain.max_elev_m.toFixed(0)} m
            (dénivelé {result.terrain.relief_m.toFixed(0)} m), pente moyenne {result.terrain.mean_slope_pct} %,
            pente max {result.terrain.max_slope_pct} %. Sources : {result.terrain.sources.join(" ; ")}.
          </p>
          {result.map_png_base64 && (
            <img
              className="max-h-[50vh] w-auto self-start rounded border"
              src={`data:image/png;base64,${result.map_png_base64}`}
              alt="Carte et modélisation 3D de la zone"
            />
          )}
          {result.routes.map((r, i) => (
            <div key={i} className="rounded border p-2">
              <strong style={{ color: ROUTE_COLORS[r.profile.mode] }}>
                {r.profile.label ?? r.profile.mode}
              </strong>{" "}
              {r.found ? (
                <span>
                  — {(r.distance_m / 1000).toFixed(2)} km, {(r.duration_s / 3600).toFixed(2)} h,{" "}
                  {r.segments.length} tronçons
                </span>
              ) : (
                <span>— itinéraire introuvable ({r.warnings.join("; ")})</span>
              )}
              {r.found && (
                <ul className="mt-1 max-h-40 overflow-auto pl-4">
                  {r.segments.map((s, j) => (
                    <li key={j}>
                      {s.name} ({s.highway}) — {s.length_m.toFixed(0)} m | surface {s.surface ?? "-"}, track{" "}
                      {s.tracktype ?? "-"}, largeur {s.width_m ?? "-"} m, pente {s.mean_slope_pct} %, forêt{" "}
                      {Math.round(s.forest_density * 100)} %, trafiquabilité {s.trafficability}/100
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
          {executionId && (
            <p className="flex gap-4 text-blue-600 underline">
              <a href={`/api/v1/terraroute/analyses/${executionId}/report?format=pdf`} download>PDF</a>
              <a href={`/api/v1/terraroute/analyses/${executionId}/report?format=gpx`} download>GPX</a>
              <a href={`/api/v1/terraroute/analyses/${executionId}/report?format=kml`} download>KML</a>
              <a href={`/api/v1/terraroute/analyses/${executionId}/report?format=json`} download>JSON</a>
            </p>
          )}
        </section>
      )}
    </main>
  );
}
