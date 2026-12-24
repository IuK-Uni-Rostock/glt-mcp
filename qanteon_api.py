#!/usr/bin/env python3
"""
qanteon_api.py - Lese-Client fuer die REST-API von Qanteon-GLTs (Kieback&Peter).

Nur Python-Standardbibliothek, laeuft mit dem beiliegenden Embedded Python auch offline.
Der Client aendert nichts in der GLT:
  - alle Abfragen sind GET, ausser "spec": PUT /api/datapoints OHNE dpid ist laut
    dp.php eine reine Abfrage (get_specified_dps).
  - Schreibende Aufrufe (PUT/POST/DELETE auf einzelne Datenpunkte, shutdown usw.)
    bietet der Client absichtlich nicht an.

Einstellungen stehen in qanteon.ini neben diesem Skript, ein Abschnitt je GLT
(Standard: [glt], andere mit --glt NAME). Kommandozeilen-Optionen ueberschreiben die INI.

TLS-Pruefung (eine der beiden Varianten):
  fingerabdruck = SHA-256 des Serverzertifikats  (empfohlen, mit "zertifikat" ermitteln)
  zertifikat    = Datei mit vertrauenswuerdigen CA-Zertifikaten

Passwort-Reihenfolge: INI "passwort" -> Umgebungsvariable QANTEON_PASSWORD -> Abfrage.
Siehe LIESMICH.txt und API-Dokumentation.html.
"""
import argparse
import base64
import configparser
import getpass
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.4.1"
BASE_DIR = Path(__file__).resolve().parent
INI_FILE = BASE_DIR / "qanteon.ini"
DEFAULT_SECTION = "glt"

# Schonung der GLT beim Durchblaettern langer Listen
PAGE_PAUSE_S = 0.2      # Pause zwischen zwei Seiten
MAX_PAGES = 1000        # harte Obergrenze gegen Endlosschleifen

# Der Befehl "get" darf nur diese Pfade abfragen. Grund: In dieser API loesen auch
# GET-Aufrufe Aktionen aus (z. B. /api/reinitdev -> Backend-Kommando GETBACREINITDEV,
# /api/bacdelobject -> GETBACNETDELOBJECT, /api/devcomcntrl, /api/timesync, /api/tcpdump ...).
READ_ONLY_GET = [re.compile(p + r"/?") for p in (
    r"/api/server-infos",
    r"/api/sessions",
    r"/api/datapoints(/[^/]+)?",
    r"/api/trendlogs(/[^/]+)?",
    r"/api/trendvalues/[^/]+",
    r"/api/onlinetrendvalues/[^/]+",
    r"/api/bacprops",
    r"/api/values(/[^/]+)?",
    r"/api/eventlog",
    r"/api/eventstatistics",
    r"/api/eventdetails/\d+",
    r"/api/eventdef/[^/]+",
    r"/api/issues(/\d+/events(/\d+)?)?",
    r"/api/facilities(/[^/]+)?",
    r"/api/plantimages(/[^/]+)?",
    r"/api/valtextrefs(/\d+)?",
    r"/api/systemtime",
    r"/api/licensing/info",
    r"/api/log",
    r"/api/logfilter",
    r"/api/userprofile",
    r"/api/permissions",
    r"/api/languages",
    r"/api/systemlanguage",
    r"/api/backupinfo",
    r"/api/backupfailinfo",
    r"/api/sysmonitor",
    r"/api/networks(/\d+)?",
    r"/api/bactrendobjects",
    r"/api/bactrendsources",
    r"/api/emax-channels(/[^/]+(/(status|status-switchpoints|settings|limits|priolist))?)?",
    r"/api/(consumption|location|calculation)-datapoints(/details)?",
    r"/api/consumptions",
    r"/api/costs",
)]

STATUS_TEXT = {
    200: "OK",
    201: "angelegt",
    400: "Bad Request (Parameter oder Body falsch)",
    401: "keine oder ungueltige Session",
    403: "Zugang verweigert (Benutzer/Passwort falsch?)",
    404: "nicht gefunden",
    405: "Methode nicht erlaubt",
    416: "Range Not Satisfiable",
    420: "Sicherheitsrichtlinie nicht erfuellt (z. B. Passwort abgelaufen)",
    421: "zu viele Sitzungen offen",
    423: "Benutzer gesperrt",
    500: "interner Fehler",
    503: "Dienst nicht verfuegbar",
    504: "GLT-Backend antwortet nicht",
}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- INI

def ini_text():
    raw = INI_FILE.read_bytes()
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:  # Editor hat ANSI gespeichert (z. B. Umlaute im Passwort)
        return raw.decode("cp1252"), "cp1252"


def read_ini(section):
    if not INI_FILE.exists():
        return {}
    text, _ = ini_text()
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(text)
    if not cfg.has_section(section):
        known = ", ".join(cfg.sections()) or "-"
        sys.exit(f"Abschnitt [{section}] fehlt in qanteon.ini (vorhanden: {known})")
    return dict(cfg[section])


def write_ini_value(section, key, value):
    """Setzt key = value im Abschnitt, Kommentare und Rest der Datei bleiben erhalten."""
    text, enc = ini_text()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    sec_re = re.compile(r"^\s*\[(.+?)\]\s*$")
    start = next((i for i, l in enumerate(lines)
                  if (m := sec_re.match(l)) and m.group(1).strip().lower() == section.lower()), None)
    if start is None:
        sys.exit(f"Abschnitt [{section}] nicht gefunden - Wert nicht gespeichert")
    end = next((i for i in range(start + 1, len(lines)) if sec_re.match(lines[i])), len(lines))
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*[=:]", re.I)
    for i in range(start + 1, end):
        if key_re.match(lines[i]):
            lines[i] = f"{key} = {value}"
            break
    else:
        lines.insert(start + 1, f"{key} = {value}")
    data = nl.join(lines) + nl
    INI_FILE.write_bytes((b"\xef\xbb\xbf" if enc == "utf-8" else b"") + data.encode(enc))


# --------------------------------------------------------------------------- TLS

def norm_fp(fp):
    return re.sub(r"[^0-9a-f]", "", (fp or "").lower())


def pretty_fp(fp):
    fp = norm_fp(fp).upper()
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


