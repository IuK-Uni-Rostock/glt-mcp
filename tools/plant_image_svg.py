#!/usr/bin/env python3
"""
plant_image_svg.py - redraws a Qanteon plant image (JSON from GET /api/plantimages/{guid}) as SVG.

Usage:
  python3 tools/plant_image_svg.py IMAGE.json [--components COMP.json] [--datapoints DPS.json]
                                   [--highlight G1769] [--title TEXT] [--out IMAGE.svg]

  IMAGE.json        result of  qanteon.sh --out ... get /api/plantimages/<guid>
  --components      mapping component ID -> data points (result of the queries with filter component::<id>)
  --datapoints      data point list of the image (datapoints --filter plantimage::<guid>), for plain texts
  --highlight       data point ID whose component is highlighted

Note: the API does not provide the symbol graphics of the Qanteon web interface. Components are therefore
drawn with simplified symbols; position, ducts, pipes, lines and texts correspond to the original.
Python standard library only.
"""
import argparse
import json
import re
from html import escape
from pathlib import Path

CELL = 80  # grid size of the components in pixels

DIR_ROT = {"RIGHT": 0, "DOWN": 90, "LEFT": 180, "UP": 270, None: 0}


HEX_COLOUR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
POINT = re.compile(r"-?[\d.]+,-?[\d.]+")
NUMERIC_KEYS = {"posX", "posY", "width", "height", "line_width", "text_width", "text_height", "textarea_width"}


