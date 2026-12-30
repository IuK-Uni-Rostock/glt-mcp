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

# Sizes of the components in pixels (width, height). The API does not state them; they were derived from
# the end points of the connected ducts and pipes. Duct components: 80 x 80, pipe components: 40 x 40.
CELL = 80
PIPE_CELL = 40
SIZES = {t: (PIPE_CELL, PIPE_CELL) for t in
         ("pipeend", "pipetpiece", "pipeintersection", "pipedamper", "pump", "valve", "flapvalve")}
SIZES.update({"rotaryheatexchanger": (160, 400), "crossplateheatexchanger": (480, 400), "chp": (160, 240),
              "boiler": (200, 240), "hydraulicseparator_big": (80, 200), "hotwatertank_small_high": (80, 240),
              "hotwatertank_small_low": (80, 200), "coolingtower": (160, 160), "chillertwoexchanger": (240, 80), "compressor": (160, 80),
              "storagetank": (160, 320), "hotwatertank_wide_high": (160, 240), "chilleroneexchanger": (160, 80),
              "exhaustheatexchanger": (40, 80), "aircurtain1reg": (80, 160), "heatingcurve": (280, 200)})

DIR_ROT = {"RIGHT": 0, "DOWN": 90, "LEFT": 180, "UP": 270, None: 0}
# Symbols whose basic form points upwards (T-pieces: branch, valves: actuator)
DIR_ROT_UP = {"UP": 0, "RIGHT": 90, "DOWN": 180, "LEFT": 270, None: 0}

# Large components: connections as (colour property, x, y); a short pipe leads from there into the symbol
PORTS = {
    "chp": [("p2", 80, 0), ("p5", 80, 240)],
    "boiler": [("p1", 100, 0), ("p2", 100, 240)],
    "hydraulicseparator_big": [("p1", 0, 20), ("p2", 80, 20), ("p3", 0, 180), ("p4", 80, 180)],
    "hotwatertank_small_high": [("p1", 40, 0), ("p2", 80, 120), ("p3", 40, 240), ("p4", 0, 200), ("p5", 0, 160)],
    "hotwatertank_small_low": [("p1", 40, 0), ("p3", 40, 200)],
    "coolingtower": [("p1", 40, 160), ("p2", 120, 160)],
    "chillertwoexchanger": [("p1", 40, 0), ("p2", 40, 80), ("p3", 200, 0), ("p4", 200, 80)],
    "chilleroneexchanger": [("p1", 140, 0), ("p2", 140, 80)],
    "storagetank": [("p1", 40, 0), ("p3", 120, 0), ("p4", 160, 60), ("p7", 160, 260), ("p9", 80, 320), ("p11", 0, 260),
                    ("p13", 0, 100), ("p14", 0, 60), ("p15", 160, 40), ("p16", 160, 80), ("p24", 0, 280), ("p26", 0, 200)],
    "hotwatertank_wide_high": [],           # positions of the connections not known yet
    "heatingcircuit": [("p1", 0, 40), ("p2", 80, 40)],
    # small heat exchanger: three possible connections per side, numbered clockwise from the top left
    "heatexchanger_small": [("p1", 20, 0), ("p2", 40, 0), ("p3", 60, 0), ("p4", 80, 20), ("p5", 80, 40), ("p6", 80, 60),
                            ("p7", 60, 80), ("p8", 40, 80), ("p9", 20, 80), ("p10", 0, 60), ("p11", 0, 40), ("p12", 0, 20)],
}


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


def text_block(text, x, y, size=12, anchor="start", color="#000", weight="normal"):
    """Text with line breaks, vertically centred on y."""
    rows = str(text).splitlines() or [""]
    step = size * 1.2
    return "".join(t(r.strip(), x, round(y + (i - (len(rows) - 1) / 2) * step, 1), size, anchor, color, weight)
                   for i, r in enumerate(rows))


def size(c):
    return SIZES.get(c["type"], (CELL, CELL))