class FingerprintMismatch(ssl.SSLError):
    pass


def split_host(host):
    name, _, port = host.partition(":")
    return name, int(port or 443)


def fetch_server_cert(host, timeout):
    """Holt das Serverzertifikat OHNE Pruefung (nur zur Anzeige / zum Vergleich)."""
    name, port = split_host(host)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((name, port), timeout=timeout) as s:
        with ctx.wrap_socket(s, server_hostname=name) as ts:
            der = ts.getpeercert(binary_form=True)
    info = {}
    pem = ssl.DER_cert_to_PEM_cert(der)
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(pem)
        tmp = f.name
    try:
        info = ssl._ssl._test_decode_cert(tmp)
    except Exception:
        pass
    finally:
        os.unlink(tmp)
    return hashlib.sha256(der).hexdigest(), info


def build_opener(fingerprint=None, cafile=None, verify=True):
    """urllib-Opener ohne System-Proxy, mit Fingerabdruck- oder CA-Pruefung."""
    handlers = [urllib.request.ProxyHandler({})]  # GLT immer direkt ansprechen, nie ueber Proxy

    if not verify:
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    elif fingerprint:
        pin = norm_fp(fingerprint)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # Vertrauen ergibt sich aus dem Fingerabdruck

        class PinnedConnection(http.client.HTTPSConnection):
            def connect(self):
                http.client.HTTPSConnection.connect(self)
                got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
                if got != pin:
                    self.sock.close()
                    raise FingerprintMismatch(
                        f"Fingerabdruck stimmt nicht: erwartet {pretty_fp(pin)}, erhalten {pretty_fp(got)}")

        class PinnedHandler(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(PinnedConnection, req, context=ctx)

        handlers.append(PinnedHandler())
    else:
        ctx = ssl.create_default_context(cafile=cafile)
        # Appliance-Zertifikate sind oft selbstsigniert ohne CA-Erweiterungen
        if hasattr(ssl, "VERIFY_X509_STRICT"):
            ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        handlers.append(urllib.request.HTTPSHandler(context=ctx))

    return urllib.request.build_opener(*handlers)


# --------------------------------------------------------------------------- API

class Qanteon:
    def __init__(self, host, opener, timeout=60):
        self.base = f"https://{host}"
        self.opener = opener
        self.timeout = timeout
        self.token = None
        self.session_id = None

    def request(self, method, path, params=None, body=None, extra_headers=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json"}
        if extra_headers:          # z. B. {"x-kup-param": json} fuer EMS-Abfragen (/api/consumptions)
            headers.update(extra_headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-KuP-Session"] = self.token
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, FingerprintMismatch):
                sys.exit(f"ABBRUCH - {reason.args[0] if reason.args else reason}\n"
                         "-> Falsche GLT, neues Zertifikat oder Angriff. Mit  qanteon.cmd zertifikat  pruefen.")
            if isinstance(reason, ssl.SSLCertVerificationError):
                sys.exit(f"TLS-Zertifikat der GLT wird nicht akzeptiert: {reason.verify_message}\n"
                         "-> Mit  qanteon.cmd zertifikat  den Fingerabdruck ermitteln und uebernehmen.")
            sys.exit(f"Keine Verbindung zu {self.base}: {reason}")
        except (socket.timeout, TimeoutError):
            sys.exit(f"Zeitueberschreitung bei {self.base}")
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text) if text.strip() else None
        except json.JSONDecodeError:
            payload = text
        return status, payload

    def login(self, user, password):
        b64 = lambda s: base64.b64encode(s.encode("utf-8")).decode("ascii")
        status, p = self.request("POST", "/api/login",
                                 body={"username": b64(user), "password": b64(password)})
        if status != 201 or not isinstance(p, dict) or not p.get("token"):
            sys.exit(f"Login fehlgeschlagen: HTTP {status} {STATUS_TEXT.get(status, '')}")
        self.token = p["token"]
        self.session_id = p.get("session_id")
        log(f"# angemeldet als {user} (userid={p.get('userid')}, session_id={self.session_id})")

    def logout(self):
        if not self.token:
            return
        # Wie die Qanteon-Weboberflaeche (im Browser mitgeschnitten):
        #   PUT /api/sessions/{id}   (-> session.php?sessionid={id}), Header X-KuP-Session,
        #   Body {"is_active": false}. Ohne is_active antwortet das Backend mit 400.
        try:
            sid = int(self.session_id)
        except (TypeError, ValueError):
            log("# WARNUNG: Keine Sitzungsnummer vom Login erhalten - Abmeldung nicht moeglich.")
            self.token = None
            return
        status, _ = self.request("PUT", f"/api/sessions/{sid}", body={"is_active": False})
        if status in (200, 204):
            log(f"# Abmeldung: HTTP {status} OK")
        else:
            log(f"# WARNUNG: Abmeldung nicht bestaetigt (HTTP {status} {STATUS_TEXT.get(status, '')}).\n"
                f"#          Sitzung {self.session_id} bleibt evtl. bis zum Zeitablauf offen.")
        self.token = None


# --------------------------------------------------------------------------- Ausgabe

def items_of(payload):
    """Liste der Eintraege aus einer Antwort holen (Liste direkt oder erste Liste in einem Objekt)."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for v in payload.values():
            if isinstance(v, list):
                return v
    return []


def paginate(q, path, base_params=None, limit=100, start=0):
    """Blaettert eine Liste schonend durch. Gibt (eintraege, status, payload_bei_fehler) zurueck."""
    import time
    params = dict(base_params or {})
    params["limit"] = limit
    collected, offset, last_first, pages, last_len, total = [], start, None, 0, 0, None
    while True:
        params["offset"] = offset
        status, payload = q.request("GET", path, params)
        if status != 200:
            return collected, status, payload
        page = items_of(payload)
        if isinstance(payload, dict) and isinstance(payload.get("total_count"), int):
            total = payload["total_count"]
        if not page:                                  # Ende der Liste
            break
        first = json.dumps(page[0], sort_keys=True)
        if first == last_first:                       # Server ignoriert offset -> nicht endlos fragen
            if pages == 1 and last_len < limit:
                log("# Hinweis: GLT liefert die Liste ohne Seiten - vollstaendig in einem Abruf")
            else:
                log(f"# WARNUNG: {path} ignoriert 'offset' - Liste ist UNVOLLSTAENDIG "
                    f"({len(collected)} Eintraege abgerufen)")
            break
        last_len = len(page)
        last_first = first
        collected.extend(page)
        pages += 1
        log(f"# {path} offset {offset}: {len(page)} Eintraege")
        if pages >= MAX_PAGES:
            log(f"# WARNUNG: Obergrenze von {MAX_PAGES} Seiten erreicht - Liste evtl. unvollstaendig")
            break
        offset += len(page)                           # funktioniert auch, wenn die GLT limit kappt
        time.sleep(PAGE_PAUSE_S)
    if total is not None:
        if len(collected) + start >= total:
            log(f"# {path}: vollstaendig ({len(collected)} von total_count {total})")
        else:
            log(f"# WARNUNG: {path}: nur {len(collected)} von total_count {total} abgerufen")
    return collected, 200, None


# BACnet-Objekttypen (ASHRAE 135) fuer die Klartextspalte im Inventar
BACNET_OBJECT_TYPES = {
    0: "AI", 1: "AO", 2: "AV", 3: "BI", 4: "BO", 5: "BV", 6: "Calendar", 7: "Command",
    8: "Device", 9: "EventEnrollment", 10: "File", 11: "Group", 12: "Loop", 13: "MI",
    14: "MO", 15: "NotificationClass", 16: "Program", 17: "Schedule", 18: "Averaging",
    19: "MV", 20: "TrendLog", 21: "LifeSafetyPoint", 22: "LifeSafetyZone", 23: "Accumulator",
    24: "PulseConverter", 25: "EventLog", 26: "GlobalGroup", 27: "TrendLogMultiple",
    28: "LoadControl", 29: "StructuredView", 30: "AccessDoor", 40: "CharacterString",
    45: "Integer", 46: "LargeAnalog", 48: "PositiveInteger", 56: "NetworkPort",
}

PREFERRED_COLUMNS = [
    "dpid", "std_text", "bms_text", "text", "dp_type", "unit",
    "trend_vorhanden", "trend_art", "trend_aufzeichnung_ab", "trend_aufzeichnung_bis",
    "address", "tech_address",
    "bacnet_addr_detail.automation_net", "bacnet_addr_detail.device_id",
    "bacnet_addr_detail.object_type", "bacnet_objekttyp", "bacnet_addr_detail.object_instance",
    "bacnet_addr_detail.property_id",
]

LOG_END_UNLIMITED = 4294967295   # 0xFFFFFFFF = Aufzeichnung ohne Ende


def trend_info(dp):
    """Lesbare Trendangaben aus dem Feld 'trending' eines Datenpunkts (with_trend=true).
    log_start/log_end sind Unix-Sekunden; 4294967295 = unbegrenzt; 0 = nicht gesetzt."""
    tr = dp.get("trending") if isinstance(dp, dict) else None
    if not isinstance(tr, dict):
        return {"trend_vorhanden": "nein", "trend_art": "", "trend_aufzeichnung_ab": "",
                "trend_aufzeichnung_bis": ""}
    import datetime as dt

    def ts(v, end=False):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return ""
        if v == 0:
            return ""
        if end and v == LOG_END_UNLIMITED:
            return "unbegrenzt"
        return dt.datetime.fromtimestamp(v).strftime("%d.%m.%Y %H:%M")

    ab = ts(tr.get("log_start"))
    bis = ts(tr.get("log_end"), end=True)
    if not ab and not tr.get("is_external"):
        ab = "kein Zeitfenster"       # beobachtet: zeichnet trotzdem durchgehend auf (z. B. G13493)
    return {
        "trend_vorhanden": "ja",
        "trend_art": "extern (BACnet-TrendLog im Geraet)" if tr.get("is_external") else "GLT-Trend",
        "trend_aufzeichnung_ab": ab,
        "trend_aufzeichnung_bis": bis,
    }


def flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif isinstance(v, list):
            out[key] = json.dumps(v, ensure_ascii=False) if v else ""
        elif isinstance(v, bool):
            out[key] = "ja" if v else "nein"
        elif v is None:
            out[key] = ""
        else:
            out[key] = v
    return out


def write_csv(rows, path):
    """CSV fuer deutsches Excel: Semikolon, UTF-8 mit BOM, Spalten bevorzugt sortiert."""
    import csv
    flat = []
    for r in rows:
        f = flatten(r) if isinstance(r, dict) else {"wert": r}
        ot = f.get("bacnet_addr_detail.object_type")
        if ot not in (None, ""):
            try:
                f["bacnet_objekttyp"] = BACNET_OBJECT_TYPES.get(int(ot), f"Typ {ot}")
            except (TypeError, ValueError):
                pass
        flat.append(f)
    keys = set().union(*(f.keys() for f in flat)) if flat else set()
    cols = [c for c in PREFERRED_COLUMNS if c in keys] + sorted(keys - set(PREFERRED_COLUMNS))
    path = Path(path)
    if not path.is_absolute():
        path = BASE_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(flat)
    return path, len(flat), len(cols)


# --------------------------------------------------------------------------- Zeit und Trendexport

DPID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*")


def parse_time(s, end=False):
    """Zeitangabe -> Unix-Millisekunden (Ortszeit des Rechners).
    Erlaubt: 01.11.2026 | 01.11.2026 06:00[:00] | 2026-11-01[ 06:00[:00]] | jetzt | -7d / -12h / -30m
    | Unix-Sekunden | Unix-Millisekunden. Bei end=True und reinem Datum: Ende des Tages (inklusive)."""
    import datetime as dt
    s = (s or "").strip()
    if not s:
        raise ValueError("leere Zeitangabe")
    now = dt.datetime.now()
    if s.lower() in ("jetzt", "now"):
        return int(now.timestamp() * 1000)
    m = re.fullmatch(r"-(\d+)\s*([dhm])", s.lower())
    if m:
        delta = {"d": dt.timedelta(days=1), "h": dt.timedelta(hours=1), "m": dt.timedelta(minutes=1)}[m.group(2)]
        return int((now - int(m.group(1)) * delta).timestamp() * 1000)
    if re.fullmatch(r"\d{12,}", s):
        return int(s)
    if re.fullmatch(r"\d{9,11}", s):
        return int(s) * 1000
    for fmt, date_only in (("%d.%m.%Y %H:%M:%S", False), ("%d.%m.%Y %H:%M", False), ("%d.%m.%Y", True),
                           ("%Y-%m-%d %H:%M:%S", False), ("%Y-%m-%dT%H:%M:%S", False),
                           ("%Y-%m-%d %H:%M", False), ("%Y-%m-%d", True)):
        try:
            t = dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
        if date_only and end:
            t = t + dt.timedelta(days=1)      # "bis 30.11.2026" schliesst den 30.11. ganz ein
            return int(t.timestamp() * 1000) - 1
        return int(t.timestamp() * 1000)
    raise ValueError(f"Zeitangabe nicht erkannt: {s!r} (z. B. 01.11.2026 oder 01.11.2026 06:00)")


def fmt_local(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y %H:%M:%S")


def fmt_utc(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def num_de(x):
    """Zahl fuer deutsches Excel (Dezimalkomma), ohne unnoetige Nachkommastellen."""
    if x is None or x == "":
        return ""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    text = f"{f:.6f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def trend_entries(payload):
    if isinstance(payload, dict):
        return payload.get("entries") or items_of(payload), payload.get("type")
    return items_of(payload), None


MIN_TABLE_LIMIT = 50


def fetch_trend_table(q, dpid, t_from, t_to, state):
    """Alle Trendwerte im Zeitraum, abschnittsweise.
    - Die GLT antwortet bei zu grossem 'limit' mit HTTP 204 statt die Menge zu kuerzen (beobachtet
      bei 5000). Deshalb wird das limit bei 204 halbiert, bis Daten kommen; der funktionierende
      Wert wird in state['limit'] gemerkt (gilt fuer alle weiteren Abfragen/Datenpunkte).
    - 204 bei bereits bewaehrtem limit = keine (weiteren) Werte im Zeitraum.
    - Funktioniert bei auf- und absteigender Sortierung."""
    import time
    path = "/api/trendvalues/" + urllib.parse.quote(dpid, safe="")
    lo, hi = t_from, t_to
    seen, out, typ, pages = set(), [], None, 0
    while lo < hi:
        status, payload = q.request("GET", path, {"mode": "table", "from": lo, "to": hi, "limit": state["limit"]})
        if status == 204:
            if not state.get("bewaehrt") and state["limit"] > MIN_TABLE_LIMIT:
                state["limit"] = max(MIN_TABLE_LIMIT, state["limit"] // 2)
                log(f"# GLT liefert bei dieser Abfragegroesse nichts (HTTP 204) - versuche limit={state['limit']}")
                time.sleep(PAGE_PAUSE_S)
                continue
            break                                        # keine (weiteren) Werte im Zeitraum
        if status != 200:
            return out, typ, status
        page, ptyp = trend_entries(payload)
        typ = typ or ptyp
        if page and not state.get("bewaehrt"):
            state["bewaehrt"] = True
            log(f"# Abfragegroesse limit={state['limit']} funktioniert")
        ts = []
        new = 0
        for e in page:
            try:
                t = int(e.get("t"))
            except (TypeError, ValueError, AttributeError):
                continue
            ts.append(t)
            if t in seen or t < t_from or t > t_to:
                continue
            seen.add(t)
            out.append(e)
            new += 1
        pages += 1
        if page and new == 0 and ts:
            # Diagnose fuer unerwartete Antworten (z. B. Zeitstempel in anderem Format)
            if not out:
                log(f"# Hinweis {dpid}: {len(page)} Werte erhalten, aber keiner im Zeitraum "
                    f"(erster t={ts[0]}, Zeitraum {t_from}..{t_to})")
        if not ts or new == 0 or pages >= MAX_PAGES:     # fertig oder keine neuen Werte mehr
            if pages >= MAX_PAGES:
                log(f"# WARNUNG: {dpid}: Obergrenze von {MAX_PAGES} Abschnitten erreicht")
            break
        if ts[0] <= ts[-1]:
            lo = max(ts) + 1                             # aufsteigend: weiter nach hinten
        else:
            hi = min(ts) - 1                             # absteigend: weiter nach vorne
        time.sleep(PAGE_PAUSE_S)
    out.sort(key=lambda e: int(e["t"]))
    return out, typ, 200


def read_dp_list(path):
    """dpids aus Textdatei (eine je Zeile, # = Kommentar) oder CSV mit Spalte dpid
    (z. B. gefilterte Inventar-CSV, auch aus Excel gespeichert)."""
    import csv
    import io
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    lines = [l for l in text.splitlines() if l.strip()]
    if lines and "dpid" in lines[0].lower() and any(c in lines[0] for c in ";,\t"):
        delim = max(";,\t", key=lines[0].count)
        rows = list(csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim))
        key = next(k for k in rows[0].keys() if k and k.strip().lower() == "dpid") if rows else None
        result = []
        for r in rows:
            d = (r.get(key) or "").strip()
            if d:
                result.append((d, {k: v for k, v in r.items() if k}))
        return result
    result = []
    for l in lines:
        l = l.strip()
        if l.startswith("#") or l.startswith(";"):
            continue
        result.append((re.split(r"[\s;,]+", l)[0], {}))
    return result


def contains(obj, needle):
    if isinstance(obj, dict):
        return any(contains(v, needle) for v in obj.values())
    if isinstance(obj, list):
        return any(contains(v, needle) for v in obj)
    return needle in str(obj).lower()


def output(payload, out=None):
    if payload is None:
        return
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    if out:
        path = Path(out)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        log(f"# gespeichert in {path}")
        preview = text if len(text) <= 3000 else text[:3000] + "\n... (gekuerzt, vollstaendig in der Datei)"
        print(preview)
    else:
        print(text)


def show(status, payload, out=None):
    log(f"# HTTP {status} {STATUS_TEXT.get(status, '')}".rstrip())
    output(payload, out)


# --------------------------------------------------------------------------- Zertifikat-Befehl

def cmd_zertifikat(a, section, configured_fp, cafile):
    try:
        fp, info = fetch_server_cert(a.host, a.timeout)
    except OSError as e:
        sys.exit(f"Keine Verbindung zu {a.host}: {e}")
    fmt = lambda rdns: ", ".join(f"{k}={v}" for rdn in rdns for k, v in rdn)
    print(f"GLT              : {a.host}   (Abschnitt [{section}] in qanteon.ini)")
    print(f"Ausgestellt fuer : {fmt(info.get('subject', ()))}")
    print(f"Aussteller       : {fmt(info.get('issuer', ()))}")
    print(f"Alternativnamen  : {', '.join(v for _, v in info.get('subjectAltName', ())) or '-'}")
    print(f"Gueltig bis      : {info.get('notAfter', '?')}")
    print(f"SHA-256          : {pretty_fp(fp)}")
    print()

    if configured_fp:
        if norm_fp(configured_fp) == fp:
            print("Fingerabdruck in qanteon.ini: STIMMT UEBEREIN - Verbindung ist vertrauenswuerdig.")
            return
        print("!!! Fingerabdruck in qanteon.ini STIMMT NICHT UEBEREIN !!!")
        print(f"    eingetragen: {pretty_fp(configured_fp)}")
        print("    Moegliche Gruende: andere GLT unter dieser Adresse, Zertifikat erneuert - oder ein Angriff.")
        if not a.uebernehmen:
            print("    Nur wenn sicher ist, dass das neue Zertifikat korrekt ist:  qanteon.cmd zertifikat --uebernehmen")
            sys.exit(2)
    elif cafile and not a.uebernehmen:
        name, port = split_host(a.host)
        ctx = ssl.create_default_context(cafile=cafile)
        if hasattr(ssl, "VERIFY_X509_STRICT"):
            ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        try:
            with socket.create_connection((name, port), timeout=a.timeout) as s:
                with ctx.wrap_socket(s, server_hostname=name):
                    pass
            print(f"Pruefung gegen Zertifikatsdatei {cafile}: OK")
            return
        except ssl.SSLError as e:
            print(f"Pruefung gegen Zertifikatsdatei {cafile}: FEHLGESCHLAGEN ({e.reason or e})")
            print("-> Einfacher: Fingerabdruck verwenden (siehe unten).")
            print()

    print("Fingerabdruck vergleichen: Per PuTTY auf der GLT anmelden und dort ausfuehren:")
    print("  openssl s_client -connect 127.0.0.1:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256")
    print("Die Ausgabe muss mit dem SHA-256-Wert oben uebereinstimmen.")
    print()
    if a.uebernehmen:
        ok = True
    elif sys.stdin.isatty():
        ok = input("Stimmt der Wert ueberein? Dann in qanteon.ini uebernehmen (j/n): ").strip().lower() in ("j", "ja", "y", "yes")
    else:
        ok = False
    if ok:
        write_ini_value(section, "fingerabdruck", pretty_fp(fp))
        print(f"-> Fingerabdruck in qanteon.ini, Abschnitt [{section}], gespeichert.")
    else:
        print("-> Nicht gespeichert.")


# --------------------------------------------------------------------------- main

def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--glt", default=DEFAULT_SECTION)
    section = pre.parse_known_args()[0].glt
    ini = read_ini(section)

    ap = argparse.ArgumentParser(
        description=f"Lese-Client fuer die Qanteon-GLT-REST-API (v{VERSION}). "
                    "Standardwerte kommen aus qanteon.ini.")
    ap.add_argument("--glt", default=DEFAULT_SECTION,
                    help="Abschnitt in qanteon.ini (Standard: glt), z. B. --glt testanlage")
    ap.add_argument("--host", default=ini.get("host"), help="IP oder Name der GLT (optional :port)")
    ap.add_argument("-u", "--user", default=ini.get("benutzer"), help="GLT-Benutzername")
    ap.add_argument("--fingerprint", default=ini.get("fingerabdruck"),
                    help="SHA-256-Fingerabdruck des Serverzertifikats")
    ap.add_argument("--cafile", default=ini.get("zertifikat"),
                    help="alternativ: Datei mit CA-Zertifikaten (Pfad relativ zum Paket)")
    ap.add_argument("--insecure", action="store_true", help="TLS-Pruefung abschalten (nur zum Testen)")
    ap.add_argument("--timeout", type=int, default=int(ini.get("timeout") or 60))
    ap.add_argument("--out", help="Ergebnis zusaetzlich als JSON-Datei speichern (z. B. ausgabe\\x.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("zertifikat", help="Serverzertifikat anzeigen, Fingerabdruck pruefen/uebernehmen")
    p.add_argument("--uebernehmen", action="store_true",
                   help="Fingerabdruck ohne Rueckfrage in qanteon.ini speichern")
    sub.add_parser("info", help="Serverinfo (/api/server-infos) - guter Verbindungstest")
    sub.add_parser("sessions", help="aktive Sitzungen")

    p = sub.add_parser("datapoints", help="Datenpunktliste")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--with-trend", action="store_true")
    p.add_argument("--all", action="store_true", help="alle Seiten abrufen")
    p.add_argument("--search", help="Suchtext (clientseitig, Gross-/Kleinschreibung egal); ruft alle Seiten ab")
    p.add_argument("--filter", help='serverseitiger Filter der GLT, z. B. plantimage::<guid> oder component::<id>')

    p = sub.add_parser("inventar", help="alle Datenpunkte und Trendlogs als CSV (fuer Excel) in den Ordner ausgabe")
    p.add_argument("--limit", type=int, default=200, help="Eintraege pro Seite (Standard 200)")

    p = sub.add_parser("istwert", help="aktuelle Werte live aus den BACnet-Geraeten lesen (ueber /api/bacprops)")
    p.add_argument("dpids", nargs="*", help="Datenpunkt-IDs, z. B. G15585 G22830")
    p.add_argument("--liste", help="Datei mit dpids (eine je Zeile) oder CSV mit Spalte dpid")
    p.add_argument("--alle-eigenschaften", action="store_true",
                   help="alle BACnet-Eigenschaften ausgeben statt nur Wert/Status")
    p.add_argument("--max", type=int, default=200, help="Obergrenze Datenpunkte je Lauf (Standard 200)")

    p = sub.add_parser("dp", help="einzelner Datenpunkt")
    p.add_argument("dpid", help="Datenpunkt-ID, beginnt mit G")
    p.add_argument("--with-trend", action="store_true")
    p.add_argument("--with-event", action="store_true")

    p = sub.add_parser("trend", help="Trendwerte eines Datenpunkts")
    p.add_argument("dpid")
    p.add_argument("--mode", choices=["bounds", "table", "chart", "carpetplot"], default="bounds")
    p.add_argument("--from", dest="from_", help="Beginn, z. B. 01.11.2026 oder 01.11.2026 06:00")
    p.add_argument("--to", help="Ende, z. B. 30.11.2026 (reines Datum = ganzer Tag)")
    p.add_argument("--limit")
    p.add_argument("--res")
    p.add_argument("--interval")
    p.add_argument("--tlm-index")

    p = sub.add_parser("export", help="Trendwerte eines oder mehrerer Datenpunkte als CSV exportieren")
    p.add_argument("dpids", nargs="*", help="Datenpunkt-IDs, z. B. G22830 G22831")
    p.add_argument("--liste", help="Datei mit dpids (eine je Zeile) oder CSV mit Spalte dpid (z. B. Inventar)")
    p.add_argument("--von", required=True, help="Beginn, z. B. 01.11.2026 | 01.11.2026 06:00 | relativ: --von=-30d")
    p.add_argument("--bis", default="jetzt", help="Ende, z. B. 30.11.2026 (ganzer Tag) | jetzt (Standard)")
    p.add_argument("--limit", type=int, default=1000, help="Start-Abfragegroesse; wird bei HTTP 204 automatisch verkleinert")

    p = sub.add_parser("spec", help="mehrere Datenpunkte per PUT /api/datapoints abfragen (nur lesend)")
    p.add_argument("body", help="JSON-Body, z. B. [{\"dpid\": \"G0000123\"}] oder @datei.json")

    p = sub.add_parser("get", help="beliebigen GET-Pfad abfragen")
    p.add_argument("path", help="z. B. /api/trendlogs")
    p.add_argument("--param", action="append", default=[], help="key=value, mehrfach moeglich")

    a = ap.parse_args()

    if not a.host:
        ap.error(f"Host fehlt: in qanteon.ini, Abschnitt [{section}], bei 'host' eintragen oder --host angeben")

    cafile = None
    if a.cafile:
        cafile = Path(a.cafile)
        if not cafile.is_absolute():
            cafile = BASE_DIR / cafile
        if not cafile.exists():
            sys.exit(f"Zertifikatsdatei nicht gefunden: {cafile}")
        cafile = str(cafile)

    if a.cmd == "zertifikat":
        cmd_zertifikat(a, section, a.fingerprint, cafile)
        return

    if not a.user:
        ap.error(f"Benutzer fehlt: in qanteon.ini, Abschnitt [{section}], bei 'benutzer' eintragen oder -u angeben")

    verify = not a.insecure and (ini.get("tls_pruefung") or "ja").strip().lower() not in ("nein", "no", "0", "false")
    if not verify:
        log("# WARNUNG: TLS-Pruefung ist abgeschaltet")
    elif not a.fingerprint and not cafile:
        sys.exit("Noch kein Zertifikat hinterlegt. Bitte zuerst  1_Verbindung_testen.cmd  ausfuehren\n"
                 "(oder  qanteon.cmd zertifikat ) und den Fingerabdruck uebernehmen.")

    opener = build_opener(fingerprint=a.fingerprint, cafile=cafile, verify=verify)
    q = Qanteon(a.host, opener, timeout=a.timeout)

    # Alle Eingaben pruefen, BEVOR eine Sitzung an der GLT geoeffnet wird
    get_path = None
    if a.cmd == "get":
        if "?" in a.path:
            sys.exit("Parameter bitte mit --param key=value angeben, nicht mit ? im Pfad.")
        get_path = "/" + a.path.lstrip("/")
        if ".." in get_path or "%" in get_path or "\\" in get_path or \
                not any(r.fullmatch(get_path) for r in READ_ONLY_GET):
            sys.exit(f"Abgelehnt: {get_path} steht nicht auf der Liste der reinen Lesefunktionen.\n"
                     "In dieser API loesen auch GET-Aufrufe Aktionen aus (z. B. Geraeteneustart).\n"
                     "Erlaubte Pfade: siehe READ_ONLY_GET in qanteon_api.py und API-Dokumentation.html.")
        if any("=" not in kv for kv in a.param):
            sys.exit("--param bitte als key=value angeben")
    spec_body = None
    if a.cmd == "spec":
        raw = a.body
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8-sig")
        try:
            spec_body = json.loads(raw)
        except json.JSONDecodeError as e:
            sys.exit(f"spec: ungueltiges JSON ({e})")

    # Datenpunkt-IDs landen im URL-Pfad -> nur harmlose Zeichen zulassen (kein .., /, ? usw.)
    if a.cmd in ("dp", "trend") and (not DPID_RE.fullmatch(a.dpid) or ".." in a.dpid):
        sys.exit(f"Ungueltige Datenpunkt-ID: {a.dpid!r} (erwartet z. B. G0000123)")

    trend_from = trend_to = None
    if a.cmd == "trend":
        try:
            trend_from = parse_time(a.from_) if a.from_ else None
            trend_to = parse_time(a.to, end=True) if a.to else None
        except ValueError as e:
            sys.exit(str(e))

    export_dps, export_range = [], None
    if a.cmd == "export":
        try:
            export_range = (parse_time(a.von), parse_time(a.bis, end=True))
        except ValueError as e:
            sys.exit(str(e))
        if export_range[0] >= export_range[1]:
            sys.exit("--bis muss nach --von liegen")
    if a.cmd in ("export", "istwert"):
        export_dps = [(d, {}) for d in a.dpids]
        if a.liste:
            lp = Path(a.liste)
            if not lp.is_absolute():
                lp = Path.cwd() / lp if (Path.cwd() / lp).exists() else BASE_DIR / lp
            if not lp.exists():
                sys.exit(f"Liste nicht gefunden: {lp}")
            export_dps += read_dp_list(lp)
        bad = [d for d, _ in export_dps if not DPID_RE.fullmatch(d) or ".." in d]
        if bad:
            sys.exit(f"Ungueltige Datenpunkt-ID(s) in der Liste: {', '.join(bad[:10])}")
        uniq = {}
        for d, meta in export_dps:
            uniq.setdefault(d, meta)
        export_dps = list(uniq.items())
        if not export_dps:
            print("Keine Datenpunkte angegeben. dpids als Parameter oder mit --liste <datei> angeben.")
            sys.exit(3)
        if a.cmd == "istwert" and len(export_dps) > a.max:
            sys.exit(f"{len(export_dps)} Datenpunkte - mehr als --max {a.max}. Jeder Istwert ist eine Live-Abfrage "
                     "am Automationsgeraet; Liste verkleinern oder --max bewusst erhoehen.")

    password = (ini.get("passwort") or "").strip() or os.environ.get("QANTEON_PASSWORD") \
        or getpass.getpass(f"Passwort fuer {a.user}@{a.host}: ")
    q.login(a.user, password)
    try:
        if a.cmd == "info":
            show(*q.request("GET", "/api/server-infos"), a.out)

        elif a.cmd == "sessions":
            show(*q.request("GET", "/api/sessions", {"filter": "is_active::true"}), a.out)

        elif a.cmd == "datapoints":
            params = {"limit": a.limit, "offset": a.offset}
            if a.with_trend:
                params["with_trend"] = "true"
            if a.filter:
                params["filter"] = '"' + a.filter.strip('"') + '"'
            if not a.all and not a.search:
                show(*q.request("GET", "/api/datapoints", params), a.out)
            else:
                base = {k: v for k, v in params.items() if k not in ("limit", "offset")}
                collected, status, payload = paginate(q, "/api/datapoints", base, a.limit, a.offset)
                if status != 200:
                    show(status, payload)
                if a.search:
                    needle = a.search.lower()
                    collected = [e for e in collected if contains(e, needle)]
                log(f"# {len(collected)} Eintraege")
                output(collected, a.out)

        elif a.cmd == "inventar":
            stamp = __import__("datetime").datetime.now().strftime("%Y-%m-%d_%H%M")
            prefix = f"ausgabe/inventar_{section}_{stamp}"
            # 1) alle Datenpunkte inkl. Trend- und Meldungsinformationen
            dps, status, payload = paginate(q, "/api/datapoints",
                                            {"with_trend": "true", "with_event": "true"}, a.limit)
            if status != 200:
                show(status, payload)
            (BASE_DIR / (prefix + "_datenpunkte.json")).write_text(
                json.dumps(dps, indent=2, ensure_ascii=False), encoding="utf-8")
            enriched = [dict(d, **trend_info(d)) for d in dps if isinstance(d, dict)]
            p, n, c = write_csv(enriched, prefix + "_datenpunkte.csv")
            print(f"Datenpunkte : {n:6d} Zeilen, {c} Spalten -> {p}")
            # Uebersicht nach Datenpunkttyp und Objekttyp
            from collections import Counter
            by_type = Counter(str(d.get("dp_type", "?")) for d in dps if isinstance(d, dict))
            by_obj = Counter(BACNET_OBJECT_TYPES.get((d.get("bacnet_addr_detail") or {}).get("object_type"), "-")
                             for d in dps if isinstance(d, dict))
            if by_type:
                print("  nach dp_type    : " + ", ".join(f"{k} {v}" for k, v in by_type.most_common()))
            if by_obj:
                print("  nach BACnet-Typ : " + ", ".join(f"{k} {v}" for k, v in by_obj.most_common()))
            # 2) Trends: aus den Datenpunkten mit Feld 'trending' (vollstaendig, mit Bezeichnung).
            #    /api/trendlogs wird nicht verwendet - es ignoriert 'offset' und liefert nur eine Seite.
            keep = ["dpid", "std_text", "bms_text", "dp_type", "unit", "bacnet_addr_detail",
                    "trending", "transfer_to_odbc_trend"]
            trends = [dict({k: d[k] for k in keep if k in d}, **trend_info(d))
                      for d in enriched if d.get("trend_vorhanden") == "ja"]
            p, n, c = write_csv(trends, prefix + "_trends.csv")
            print(f"Trends      : {n:6d} Zeilen, {c} Spalten -> {p}")
            by_art = Counter(t["trend_art"] for t in trends)
            if by_art:
                print("  nach Art       : " + ", ".join(f"{k} {v}" for k, v in by_art.most_common()))
            nowin = sum(1 for t in trends if t["trend_aufzeichnung_ab"] == "kein Zeitfenster")
            print(f"  GLT-Trends ohne Zeitfenster (zeichnen durchgehend auf): {nowin}")
            print("Die CSV-Dateien lassen sich per Doppelklick in Excel oeffnen (Trennzeichen Semikolon).")

        elif a.cmd == "istwert":
            import csv
            import time
            stamp = __import__("datetime").datetime.now()
            out = Path(a.out or f"ausgabe/istwerte_{section}_{stamp:%Y-%m-%d_%H%M}.csv")
            if not out.is_absolute():
                out = BASE_DIR / out
            out.parent.mkdir(parents=True, exist_ok=True)
            pick = {"present-value": "wert", "units": "einheit", "status-flags": "status_flags",
                    "reliability": "zuverlaessigkeit", "out-of-service": "ausser_betrieb",
                    "event-state": "ereigniszustand", "object-name": "objektname", "description": "beschreibung"}
            if a.alle_eigenschaften:
                cols = ["dpid", "std_text", "bms_text", "zeit", "property_id", "property", "displayvalue", "epicsvalue"]
            else:
                cols = ["dpid", "std_text", "bms_text", "zeit", "wert", "einheit", "status_flags",
                        "zuverlaessigkeit", "ausser_betrieb", "ereigniszustand", "objektname", "beschreibung", "fehler"]
            ok = 0
            with open(out, "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(cols)
                for i, (dpid, meta) in enumerate(export_dps, 1):
                    st, p = q.request("GET", "/api/bacprops", {"filter": f'"dpid::{dpid}"'})
                    now = fmt_local(int(time.time() * 1000))
                    props = p.get("bacprops") if isinstance(p, dict) else None
                    if st != 200 or not isinstance(props, list):
                        w.writerow([dpid, meta.get("std_text", ""), meta.get("bms_text", ""), now]
                                   + [""] * (len(cols) - 5) + [f"HTTP {st} {STATUS_TEXT.get(st, '')}"])
                        log(f"# [{i}/{len(export_dps)}] {dpid}: HTTP {st}")
                        continue
                    ok += 1
                    if a.alle_eigenschaften:
                        for pr in props:
                            w.writerow([dpid, meta.get("std_text", ""), meta.get("bms_text", ""), now,
                                        pr.get("property_id"), pr.get("property"),
                                        pr.get("displayvalue"), pr.get("epicsvalue")])
                    else:
                        v = {pick[pr["property"]]: pr for pr in props if pr.get("property") in pick}
                        disp = lambda k: (v.get(k) or {}).get("displayvalue", "")
                        unit = disp("einheit").split("=>")[-1].strip()
                        val = (v.get("wert") or {}).get("epicsvalue", "")
                        row = {"dpid": dpid, "std_text": meta.get("std_text", ""), "bms_text": meta.get("bms_text", ""),
                               "zeit": now, "wert": num_de(val) if re.fullmatch(r"-?[\d.]+(e-?\d+)?", str(val)) else val,
                               "einheit": unit, "status_flags": disp("status_flags"),
                               "zuverlaessigkeit": disp("zuverlaessigkeit"), "ausser_betrieb": disp("ausser_betrieb"),
                               "ereigniszustand": disp("ereigniszustand"), "objektname": disp("objektname"),
                               "beschreibung": disp("beschreibung"), "fehler": ""}
                        w.writerow([row[c] for c in cols])
                        if len(export_dps) <= 20:
                            print(f"{dpid:10} {row['wert']:>14} {unit:20} {row['beschreibung'][:60]}")
                    log(f"# [{i}/{len(export_dps)}] {dpid}: ok")
                    time.sleep(PAGE_PAUSE_S)
            print(f"Istwerte: {ok} von {len(export_dps)} gelesen -> {out}")

        elif a.cmd == "dp":
            params = {}
            if a.with_trend:
                params["with_trend"] = "true"
            if a.with_event:
                params["with_event"] = "true"
            show(*q.request("GET", "/api/datapoints/" + urllib.parse.quote(a.dpid, safe=""), params), a.out)

        elif a.cmd == "trend":
            params = {"mode": a.mode}
            for k, v in (("from", trend_from), ("to", trend_to), ("limit", a.limit), ("res", a.res),
                         ("interval", a.interval), ("tlm_index", a.tlm_index)):
                if v not in (None, ""):
                    params[k] = v
            status, payload = q.request("GET", "/api/trendvalues/" + urllib.parse.quote(a.dpid, safe=""), params)
            show(status, payload, a.out)
            entries, typ = trend_entries(payload) if status == 200 else ([], None)
            stamps = [int(e["t"]) for e in entries if isinstance(e, dict) and str(e.get("t", "")).isdigit()]
            if stamps:
                label = "Trenddaten vorhanden" if a.mode == "bounds" else f"{len(stamps)} Werte"
                print(f"\n{label} von {fmt_local(min(stamps))} bis {fmt_local(max(stamps))}"
                      + (f"  (Typ {typ})" if typ else ""))

        elif a.cmd == "export":
            import csv
            import time
            t_from, t_to = export_range
            stamp = __import__("datetime").datetime.now().strftime("%Y-%m-%d_%H%M")
            out = Path(a.out or f"ausgabe/export_{section}_{stamp}.csv")
            if not out.is_absolute():
                out = BASE_DIR / out
            out.parent.mkdir(parents=True, exist_ok=True)
            print(f"Zeitraum: {fmt_local(t_from)} bis {fmt_local(t_to)}, {len(export_dps)} Datenpunkt(e)")
            cols = ["dpid", "std_text", "bms_text", "zeit", "zeit_utc", "zeitstempel_ms", "wert",
                    "differenz", "typ", "p", "g", "r", "c"]
            total, failed = 0, []
            table_state = {"limit": max(MIN_TABLE_LIMIT, a.limit)}
            with open(out, "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(cols)
                for i, (dpid, meta) in enumerate(export_dps, 1):
                    std_text = meta.get("std_text", "")
                    bms_text = meta.get("bms_text", "")
                    if not std_text and not bms_text:          # Bezeichnung nachschlagen
                        st, d = q.request("GET", "/api/datapoints/" + urllib.parse.quote(dpid, safe=""))
                        if st == 200 and isinstance(d, dict):
                            d = d if "dpid" in d else next((v for v in d.values() if isinstance(v, dict)), d)
                            std_text, bms_text = d.get("std_text", ""), d.get("bms_text", "")
                    rows, typ, st = fetch_trend_table(q, dpid, t_from, t_to, table_state)
                    if st != 200:
                        failed.append(f"{dpid} (HTTP {st})")
                        log(f"# {dpid}: Abruf fehlgeschlagen, HTTP {st} {STATUS_TEXT.get(st, '')}")
                        continue
                    prev = None
                    for e in rows:
                        v = e.get("v")
                        try:
                            fv = float(v)
                        except (TypeError, ValueError):
                            fv = None
                        diff = fv - prev if fv is not None and prev is not None else None
                        prev = fv if fv is not None else prev
                        t = int(e["t"])
                        w.writerow([dpid, std_text, bms_text, fmt_local(t), fmt_utc(t), t,
                                    num_de(v), num_de(diff), typ or "",
                                    e.get("p", ""), e.get("g", ""), e.get("r", ""), e.get("c", "")])
                    total += len(rows)
                    log(f"# [{i}/{len(export_dps)}] {dpid}: {len(rows)} Werte")
                    time.sleep(PAGE_PAUSE_S)
            print(f"Export: {total} Werte -> {out}")
            if failed:
                print("Nicht exportiert: " + ", ".join(failed))

        elif a.cmd == "spec":
            show(*q.request("PUT", "/api/datapoints", body=spec_body), a.out)

        elif a.cmd == "get":
            params = dict(kv.split("=", 1) for kv in a.param)
            show(*q.request("GET", get_path, params), a.out)
    finally:
        q.logout()


if __name__ == "__main__":
    main()
