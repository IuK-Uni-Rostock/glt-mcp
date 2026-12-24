#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.2,<2", "matplotlib>=3.7"]
# ///
"""
qanteon_mcp.py - MCP-Server fuer den Qanteon-API-Client.

Meldet sich beim Start an der GLT an (Einstellungen aus qanteon.ini, Abschnitt [glt]
oder per Umgebungsvariable QANTEON_GLT) und stellt die Funktionen der Startskripte
1_ bis 6_ als MCP-Tools zur Verfuegung:

  1 verbindung_testen     Zertifikat/Fingerabdruck pruefen + Serverinfo
  2 datenpunkte_suchen    Datenpunkte suchen bzw. erste Seite auflisten
  3 datenpunkt_anzeigen   einzelnen Datenpunkt (mit Trendinfo) anzeigen
  4 trend_abfragen        Zeitraum der Trenddaten + optional CSV-Export
  5 inventar_erstellen    alle Datenpunkte und Trendlogs als CSV
  6 istwerte_lesen        Istwerte live aus den Automationsstationen lesen

Anlagenschaltbilder (nur lesend):
    anlagenbilder_suchen         Anlagenbilder nach Name suchen (Bezeichnung + GUID)
    anlagenbilder_zu_datenpunkt  Anlagenbilder finden, die einen Datenpunkt enthalten
    anlagenbild_datenpunkte      Datenpunkte eines Anlagenbilds auflisten
    anlagenbild_svg              Anlagenbild als SVG nachzeichnen (optional Datenpunkt markieren)

Weitere Auswertungen (nur lesend):
    trend_export           Trendwerte mehrerer Datenpunkte als eine CSV (wie 7_Export_erstellen.sh)
    trend_diagramm         Trendverlauf von 1-6 Datenpunkten als PNG (Standard: Diagramm-Modus der GLT)
    zeitprogramm_anzeigen  Wochenplan und Ausnahmen eines Zeitprogramms (BACnet-Schedule)
    meldungen_lesen        Alarme und Meldungen der letzten Stunden
    liegenschaften_suchen  Liegenschaften/Gebaeude (Nummer, Adresse, Datenpunktzahl), auch zu einer dpid
    verbrauch_abfragen     Verbraeuche (und Kosten) aus dem EMS je Gebaeude/Verbrauchsstelle und Medium

Die Sitzung bleibt fuer die Laufzeit des Servers offen; laeuft sie ab (HTTP 401),
wird automatisch neu angemeldet. Beim Beenden wird abgemeldet.

Passwort: qanteon.ini "passwort" oder Umgebungsvariable QANTEON_PASSWORD
(eine interaktive Abfrage ist im MCP-Betrieb nicht moeglich).

Start:  uv run --script qanteon_mcp.py      (stdio-Transport)
"""
import atexit
import contextlib
import io
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import anyio  # noqa: E402  (kommt mit mcp)
from mcp.server.fastmcp import FastMCP  # noqa: E402

import qanteon_api as qa  # noqa: E402
import anlagenbild_svg as svgzeichner  # noqa: E402  (tools/anlagenbild_svg.py)

GLT = os.environ.get("QANTEON_GLT", qa.DEFAULT_SECTION)
_lock = threading.Lock()