def port_symbol(c):
    """Large components and heat exchangers: outline with short pipes to the connections."""
    typ, p = c["type"], c.get("properties", {})
    x, y, (w, h) = c["posX"], c["posY"], size(c)
    m = 16 if typ == "heatexchanger_small" else 12
    out = []
    for key, px, py in PORTS[typ]:
        if not p.get(key):
            continue
        px = w - px if p.get("direction") == "LEFT" else px     # LEFT is the mirrored form
        ex = m if px == 0 else w - m if px == w else px
        ey = m if py == 0 else h - m if py == h else py
        out.append(f'<line x1="{x + px}" y1="{y + py}" x2="{x + ex}" y2="{y + ey}" '
                   f'stroke="{col(p.get(key), "#999")[0]}" stroke-width="6" stroke-linecap="square"/>')
    rx = 20 if typ.startswith(("hotwatertank", "hydraulicseparator", "storagetank")) else 0
    out.append(f'<rect x="{x + m}" y="{y + m}" width="{w - 2 * m}" height="{h - 2 * m}" rx="{rx}" '
               f'fill="#eee" stroke="#000" stroke-width="2"/>')
    if typ == "heatexchanger_small":
        out.append(f'<line x1="{x + m}" y1="{y + h - m}" x2="{x + w - m}" y2="{y + m}" stroke="#000" stroke-width="2"/>')
    elif typ == "heatingcircuit":
        out.append(f'<path d="M{x + 28},{y + 24} V{y + 56} M{x + 36},{y + 24} V{y + 56} M{x + 44},{y + 24} V{y + 56} '
                   f'M{x + 52},{y + 24} V{y + 56}" stroke="#000" stroke-width="2"/>')
    return "".join(out)


