"""Render a TerraRoute analysis result as a downloadable report: JSON, GPX, KML or PDF."""

import base64
import io
import json
import xml.sax.saxutils as saxutils
from typing import Any


def build_json(result: dict[str, Any]) -> bytes:
    return json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")


def _route_points(route: dict[str, Any]) -> list[dict[str, float]]:
    return route.get("polyline", [])


def build_gpx(result: dict[str, Any]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="TerraRoute" xmlns="http://www.topografix.com/GPX/1/1">',
    ]
    for route in result.get("routes", []):
        name = saxutils.escape(route.get("profile", {}).get("label") or route.get("profile", {}).get("mode", "route"))
        lines.append(f"  <trk><name>{name}</name><trkseg>")
        for p in _route_points(route):
            lines.append(f'    <trkpt lat="{p["lat"]}" lon="{p["lon"]}"></trkpt>')
        lines.append("  </trkseg></trk>")
    lines.append("</gpx>")
    return "\n".join(lines).encode("utf-8")


def build_kml(result: dict[str, Any]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>TerraRoute</name>',
    ]
    for route in result.get("routes", []):
        name = saxutils.escape(route.get("profile", {}).get("label") or route.get("profile", {}).get("mode", "route"))
        coords = " ".join(f'{p["lon"]},{p["lat"]},0' for p in _route_points(route))
        lines.append(
            f'<Placemark><name>{name}</name><LineString><tessellate>1</tessellate>'
            f"<coordinates>{coords}</coordinates></LineString></Placemark>"
        )
    lines.append("</Document></kml>")
    return "\n".join(lines).encode("utf-8")


def build_pdf(result: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin = 2 * cm
    y = height - margin

    def line(text: str, size: int = 10, bold: bool = False) -> None:
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        c.drawString(margin, y, text[:150])
        y -= size * 1.6

    line("TerraRoute - Rapport d'analyse de terrain", 16, bold=True)
    y -= 0.4 * cm
    terrain = result.get("terrain", {})
    line(f"Relief: min {terrain.get('min_elev_m', 0):.0f} m, max {terrain.get('max_elev_m', 0):.0f} m "
         f"(denivele {terrain.get('relief_m', 0):.0f} m)", 11)
    line(f"Pente moyenne {terrain.get('mean_slope_pct', 0)} %, pente max {terrain.get('max_slope_pct', 0)} %", 11)
    for src in terrain.get("sources", []):
        line(f"Source: {src}", 9)
    y -= 0.3 * cm

    png = result.get("map_png_base64")
    if png:
        from reportlab.lib.utils import ImageReader

        img_reader = ImageReader(io.BytesIO(base64.b64decode(png)))
        img_w = width - 2 * margin
        img_h = img_w * 0.45
        if y - img_h < margin:
            c.showPage()
            y = height - margin
        c.drawImage(img_reader, margin, y - img_h, width=img_w, height=img_h)
        y -= img_h + 0.3 * cm

    for route in result.get("routes", []):
        profile = route.get("profile", {})
        label = profile.get("label") or profile.get("mode", "?")
        if not route.get("found"):
            line(f"[{label}] itineraire introuvable: {'; '.join(route.get('warnings', []))}", 10, bold=True)
            continue
        line(f"[{label}] {route.get('distance_m', 0) / 1000:.2f} km, "
             f"{route.get('duration_s', 0) / 3600:.2f} h, {len(route.get('segments', []))} troncons", 11, bold=True)
        for seg in route.get("segments", [])[:200]:
            line(f"  - {seg.get('name')} ({seg.get('highway')}) {seg.get('length_m', 0):.0f} m | "
                 f"surface={seg.get('surface') or '-'} track={seg.get('tracktype') or '-'} "
                 f"largeur={seg.get('width_m') or '-'} m pente={seg.get('mean_slope_pct')} % "
                 f"foret={round(seg.get('forest_density', 0) * 100)} % traficabilite={seg.get('trafficability')}/100",
                 8)
        y -= 0.2 * cm
        if y < 3 * cm:
            c.showPage()
            y = height - margin

    c.showPage()
    c.save()
    return buf.getvalue()


_BUILDERS = {
    "json": ("application/json", build_json),
    "gpx": ("application/gpx+xml", build_gpx),
    "kml": ("application/vnd.google-earth.kml+xml", build_kml),
    "pdf": ("application/pdf", build_pdf),
}


def build_report(result: dict[str, Any], fmt: str) -> tuple[str, bytes]:
    media_type, builder = _BUILDERS[fmt]
    return media_type, builder(result)