def _err(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- Sitzung

class Sitzung:
    """Eine gemeinsame, dauerhafte Anmeldung an der GLT."""

    def __init__(self, section):
        self.section = section
        self.api = None
        self.password = None

    def _config(self):
        ini = qa.read_ini(self.section)
        host, user = ini.get("host"), ini.get("benutzer")
        if not host or not user:
            raise RuntimeError(f"host/benutzer fehlen in qanteon.ini, Abschnitt [{self.section}]")
        fp = ini.get("fingerabdruck")
        cafile = ini.get("zertifikat")
        if cafile:
            p = Path(cafile)
            cafile = str(p if p.is_absolute() else qa.BASE_DIR / p)
        verify = (ini.get("tls_pruefung") or "ja").strip().lower() not in ("nein", "no", "0", "false")
        if verify and not fp and not cafile:
            raise RuntimeError("Noch kein Zertifikat hinterlegt - zuerst 1_Verbindung_testen.sh ausfuehren "
                               "und den Fingerabdruck uebernehmen.")
        password = (ini.get("passwort") or "").strip() or os.environ.get("QANTEON_PASSWORD")
        if not password:
            raise RuntimeError("Kein Passwort: in qanteon.ini 'passwort' eintragen oder "
                               "Umgebungsvariable QANTEON_PASSWORD setzen.")
        timeout = int(ini.get("timeout") or 60)
        opener = qa.build_opener(fingerprint=fp, cafile=cafile, verify=verify)
        return host, user, password, opener, timeout

    def login(self):
        host, user, password, opener, timeout = self._config()
        api = _BaseQanteon(host, opener, timeout=timeout)
        try:
            api.login(user, password)
        except SystemExit as e:
            raise RuntimeError(str(e.code)) from None
        self.api, self.user, self.password = api, user, password

    def ensure(self):
        if self.api is None or not self.api.token:
            self.login()
        return self.api

    def relogin(self):
        _err("# Sitzung abgelaufen - neue Anmeldung")
        self.api = None
        return self.ensure()

    def logout(self):
        if self.api and self.api.token:
            try:
                self.api.logout()
            except BaseException as e:  # beim Beenden nie haengen bleiben
                _err(f"# Abmeldung fehlgeschlagen: {e}")


_BaseQanteon = qa.Qanteon
SITZUNG = Sitzung(GLT)


class _GeteilteQanteon(_BaseQanteon):
    """Ersatz fuer qa.Qanteon innerhalb von qa.main(): nutzt die dauerhafte Sitzung,
    meldet weder an noch ab und meldet sich bei HTTP 401 einmal neu an."""

    def login(self, user, password):
        api = SITZUNG.ensure()
        self.base, self.opener, self.timeout = api.base, api.opener, api.timeout
        self.token, self.session_id = api.token, api.session_id

    def logout(self):
        pass

    def request(self, method, path, params=None, body=None, extra_headers=None):
        status, payload = super().request(method, path, params, body, extra_headers)
        if status == 401:
            api = SITZUNG.relogin()
            self.token, self.session_id = api.token, api.session_id
            status, payload = super().request(method, path, params, body, extra_headers)
        return status, payload


def _cli(*args):
    """Fuehrt einen Befehl von qanteon_api.py im Prozess aus und liefert die Textausgabe
    (stdout + Protokoll) zurueck. Fehler (sys.exit) werden als Text zurueckgegeben."""
    out, log = io.StringIO(), io.StringIO()
    argv = ["qanteon_api.py", "--glt", GLT, *args]
    code = 0
    with _lock:
        old_argv, old_cls, old_getpass = sys.argv, qa.Qanteon, qa.getpass.getpass
        sys.argv, qa.Qanteon = argv, _GeteilteQanteon
        qa.getpass.getpass = lambda prompt="": SITZUNG.password or ""
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
                try:
                    if args and args[0] != "zertifikat":
                        SITZUNG.ensure()
                    qa.main()
                except SystemExit as e:
                    code = e.code
                except RuntimeError as e:
                    code = str(e)
        finally:
            sys.argv, qa.Qanteon, qa.getpass.getpass = old_argv, old_cls, old_getpass
    text = out.getvalue().rstrip()
    zeilen = [l for l in log.getvalue().splitlines() if l.strip()]
    seiten = [l for l in zeilen if " offset " in l and l.rstrip().endswith("Eintraege")]
    zeilen = [l for l in zeilen if l not in seiten]
    if seiten:
        zeilen.insert(0, f"# {len(seiten)} Seiten abgerufen")
    protokoll = "\n".join(zeilen)
    parts = []
    if text:
        parts.append(text)
    if protokoll:
        parts.append("--- Protokoll ---\n" + protokoll)
    if code not in (0, None):
        parts.append(f"FEHLER: {code}")
    return "\n\n".join(parts) or "(keine Ausgabe)"


async def _run(*args):
    return await anyio.to_thread.run_sync(lambda: _cli(*args))


def _dpid_ok(dpid):
    return bool(qa.DPID_RE.fullmatch(dpid)) and ".." not in dpid


# --------------------------------------------------------------------------- MCP

mcp = FastMCP(
    "qanteon",
    instructions=(
        "Lesender Zugriff auf eine Qanteon-Gebaeudeleittechnik (GLT, Kieback&Peter). "
        "Datenpunkt-IDs beginnen mit G (z. B. G15585). Typischer Ablauf: datenpunkte_suchen -> "
        "datenpunkt_anzeigen -> trend_abfragen bzw. istwerte_lesen. Mehrere Datenpunkte: trend_export, "
        "Diagramm: trend_diagramm, Zeitprogramme: zeitprogramm_anzeigen, Alarme: meldungen_lesen, Gebaeude/Liegenschaften: liegenschaften_suchen, Energieverbraeuche: verbrauch_abfragen. Ergebnisdateien liegen im Ordner "
        f"{HERE / 'ausgabe'}. Zeitangaben: 01.11.2026, 01.11.2026 06:00, -7d, -12h, jetzt."
    ),
)


@mcp.tool()
async def verbindung_testen() -> str:
    """Skript 1: Zertifikat der GLT anzeigen, Fingerabdruck mit qanteon.ini vergleichen
    und - wenn er stimmt - Serverinfo abrufen (gespeichert in ausgabe/serverinfo_<glt>.json)."""
    zert = await _run("zertifikat")
    if "FEHLER" in zert or "STIMMT NICHT" in zert:
        return zert
    info = await _run("--out", f"ausgabe/serverinfo_{GLT}.json", "info")
    return f"=== Zertifikat ===\n{zert}\n\n=== Anmeldung und Serverinfo ===\n{info}"


@mcp.tool()
async def datenpunkte_suchen(suchbegriff: str = "", limit: int = 100) -> str:
    """Skript 2: Datenpunkte suchen (Gross-/Kleinschreibung egal, durchsucht alle Felder,
    z. B. 'Zaehler', 'Waermemenge', 'kWh'). Ohne Suchbegriff: die ersten `limit` Datenpunkte.
    Liefert eine kompakte Liste (dpid | std_text | bms_text | Einheit); das vollstaendige
    Ergebnis steht als JSON im Ordner ausgabe."""
    if suchbegriff.strip():
        out = "ausgabe/suche.json"
        text = await _run("--out", out, "datapoints", "--search", suchbegriff.strip())
    else:
        out = "ausgabe/datenpunkte_seite1.json"
        text = await _run("--out", out, "datapoints", "--limit", str(max(1, int(limit))))
    if "FEHLER:" in text:
        return text
    try:
        data = json.loads((HERE / out).read_text(encoding="utf-8"))
    except Exception:
        return text
    eintraege = qa.items_of(data) if not isinstance(data, list) else data
    zeilen = [f"{len(eintraege)} Datenpunkte (vollstaendig in {HERE / out})", "dpid | std_text | bms_text | unit"]
    for e in eintraege[:500]:
        if isinstance(e, dict):
            zeilen.append(" | ".join(str(e.get(k, "") or "") for k in ("dpid", "std_text", "bms_text", "unit")))
    if len(eintraege) > 500:
        zeilen.append(f"... {len(eintraege) - 500} weitere, siehe Datei")
    return "\n".join(zeilen)


@mcp.tool()
async def datenpunkt_anzeigen(dpid: str) -> str:
    """Skript 3: Einzelnen Datenpunkt inkl. Trendinformationen anzeigen
    (gespeichert in ausgabe/dp_<dpid>.json). dpid beginnt mit G, z. B. G15585."""
    dpid = dpid.strip()
    if not _dpid_ok(dpid):
        return f"Ungueltige Datenpunkt-ID: {dpid!r}"
    return await _run("--out", f"ausgabe/dp_{dpid}.json", "dp", dpid, "--with-trend")


@mcp.tool()
async def trend_abfragen(dpid: str, von: str = "", bis: str = "jetzt") -> str:
    """Skript 4: Trend- bzw. Zaehlerwerte eines Datenpunkts.
    Schritt 1 ermittelt immer den Zeitraum der vorhandenen Trenddaten.
    Wenn `von` angegeben ist, werden die Werte von `von` bis `bis` zusaetzlich als CSV
    nach ausgabe/trend_<dpid>.csv exportiert. Formate: 01.11.2026 | 01.11.2026 06:00 |
    -7d | -12h | jetzt. Ein reines Datum bei `bis` schliesst den ganzen Tag ein."""
    dpid = dpid.strip()
    if not _dpid_ok(dpid):
        return f"Ungueltige Datenpunkt-ID: {dpid!r}"
    teile = ["=== Zeitraum der vorhandenen Trenddaten ===",
             await _run("--out", f"ausgabe/trend_{dpid}_bounds.json", "trend", dpid, "--mode", "bounds")]
    if von.strip():
        csv_pfad = HERE / "ausgabe" / f"trend_{dpid}.csv"
        teile += ["=== CSV-Export ===",
                  await _run("--out", str(csv_pfad), "export", dpid,
                             f"--von={von.strip()}", f"--bis={bis.strip() or 'jetzt'}")]
        if csv_pfad.exists():
            zeilen = csv_pfad.read_text(encoding="utf-8-sig").splitlines()
            vorschau = zeilen[:21]
            if len(zeilen) > 21:
                vorschau += ["...", *zeilen[-5:]]
            teile += ["=== Vorschau (CSV, Semikolon) ===", "\n".join(vorschau)]
    return "\n\n".join(teile)


@mcp.tool()
async def inventar_erstellen() -> str:
    """Skript 5: Inventar - alle Datenpunkte und Trendlogs der GLT als CSV (und JSON) in den
    Ordner ausgabe (inventar_<glt>_<zeit>_*.csv). Kann je nach Anlagengroesse Sekunden bis
    Minuten dauern; die Abfrage erfolgt seitenweise mit Pausen, um die GLT zu schonen."""
    text = await _run("inventar")
    return f"{text}\n\nOrdner: {HERE / 'ausgabe'}"


@mcp.tool()
async def istwerte_lesen(dpids: list[str] | None = None, alle_eigenschaften: bool = False) -> str:
    """Skript 6: Istwerte live aus den Automationsstationen (BACnet) lesen.
    `dpids`: Liste von Datenpunkt-IDs, z. B. ["G15585", "G22830"]. Leer = Datenpunkte aus
    exportliste.csv bzw. exportliste.txt. Hoechstens 200 je Lauf - jeder Wert ist eine
    Live-Abfrage am Geraet. Ergebnis zusaetzlich als CSV im Ordner ausgabe."""
    ids = [d.strip() for d in (dpids or []) if d and d.strip()]
    bad = [d for d in ids if not _dpid_ok(d)]
    if bad:
        return f"Ungueltige Datenpunkt-ID(s): {', '.join(bad)}"
    extra = ["--alle-eigenschaften"] if alle_eigenschaften else []
    if ids:
        return await _run("istwert", *ids, *extra)
    liste = "exportliste.csv" if (HERE / "exportliste.csv").exists() else "exportliste.txt"
    return await _run("istwert", "--liste", str(HERE / liste), *extra)


# --------------------------------------------------------------------------- Anlagenschaltbilder

AUSGABE = HERE / "ausgabe"
GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
BILD_TIMEOUT = 180          # die GLT antwortet bei Anlagenbildern teils sehr langsam
SKIP_BAUTEILE = {"statictext", "ductend", "ducttpiece", "pipetpiece", "pipeend"}


def _get(path, params=None, headers=None):
    """Lesende GET-Abfrage ueber die dauerhafte Sitzung (nur Pfade aus qa.READ_ONLY_GET).
    Bei HTTP 401 einmal neu anmelden. Verbindungsfehler -> RuntimeError."""
    if not any(r.fullmatch(path) for r in qa.READ_ONLY_GET):
        raise RuntimeError(f"Pfad nicht freigegeben: {path}")
    out, log = io.StringIO(), io.StringIO()
    with _lock, contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
        try:
            api = SITZUNG.ensure()
            api.timeout = max(api.timeout, BILD_TIMEOUT)
            st, p = api.request("GET", path, params, None, headers)
            if st == 401:
                api = SITZUNG.relogin()
                api.timeout = max(api.timeout, BILD_TIMEOUT)
                st, p = api.request("GET", path, params, None, headers)
        except SystemExit as e:
            raise RuntimeError(str(e.code)) from None
    for line in log.getvalue().splitlines():
        _err(line)
    return st, p


def _json_lesen(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _json_schreiben(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _bilderliste(neu_laden=False):
    datei = AUSGABE / "plantimages.json"
    if datei.exists() and not neu_laden:
        return _json_lesen(datei)
    st, p = _get("/api/plantimages")
    if st != 200:
        raise RuntimeError(f"Anlagenbildliste: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    liste = qa.items_of(p) if not isinstance(p, list) else p
    _json_schreiben(datei, liste)
    return liste


def _bild_datenpunkte(guid, neu_laden=False):
    datei = AUSGABE / f"plantimage_{guid}_dps.json"
    if datei.exists() and not neu_laden:
        d = _json_lesen(datei)
        return d if isinstance(d, list) else qa.items_of(d)
    st, p = _get("/api/datapoints", {"limit": 10000, "offset": 0, "filter": f'"plantimage::{guid}"'})
    if st == 204:
        dps = []
    elif st != 200:
        raise RuntimeError(f"Datenpunkte des Bildes {guid}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    else:
        dps = qa.items_of(p)
    _json_schreiben(datei, dps)
    return dps


def _bild(guid, neu_laden=False):
    datei = AUSGABE / f"plantimage_{guid}.json"
    if datei.exists() and not neu_laden:
        return _json_lesen(datei)
    st, p = _get(f"/api/plantimages/{guid}")
    if st != 200 or not isinstance(p, dict):
        raise RuntimeError(f"Anlagenbild {guid}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    _json_schreiben(datei, p)
    return p


def _bauteile(guid, bild, neu_laden=False):
    """Zuordnung Bauteil-ID -> Datenpunkte (je Bauteil eine Abfrage mit Filter component::<id>)."""
    datei = AUSGABE / f"plantimage_{guid}_components.json"
    if datei.exists() and not neu_laden:
        return _json_lesen(datei)
    res = {}
    for c in bild.get("components", []):
        if c.get("type") in SKIP_BAUTEILE:
            continue
        st, p = _get("/api/datapoints", {"limit": 1000, "offset": 0, "filter": f'"component::{c["id"]}"'})
        res[c["id"]] = ([{k: e.get(k) for k in ("dpid", "bms_text", "unit", "dp_type")} for e in qa.items_of(p)]
                        if st == 200 else [])
        time.sleep(qa.PAGE_PAUSE_S)
    _json_schreiben(datei, res)
    return res


def _guid_pruefen(guid):
    guid = (guid or "").strip()
    if not GUID_RE.fullmatch(guid):
        raise RuntimeError(f"Ungueltige GUID: {guid!r} (z. B. 9190bde4-86fe-4337-a75d-95a72b590c8f)")
    return guid


def _fehlertext(fn):
    """Fuehrt fn im Thread aus und gibt RuntimeError als Text zurueck."""
    async def wrapper():
        try:
            return await anyio.to_thread.run_sync(fn)
        except RuntimeError as e:
            return f"FEHLER: {e}"
    return wrapper()


@mcp.tool()
async def anlagenbilder_suchen(suchbegriff: str = "", neu_laden: bool = False) -> str:
    """Anlagenschaltbilder der GLT nach Bezeichnung suchen (Gross-/Kleinschreibung egal).
    Liefert Bezeichnung und GUID. Die Bilderliste wird in ausgabe/plantimages.json
    zwischengespeichert; neu_laden=True holt sie frisch von der GLT."""
    def run():
        liste = _bilderliste(neu_laden)
        s = suchbegriff.strip().lower()
        treffer = [b for b in liste if s in str(b.get("label", "")).lower()] if s else liste
        zeilen = [f"{len(treffer)} von {len(liste)} Anlagenbildern" + (f" mit '{suchbegriff}'" if s else ""),
                  "Bezeichnung | GUID"]
        zeilen += [f'{b.get("label")} | {b.get("guid")}' for b in treffer[:300]]
        if len(treffer) > 300:
            zeilen.append(f"... {len(treffer) - 300} weitere - Suchbegriff eingrenzen")
        return "\n".join(zeilen)
    return await _fehlertext(run)


@mcp.tool()
async def anlagenbilder_zu_datenpunkt(dpid: str, suchbegriffe: list[str] | None = None,
                                      max_bilder: int = 60) -> str:
    """Findet Anlagenbilder, die den Datenpunkt `dpid` enthalten.
    Die API kennt keine direkte Rueckwaertssuche; geprueft werden daher nur Kandidaten-Bilder,
    deren Bezeichnung einen der `suchbegriffe` enthaelt (z. B. ["LU010", "Atrium"]).
    Ohne suchbegriffe werden sie aus der Klartextbezeichnung des Datenpunkts abgeleitet
    (Anlagenkennungen wie LU010, HZ110 sowie Woerter wie 'Atrium'). Jede Kandidatenpruefung
    ist eine Abfrage an der GLT; hoechstens `max_bilder` je Aufruf."""
    def run():
        d = dpid.strip()
        if not _dpid_ok(d):
            raise RuntimeError(f"Ungueltige Datenpunkt-ID: {d!r}")
        begriffe = [b.strip() for b in (suchbegriffe or []) if b and b.strip()]
        abgeleitet = False
        if not begriffe:
            st, p = _get("/api/datapoints/" + d)
            if st != 200 or not isinstance(p, dict):
                raise RuntimeError(f"Datenpunkt {d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
            text = " ".join(str(p.get(k) or "") for k in ("bms_text", "bms_add_text", "std_text"))
            begriffe = sorted(set(re.findall(r"[A-Z]{2}\d{3}", text)))
            begriffe += [w for w in re.findall(r"[A-Za-zÄÖÜäöüß]{5,}", text)
                         if w.lower() not in {"temp", "zuluft", "fortluft", "abluft"} and not w.isupper()][:3]
            abgeleitet = True
        if not begriffe:
            raise RuntimeError("Keine Suchbegriffe ableitbar - bitte 'suchbegriffe' angeben, z. B. ['LU010'].")
        liste = _bilderliste()
        kand = [b for b in liste if any(x.lower() in str(b.get("label", "")).lower() for x in begriffe)]
        hinweis = ""
        if len(kand) > max_bilder:
            hinweis = f"\nHinweis: {len(kand)} Kandidaten, nur die ersten {max_bilder} geprueft - Suchbegriffe eingrenzen."
            kand = kand[:max_bilder]
        treffer = []
        for b in kand:
            dps = _bild_datenpunkte(b["guid"])
            if any(isinstance(e, dict) and e.get("dpid") == d for e in dps):
                treffer.append(b)
            time.sleep(qa.PAGE_PAUSE_S)
        zeilen = [f"Suchbegriffe{' (abgeleitet)' if abgeleitet else ''}: {', '.join(begriffe)}",
                  f"{len(kand)} Kandidaten-Bilder geprueft, {len(treffer)} enthalten {d}:"]
        zeilen += [f'  {b.get("label")} | {b.get("guid")}' for b in treffer]
        zeilen.append("Hinweis: Bilder mit anderer Bezeichnung wurden nicht geprueft." + hinweis)
        return "\n".join(zeilen)
    return await _fehlertext(run)


@mcp.tool()
async def anlagenbild_datenpunkte(guid: str, neu_laden: bool = False) -> str:
    """Listet die Datenpunkte eines Anlagenbilds (dpid | Typ | Einheit | Klartext).
    Zwischengespeichert in ausgabe/plantimage_<guid>_dps.json."""
    def run():
        g = _guid_pruefen(guid)
        dps = [e for e in _bild_datenpunkte(g, neu_laden) if isinstance(e, dict)]
        label = next((b.get("label") for b in _bilderliste() if b.get("guid") == g), "?")
        zeilen = [f"Anlagenbild '{label}' ({g}): {len(dps)} Datenpunkte", "dpid | Typ | Einheit | Klartext"]
        zeilen += [" | ".join(str(e.get(k) or "") for k in ("dpid", "dp_type", "unit", "bms_text")) for e in dps]
        return "\n".join(zeilen)
    return await _fehlertext(run)


@mcp.tool()
async def anlagenbild_svg(guid: str, markiere_dpid: str = "", neu_laden: bool = False) -> str:
    """Zeichnet ein Anlagenbild als SVG nach (ausgabe/Anlagenbild_<name>.svg): Zeichenflaeche,
    Kanaele, Rohre, Texte und Bauteile mit ihren Datenpunkt-IDs (Tooltip mit Klartext).
    Optional wird das Bauteil von `markiere_dpid` rot hervorgehoben.
    Beim ersten Mal wird je Bauteil die Datenpunktzuordnung abgefragt (oft 30-60 Abfragen,
    bei langsamer GLT einige Minuten); danach kommt sie aus dem Zwischenspeicher.
    Symbole sind vereinfacht, da die API die Originalgrafiken nicht liefert."""
    def run():
        g = _guid_pruefen(guid)
        mark = markiere_dpid.strip() or None
        if mark and not _dpid_ok(mark):
            raise RuntimeError(f"Ungueltige Datenpunkt-ID: {mark!r}")
        bild = _bild(g, neu_laden)
        comps = _bauteile(g, bild, neu_laden)
        dps = {e["dpid"]: e for e in _bild_datenpunkte(g, neu_laden) if isinstance(e, dict) and "dpid" in e}
        label = next((b.get("label") for b in _bilderliste() if b.get("guid") == g), g)
        titel = f"Anlagenbild {label}" + (f" – markiert: {mark}" if mark else "")
        svg, marked = svgzeichner.render(bild, comps, dps, mark, titel)
        name = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_-]+", "_", str(label)).strip("_") or g
        out = AUSGABE / f"Anlagenbild_{name}{'_' + mark if mark else ''}.svg"
        out.write_text(svg, encoding="utf-8")
        zuordnung = sum(1 for v in comps.values() if isinstance(v, list) and v)
        text = [f"SVG gespeichert: {out}",
                f"Bild '{label}': {bild.get('width')}x{bild.get('height')} px, {len(bild.get('components', []))} Bauteile, "
                f"{zuordnung} mit Datenpunkten, {len(dps)} Datenpunkte im Bild."]
        if mark:
            text.append(f"Markiert: {mark} = Bauteil {marked['type']} {marked['id']} bei "
                        f"({marked['posX']}, {marked['posY']})" if marked
                        else f"{mark} ist keinem Bauteil dieses Bildes zugeordnet - nichts markiert.")
        return "\n".join(text)
    return await _fehlertext(run)


# --------------------------------------------------------------------------- Export, Diagramm, Zeitprogramm, Meldungen

import csv  # noqa: E402
import datetime as dt  # noqa: E402

MAX_DIAGRAMM = 6
# validierte Kategorie-Farben (feste Reihenfolge, nie zyklisch)
FARBEN = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
BETRIEBSGRUENDE = {"TO_OPERATION", "TO_IDLE", "TO_NORMAL", "ACKNOWLEDGED"}
MELDUNGEN_LIMITS = (500, 2000, 8000, 20000)


def _stempel():
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def _ids_pruefen(dpids):
    ids = list(dict.fromkeys(d.strip() for d in (dpids or []) if d and d.strip()))
    bad = [d for d in ids if not _dpid_ok(d)]
    if bad:
        raise RuntimeError(f"Ungueltige Datenpunkt-ID(s): {', '.join(bad)}")
    return ids


def _zahl(s):
    try:
        return float(str(s).replace(",", "."))
    except ValueError:
        return None


def _csv_reihen(pfad):
    """Export-CSV -> {dpid: {"text", "t": [datetime], "v": [float]}}; Ersatz-/Startwerte (c=E/S) entfallen."""
    reihen = {}
    with open(pfad, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            if r.get("c") in ("E", "S"):
                continue
            v = _zahl(r.get("wert", ""))
            if v is None:
                continue
            e = reihen.setdefault(r["dpid"], {"text": (r.get("bms_text") or "").strip(), "t": [], "v": []})
            e["t"].append(dt.datetime.fromtimestamp(int(r["zeitstempel_ms"]) / 1000))
            e["v"].append(v)
    return reihen


def _de(x, stellen=3):
    return f"{x:.{stellen}g}".replace(".", ",")


def _kennzahlen(reihen):
    zeilen = ["dpid | Werte | erster | letzter | min | max | Klartext"]
    for d, e in reihen.items():
        v = e["v"]
        zeilen.append(f"{d} | {len(v)} | {_de(v[0], 4)} ({e['t'][0]:%d.%m. %H:%M}) | {_de(v[-1], 4)} ({e['t'][-1]:%d.%m. %H:%M}) | "
                      f"{_de(min(v), 4)} | {_de(max(v), 4)} | {e['text']}")
    return "\n".join(zeilen)


def _export(ids, von, bis, liste=None, name=None):
    """Trendexport ueber qanteon_api.py (volle Aufloesung); liefert (Text, Pfad)."""
    out = AUSGABE / (name or f"export_{GLT}_{_stempel()}.csv")
    args = ["--out", str(out), "export", *ids]
    if liste:
        args += ["--liste", liste]
    args += [f"--von={von.strip()}", f"--bis={(bis or 'jetzt').strip()}"]
    return _cli(*args), out


# ---- reduzierte Aufloesung (GET /api/trendvalues/<dpid>?mode=chart&res=N)
# Die GLT liefert bei wenigen Werten alle Werte, bei dichten Trends (z. B. sekuendlich) etwa
# 4*res Punkte je Zeitraum, wobei Spitzen (Min/Max) erhalten bleiben. Eine Abfrage je Datenpunkt.
REDUZIERT_RES = 1000
DICHT_AB = 1500            # ab so vielen Punkten: Band (Min-Max) + Mittelwert statt Treppenkurve
MAX_REDUZIERT = 200
VORLAUF_MS = 7 * 24 * 3600_000


def _zeitraum(von, bis):
    try:
        t0 = qa.parse_time(von.strip())
        t1 = qa.parse_time((bis or "jetzt").strip(), end=True)
    except SystemExit as e:
        raise RuntimeError(str(e.code)) from None
    except ValueError as e:
        raise RuntimeError(str(e)) from None
    if t0 >= t1:
        raise RuntimeError("'von' liegt nicht vor 'bis'.")
    return t0, t1


def _dp_info(d):
    st, p = _get("/api/datapoints/" + d)
    if st == 200 and isinstance(p, dict):
        return str(p.get("bms_text") or "").strip(), str(p.get("unit") or "").strip()
    return "", ""


def _trend_reduziert(d, t0, t1, res=REDUZIERT_RES):
    """[(ms, wert, c)] im Diagramm-Modus der GLT; Ersatz-/Startwerte (E/S) und Nicht-Zahlen entfallen."""
    st, p = _get(f"/api/trendvalues/{d}", {"mode": "chart", "from": int(t0), "to": int(t1), "res": int(res)})
    if st == 204:
        return []
    if st != 200:
        raise RuntimeError(f"{d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    werte = []
    for e in qa.trend_entries(p)[0]:
        if not isinstance(e, dict) or e.get("c") in ("E", "S"):
            continue
        v = _zahl(e.get("v", ""))
        if v is not None and e.get("t") is not None:
            werte.append((int(e["t"]), v, e.get("c", "")))
    werte.sort()
    return werte


def _reduziert_reihen(ids, t0, t1, out, mit_vorlauf=True):
    """Holt die Reihen reduziert, schreibt sie als CSV nach `out` und liefert
    (reihen im Format von _csv_reihen, Fehlerliste)."""
    reihen, fehler, zeilen = {}, [], []
    for d in ids:
        try:
            text, _ = _dp_info(d)
            werte = _trend_reduziert(d, t0, t1)
            # die GLT liefert im Diagramm-Modus teils den letzten Wert vor 'von' mit
            vor = [w for w in werte if w[0] < t0]
            werte = [w for w in werte if t0 <= w[0] <= t1]
            if mit_vorlauf and (not werte or werte[0][0] > t0):
                if not vor:
                    vor = _trend_reduziert(d, t0 - VORLAUF_MS, t0 - 1, res=20)
                if vor:
                    werte.insert(0, (t0, vor[-1][1], "Vorlauf"))
        except RuntimeError as e:
            fehler.append(str(e))
            continue
        for ms, v, c in werte:
            zeilen.append([d, text, dt.datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y %H:%M:%S"),
                           ms, qa.num_de(v), c])
        if werte:
            reihen[d] = {"text": text, "t": [dt.datetime.fromtimestamp(w[0] / 1000) for w in werte],
                         "v": [w[1] for w in werte]}
        time.sleep(qa.PAGE_PAUSE_S)
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["dpid", "bms_text", "zeit", "zeitstempel_ms", "wert", "c"])
        w.writerows(zeilen)
    return reihen, fehler


@mcp.tool()
async def trend_export(dpids: list[str] | None = None, von: str = "-24h", bis: str = "jetzt",
                       liste: str = "", aufloesung: str = "voll") -> str:
    """Skript 7: Trendwerte MEHRERER Datenpunkte in eine gemeinsame CSV exportieren
    (ausgabe/export_<glt>_<zeit>.csv, Semikolon, deutsches Zahlenformat).
    `dpids`: z. B. ["G1390", "G1702"]; alternativ/zusaetzlich `liste`: Datei im Projektordner
    mit einer dpid je Zeile oder CSV mit Spalte dpid (z. B. ein Inventar).
    `aufloesung`: "voll" (Standard, jeder gespeicherte Wert) oder "reduziert" (Diagramm-Modus der GLT:
    bei wenigen Werten vollstaendig, bei dichten Trends ca. 4000 Punkte je Datenpunkt mit erhaltenen
    Spitzen - fuer sekuendlich aufgezeichnete Werte wie die Server-Auslastung G57041 ff. verwenden,
    sonst werden es Hunderttausende Werte und viele Abfragen; hoechstens 200 Datenpunkte).
    Zeitangaben wie bei trend_abfragen. Liefert je Datenpunkt Anzahl, erster/letzter Wert, min, max.
    Ersatzwerte (Spalte c = E oder S) stehen bei voller Aufloesung in der CSV, in der Uebersicht nicht."""
    def run():
        ids = _ids_pruefen(dpids)
        lp = None
        if liste.strip():
            p = Path(liste.strip())
            p = (p if p.is_absolute() else HERE / p).resolve()
            if HERE not in p.parents or not p.is_file():
                raise RuntimeError(f"Liste nicht gefunden oder ausserhalb des Projektordners: {p}")
            lp = str(p)
        if not ids and not lp:
            raise RuntimeError("Keine Datenpunkte: 'dpids' oder 'liste' angeben.")
        modus = (aufloesung or "voll").strip().lower()
        if modus not in ("voll", "reduziert"):
            raise RuntimeError("aufloesung muss 'voll' oder 'reduziert' sein.")
        if modus == "reduziert":
            if lp:
                ids = list(dict.fromkeys(ids + _ids_pruefen([d for d, _ in qa.read_dp_list(lp)])))
            if len(ids) > MAX_REDUZIERT:
                raise RuntimeError(f"{len(ids)} Datenpunkte - hoechstens {MAX_REDUZIERT} bei reduzierter Aufloesung.")
            t0, t1 = _zeitraum(von, bis)
            out = AUSGABE / f"export_{GLT}_{_stempel()}_reduziert.csv"
            reihen, fehler = _reduziert_reihen(ids, t0, t1, out, mit_vorlauf=False)
            text = (f"Zeitraum: {qa.fmt_local(t0)} bis {qa.fmt_local(t1)}, {len(ids)} Datenpunkt(e), "
                    f"reduzierte Aufloesung (Diagramm-Modus der GLT): "
                    f"{sum(len(e['v']) for e in reihen.values())} Werte -> {out}")
            if fehler:
                text += "\nNicht exportiert: " + "; ".join(fehler)
        else:
            text, out = _export(ids, von, bis, lp)
            if not out.exists():
                return text
            reihen = _csv_reihen(out)
        uebersicht = _kennzahlen(reihen) if reihen else "(keine gueltigen Zahlenwerte)"
        if len(reihen) > 100:
            uebersicht = "\n".join(uebersicht.splitlines()[:101]) + f"\n... {len(reihen) - 100} weitere, siehe CSV"
        return f"{text}\n\n=== Uebersicht ===\n{uebersicht}\n\nCSV: {out}"
    return await _fehlertext(run)


@mcp.tool()
async def trend_diagramm(dpids: list[str], von: str = "-24h", bis: str = "jetzt", titel: str = "",
                         aufloesung: str = "auto") -> str:
    """Trendverlauf von 1-6 Datenpunkten als PNG-Diagramm (ausgabe/Trend_<dpids>_<zeit>.png)
    plus CSV der dargestellten Werte. Datenpunkte mit verschiedenen Einheiten erhalten je ein eigenes
    Teildiagramm mit gemeinsamer Zeitachse (nie zwei y-Achsen). Bei einem einzelnen Datenpunkt sind
    min, max und aktueller Wert beschriftet. Zeitangaben wie bei trend_abfragen.
    `aufloesung`: "auto" (Standard) nutzt den Diagramm-Modus der GLT - eine schnelle Abfrage je
    Datenpunkt, bei wenigen Werten vollstaendig, bei dichten Trends reduziert mit erhaltenen Spitzen;
    "voll" holt jeden gespeicherten Wert (bei sekuendlichen Trends sehr langsam).
    Seltene Werte (Speicherung bei Aenderung) werden als Treppenkurve gezeichnet, dichte Reihen
    (ueber 1500 Punkte) als Band zwischen Minimum und Maximum mit Mittelwertlinie.
    Der Wert zu Beginn des Zeitraums wird aus bis zu 7 Tagen Vorlauf ergaenzt."""
    def run():
        ids = _ids_pruefen(dpids)
        if not ids:
            raise RuntimeError("Mindestens einen Datenpunkt angeben.")
        if len(ids) > MAX_DIAGRAMM:
            raise RuntimeError(f"Hoechstens {MAX_DIAGRAMM} Datenpunkte je Diagramm (sonst unlesbar).")
        modus = (aufloesung or "auto").strip().lower()
        if modus not in ("auto", "voll"):
            raise RuntimeError("aufloesung muss 'auto' oder 'voll' sein.")
        t0, t1 = _zeitraum(von, bis)
        stamp = _stempel()
        start = dt.datetime.fromtimestamp(t0 / 1000)
        out = AUSGABE / f"Trend_{'_'.join(ids)}_{stamp}.csv"
        text = ""
        if modus == "auto":
            reihen, fehler = _reduziert_reihen(ids, t0, t1, out)
            if fehler:
                text = "Fehler: " + "; ".join(fehler)
        else:
            # Trendlogs speichern nur bei Aenderung: 7 Tage frueher beginnen, damit der Wert,
            # der zu Beginn des Zeitraums galt, bekannt ist.
            roh_von = dt.datetime.fromtimestamp((t0 - VORLAUF_MS) / 1000).strftime("%d.%m.%Y %H:%M")
            text, roh = _export(ids, roh_von, bis, name=f"_roh_Trend_{stamp}.csv")
            if not roh.exists():
                return text
            with open(roh, encoding="utf-8-sig", newline="") as fi, \
                    open(out, "w", encoding="utf-8-sig", newline="") as fo:
                r = csv.reader(fi, delimiter=";")
                w = csv.writer(fo, delimiter=";")
                kopf = next(r, None)
                if kopf:
                    w.writerow(kopf)
                    i_ms = kopf.index("zeitstempel_ms")
                    w.writerows(z for z in r if len(z) > i_ms and z[i_ms].isdigit() and int(z[i_ms]) >= t0)
            reihen = {}
            for d, e in _csv_reihen(roh).items():
                vor = [i for i, t in enumerate(e["t"]) if t < start]
                if vor:
                    k = vor[-1]
                    e["t"] = [start] + e["t"][k + 1:]
                    e["v"] = e["v"][k:k + 1] + e["v"][k + 1:]
                if e["t"]:
                    reihen[d] = e
            roh.unlink(missing_ok=True)
            text = text.replace(str(roh), str(out))
        if not reihen:
            return f"{text}\n\nKeine darstellbaren Zahlenwerte im Zeitraum.".strip()
        einheiten = {d: _dp_info(d)[1] for d in ids if d in reihen}
        ende = min(dt.datetime.fromtimestamp(t1 / 1000), dt.datetime.now())

        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.dates as md
        import matplotlib.pyplot as plt
        import matplotlib.ticker  # noqa: F401

        farbe = {d: FARBEN[i] for i, d in enumerate(ids)}
        gruppen = {}
        for d in ids:
            if d in reihen:
                gruppen.setdefault(einheiten[d], []).append(d)
        fig, achsen = plt.subplots(len(gruppen), 1, sharex=True, squeeze=False,
                                   figsize=(11, 1.2 + 3.3 * len(gruppen)), dpi=130)
        dichte = []
        for ax, (einheit, ds) in zip(achsen[:, 0], gruppen.items()):
            for d in ds:
                e = reihen[d]
                t, v = list(e["t"]), list(e["v"])
                name = f"{d} {e['text']}"[:70]
                if len(v) > DICHT_AB:
                    dichte.append(d)
                    n = 400
                    breite = (ende - start) / n
                    kuebel = {}
                    for ti, vi in zip(t, v):
                        k = min(n - 1, max(0, int((ti - start) / breite)))
                        kuebel.setdefault(k, []).append(vi)
                    ks = sorted(kuebel)
                    tm = [start + breite * (k + 0.5) for k in ks]
                    ax.fill_between(tm, [min(kuebel[k]) for k in ks], [max(kuebel[k]) for k in ks],
                                    color=farbe[d], alpha=0.2, lw=0)
                    ax.plot(tm, [sum(kuebel[k]) / len(kuebel[k]) for k in ks], color=farbe[d], lw=1.5, label=name)
                else:
                    if t[-1] < ende:
                        t.append(ende)
                        v.append(v[-1])
                    ax.step(t, v, where="post", color=farbe[d], lw=2, label=name)
            if len(ds) == 1:
                e = reihen[ds[0]]
                v, t = e["v"], e["t"]
                i_max, i_min = v.index(max(v)), v.index(min(v))
                for i in {i_max, i_min}:
                    ax.plot([t[i]], [v[i]], "o", ms=8, color=farbe[ds[0]], mec="white", mew=2)
                ax.annotate(f"max {_de(v[i_max])} {einheit} ({t[i_max]:%d.%m. %H:%M})", (t[i_max], v[i_max]),
                            xytext=(0, 9), textcoords="offset points", ha="center", fontsize=9, color="#191919")
                if i_min != i_max:
                    ax.annotate(f"min {_de(v[i_min])} {einheit} ({t[i_min]:%d.%m. %H:%M})", (t[i_min], v[i_min]),
                                xytext=(0, -16), textcoords="offset points", ha="center", fontsize=9, color="#191919")
                ax.set_title(f"{ds[0]} {e['text']}  –  aktuell {_de(v[-1])} {einheit}", loc="left",
                             fontsize=10, color="#191919")
                lo, hi = min(v), max(v)
                rand = (hi - lo) * 0.15 or 1
                ax.set_ylim(lo - rand, hi + rand)
            else:
                ax.legend(loc="upper left", bbox_to_anchor=(0, 1.16), ncol=2, frameon=False, fontsize=8.5)
            ax.set_ylabel(einheit or "Wert", color="#666666")
            ax.grid(axis="y", color="#e5e5e5", lw=0.8)
            for s in ("top", "right"):
                ax.spines[s].set_visible(False)
            ax.tick_params(colors="#666666")
        ax = achsen[-1, 0]
        ax.set_xlim(start, ende)
        ax.xaxis.set_major_locator(md.AutoDateLocator(minticks=5, maxticks=10))
        ax.xaxis.set_major_formatter(md.DateFormatter("%d.%m.\n%H:%M"))
        for a in achsen[:, 0]:
            a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda y, _: f"{y:g}".replace(".", ",")))
        fig.suptitle(titel.strip() or f"Trendverlauf {start:%d.%m.%Y %H:%M} – {ende:%d.%m.%Y %H:%M}",
                     x=0.01, ha="left", fontsize=11.5, color="#191919")
        if dichte:
            fig.text(0.01, 0.005, "Dichte Reihen: Linie = Mittelwert, helle Fläche = Minimum bis Maximum je Zeitabschnitt."
                     + (" Werte reduziert (Diagramm-Modus der GLT, Spitzen erhalten)." if modus == "auto" else ""),
                     fontsize=7.5, color="#666666")
            fig.tight_layout(rect=(0, 0.02, 1, 1))
        else:
            fig.tight_layout()
        png = AUSGABE / f"Trend_{'_'.join(ids)}_{stamp}.png"
        fig.savefig(png)
        plt.close(fig)
        fehlen = [d for d in ids if d not in reihen]
        teile = [f"PNG: {png}", f"CSV: {out}",
                 f"Aufloesung: {'Diagramm-Modus der GLT (reduziert bei dichten Trends)' if modus == 'auto' else 'voll'}",
                 _kennzahlen(reihen)]
        if text and modus == "auto":
            teile.append(text)
        if fehlen:
            teile.append("Ohne Werte im Zeitraum: " + ", ".join(fehlen))
        return "\n\n".join(teile)
    return await _fehlertext(run)


def _bac_datum(d):
    if not isinstance(d, dict):
        return str(d)
    tag = "*" if d.get("dd", 255) == 255 else f"{d['dd']:02d}"
    mon = "*" if d.get("mm", 255) == 255 else f"{d['mm']:02d}"
    jahr = "*" if d.get("yy", 255) == 255 else str(1900 + d["yy"])
    wt = d.get("day_of_week", 255)
    s = f"{tag}.{mon}.{jahr}"
    if wt not in (255, None) and 1 <= wt <= 7:
        s = f"{WOCHENTAGE[wt - 1]} {s}"
    return s


def _bac_zeit(tv):
    ts = tv.get("ts", {})
    val = tv.get("val", {})
    hh, mm = ts.get("hh", 0), ts.get("mm", 0)
    zeit = "--:--" if hh == 255 else f"{hh:02d}:{mm:02d}"
    wert = val.get("val_string", "") if val.get("val_type") != "NULL" else "NULL (freigeben)"
    return f"{zeit} → {wert}"


def _ausnahme_periode(per):
    ce = per.get("calendar_entry") if isinstance(per, dict) else None
    if not isinstance(ce, dict):
        return json.dumps(per, ensure_ascii=False), None
    if "date" in ce:
        return _bac_datum(ce["date"]), ce["date"].get("yy", 255)
    if "date_range" in ce:
        a, b = ce["date_range"].get("start", {}), ce["date_range"].get("end", {})
        return f"{_bac_datum(a)} – {_bac_datum(b)}", b.get("yy", 255)
    if "week_n_day" in ce:
        return "Woche/Tag " + json.dumps(ce["week_n_day"], ensure_ascii=False), None
    return json.dumps(ce, ensure_ascii=False), None


@mcp.tool()
async def zeitprogramm_anzeigen(dpid: str) -> str:
    """Zeitprogramm (BACnet-Schedule) eines Datenpunkts lesbar anzeigen: Wochenplan Mo-So mit
    Schaltzeiten und Werten, Ausnahmen (Feiertage, Ferien; abgelaufene markiert), Standardwert,
    aktueller Wert, Schreibprioritaet und die Objekte, auf die das Programm schreibt.
    Nur lesend (GET /api/values). Rohdaten in ausgabe/zeitprogramm_<dpid>.json."""
    def run():
        d = dpid.strip()
        if not _dpid_ok(d):
            raise RuntimeError(f"Ungueltige Datenpunkt-ID: {d!r}")
        st, p = _get("/api/values", {"filter": f'"dpid::{d}"'})
        if st == 400:
            return f"{d}: kein Zeitprogramm bzw. von der GLT nicht als Zeitprogramm lesbar (HTTP 400)."
        if st != 200 or not isinstance(p, dict):
            raise RuntimeError(f"{d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
        s = p.get("bac_schedule")
        if not isinstance(s, dict):
            return f"{d} ist kein Zeitprogramm (Antwort enthaelt: {', '.join(p)})."
        _json_schreiben(AUSGABE / f"zeitprogramm_{d}.json", p)
        st2, dp = _get("/api/datapoints/" + d)
        text = (dp.get("bms_text") or "").strip() if st2 == 200 and isinstance(dp, dict) else ""

        def wert(k):
            x = (s.get(k) or {}).get("data")
            return x.get("val_string") if isinstance(x, dict) and "val_string" in x else x

        z = [f"Zeitprogramm {d} {text}".rstrip(),
             f"Aktueller Wert: {wert('present_value')} | Standardwert: {wert('schedule_default')} | "
             f"Schreibprioritaet: {wert('priority_for_writing')} | Zuverlaessigkeit: {wert('reliability')} | "
             f"ausser Betrieb: {wert('out_of_service')}"]
        ep = (s.get("effective_period") or {}).get("data") or {}
        if ep:
            z.append(f"Gueltig: {_bac_datum(ep.get('start'))} – {_bac_datum(ep.get('end'))}")
        z += ["", "Wochenplan:"]
        woche = (s.get("weekly_schedule") or {}).get("data") or []
        for i, tag in enumerate(woche[:7]):
            z.append(f"  {WOCHENTAGE[i]}: " + (", ".join(_bac_zeit(tv) for tv in tag) if tag else "(keine Schaltzeiten)"))
        aus = (s.get("exception_schedule") or {}).get("data") or []
        z += ["", f"Ausnahmen ({len(aus)}):"]
        jahr = dt.date.today().year - 1900
        for e in aus:
            per, end_yy = _ausnahme_periode(e.get("period"))
            alt = "  [abgelaufen]" if isinstance(end_yy, int) and end_yy != 255 and end_yy < jahr else ""
            zeiten = ", ".join(_bac_zeit(tv) for tv in e.get("timevalues") or [])
            z.append(f"  {per} (Prio {e.get('event_priority')}): {zeiten}{alt}")
        refs = (s.get("list_of_references") or {}).get("data") or []
        if refs:
            z += ["", "Schreibt auf: " + "; ".join(
                f"Geraet {r.get('deviceinstance')}, Objekt {r.get('objecttyp')}:{r.get('objectinstance')}, "
                f"Eigenschaft {r.get('propertyid')}" for r in refs)]
        return "\n".join(z)
    return await _fehlertext(run)


def _lokal(iso):
    if not iso:
        return ""
    try:
        return dt.datetime.fromisoformat(iso).astimezone().strftime("%d.%m. %H:%M")
    except ValueError:
        return iso


@mcp.tool()
async def meldungen_lesen(stunden: float = 24, nur_alarme: bool = True, nur_offen: bool = False,
                          dpid: str = "", max_eintraege: int = 200) -> str:
    """Alarme und Meldungen der GLT (GET /api/issues, nur lesend) der letzten `stunden`.
    nur_alarme=True blendet reine Betriebsmeldungen (Ein/Aus: TO_OPERATION/TO_IDLE/TO_NORMAL) aus
    und zeigt nur Meldungen mit Alarm-/Stoerungsgrund (z. B. TO_ALARM, TO_FAULT).
    nur_offen=True zeigt nur noch nicht beendete Meldungen. `dpid` grenzt auf einen Datenpunkt ein.
    Liefert eine Statistik nach Grund und die Liste (neueste zuerst); vollstaendig als JSON in
    ausgabe/meldungen_<zeit>.json. Gelesen werden hoechstens die neuesten 20000 Meldungen (etwa 5 Tage)."""
    def run():
        d = dpid.strip()
        if d and not _dpid_ok(d):
            raise RuntimeError(f"Ungueltige Datenpunkt-ID: {d!r}")
        grenze = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=max(0.1, float(stunden)))
        # Die GLT ignoriert 'offset' bei /api/issues (liefert immer die neuesten) - daher das
        # limit stufenweise vergroessern, bis die aelteste Meldung vor der Zeitgrenze liegt.
        alle, gesamt, vollstaendig = [], None, False
        for limit in MELDUNGEN_LIMITS:
            params = {"limit": limit, "offset": 0}
            if d:
                params["filter"] = f'"dpid::{d}"'
            st, p = _get("/api/issues", params)
            if st == 204:
                alle, vollstaendig = [], True
                break
            if st != 200 or not isinstance(p, dict):
                raise RuntimeError(f"Meldungen: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
            gesamt = p.get("filtered_issue_count", gesamt)
            alle = p.get("issues") or []
            if len(alle) < limit or dt.datetime.fromisoformat(alle[-1]["created"]) < grenze:
                vollstaendig = True
                break
            time.sleep(qa.PAGE_PAUSE_S)
        im_fenster = [i for i in alle if dt.datetime.fromisoformat(i["created"]) >= grenze]

        def gruende(i):
            return {e.get("reason") for e in i.get("events", []) if e.get("type") != "USER"}

        def ist_alarm(i):
            return bool(gruende(i) - BETRIEBSGRUENDE)

        statistik = {}
        for i in im_fenster:
            for g in gruende(i):
                statistik[g] = statistik.get(g, 0) + 1
        auswahl = [i for i in im_fenster if (not nur_alarme or ist_alarm(i)) and (not nur_offen or not i.get("closed"))]
        _json_schreiben(AUSGABE / f"meldungen_{_stempel()}.json", auswahl)
        z = [f"Meldungen seit {grenze.astimezone():%d.%m.%Y %H:%M}" + (f" fuer {d}" if d else "") +
             f": {len(im_fenster)} (davon mit Alarmgrund: {sum(map(ist_alarm, im_fenster))}, "
             f"offen: {sum(1 for i in im_fenster if not i.get('closed'))})",
             "Nach Grund: " + ", ".join(f"{g} {n}" for g, n in sorted(statistik.items(), key=lambda x: -x[1]))]
        if not vollstaendig:
            z.append(f"HINWEIS: nur die neuesten {len(alle)} von {gesamt} Meldungen gelesen - Zeitraum nicht vollstaendig.")
        z += ["", f"{len(auswahl)} angezeigt" + (" (nur Alarme)" if nur_alarme else "") + (" (nur offene)" if nur_offen else ""),
              "Beginn | Ende | dpid | Klartext | Grund/Wert/Prio | quittiert"]
        for i in auswahl[:max(1, int(max_eintraege))]:
            ev = [e for e in i.get("events", []) if e.get("type") != "USER"]
            erst = ev[-1] if ev else {}
            quitt = next((f"{e.get('username', '?')} {_lokal(e.get('created'))}" for e in i.get("events", [])
                          if e.get("reason") == "ACKNOWLEDGED"), "")
            grund = ", ".join(dict.fromkeys(f"{e.get('reason')}"
                                            f"{'/' + str(e['text']) if e.get('text') else ''}"
                                            f"={e.get('value', '')}/P{e.get('priority', '')}" for e in reversed(ev)))
            z.append(f"{_lokal(i.get('created'))} | {_lokal(i.get('closed')) or 'OFFEN'} | {i.get('dpid')} | "
                     f"{(i.get('bms_text') or '').strip()} | {grund or erst.get('reason', '')} | {quitt}")
        if len(auswahl) > max_eintraege:
            z.append(f"... {len(auswahl) - max_eintraege} weitere, siehe JSON")
        return "\n".join(z)
    return await _fehlertext(run)


# --------------------------------------------------------------------------- Liegenschaften und Gebaeude

FAC_TYP = {"PROJECT": "Projekt", "PROPERTY": "Liegenschaft", "BUILDING": "Gebaeude",
           "BUILDING_PART": "Gebaeudeteil", "ROOM": "Raum", "UNKNOWN": "Ordner"}
GEB_NR_RE = re.compile(r"\b(\d{8})\b")


def _liegenschaften(neu_laden=False):
    """Liegenschaftsbaum als flache Liste [(tiefe, knoten, pfad)]; zwischengespeichert in ausgabe/facilities.json."""
    datei = AUSGABE / "facilities.json"
    if datei.exists() and not neu_laden:
        baum = _json_lesen(datei)
    else:
        st, baum = _get("/api/facilities")
        if st != 200 or not isinstance(baum, dict):
            raise RuntimeError(f"Liegenschaften: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
        _json_schreiben(datei, baum)
    knoten = []

    def walk(n, pfad, tiefe):
        knoten.append((tiefe, n, pfad))
        for c in n.get("children") or []:
            walk(c, pfad + [str(n.get("label", "")).strip()], tiefe + 1)
    walk(baum, [], 0)
    return knoten


def _inventar_datei():
    dateien = sorted(AUSGABE.glob("inventar_*_datenpunkte.csv"), key=lambda p: p.stat().st_mtime)
    return dateien[-1] if dateien else None


def _dp_je_gebaeude(nummern):
    """Zaehlt Datenpunkte je Gebaeudenummer (Klartext beginnt mit der Nummer) aus dem neuesten Inventar.
    -> (datei, {nr: {"gesamt", "trend", "gewerke": {kennung: anzahl}}})"""
    datei = _inventar_datei()
    if not datei or not nummern:
        return datei, {}
    res = {nr: {"gesamt": 0, "trend": 0, "gewerke": {}} for nr in nummern}
    with open(datei, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            t = (r.get("bms_text") or "").strip()
            e = res.get(t[:8])
            if e is None:
                continue
            e["gesamt"] += 1
            if str(r.get("trend_vorhanden", "")).lower() in ("ja", "true", "1"):
                e["trend"] += 1
            g = re.match(r"[A-Z]{2,3}", t[8:])
            k = g.group(0) if g else "?"
            e["gewerke"][k] = e["gewerke"].get(k, 0) + 1
    return datei, res


def _knoten_text(tiefe, n, pfad, mit_kindern=True):
    z = [f"{FAC_TYP.get(n.get('type'), n.get('type'))}: {str(n.get('label', '')).strip()}"]
    if pfad[1:]:
        z.append("  Pfad: " + " > ".join(pfad[1:]))
    beschr = " ".join(str(n.get("description") or "").split())
    if beschr:
        z.append(f"  Beschreibung: {beschr}")
    z.append(f"  GUID: {n.get('guid')}")
    kinder = n.get("children") or []
    if mit_kindern and kinder:
        z.append(f"  Untergeordnet ({len(kinder)}):")
        z += [f"    - {FAC_TYP.get(c.get('type'), c.get('type'))}: {str(c.get('label', '')).strip()}"
              + (f" ({' '.join(str(c.get('description') or '').split())})" if c.get("description") else "")
              for c in kinder[:40]]
        if len(kinder) > 40:
            z.append(f"    ... {len(kinder) - 40} weitere")
    return z


@mcp.tool()
async def liegenschaften_suchen(suchbegriff: str = "", nur_gebaeude: bool = False,
                                mit_datenpunkten: bool = True, neu_laden: bool = False) -> str:
    """Liegenschaften und Gebaeude der GLT (Baum aus GET /api/facilities, nur lesend).
    Ohne Suchbegriff: Uebersicht aller Liegenschaften (oberste Ebene).
    Suchbegriff: Gebaeudenummer (z. B. 68006841), Strasse, Name ('Informatik' steht meist nicht im
    Namen - besser Nummer oder Strasse), GUID - oder eine Datenpunkt-ID (z. B. G1390): dann wird das
    Gebaeude ueber die Nummer am Anfang des Datenpunkt-Klartexts ermittelt.
    Zeigt Typ, Pfad, Beschreibung, untergeordnete Gebaeude/Teile und - aus dem neuesten Inventar
    (inventar_erstellen) - die Zahl der Datenpunkte je Gebaeude, davon mit Trend, und je Anlagenkennung
    (HZ Heizung, LU Lueftung, EL Elektro ...). Der Baum wird in ausgabe/facilities.json zwischengespeichert."""
    def run():
        knoten = _liegenschaften(neu_laden)
        s = suchbegriff.strip()
        hinweis = []
        if s and re.fullmatch(r"[Gg]\d+", s) and _dpid_ok(s.upper()):
            s = s.upper()
            st, dp = _get("/api/datapoints/" + s)
            if st != 200 or not isinstance(dp, dict):
                raise RuntimeError(f"Datenpunkt {s}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
            text = (dp.get("bms_text") or "").strip()
            m = re.match(r"(\d{8})", text)
            if not m:
                return f"{s} {text}: keine Gebaeudenummer am Anfang des Klartexts - Gebaeude nicht ermittelbar."
            hinweis.append(f"{s} {text} -> Gebaeudenummer {m.group(1)}")
            s = m.group(1)
        if not s:
            props = [(t, n, p) for t, n, p in knoten if t == 1]
            z = [f"{len(props)} Eintraege auf oberster Ebene ({len(knoten)} Knoten insgesamt, davon "
                 f"{sum(1 for _, n, _ in knoten if n.get('type') == 'BUILDING')} Gebaeude):"]
            z += [f"  {str(n.get('label', '')).strip()} | {FAC_TYP.get(n.get('type'), n.get('type'))} | "
                  f"{len(n.get('children') or [])} untergeordnet" for _, n, _ in props]
            return "\n".join(z)
        sl = s.lower()
        treffer = [(t, n, p) for t, n, p in knoten
                   if sl in str(n.get("label", "")).lower() or sl in str(n.get("description", "")).lower()
                   or sl == str(n.get("guid", "")).lower()]
        if nur_gebaeude:
            treffer = [x for x in treffer if x[1].get("type") == "BUILDING"]
        if not treffer:
            return "\n".join(hinweis + [f"Keine Liegenschaft/kein Gebaeude mit '{s}' gefunden."])
        z = hinweis + [f"{len(treffer)} Treffer fuer '{s}'" + (" (nur Gebaeude)" if nur_gebaeude else "")]
        zeigen = treffer[:25]
        nummern = set()
        for _, n, _ in zeigen:
            nummern.update(GEB_NR_RE.findall(str(n.get("label", ""))))
            for c in n.get("children") or []:
                nummern.update(GEB_NR_RE.findall(str(c.get("label", ""))))
        datei, zahlen = _dp_je_gebaeude(nummern) if mit_datenpunkten else (None, {})
        for t, n, p in zeigen:
            z.append("")
            z += _knoten_text(t, n, p, mit_kindern=len(zeigen) <= 5)
            for nr in GEB_NR_RE.findall(str(n.get("label", ""))):
                e = zahlen.get(nr)
                if e and e["gesamt"]:
                    gw = ", ".join(f"{k} {v}" for k, v in sorted(e["gewerke"].items(), key=lambda x: -x[1])[:12])
                    z.append(f"  Datenpunkte {nr}: {e['gesamt']} (mit Trend: {e['trend']}) - nach Anlagenkennung: {gw}")
                elif mit_datenpunkten and datei:
                    z.append(f"  Datenpunkte {nr}: keine im Inventar")
        if len(treffer) > len(zeigen):
            z.append(f"\n... {len(treffer) - len(zeigen)} weitere Treffer - Suchbegriff eingrenzen")
        if mit_datenpunkten:
            z.append("\nDatenpunktzahlen aus " + (f"{datei.name} (Stand {dt.datetime.fromtimestamp(datei.stat().st_mtime):%d.%m.%Y})"
                                                if datei else "- kein Inventar vorhanden, zuerst inventar_erstellen ausfuehren"))
            z.append("Datenpunkte eines Gebaeudes auflisten: datenpunkte_suchen mit der Gebaeudenummer.")
        return "\n".join(z)
    return await _fehlertext(run)


# --------------------------------------------------------------------------- Verbraeuche (EMS)

INTERVALLE = {"VIERTELSTUNDE": "QUARTERHOUR", "QUARTERHOUR": "QUARTERHOUR", "QUARTER_HOUR": "QUARTERHOUR",
              "STUNDE": "HOUR", "HOUR": "HOUR", "TAG": "DAY", "DAY": "DAY", "WOCHE": "WEEK", "WEEK": "WEEK",
              "MONAT": "MONTH", "MONTH": "MONTH", "JAHR": "YEAR", "YEAR": "YEAR"}
INTERVALL_FMT = {"QUARTERHOUR": "%d.%m.%Y %H:%M", "HOUR": "%d.%m.%Y %H:%M", "DAY": "%a %d.%m.%Y",
                 "WEEK": "KW %V/%G", "MONTH": "%m/%Y", "YEAR": "%Y"}
WT_EN_DE = {"Mon": "Mo", "Tue": "Di", "Wed": "Mi", "Thu": "Do", "Fri": "Fr", "Sat": "Sa", "Sun": "So"}


MEDIUM_SYNONYME = {"strom": "elektro", "elektrizitaet": "elektro", "elektrizität": "elektro",
                   "heizung": "wärme", "waerme": "wärme", "fernwaerme": "fernwärme", "kaelte": "kälte"}


def _menge(x):
    """Zahl lesbar mit deutschem Format: grosse Werte mit Tausenderpunkt, kleine mit bis zu 3 Nachkommastellen."""
    if not isinstance(x, (int, float)):
        return "-"
    if abs(x) >= 1000:
        return f"{x:,.0f}".replace(",", ".")
    return f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".") or "0"


def _intervall_anfang(ms, iv):
    d = dt.datetime.fromtimestamp(ms / 1000)
    if iv == "QUARTERHOUR":
        d = d.replace(minute=d.minute - d.minute % 15, second=0, microsecond=0)
    elif iv == "HOUR":
        d = d.replace(minute=0, second=0, microsecond=0)
    else:
        d = d.replace(hour=0, minute=0, second=0, microsecond=0)
        if iv == "WEEK":
            d -= dt.timedelta(days=d.weekday())
        elif iv == "MONTH":
            d = d.replace(day=1)
        elif iv == "YEAR":
            d = d.replace(month=1, day=1)
    return int(d.timestamp() * 1000)


def _ems_liste(pfad, datei, neu_laden=False):
    d = AUSGABE / datei
    if d.exists() and not neu_laden:
        return _json_lesen(d)
    st, p = _get(pfad)
    if st != 200 or not isinstance(p, list):
        raise RuntimeError(f"{pfad}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    _json_schreiben(d, p)
    return p


def _medien_cache():
    d = AUSGABE / "ems_medien.json"
    return _json_lesen(d) if d.exists() else {}


def _verbrauch_get(item, utility_id, t0, t1, intervall, mit_kosten):
    param = {"from": dt.datetime.fromtimestamp(t0 / 1000).astimezone().isoformat(timespec="seconds"),
             "to": dt.datetime.fromtimestamp(t1 / 1000).astimezone().isoformat(timespec="seconds"),
             "utility_id": int(utility_id), "interval": intervall, "climate_corrected": False,
             "items": [item], "include_costs": bool(mit_kosten)}
    st, p = _get("/api/consumptions", None, {"x-kup-param": json.dumps(param)})
    if st == 209:
        return None
    if st != 200 or not isinstance(p, dict):
        msg = json.dumps(p, ensure_ascii=False)[:300] if p else ""
        raise RuntimeError(f"Verbrauch {item}/Medium {utility_id}: HTTP {st} {qa.STATUS_TEXT.get(st, '')} {msg}")
    u = p.get("utility") or {}
    if u.get("id") is not None:
        cache = _medien_cache()
        cache[str(u["id"])] = {"name": u.get("name"), "unit": u.get("unit")}
        _json_schreiben(AUSGABE / "ems_medien.json", cache)
    return p


@mcp.tool()
async def verbrauch_abfragen(objekt: str, von: str = "-7d", bis: str = "jetzt", intervall: str = "Tag",
                             medium: str = "", mit_kosten: bool = False, neu_laden: bool = False) -> str:
    """Verbraeuche aus dem Energiemanagement (EMS) der GLT, nur lesend (GET /api/consumptions).
    Die GLT rechnet selbst aus den Zaehlern (Skalierung, Formeln, Summen ueber Gebaeude).
    `objekt`: Gebaeudenummer (z. B. 54003015), Gebaeude-/Liegenschaftsname oder Strasse,
    Liegenschafts-GUID, Datenpunkt-ID eines Gebaeudes (z. B. G3683 -> Haus 6) oder eine
    EMS-Verbrauchsstelle (V65). Bei Gebaeuden/Liegenschaften wird ueber alle darunterliegenden
    Verbrauchsstellen summiert, je Medium getrennt (Strom, Fernwaerme, Wasser ...).
    `intervall`: Viertelstunde, Stunde, Tag (Standard), Woche, Monat, Jahr.
    `medium`: optional Teil des Mediennamens, z. B. 'Strom', 'Fernwärme', 'Wasser'.
    `mit_kosten`: zusaetzlich Kosten anfordern (falls in der GLT hinterlegt).
    Zeitangaben wie bei trend_abfragen. Ergebnis als Tabelle plus CSV in ausgabe/verbrauch_<objekt>_<zeit>.csv.
    Die Liste der EMS-Verbrauchsstellen wird in ausgabe/ems_verbrauchsstellen.json zwischengespeichert."""
    def run():
        o = objekt.strip()
        if not o:
            raise RuntimeError("objekt angeben, z. B. 54003015, 'Haus 6', V65 oder G3683.")
        iv = INTERVALLE.get(intervall.strip().upper().replace("Ä", "AE"))
        if not iv:
            raise RuntimeError("intervall: Viertelstunde, Stunde, Tag, Woche, Monat oder Jahr.")
        t0, t1 = _zeitraum(von, bis)
        t0 = _intervall_anfang(t0, iv)
        punkte = (t1 - t0) / {"QUARTERHOUR": 9e5, "HOUR": 3.6e6, "DAY": 8.64e7, "WEEK": 6.048e8,
                              "MONTH": 2.6e9, "YEAR": 3.15e10}[iv]
        if punkte > 3000:
            raise RuntimeError(f"Zu viele Werte ({punkte:.0f}) - groesseres Intervall oder kuerzeren Zeitraum waehlen.")
        vs = _ems_liste("/api/consumption-datapoints", "ems_verbrauchsstellen.json", neu_laden)
        hinweis = []
        if re.fullmatch(r"[Vv]\d+", o):
            v = next((x for x in vs if x.get("id", "").upper() == o.upper()), None)
            if not v:
                raise RuntimeError(f"Verbrauchsstelle {o} nicht gefunden.")
            ziel = (v["id"], v.get("name", ""))
            medien = [v.get("utility_id")]
        else:
            knoten = _liegenschaften(neu_laden)
            if re.fullmatch(r"[Gg]\d+", o) and _dpid_ok(o.upper()):
                text, _ = _dp_info(o.upper())
                mt = re.match(r"(\d{8})", text)
                if not mt:
                    raise RuntimeError(f"{o.upper()} {text}: keine Gebaeudenummer im Klartext.")
                hinweis.append(f"{o.upper()} {text} -> Gebaeude {mt.group(1)}")
                o = mt.group(1)
            ol = o.lower()
            treffer = [(t, n) for t, n, _ in knoten if ol == str(n.get("guid", "")).lower()]
            if not treffer:
                treffer = [(t, n) for t, n, _ in knoten if ol in str(n.get("label", "")).lower()]
            if not treffer:
                return "\n".join(hinweis + [f"Kein Gebaeude/keine Liegenschaft zu '{o}' gefunden."])
            if len(treffer) > 1:
                exakt = [x for x in treffer if str(x[1].get("label", "")).lower().startswith(ol)]
                treffer = exakt if len(exakt) == 1 else treffer
            if len(treffer) > 1:
                return "\n".join(hinweis + [f"{len(treffer)} Treffer fuer '{o}' - bitte genauer angeben "
                                            "(Gebaeudenummer oder GUID):"] +
                                 [f"  {FAC_TYP.get(n.get('type'), n.get('type'))}: {str(n.get('label')).strip()} | {n.get('guid')}"
                                  for _, n in treffer[:30]])
            _, n = treffer[0]
            ids = set()

            def sammeln(k):
                ids.add(k.get("guid"))
                for c in k.get("children") or []:
                    sammeln(c)
            sammeln(n)
            ziel = (n["guid"], str(n.get("label", "")).strip())
            medien = sorted({x.get("utility_id") for x in vs if x.get("facility_id") in ids and x.get("utility_id")})
            if not medien:
                return "\n".join(hinweis + [f"{ziel[1]}: keine EMS-Verbrauchsstellen hinterlegt."])
        cache = _medien_cache()
        ml = medium.strip().lower()
        ml = MEDIUM_SYNONYME.get(ml, ml)
        if ml:
            bekannt = [m_ for m_ in medien if str(m_) in cache]
            passend = [m_ for m_ in bekannt if ml in str(cache[str(m_)].get("name", "")).lower()]
            medien = passend + [m_ for m_ in medien if str(m_) not in cache]
        ergebnisse = []
        for mid in medien:
            p = _verbrauch_get(ziel[0], mid, t0, t1, iv, mit_kosten)
            time.sleep(qa.PAGE_PAUSE_S)
            if not p:
                continue
            u = p.get("utility") or {}
            if ml and ml not in str(u.get("name", "")).lower():
                continue
            werte = [(w.get("timestamp"), w.get("value"), w.get("costs", w.get("cost")))
                     for it in p.get("items") or [] for w in it.get("values") or []]
            ergebnisse.append((u, p.get("unit") or u.get("unit") or "", werte, p))
        if not ergebnisse:
            return "\n".join(hinweis + [f"{ziel[1]}: keine Verbrauchswerte" + (f" fuer Medium '{medium}'" if medium else "") + "."])
        stamp = _stempel()
        name = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_-]+", "_", ziel[1])[:40].strip("_") or "objekt"
        out = AUSGABE / f"verbrauch_{name}_{stamp}.csv"
        z = hinweis + [f"Verbrauch {ziel[1]} ({ziel[0]}), {qa.fmt_local(t0)} bis {qa.fmt_local(t1)}, Intervall {intervall}"]
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["objekt", "medium", "einheit", "zeitpunkt", "verbrauch", "kosten"])
            for u, einheit, werte, _ in ergebnisse:
                zahlen = [v for _, v, _ in werte if isinstance(v, (int, float))]
                summe = sum(zahlen)
                z += ["", f"{u.get('name')} [{einheit}]: Summe {_menge(summe)} {einheit}"
                      + (f", Mittel {_menge(summe / len(zahlen))} {einheit} je Intervall" if zahlen else "")]
                if any(k is not None for _, _, k in werte):
                    z[-1] += (f", Kosten {_menge(sum(k for _, _, k in werte if isinstance(k, (int, float))))} "
                              "(Waehrung/Einheit laut EMS-Preisen - Plausibilitaet pruefen)")
                if werte and zahlen:
                    letzt = max((ts for ts, v, _ in werte if isinstance(v, (int, float)) and v), default=None)
                    if letzt and dt.datetime.fromisoformat(letzt).timestamp() * 1000 < t1 - 35 * 86400_000:
                        z.append(f"  ACHTUNG: letzter Verbrauch > 0 am {dt.datetime.fromisoformat(letzt):%d.%m.%Y} - "
                                 "Erfassung danach vermutlich unterbrochen.")
                for ts, v, k in werte:
                    w.writerow([ziel[1], u.get("name"), einheit, ts, qa.num_de(v) if v is not None else "",
                                qa.num_de(k) if isinstance(k, (int, float)) else ""])
                for ts, v, k in werte[:60]:
                    try:
                        tl = dt.datetime.fromisoformat(ts).strftime(INTERVALL_FMT[iv])
                        for en, de_ in WT_EN_DE.items():
                            tl = tl.replace(en, de_)
                    except (TypeError, ValueError):
                        tl = str(ts)
                    z.append(f"  {tl}: {_menge(v)} {einheit}"
                             + (f" | Kosten {_menge(k)}" if isinstance(k, (int, float)) else ""))
                if len(werte) > 60:
                    z.append(f"  ... {len(werte) - 60} weitere, siehe CSV")
        z += ["", f"CSV: {out}",
              "Hinweis: Das laufende Intervall ist unvollstaendig (Wert bis jetzt)." if t1 >= int(time.time() * 1000) - 60_000 else ""]
        return "\n".join(x for x in z if x is not None).rstrip()
    return await _fehlertext(run)


# --------------------------------------------------------------------------- Start

def main():
    try:
        SITZUNG.login()
        _err(f"# Qanteon-MCP: angemeldet an GLT [{GLT}]")
    except Exception as e:
        # Server trotzdem starten; die Tools versuchen die Anmeldung erneut und melden den Fehler.
        _err(f"# Qanteon-MCP: Anmeldung beim Start fehlgeschlagen: {e}")
    atexit.register(SITZUNG.logout)
    mcp.run()


if __name__ == "__main__":
    main()