def symbol(c):
    """Simplified symbol of a component, drawn around the centre of its cell."""
    typ, p = c["type"], c.get("properties", {})
    x, y, (w, h) = c["posX"], c["posY"], size(c)
    cx, cy = x + w / 2, y + h / 2
    rot, rot_up = DIR_ROT.get(p.get("direction"), 0), DIR_ROT_UP.get(p.get("direction"), 0)
    colour = lambda key, default="#999": col(p.get(key), default)[0]
    d1, d2 = colour("d1"), col(p.get("d2") or p.get("d1"), "#999")[0]
    p1, p2 = colour("p1"), col(p.get("p2") or p.get("p1"), "#999")[0]
    p3 = col(p.get("p3") or p.get("p1"), "#999")[0]
    g = lambda inner, r=rot: f'<g transform="translate({cx},{cy}) rotate({r})">{inner}</g>'
    duct = f'<rect x="-40" y="-14" width="80" height="28" fill="{d1}"/>'
    pipe = f'<rect x="-20" y="-3" width="40" height="6" fill="{p1}"/>'
    if typ in PORTS:
        return port_symbol(c)
    if typ == "fan":
        return g(duct + '<circle r="26" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-14,-18 L20,0 L-14,18 Z" fill="none" stroke="#000" stroke-width="2"/>')
    if typ == "channeldamper":
        return g(duct + '<line x1="-12" y1="16" x2="12" y2="-16" stroke="#000" stroke-width="3"/>'
                 '<circle r="3" fill="#000"/>')
    if typ == "volumeflowcontroller":
        return g(duct + '<rect x="-24" y="-20" width="48" height="40" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<line x1="-12" y1="14" x2="12" y2="-14" stroke="#000" stroke-width="3"/>') + t("V", cx - 14, cy - 10, 11, "middle")
    if typ == "ductintersection":           # two ducts crossing without a connection
        return g(f'<rect x="-40" y="-14" width="80" height="28" fill="{d2}"/>'
                 f'<rect x="-14" y="-40" width="28" height="80" fill="{d1}"/>', 0)
    if typ == "twinpump":
        one = ('<circle cy="{0}" r="15" fill="#fff" stroke="#000" stroke-width="2"/>'
               '<path d="M-7,{1} L14,{0} L-7,{2}" fill="none" stroke="#000" stroke-width="2"/>')
        return g(f'<rect x="-40" y="-3" width="80" height="6" fill="{p1}"/>' + one.format(-16, -29, -3) + one.format(16, 3, 29))
    if typ == "compressor":
        return (f'<rect x="{x + 4}" y="{y + 4}" width="{w - 8}" height="{h - 8}" fill="#eee" stroke="#000" stroke-width="2"/>'
                + t("Compressor", cx, cy, 14, "middle"))
    if typ == "exhaustheatexchanger":       # two pipes, 40 px apart; LEFT is turned by 180 degrees
        return g(f'<rect x="-20" y="-23" width="40" height="6" fill="{p1}"/><rect x="-20" y="17" width="40" height="6" fill="{p2}"/>'
                 '<rect x="-13" y="-34" width="26" height="68" fill="#eee" stroke="#000" stroke-width="2"/>'
                 '<line x1="-13" y1="34" x2="13" y2="-34" stroke="#000" stroke-width="2"/>')
    if typ == "aircurtain1reg":             # fan with coil (also cooling towers); basic form DOWN, UP is turned by 180 degrees
        rc = {"HEATING": "#e53935", "COOLING": "#1e88e5"}.get(p.get("register_type"), "#555")
        stubs = "".join(f'<rect x="{px}" y="{py - 3}" width="14" height="6" fill="{colour(key)}"/>'
                        for key, px, py in (("p1", -40, 0), ("p2", -40, 40), ("p3", 26, 0), ("p4", 26, 40)) if p.get(key))
        return g(stubs + '<rect x="-30" y="-72" width="60" height="144" fill="#eee" stroke="#000" stroke-width="2"/>'
                 '<circle cy="-42" r="20" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-14,-54 L0,-24 L14,-54" fill="none" stroke="#000" stroke-width="2"/>'
                 f'<rect x="-22" y="-10" width="44" height="60" fill="#fff" stroke="{rc}" stroke-width="2.5"/>'
                 f'<line x1="-22" y1="50" x2="22" y2="-10" stroke="{rc}" stroke-width="2.5"/>', 180 if p.get("direction") == "UP" else 0)
    if typ == "heatingcurve":               # only a symbol: the API does not state the curve shown
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#fff" stroke="#666"/>'
                f'<path d="M{x + 30},{y + 34} V{y + h - 28} H{x + w - 16}" fill="none" stroke="#000" stroke-width="1.5"/>'
                f'<path d="M{x + 36},{y + 56} Q{x + w * 0.6},{y + 84} {x + w - 24},{y + h - 40}" fill="none" stroke="#e53935" '
                'stroke-width="2.5"/>' + t("Heating curve (symbol)", cx, y + 16, 12, "middle")
                + t("Outdoor temperature", cx + 10, y + h - 13, 11, "middle", "#444")
                + f'<g transform="rotate(-90 {x + 14} {cy})">{t("Flow temperature", x + 14, cy, 11, "middle", "#444")}</g>')
    if typ == "universalcomponent":         # freely chosen symbol, drawn as a plain box
        uw, uh = p.get("text_width") or 40, p.get("text_height") or 40
        return f'<rect x="{x}" y="{y}" width="{uw}" height="{uh}" fill="#d8d8d8" stroke="#999" stroke-dasharray="4 3"/>'
    if typ == "pipedamper":
        return g(pipe + '<rect x="-12" y="-10" width="24" height="20" fill="#eee" stroke="#000" stroke-width="1.5"/>'
                 '<line x1="-8" y1="10" x2="8" y2="-10" stroke="#000" stroke-width="3"/>')
    if typ == "flapvalve":
        return g(pipe + '<rect x="0" y="-3" width="20" height="6" fill="%s"/>'
                 '<path d="M-10,-10 L10,0 L-10,10 Z" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<line x1="10" y1="-10" x2="10" y2="10" stroke="#000" stroke-width="2"/>' % p2)
    if typ == "airregister":                # pipe connections at the bottom, independent of the direction
        rc = {"HEATING": "#e53935", "COOLING": "#1e88e5"}.get(p.get("register_type"), "#888")
        pipes = "".join(f'<line x1="{px}" y1="24" x2="{px}" y2="40" stroke="{c_}" stroke-width="6"/>'
                        for px, c_ in ((-20, p1), (20, p2)) if p.get("p1"))
        return g(pipes, 0) + g(duct + f'<rect x="0" y="-14" width="40" height="28" fill="{d2}"/>'
                 f'<rect x="-26" y="-26" width="52" height="52" fill="#fff" stroke="{rc}" stroke-width="2.5"/>'
                 f'<line x1="-26" y1="26" x2="26" y2="-26" stroke="{rc}" stroke-width="2.5"/>')
    if typ == "airfilter":
        return g(duct + '<rect x="-14" y="-26" width="28" height="52" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-14,-26 L0,0 L-14,26 M14,-26 L0,0 L14,26" fill="none" stroke="#000"/>')
    if typ == "humidifier":
        return g(duct + '<rect x="-20" y="-26" width="40" height="52" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-10,-14 V14 M0,-14 V14 M10,-14 V14" stroke="#1e88e5" stroke-width="2" stroke-dasharray="4 4"/>')
    if typ in ("rotaryheatexchanger", "crossplateheatexchanger"):    # connects two ducts, 320 px apart
        ducts = "".join(f'<rect x="{x + dx}" y="{y + dy - 14}" width="{w / 2}" height="28" fill="{colour(key)}"/>'
                        for key, dx, dy in (("d1", 0, 40), ("d2", w / 2, 40), ("d3", 0, 360), ("d4", w / 2, 360)))
        if typ == "rotaryheatexchanger":
            return ducts + (f'<rect x="{cx - 22}" y="{y + 12}" width="44" height="376" rx="8" fill="#fff" stroke="#000" '
                            f'stroke-width="2"/><line x1="{cx - 22}" y1="{cy}" x2="{cx + 22}" y2="{cy}" stroke="#000" stroke-width="2"/>')
        return ducts + (f'<rect x="{x + 40}" y="{y + 12}" width="400" height="376" fill="#fff" stroke="#000" stroke-width="2"/>'
                        f'<path d="M{x + 40},{y + 12} L{x + 440},{y + 388} M{x + 440},{y + 12} L{x + 40},{y + 388}" '
                        f'stroke="#000" stroke-width="2"/>')
    if typ == "valve":                      # basic form: pipe horizontal, actuator at the top, third way at the bottom
        s = pipe + '<path d="M-14,-9 L0,0 L-14,9 Z M14,-9 L0,0 L14,9 Z" fill="#fff" stroke="#000" stroke-width="2"/>'
        if p.get("valve_type") == "THREE_WAY":
            s += (f'<rect x="-3" y="10" width="6" height="10" fill="{p3}"/>'
                  '<path d="M-9,14 L0,0 L9,14 Z" fill="#000" stroke="#000" stroke-width="2"/>')
        s += ('<line x1="0" y1="0" x2="0" y2="-13" stroke="#000" stroke-width="2"/>'
              '<rect x="-6" y="-20" width="12" height="7" fill="#fff" stroke="#000"/>')
        return g(s, rot_up)
    if typ == "pump":
        return g(pipe + '<circle r="16" fill="#fff" stroke="#000" stroke-width="2"/>'
                 '<path d="M-7,-14 L15,0 L-7,14" fill="none" stroke="#000" stroke-width="2"/>')
    if typ == "ducttpiece":
        return g(f'<rect x="-14" y="-40" width="28" height="40" fill="{d2}"/>' + duct, rot_up)
    if typ == "pipetpiece":
        return g(f'<rect x="-3" y="-20" width="6" height="20" fill="{p2}"/>' + pipe, rot_up)
    if typ == "pipeintersection":           # two pipes crossing without a connection
        return g(f'<rect x="-20" y="-3" width="40" height="6" fill="{p2}"/>'
                 f'<rect x="-3" y="-20" width="6" height="40" fill="{p1}"/>', 0)
    # Ends: the arrow shows the direction of flow; INPUT continues in this direction, OUTPUT comes from behind
    if typ == "ductend":
        inp = p.get("inout_type") == "INPUT"
        return g(f'<rect x="{-10 if inp else -40}" y="-14" width="50" height="28" fill="{d1}"/>'
                 f'<path d="{"M-26,-14 L-4,0 L-26,14" if inp else "M4,-14 L26,0 L4,14"}" fill="none" stroke="#000" stroke-width="3"/>')
    if typ == "pipeend":
        inp = p.get("inout_type") == "INPUT"
        return g(f'<rect x="{0 if inp else -20}" y="-3" width="20" height="6" fill="{p1}"/>'
                 '<path d="M-6,-10 L6,0 L-6,10" fill="none" stroke="#000" stroke-width="2"/>')
    return ""