def clean(node):
    """Copy of the image data in which all coordinates and sizes are really numbers (anything else -> 0).
    They are written into SVG attributes; a text there could smuggle a script into the file."""
    if isinstance(node, list):
        return [clean(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if k in NUMERIC_KEYS and v is not None and not isinstance(v, (int, float)):
            try:
                v = float(v)
            except (TypeError, ValueError):
                v = 0
        out[k] = clean(v)
    return out


def col(argb, default="none"):
    """#AARRGGBB -> (CSS colour, opacity)."""
    if not isinstance(argb, str) or not HEX_COLOUR.fullmatch(argb):
        return default, 1.0
    h = argb[1:]
    if len(h) == 8:
        return "#" + h[2:], round(int(h[:2], 16) / 255, 3)
    return "#" + h, 1.0


def fill_attr(argb, default="none"):
    c, a = col(argb, default)
    return f'fill="{c}"' + (f' fill-opacity="{a}"' if a < 1 else "")


def stroke_attr(argb, width=1, default="#000"):
    c, a = col(argb, default)
    return f'stroke="{c}" stroke-width="{width}"' + (f' stroke-opacity="{a}"' if a < 1 else "")


def pts(points):
    points = (str(p).replace(" ", "") for p in points)
    return " ".join(p for p in points if POINT.fullmatch(p))


def t(text, x, y, size=12, anchor="start", color="#000", weight="normal", extra=""):
    return (f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
            f'font-weight="{weight}" dominant-baseline="central" {extra}>{escape(str(text))}</text>')


def symbol(c):
    """Simplified symbol of a component in the 80x80 grid, drawn around the centre of the cell."""
    typ, p = c["type"], c.get("properties", {})
    x, y = c["posX"], c["posY"]
    cx, cy = x + CELL / 2, y + CELL / 2
    rot = DIR_ROT.get(p.get("direction"), 0)
    d1 = col(p.get("d1") or p.get("p1"), "#999")[0]
    g = lambda inner: f'<g transform="translate({cx},{cy}) rotate({rot})">{inner}</g>'
    duct = f'<rect x="-40" y="-14" width="80" height="28" fill="{d1}" stroke="#555" stroke-width="1"/>'
    if typ == "fan":
        return g(duct + '<circle r="26" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-14,-18 L20,0 L-14,18 Z" fill="none" stroke="#000" stroke-width="2"/>')
    if typ == "channeldamper":
        return g(duct + '<line x1="-12" y1="16" x2="12" y2="-16" stroke="#000" stroke-width="3"/>'
                 '<circle r="3" fill="#000"/>')
    if typ == "pipedamper":
        return g('<rect x="-30" y="-10" width="60" height="20" fill="#eee" stroke="#000" stroke-width="1.5"/>'
                 '<line x1="-10" y1="10" x2="10" y2="-10" stroke="#000" stroke-width="3"/>')
    if typ == "airregister":
        rc = {"HEATING": "#e53935", "COOLING": "#1e88e5"}.get(p.get("register_type"), "#888")
        return g(duct + f'<rect x="-22" y="-26" width="44" height="52" fill="#fff" stroke="{rc}" stroke-width="2.5"/>'
                 f'<line x1="-22" y1="26" x2="22" y2="-26" stroke="{rc}" stroke-width="2.5"/>')
    if typ == "airfilter":
        return g(duct + '<rect x="-14" y="-26" width="28" height="52" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-14,-26 L0,0 L-14,26 M14,-26 L0,0 L14,26" fill="none" stroke="#000"/>')
    if typ == "rotaryheatexchanger":
        return g(duct + '<circle r="26" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<line x1="-26" y1="0" x2="26" y2="0" stroke="#000" stroke-width="2"/>')
    if typ == "valve":
        three = p.get("valve_type") == "THREE_WAY"
        s = ('<path d="M-22,-14 L0,0 L-22,14 Z M22,-14 L0,0 L22,14 Z" fill="#fff" stroke="#000" stroke-width="2"/>')
        if three:
            s += '<path d="M-14,22 L0,0 L14,22 Z" fill="#000" stroke="#000" stroke-width="2"/>'
        s += '<line x1="0" y1="0" x2="0" y2="-24" stroke="#000" stroke-width="2"/><rect x="-8" y="-32" width="16" height="8" fill="#fff" stroke="#000"/>'
        return g(s)
    if typ == "pump":
        return g('<circle r="22" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-10,-19 L20,0 L-10,19" fill="none" stroke="#000" stroke-width="2"/>')
    if typ in ("ducttpiece",):
        return g('<rect x="-40" y="-14" width="80" height="28" fill="%s"/><rect x="-14" y="-40" width="28" height="54" fill="%s"/>' % (d1, d1))
    if typ in ("pipetpiece",):
        return g(f'<rect x="-40" y="-3" width="80" height="6" fill="{d1}"/><rect x="-3" y="-40" width="6" height="43" fill="{d1}"/>')
    if typ == "ductend":
        inp = p.get("inout_type") == "INPUT"
        arrow = "M-30,-10 L-6,0 L-30,10" if inp else "M10,-10 L34,0 L10,10"
        return g(f'<rect x="-10" y="-14" width="50" height="28" fill="{d1}"/><path d="{arrow}" fill="none" stroke="#000" stroke-width="3"/>')
    if typ == "pipeend":
        return g(f'<rect x="0" y="-3" width="40" height="6" fill="{d1}"/><path d="M-6,-10 L6,0 L-6,10" fill="none" stroke="#000" stroke-width="2"/>')
    return ""


def small_symbol(c):
    """Sensors, guards: small symbol at posX/posY (approx. 20x20).
    Letters as in German plant diagrams: T temperature, F humidity, P pressure, Q CO2, W guard."""
    p = c.get("properties", {})
    x, y = c["posX"] + 10, c["posY"] + 10
    letter = {"TEMP": "T", "HUMIDITY": "F", "PRESSURE": "P", "CO2": "Q"}.get(p.get("sensor_type"), "")
    if c["type"] == "guardian":
        return (f'<rect x="{x - 10}" y="{y - 10}" width="20" height="20" fill="#fff" stroke="#000" stroke-width="1.5"/>'
                + t("W", x, y, 11, "middle"))
    return f'<circle cx="{x}" cy="{y}" r="10" fill="#fff" stroke="#000" stroke-width="1.5"/>' + t(letter, x, y, 11, "middle")


VALUE_TYPES = {"actualvalue", "actualdigitalvalue", "setpoint", "switch", "timeprogram"}
SMALL_TYPES = {"sensor", "guardian"}


def render(img, comps=None, dps=None, mark=None, title=""):
    img, comps, dps = clean(img), comps or {}, dps or {}
    W, H = img["width"], img["height"]
    bg, bga = col(img.get("background", {}).get("color"), "#fff")
    top = 70 if title else 0
    foot = 40
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -{top} {W} {H + top + foot}" width="{W}" '
         f'height="{H + top + foot}" font-family="Arial, Helvetica, sans-serif">',
         f'<rect y="-{top}" width="{W}" height="{H + top + foot}" fill="#fff"/>',
         f'<rect width="{W}" height="{H}" fill="{bg}" fill-opacity="{bga}"/>']

    # 1) Drawing area
    for c in img.get("canvas", []):
        if c["type"] == "rectangle" and c.get("width") and c.get("height"):
            o.append(f'<rect x="{c["posX"]}" y="{c["posY"]}" width="{c["width"]}" height="{c["height"]}" '
                     f'{fill_attr(c.get("fill_color"))} {stroke_attr(c.get("line_color"), c.get("line_width", 1))}/>')
        elif c["type"] == "path" and c.get("points"):
            tag = "polygon" if c.get("is_closed") else "polyline"
            o.append(f'<{tag} points="{pts(c["points"])}" {fill_attr(c.get("fill_color"))} '
                     f'{stroke_attr(c.get("line_color"), c.get("line_width", 1))}/>')
        elif c["type"] == "image":
            name = Path(c.get("path", "")).stem
            o.append(f'<rect x="{c["posX"]}" y="{c["posY"]}" width="{c["width"]}" height="{c["height"]}" '
                     f'fill="#d8d8d8" stroke="#999" stroke-dasharray="4 3"><title>{escape(c.get("path", ""))} '
                     f'(graphic not available via the API)</title></rect>')
            if c["width"] > 60:
                o.append(t(name, c["posX"] + c["width"] / 2, c["posY"] + c["height"] / 2, 12, "middle", "#666"))

    # 2) Connections: ducts, pipes, signal lines
    widths = {"duct": 28, "pipe": 6, "wire": 1.5}
    for cn in img.get("connectors", []):
        w = widths.get(cn["type"], 2)
        c, a = col(cn.get("color"), "#000")
        dash = ' stroke-dasharray="6 4"' if cn["type"] == "wire" else ""
        for line in cn.get("lines", []):
            o.append(f'<polyline points="{pts(line)}" fill="none" stroke="{c}" stroke-opacity="{a}" '
                     f'stroke-width="{w}" stroke-linecap="square"{dash}/>')

    # 3) Components
    marked = None
    for c in img.get("components", []):
        typ, p = c["type"], c.get("properties", {})
        ids = comps.get(c["id"]) if isinstance(comps.get(c["id"]), list) else []
        dpids = [e["dpid"] for e in ids]
        tip = "\n".join(f'{e["dpid"]}  {dps.get(e["dpid"], {}).get("bms_text") or e.get("bms_text") or ""}'
                        f'  {e.get("unit") or ""}'.rstrip() for e in ids)
        tipel = f"<title>{escape(typ + ' ' + c['id'] + (chr(10) + tip if tip else ''))}</title>"
        x, y = c["posX"], c["posY"]
        if mark and mark in dpids:
            marked = c
        if typ == "statictext":
            w, h = p.get("text_width", 100), p.get("text_height", 20)
            anchor = {"LEFT": "start", "RIGHT": "end"}.get(p.get("horizontal_alignment"), "middle")
            tx = x + {"start": 3, "end": w - 3}.get(anchor, w / 2)
            link = p.get("plantimage_link") if p.get("connection_is_plantimage") == "True" else ""
            o.append(f'<g>{tipel if not link else "<title>Link to plant image " + escape(link) + "</title>"}'
                     f'<rect x="{x}" y="{y}" width="{w}" height="{h}" {fill_attr(p.get("fill_color"))}/>'
                     + t(p.get("text", ""), tx, y + h / 2, int(p.get("font_size") or 12), anchor,
                         col(p.get("text_color"), "#000")[0], "bold" if "BOLD" in str(p.get("font_style")) else "normal")
                     + "</g>")
        elif typ in SMALL_TYPES:
            tw = p.get("text_width", 80)
            left = p.get("alignment") == "LEFT"
            bx = x - tw - 4 if left else x + 24
            if bx < 0:                      # at the left edge: label to the right of the symbol
                bx = x + 24
            o.append(f'<g>{tipel}{small_symbol(c)}'
                     f'<rect x="{bx}" y="{y}" width="{tw}" height="20" fill="#fff" stroke="#666"/>'
                     + t(", ".join(dpids) or "–", bx + tw / 2, y + 10, 11, "middle", "#0b5cad") + "</g>")
        elif typ in VALUE_TYPES:
            tw = p.get("text_width", 80)
            label = p.get("label_text", "")
            icon = {"setpoint": "S", "switch": "H", "timeprogram": "⏱", "actualdigitalvalue": "●"}.get(typ, "")
            o.append(f'<g>{tipel}<rect x="{x}" y="{y}" width="{tw}" height="20" fill="#fff" stroke="#666"/>'
                     + (t(icon, x + 8, y + 10, 10, "middle", "#666") if icon else "")
                     + t(", ".join(dpids) or "–", x + tw / 2 + (5 if icon else 0), y + 10, 11, "middle", "#0b5cad")
                     + (t(label, x + tw + 6, y + 10, 12) if label else "") + "</g>")
        else:
            s = symbol(c)
            if s:
                o.append(f"<g>{tipel}{s}</g>")
            ta = c.get("textarea")
            if ta and dpids:
                tw = ta.get("properties", {}).get("textarea_width", 80)
                o.append(f'<g>{tipel}<rect x="{ta["posX"]}" y="{ta["posY"]}" width="{tw}" height="{18 * len(dpids)}" '
                         f'fill="#fff" fill-opacity="0.85" stroke="#999"/>'
                         + "".join(t(d, ta["posX"] + tw / 2, ta["posY"] + 9 + 18 * i, 10.5, "middle", "#0b5cad")
                                   for i, d in enumerate(dpids)) + "</g>")

    # 4) Highlighting
    if marked:
        mx, my = marked["posX"] + 10, marked["posY"] + 10
        if marked["type"] not in SMALL_TYPES:
            mx, my = marked["posX"] + CELL / 2, marked["posY"] + CELL / 2
        e = next((e for e in comps[marked["id"]] if e["dpid"] == mark), {})
        txt = f'{mark}: {dps.get(mark, {}).get("bms_text") or e.get("bms_text") or ""}'.strip()
        o.append(f'<circle cx="{mx}" cy="{my}" r="34" fill="none" stroke="#d1242f" stroke-width="6"/>'
                 f'<circle cx="{mx}" cy="{my}" r="46" fill="none" stroke="#d1242f" stroke-width="2" stroke-dasharray="6 5"/>')
        bw = 14 + 9.2 * len(txt)
        below = my - 90 < 10                # too close to the top edge: label below
        lx = min(mx + 60, W - bw - 10)
        ly = my + 70 if below else my - 90
        y1 = my + 24 if below else my - 24
        o.append(f'<line x1="{mx + 28}" y1="{y1}" x2="{lx}" y2="{ly + 16}" stroke="#d1242f" stroke-width="3"/>'
                 f'<rect x="{lx}" y="{ly - 4}" width="{bw}" height="40" rx="6" fill="#d1242f"/>'
                 + t(txt, lx + 8, ly + 16, 17, "start", "#fff", "bold"))

    if title:
        o.append(t(title, 20, -top / 2, 32, "start", "#000", "bold"))
    o.append(t("Redrawn from GET /api/plantimages – simplified symbols; hover over a component to see its data points",
               20, H + foot / 2, 16, "start", "#444"))
    o.append("</svg>")
    return "\n".join(o), marked


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--components")
    ap.add_argument("--datapoints")
    ap.add_argument("--highlight")
    ap.add_argument("--title", default="")
    ap.add_argument("--out")
    a = ap.parse_args()
    img = json.loads(Path(a.image).read_text(encoding="utf-8"))
    comps = json.loads(Path(a.components).read_text(encoding="utf-8")) if a.components else {}
    dps = {}
    if a.datapoints:
        raw = json.loads(Path(a.datapoints).read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else next((v for v in raw.values() if isinstance(v, list)), [])
        dps = {e["dpid"]: e for e in items if isinstance(e, dict) and "dpid" in e}
    svg, marked = render(img, comps, dps, a.highlight, a.title)
    out = Path(a.out or Path(a.image).with_suffix(".svg"))
    out.write_text(svg, encoding="utf-8")
    print(f"SVG: {out}" + (f"  (highlighted: {a.highlight} = component {marked['type']} {marked['id']})" if marked else ""))


if __name__ == "__main__":
    main()
