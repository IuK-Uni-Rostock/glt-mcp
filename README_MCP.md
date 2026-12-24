# Qanteon-MCP-Adapter

`qanteon_mcp.py` stellt eine Qanteon-Gebäudeleittechnik (GLT, Kieback&Peter) als
**MCP-Server** zur Verfügung. KI-Assistenten wie Claude Code oder Claude Desktop können
damit Datenpunkte suchen, Trends und Verbräuche auswerten, Alarme lesen und Diagramme
erzeugen – **ausschließlich lesend**. Der Adapter ändert nichts an der GLT.

Er baut auf dem Kommandozeilen-Client `qanteon_api.py` auf und nutzt dieselbe
Konfiguration (`qanteon.ini`), dieselbe Zertifikatsprüfung und dieselbe Liste
freigegebener Lesepfade.

---

## Inhalt

1. [Voraussetzungen](#voraussetzungen)
2. [Einrichtung](#einrichtung)
3. [Werkzeuge im Überblick](#werkzeuge-im-überblick)
4. [Werkzeuge im Detail](#werkzeuge-im-detail)
5. [Zeitangaben](#zeitangaben)
6. [Ausgabedateien und Zwischenspeicher](#ausgabedateien-und-zwischenspeicher)
7. [Sicherheit](#sicherheit)
8. [Besonderheiten der GLT](#besonderheiten-der-glt)
9. [Fehlersuche](#fehlersuche)
10. [Erweitern](#erweitern)

---

## Voraussetzungen

- **uv** (Python-Paketmanager): `brew install uv` bzw. <https://docs.astral.sh/uv/>.
  uv installiert beim ersten Start automatisch Python ≥ 3.10 sowie die Abhängigkeiten
  `mcp` und `matplotlib` (im Skriptkopf deklariert, keine eigene virtuelle Umgebung nötig).
- Netzwerkzugang zur GLT (HTTPS, Port 443).
- Ein GLT-Benutzerkonto mit Leserechten; empfohlen ist ein eigener API-Benutzer.

## Einrichtung

### 1. `qanteon.ini` ausfüllen

Vorlage ohne Passwort: `qanteon.ini.default` → nach `qanteon.ini` kopieren und anpassen.

Abschnitt `[glt]` (Name frei wählbar, siehe `QANTEON_GLT`):

| Schlüssel | Bedeutung |
|---|---|
| `host` | Adresse der GLT, z. B. `10.x.x.x` oder Hostname |
| `benutzer` | GLT-Benutzername |
| `passwort` | Passwort – alternativ leer lassen und `QANTEON_PASSWORD` setzen |
| `fingerabdruck` | SHA-256-Fingerabdruck des Serverzertifikats (Schritt 2) |
| `zertifikat` | optional: CA-Datei statt Fingerabdruck |
| `timeout` | optional, Sekunden (Standard 60) |

Der MCP-Server kann das Passwort **nicht interaktiv abfragen**; es muss in der INI oder
in der Umgebungsvariablen stehen.

### 2. Zertifikat prüfen (einmalig)

```bash
./1_Verbindung_testen.sh
```

Zeigt das Zertifikat der GLT und übernimmt nach Bestätigung den Fingerabdruck in die INI.
Ohne hinterlegten Fingerabdruck (oder CA-Datei) startet der Adapter nicht.

### 3. Beim KI-Client registrieren

**Claude Code** – im Projektordner liegt bereits `.mcp.json`:

```json
{
  "mcpServers": {
    "qanteon": {
      "command": "uv",
      "args": ["run", "--quiet", "--script", "/PFAD/ZU/Qanteon-API-Client/qanteon_mcp.py"]
    }
  }
}
```

Pfad anpassen, Claude Code im Projektordner starten und den Server bestätigen.
Nach Änderungen an `qanteon_mcp.py`: `/mcp` → `qanteon` → *Reconnect*.

**Claude Desktop** – denselben Block in `claude_desktop_config.json` unter
`mcpServers` eintragen, ggf. mit `"env": {"QANTEON_PASSWORD": "…"}`.

### Umgebungsvariablen

| Variable | Wirkung |
|---|---|
| `QANTEON_GLT` | INI-Abschnitt der zu verwendenden GLT (Standard `glt`) |
| `QANTEON_PASSWORD` | Passwort, falls nicht in der INI |

### Test von Hand

```bash
uv run --script qanteon_mcp.py      # startet den Server (stdio); Abbruch mit Strg+C
```

Auf stderr erscheint `# Qanteon-MCP: angemeldet an GLT [glt]`.

---

## Werkzeuge im Überblick

| Werkzeug | Zweck |
|---|---|
| `verbindung_testen` | Zertifikat/Fingerabdruck prüfen, Anmeldung, Serverversion |
| `datenpunkte_suchen` | Datenpunkte per Volltext finden |
| `datenpunkt_anzeigen` | einen Datenpunkt mit Trendinformationen anzeigen |
| `trend_abfragen` | Zeitraum der Trenddaten + CSV-Export eines Datenpunkts |
| `trend_export` | Trendwerte mehrerer Datenpunkte in eine CSV |
| `trend_diagramm` | Trendverlauf von 1–6 Datenpunkten als PNG |
| `istwerte_lesen` | aktuelle Werte live aus den Automationsstationen |
| `inventar_erstellen` | alle Datenpunkte und Trendlogs als CSV |
| `zeitprogramm_anzeigen` | Wochenplan und Ausnahmen eines Zeitprogramms |
| `meldungen_lesen` | Alarme und Meldungen der letzten Stunden |
| `liegenschaften_suchen` | Liegenschaften/Gebäude, auch Gebäude zu einem Datenpunkt |
| `verbrauch_abfragen` | Energie-/Wasserverbräuche aus dem EMS je Gebäude und Medium |
| `anlagenbilder_suchen` | Anlagenschaltbilder nach Namen suchen |
| `anlagenbilder_zu_datenpunkt` | Anlagenbilder finden, die einen Datenpunkt enthalten |
| `anlagenbild_datenpunkte` | Datenpunkte eines Anlagenbilds auflisten |
| `anlagenbild_svg` | Anlagenbild als SVG nachzeichnen, Datenpunkt markieren |

Datenpunkt-IDs beginnen mit **G** (z. B. `G1390`). Ein typischer Ablauf:
`liegenschaften_suchen` bzw. `datenpunkte_suchen` → `datenpunkt_anzeigen` →
`trend_diagramm` / `istwerte_lesen`.

---

## Werkzeuge im Detail

### `verbindung_testen()`
Liest das Serverzertifikat, vergleicht den Fingerabdruck mit der INI und meldet sich nur
bei Übereinstimmung an. Ergebnis: Versionen von GLT, EMS, Datenbank; gespeichert in
`ausgabe/serverinfo_<glt>.json`.

### `datenpunkte_suchen(suchbegriff="", limit=100)`
Durchsucht alle Felder aller Datenpunkte (Groß-/Kleinschreibung egal), z. B. `"68006841"`
(Gebäudenummer), `"Außentemperatur"`, `"kWh"`. Ohne Suchbegriff: die ersten `limit`.
Die Suche lädt die gesamte Datenpunktliste seitenweise – bei großen Anlagen einige Sekunden.

### `datenpunkt_anzeigen(dpid)`
Alle Eigenschaften eines Datenpunkts inklusive Trendlog-Konfiguration.

### `trend_abfragen(dpid, von="", bis="jetzt")`
Ermittelt immer den Zeitraum der vorhandenen Trenddaten; mit `von` zusätzlich CSV-Export
(`ausgabe/trend_<dpid>.csv`) und Vorschau.

### `trend_export(dpids=None, von="-24h", bis="jetzt", liste="", aufloesung="voll")`
Mehrere Datenpunkte in eine gemeinsame CSV. `liste` = Datei im Projektordner mit einer
dpid je Zeile oder CSV mit Spalte `dpid` (z. B. ein Inventar).

- `aufloesung="voll"`: jeder gespeicherte Wert.
- `aufloesung="reduziert"`: Diagramm-Modus der GLT – bei wenigen Werten vollständig, bei
  dichten Trends ca. 4000 Punkte je Datenpunkt mit erhaltenen Spitzen. **Pflicht für
  sekündlich aufgezeichnete Werte** (z. B. Server-Auslastung G57041 ff.), sonst werden es
  Hunderttausende Werte und Hunderte Abfragen. Höchstens 200 Datenpunkte.

### `trend_diagramm(dpids, von="-24h", bis="jetzt", titel="", aufloesung="auto")`
PNG (`ausgabe/Trend_<dpids>_<zeit>.png`) plus CSV der dargestellten Werte.

- Verschiedene Einheiten → eigene Teildiagramme mit gemeinsamer Zeitachse (keine zweite y-Achse).
- Seltene Werte (Speicherung bei Änderung) als Treppenkurve; dichte Reihen (> 1500 Punkte)
  als Band Minimum–Maximum mit Mittelwertlinie.
- Der zu Beginn des Zeitraums gültige Wert wird ergänzt (bis zu 7 Tage Vorlauf).
- Ein einzelner Datenpunkt bekommt Min/Max-Markierung und den aktuellen Wert im Titel.
- `aufloesung="auto"` (Diagramm-Modus, schnell) oder `"voll"`.

### `istwerte_lesen(dpids=None, alle_eigenschaften=False)`
Live-Werte direkt aus den BACnet-Geräten (max. 200 je Lauf – jeder Wert ist eine Abfrage
am Gerät). Ohne `dpids` wird `exportliste.csv` bzw. `exportliste.txt` gelesen.
Datenpunkte des GLT-Servers selbst (G57037 ff.) verweigert die GLT live (HTTP 420) – dafür
`trend_diagramm` verwenden.

### `inventar_erstellen()`
Alle Datenpunkte und Trendlogs als CSV/JSON (`ausgabe/inventar_<glt>_<zeit>_*.csv`).
Wird von `liegenschaften_suchen` für die Datenpunktzahlen je Gebäude genutzt.

### `zeitprogramm_anzeigen(dpid)`
Liest einen BACnet-Schedule: aktueller Wert, Standardwert, Schreibpriorität, Wochenplan
Mo–So, Ausnahmen (abgelaufene markiert) und Zielobjekte. Rohdaten in
`ausgabe/zeitprogramm_<dpid>.json`.

### `meldungen_lesen(stunden=24, nur_alarme=True, nur_offen=False, dpid="", max_eintraege=200)`
Alarme und Meldungen. `nur_alarme` blendet reine Ein/Aus-Betriebsmeldungen aus.
Liefert Statistik nach Grund, Beginn/Ende, Wert, Priorität und Quittierung.
Vollständig in `ausgabe/meldungen_<zeit>.json`.

### `liegenschaften_suchen(suchbegriff="", nur_gebaeude=False, mit_datenpunkten=True, neu_laden=False)`
Durchsucht den Liegenschaftsbaum (Liegenschaft → Gebäude → Gebäudeteil/Raum).
Suchbegriff: Gebäudenummer, Straße, Name, GUID – oder eine Datenpunkt-ID; dann wird das
Gebäude über die Nummer am Anfang des Datenpunkt-Klartexts ermittelt.
Datenpunktzahlen je Gebäude und Anlagenkennung (HZ, LU, EL …) stammen aus dem neuesten Inventar.

### `verbrauch_abfragen(objekt, von="-7d", bis="jetzt", intervall="Tag", medium="", mit_kosten=False, neu_laden=False)`
Verbräuche aus dem Energiemanagement (EMS); die GLT rechnet selbst (Skalierung, Formeln,
Summen über Gebäude).

- `objekt`: Gebäudenummer (`54003015`), Name/Straße, GUID, Datenpunkt-ID eines Gebäudes
  oder EMS-Verbrauchsstelle (`V65`). Mehrdeutige Namen liefern eine Auswahlliste.
- `intervall`: Viertelstunde, Stunde, Tag, Woche, Monat, Jahr (Beginn wird auf den
  Intervallanfang gelegt).
- `medium`: z. B. `Strom` (findet auch „Elektroenergie“), `Fernwärme`, `Wasser`.
- Warnt, wenn die Erfassung offenbar abgebrochen ist (letzter Verbrauch > 35 Tage alt).
- Kosten: Die gelieferten Werte wirken um den Faktor 1000 zu hoch – Einheit laut
  EMS-Preiskonfiguration prüfen.

### Anlagenbilder
- `anlagenbilder_suchen(suchbegriff)` – Bezeichnung und GUID.
- `anlagenbilder_zu_datenpunkt(dpid, suchbegriffe=None, max_bilder=60)` – die API kennt
  keine Rückwärtssuche; geprüft werden Kandidaten, deren Name einen Suchbegriff enthält
  (ohne Angabe aus dem Datenpunkt-Klartext abgeleitet, z. B. `LU010`).
- `anlagenbild_datenpunkte(guid)` – Datenpunkte eines Bildes.
- `anlagenbild_svg(guid, markiere_dpid="")` – vereinfachte SVG-Nachzeichnung
  (`ausgabe/Anlagenbild_<name>.svg`); die erste Erstellung fragt je Bauteil ab und kann
  bei langsamer GLT einige Minuten dauern.

---

## Zeitangaben

| Form | Bedeutung |
|---|---|
| `01.11.2026` | Tagesbeginn; bei `bis` der ganze Tag |
| `01.11.2026 06:00` | Datum mit Uhrzeit |
| `-7d`, `-12h`, `-30m` | relativ zu jetzt |
| `2026-11-01 06:00` | ISO-Schreibweise |
| `jetzt` | aktueller Zeitpunkt |

Alle Zeiten in Ortszeit des Rechners; die API arbeitet intern mit UTC-Millisekunden.

---

## Ausgabedateien und Zwischenspeicher

Alles landet im Ordner `ausgabe/`:

| Datei | Inhalt |
|---|---|
| `Trend_*.png`, `Trend_*.csv` | Diagramme und deren Werte |
| `export_<glt>_<zeit>[_reduziert].csv` | Mehrfach-Exporte |
| `verbrauch_<objekt>_<zeit>.csv` | EMS-Verbräuche |
| `meldungen_<zeit>.json`, `zeitprogramm_<dpid>.json` | Rohdaten |
| `facilities.json` | Liegenschaftsbaum (Cache, `neu_laden=True` aktualisiert) |
| `plantimages*.json` | Anlagenbilder (Cache) |
| `ems_verbrauchsstellen.json`, `ems_medien.json` | EMS-Stammdaten (Cache) |
| `inventar_*` | Inventar |

CSV-Dateien: Semikolon, UTF-8 mit BOM, deutsches Zahlenformat – direkt in Excel öffnen.
Spalte `c` bei Trendwerten: `N` normal, `E`/`S` Ersatz- bzw. Startwert (in Auswertungen ignoriert).

---

## Sicherheit

- **Nur lesend.** Jede Abfrage läuft über die Liste `READ_ONLY_GET` in `qanteon_api.py`;
  andere Pfade werden abgewiesen. Schreibende Methoden (PUT/POST/DELETE) bietet der
  Adapter nicht an. Ausnahme nur intern: Anmeldung (POST) und Abmeldung.
- **Zertifikats-Pinning.** Verbindungen nur, wenn der SHA-256-Fingerabdruck übereinstimmt.
- **Eine Sitzung.** Der Server meldet sich beim Start einmal an, meldet sich bei HTTP 401
  automatisch neu an und beim Beenden ab. Wird der Prozess hart beendet (z. B. beim
  Reconnect), bleibt die Sitzung bis zum Ablauf auf der GLT bestehen.
- **Schonend.** Seitenweise Abfragen mit Pausen; Live-Istwerte auf 200 je Lauf begrenzt.
- **Passwort** nie in Ausgaben; die INI gehört nicht in Versionsverwaltung oder Chats.

---

## Besonderheiten der GLT

Beobachtet an Qanteon 1.14 und hier berücksichtigt:

- Trendlogs speichern meist **bei Änderung** – ein seltener Wert gilt bis zum nächsten.
- Der Export liefert am Ende des Zeitraums zusätzlich den **aktuellen Wert**.
- `GET /api/trendvalues/<dpid>?mode=chart&res=N` liefert bei wenigen Werten alle, bei
  dichten Trends ca. 4·N Punkte (Min/Max erhalten) und teils den letzten Wert **vor** `from`.
- `GET /api/issues` (Meldungen) **ignoriert `offset`** – es gibt immer die neuesten; der
  Adapter vergrößert stattdessen `limit` stufenweise (bis 20 000 ≈ 5 Tage).
- Datenpunkte lassen sich **nicht nach Liegenschaft filtern**; die Zuordnung erfolgt über die
  8-stellige Gebäudenummer am Anfang des Klartexts (`bms_text`).
- EMS-Verbräuche (`/api/consumptions`, `/api/costs`) erwarten die Parameter als JSON im
  HTTP-Header **`x-kup-param`**: `{from, to, utility_id, interval, climate_corrected,
  items:[V-ID oder Liegenschafts-GUID], include_costs}`. Rechenwerte (B…) und Zähler (D…)
  werden dort abgelehnt.
- Lizenzauslastung: `GET /api/licensing/info`; Serverlast: `GET /api/sysmonitor` liefert
  die Datenpunkt-IDs der Server-Messwerte (CPU, RAM, Platte, Netz), deren Werte als Trend.

---

## Fehlersuche

| Meldung | Ursache / Abhilfe |
|---|---|
| `Noch kein Zertifikat hinterlegt` | `./1_Verbindung_testen.sh` ausführen |
| `Fingerabdruck STIMMT NICHT` | Zertifikat erneuert – oder falscher Server. Prüfen, dann neu übernehmen |
| `Kein Passwort` | `passwort` in der INI oder `QANTEON_PASSWORD` setzen |
| `HTTP 420` | Sicherheitsrichtlinie (Passwort abgelaufen) – oder Live-Lesen nicht erlaubt (Server-Datenpunkte) |
| `HTTP 421` | Zu viele Sitzungen – alte MCP-Instanzen beenden, Ablauf abwarten |
| `HTTP 400` bei Zeitprogramm | Datenpunkt ist kein Zeitprogramm |
| `Pfad nicht freigegeben` | Pfad steht nicht in `READ_ONLY_GET` (bewusst) |
| Werkzeug fehlt nach Änderung | MCP-Server neu verbinden (`/mcp` → Reconnect) |
| Sehr langsamer Export | sekündliche Trends → `aufloesung="reduziert"` bzw. `trend_diagramm` |

Protokollzeilen (`# …`) gehen auf stderr und erscheinen in den Logs des KI-Clients.

---

## Erweitern

Neue Werkzeuge als `async`-Funktion mit `@mcp.tool()` in `qanteon_mcp.py` anlegen. Die
Docstring-Beschreibung sieht der KI-Assistent – sie sollte Zweck, Parameter und
Einschränkungen nennen. Bausteine:

- `_get(path, params=None, headers=None)` – lesende Abfrage über die dauerhafte Sitzung
  (nur Pfade aus `READ_ONLY_GET`, Neuanmeldung bei 401).
- `_cli(*args)` / `_run(*args)` – Befehle von `qanteon_api.py` im Prozess ausführen.
- `_fehlertext(fn)` – führt `fn` im Thread aus und gibt `RuntimeError` als Text zurück.
- `_zeitraum(von, bis)`, `_dp_info(dpid)`, `_trend_reduziert(...)`, `_liegenschaften()`.

Neue API-Pfade nur nach Prüfung in `API-Dokumentation.html` in `READ_ONLY_GET`
aufnehmen – Vorsicht: Bei Qanteon können auch manche GET-Aufrufe Aktionen auslösen
(z. B. `/api/reinitdev`, Netzwerk-Scans).