def small_symbol(c):
    """Sensors, guards: small symbol (approx. 20x20) beside the label.
    Letters as in German plant diagrams: T temperature, F humidity, P pressure, Q air quality, W guard, Z meter."""
    p = c.get("properties", {})
    x, y = symbol_x(c) + 10, c["posY"] + 10
    letter = {"TEMP": "T", "HUM": "F", "PRES": "P", "AIRQ": "Q"}.get(p.get("sensor_type"), "")
    letter = "Z" if c["type"] == "meter" else letter
    if c["type"] == "guardian":
        return (f'<rect x="{x - 10}" y="{y - 10}" width="20" height="20" fill="#fff" stroke="#000" stroke-width="1.5"/>'
                + t("W", x, y, 11, "middle"))
    return f'<circle cx="{x}" cy="{y}" r="10" fill="#fff" stroke="#000" stroke-width="1.5"/>' + t(letter, x, y, 11, "middle")


VALUE_TYPES = {"sensorlabel", "actualvalue", "actualdigitalvalue", "setpoint", "switch", "timeprogram"}
SMALL_TYPES = {"sensor", "guardian", "meter"}


def unknown_types(img):
    """Component types without a symbol: {type: number}. They are left out of the drawing, so the caller must say so."""
    res = {}
    for c in clean(img).get("components", []):
        if c["type"] not in VALUE_TYPES | SMALL_TYPES | {"statictext"} and not symbol(c):
            res[c["type"]] = res.get(c["type"], 0) + 1
    return res


def fit(dpids, width):
    """Font size at which the data point IDs fit into the field."""
    return round(max(5, min(11, width / (0.56 * max(1, len(", ".join(dpids)))))), 1)


def value_width(p):
    """Width of a value field; as a pure status symbol it is only as large as the symbol."""
    return 20 if p.get("show_mode") == "SYMBOL" else p.get("text_width") or 80


def label_x(c):
    """Left edge of the label of a sensor, guard or meter. `alignment` is the side of the symbol, not of the label."""
    return c["posX"] if c.get("properties", {}).get("alignment") == "RIGHT" else c["posX"] + 20


def symbol_x(c):
    """Left edge of the symbol: posX is the left edge of symbol and label together."""
    p = c.get("properties", {})
    return c["posX"] + (p.get("text_width") or 80) if p.get("alignment") == "RIGHT" else c["posX"]


def boxes(c):
    """Areas (x, y, width, height) that a component occupies and that a data point list must not cover."""
    typ, p, x, y = c["type"], c.get("properties", {}), c["posX"], c["posY"]
    if typ == "statictext":
        w, h = p.get("text_width") or 100, p.get("text_height") or 20
        x, y, w, h = {90: (x - h, y, h, w), -90: (x, y - w, h, w)}.get(p.get("rotate"), (x, y, w, h))
        return [(x, y, w, h)] if str(p.get("text") or "").strip() else []
    if typ in SMALL_TYPES:
        return [(symbol_x(c), y, 20, 20), (label_x(c), y, p.get("text_width") or 80, 20)]
    if typ in VALUE_TYPES:
        return [(x, y, value_width(p), 20)]
    w, h = size(c)
    m = 12 if min(w, h) >= CELL else 4      # the symbols do not fill their cell completely
    return [(x + m, y + m, w - 2 * m, h - 2 * m)] if symbol(c) else []


def free_place(x, y, w, h, taken, max_x, max_y, reach=200, step=10):
    """Nearest position to (x, y) at which the area w x h covers nothing; without one, (x, y) itself."""
    def free(px, py):
        return (0 <= px <= max_x - w and 0 <= py <= max_y - h and
                not any(px < bx + bw and px + w > bx and py < by + bh and py + h > by for bx, by, bw, bh in taken))
    moves = sorted(((dx, dy) for dx in range(-reach, reach + 1, step) for dy in range(-reach, reach + 1, step)),
                   key=lambda m: (abs(m[0]) + abs(m[1]), m[0] != 0, m[1] > 0))
    return next(((x + dx, y + dy) for dx, dy in moves if free(x + dx, y + dy)), (x, y))


def graphic(c, graphics):
    """Embedded graphic of the image: from `graphics` ({path: href}), otherwise a placeholder."""
    path, area = c.get("path") or "", f'x="{c["posX"]}" y="{c["posY"]}" width="{c["width"]}" height="{c["height"]}"'
    if graphics.get(path):
        return f'<image {area} preserveAspectRatio="none" href="{escape(graphics[path])}"/>'
    out = (f'<rect {area} fill="#d8d8d8" stroke="#999" stroke-dasharray="4 3"><title>{escape(path)} '
           f'(graphic not loaded)</title></rect>')
    if c["width"] > 60:
        out += t(Path(path).stem, c["posX"] + c["width"] / 2, c["posY"] + c["height"] / 2, 12, "middle", "#666")
    return out


def render(img, comps=None, dps=None, mark=None, title="", graphics=None):
    img, comps, dps = clean(img), comps or {}, dps or {}
    W, H = img["width"], img["height"]
    bg, bga = col(img.get("background", {}).get("color"), "#fff")
    top = 70 if title else 0
    foot = 40
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -{top} {W} {H + top + foot}" width="{W}" '
         f'height="{H + top + foot}" font-family="Arial, Helvetica, sans-serif">',
         f'<rect y="-{top}" width="{W}" height="{H + top + foot}" fill="#fff"/>',
         f'<rect width="{W}" height="{H}" fill="{bg}" fill-opacity="{bga}"/>']

    # 1) Drawing area, starting with the background graphic (often floor plans or whole diagrams)
    back = img.get("background", {}).get("image") or {}
    if back.get("path") and back.get("width") and back.get("height"):
        o.append(graphic(back, graphics or {}))
    for c in img.get("canvas", []):
        if c["type"] == "rectangle" and c.get("width") and c.get("height"):
            o.append(f'<rect x="{c["posX"]}" y="{c["posY"]}" width="{c["width"]}" height="{c["height"]}" '
                     f'{fill_attr(c.get("fill_color"))} {stroke_attr(c.get("line_color"), c.get("line_width", 1))}/>')
        elif c["type"] == "path" and c.get("points"):
            tag = "polygon" if c.get("is_closed") else "polyline"
            o.append(f'<{tag} points="{pts(c["points"])}" {fill_attr(c.get("fill_color"))} '
                     f'{stroke_attr(c.get("line_color"), c.get("line_width", 1))}/>')
        elif c["type"] == "image":
            o.append(graphic(c, graphics or {}))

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
    marked, lists = None, []
    # Texts first: their background must not cover values
    for c in sorted(img.get("components", []), key=lambda c: c["type"] != "statictext"):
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
            turn = f' transform="rotate({p["rotate"]} {x} {y})"' if p.get("rotate") else ""     # around the top left corner
            o.append(f'<g{turn}>{tipel if not link else "<title>Link to plant image " + escape(link) + "</title>"}'
                     f'<rect x="{x}" y="{y}" width="{w}" height="{h}" {fill_attr(p.get("fill_color"))}/>'
                     + text_block(p.get("text", ""), tx, y + h / 2, int(p.get("font_size") or 12), anchor,
                         col(p.get("text_color"), "#000")[0], "bold" if "BOLD" in str(p.get("font_style")) else "normal")
                     + "</g>")
        elif typ in SMALL_TYPES:
            tw = p.get("text_width", 80)
            bx = label_x(c)
            o.append(f'<g>{tipel}{small_symbol(c)}'
                     f'<rect x="{bx}" y="{y}" width="{tw}" height="20" fill="#fff" stroke="#666"/>'
                     + t(", ".join(dpids) or "–", bx + tw / 2, y + 10, fit(dpids, tw - 6), "middle", "#0b5cad") + "</g>")
        elif typ in VALUE_TYPES and p.get("show_mode") == "SYMBOL":
            o.append(f'<g>{tipel}<circle cx="{x + 10}" cy="{y + 10}" r="7" fill="#fff" stroke="#666"/>'
                     + t("●", x + 10, y + 10, 10, "middle", "#666") + "</g>")
        elif typ in VALUE_TYPES:
            tw = value_width(p)
            label = p.get("label_text", "")
            icon = {"setpoint": "S", "switch": "H", "timeprogram": "⏱", "actualdigitalvalue": "●"}.get(typ, "")
            o.append(f'<g>{tipel}<rect x="{x}" y="{y}" width="{tw}" height="20" fill="#fff" stroke="#666"/>'
                     + (t(icon, x + 8, y + 10, 10, "middle", "#666") if icon else "")
                     + (t(label, x + 18, y + 10, min(11, (tw - 70) / (0.55 * len(label))))
                        + t(", ".join(dpids), x + tw - 4, y + 10, 10, "end", "#0b5cad") if label else
                        t(", ".join(dpids) or "–", x + tw / 2 + (5 if icon else 0), y + 10, fit(dpids, tw - 20), "middle", "#0b5cad"))
                     + "</g>")
        else:
            s = symbol(c)
            if s:
                o.append(f"<g>{tipel}{s}</g>")
            ta = c.get("textarea")
            if ta and dpids:
                lists.append((c, ta, dpids, tipel))

    # Data point lists last: they are often longer than in the original and move aside for everything else
    taken = [b for c in img.get("components", []) for b in boxes(c)]
    for c, ta, dpids, tipel in lists:
        tw, th = ta.get("properties", {}).get("textarea_width") or 80, 18 * len(dpids)
        tx, ty = free_place(ta["posX"], ta["posY"], tw, th, taken, W, H)
        taken.append((tx, ty, tw, th))
        o.append(f'<g>{tipel}<rect x="{tx}" y="{ty}" width="{tw}" height="{th}" '
                 f'fill="#fff" fill-opacity="0.85" stroke="#999"/>'
                 + "".join(t(d, tx + tw / 2, ty + 9 + 18 * i, 10.5, "middle", "#0b5cad")
                           for i, d in enumerate(dpids)) + "</g>")

    # 4) Highlighting
    if marked:
        mx, my = (symbol_x(marked) if marked["type"] in SMALL_TYPES else marked["posX"]) + 10, marked["posY"] + 10
        if marked["type"] not in SMALL_TYPES:
            w, h = size(marked)
            if marked["type"] in VALUE_TYPES:
                w, h = value_width(marked.get("properties", {})), 20
            mx, my = marked["posX"] + w / 2, marked["posY"] + h / 2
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
    unknown = unknown_types(img)
    if unknown:
        o.append(t("Not drawn, symbol unknown: " + ", ".join(f"{k} ({n})" for k, n in sorted(unknown.items())),
                   W - 20, H + foot / 2, 16, "end", "#d1242f", "bold"))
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
