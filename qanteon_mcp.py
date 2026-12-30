#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.2,<2", "matplotlib>=3.7"]
# ///
"""
qanteon_mcp.py - MCP server for the Qanteon API client.

Logs in to the BMS (building management system, German: GLT) at startup (settings from
qanteon.ini, section [glt] or as given by the environment variable QANTEON_GLT) and provides
the functions of the start scripts 1_ to 20_ as MCP tools (same numbers, all read-only):

Basic functions:
   1 test_connection                  check certificate/fingerprint + server info
   2 search_datapoints                search data points or list the first page
   3 show_datapoint                   show a single data point (with trend info)
   4 query_trend                      period of the trend data + optional CSV export
   5 create_inventory                 all data points and trend logs as CSV
   6 read_live_values                 read live values from the automation stations

Further evaluations:
   7 export_trends                    trend values of several data points as one CSV
   8 trend_chart                      trend chart of 1-6 data points as PNG (default: chart mode of the BMS)
   9 show_schedule                    weekly schedule and exceptions of a time programme (BACnet schedule)
  10 read_messages                    alarms and messages of the last hours
  11 search_properties                properties/buildings (number, address, data point count), also for a dpid
  12 query_consumption                consumption (and costs) from the EMS by building/consumption point and medium

Plant images (schematics):
  13 search_plant_images              search plant images by name (label + GUID)
  14 find_plant_images_for_datapoint  find plant images that contain a data point
  15 list_plant_image_datapoints      list the data points of a plant image
  16 draw_plant_image                 redraw a plant image as SVG (optionally highlight a data point)

Overview and comparison:
  17 fault_overview                   faults grouped by building: open ones, duration, flapping messages
  18 compare_consumption              consumption of a period compared with an earlier one

Building checks:
  19 find_manual_overrides            plants, pumps and valves that are not in automatic mode (live)
  20 check_measurements               frozen or implausible sensors, meters with gaps, jumps or standstill

The session is shared by all queries. After 15 minutes without a query, the server logs out and logs
in again on the next query (environment variable QANTEON_IDLE_MINUTES, 0 = stay logged in). If the
session expires (HTTP 401), it logs in again automatically. It logs out on exit.

Password: qanteon.ini "passwort" or environment variable QANTEON_PASSWORD
(it cannot be asked for interactively in MCP mode).

German on purpose, because existing settings and evaluations depend on it: the INI keys, the CSV
columns and file names of qanteon_api.py, and the folder "ausgabe" (output).

Start:  uv run --script qanteon_mcp.py      (stdio transport)

Run a single tool without an MCP client (used by the start scripts 8_ to 20_):
        uv run --script qanteon_mcp.py call trend_chart dpids=G1390,G650 from_time=-24h
"""
import atexit
import base64
import contextlib
import functools
import inspect
import io
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import anyio  # noqa: E402  (comes with mcp)
from mcp.server.fastmcp import FastMCP  # noqa: E402

import qanteon_api as qa  # noqa: E402
import plant_image_svg as svg_renderer  # noqa: E402  (tools/plant_image_svg.py)

BMS = os.environ.get("QANTEON_GLT", qa.DEFAULT_SECTION)
_lock = threading.Lock()      # held during every query, so the idle logout never interrupts one


def _idle_minutes():
    try:
        return max(0.0, float(os.environ.get("QANTEON_IDLE_MINUTES", "15").replace(",", ".")))
    except ValueError:
        return 15.0


def _err(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- Session

class Session:
    """One shared, persistent login to the BMS."""

    def __init__(self, section):
        self.section = section
        self.api = None
        self.password = None
        self.last_used = time.monotonic()

    def _config(self):
        ini = qa.read_ini(self.section)
        host, user = ini.get("host"), ini.get("benutzer")
        if not host or not user:
            raise RuntimeError(f"host/benutzer missing in qanteon.ini, section [{self.section}]")
        fp = ini.get("fingerabdruck")
        cafile = ini.get("zertifikat")
        if cafile:
            p = Path(cafile)
            cafile = str(p if p.is_absolute() else qa.BASE_DIR / p)
        verify = (ini.get("tls_pruefung") or "ja").strip().lower() not in ("nein", "no", "0", "false")
        if verify and not fp and not cafile:
            raise RuntimeError("No certificate stored yet - run 1_test_connection.sh first "
                               "and accept the fingerprint.")
        password = (ini.get("passwort") or "").strip() or os.environ.get("QANTEON_PASSWORD")
        if not password:
            raise RuntimeError("No password: enter 'passwort' in qanteon.ini or "
                               "set the environment variable QANTEON_PASSWORD.")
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
        self.last_used = time.monotonic()

    def ensure(self):
        if self.api is None or not self.api.token:
            self.login()
        return self.api

    def relogin(self):
        _err("# Session expired - logging in again")
        self.api = None
        return self.ensure()

    def logout_if_idle(self, seconds):
        """Logs out if there was no query for `seconds`; ensure() logs in again on the next one."""
        if not _lock.acquire(blocking=False):
            return False                 # a query is running
        try:
            if not (self.api and self.api.token) or time.monotonic() - self.last_used < seconds:
                return False
            _err("# No query for some time - logging out")
            self.logout()
            self.api = None
            return True
        finally:
            _lock.release()

    def logout(self):
        if self.api and self.api.token:
            try:
                self.api.logout()
            except BaseException as e:  # never hang on exit
                _err(f"# Logout failed: {e}")


_BaseQanteon = qa.Qanteon
SESSION = Session(BMS)


class _SharedQanteon(_BaseQanteon):
    """Replacement for qa.Qanteon inside qa.main(): uses the persistent session,
    neither logs in nor out, and logs in again once on HTTP 401."""

    def login(self, user, password):
        api = SESSION.ensure()
        self.base, self.opener, self.timeout = api.base, api.opener, api.timeout
        self.token, self.session_id = api.token, api.session_id

    def logout(self):
        pass

    def request(self, method, path, params=None, body=None, extra_headers=None):
        status, payload = super().request(method, path, params, body, extra_headers)
        if status == 401:
            api = SESSION.relogin()
            self.token, self.session_id = api.token, api.session_id
            status, payload = super().request(method, path, params, body, extra_headers)
        return status, payload


def _cli(*args):
    """Runs a command of qanteon_api.py in-process and returns the text output
    (stdout + log). Errors (sys.exit) are returned as text."""
    out, log = io.StringIO(), io.StringIO()
    argv = ["qanteon_api.py", "--glt", BMS, *args]
    code = 0
    with _lock:
        old_argv, old_cls, old_getpass = sys.argv, qa.Qanteon, qa.getpass.getpass
        sys.argv, qa.Qanteon = argv, _SharedQanteon
        qa.getpass.getpass = lambda prompt="": SESSION.password or ""
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
                try:
                    if args and args[0] != "certificate":
                        SESSION.ensure()
                    qa.main()
                except SystemExit as e:
                    code = e.code
                except RuntimeError as e:
                    code = str(e)
        finally:
            SESSION.last_used = time.monotonic()
            sys.argv, qa.Qanteon, qa.getpass.getpass = old_argv, old_cls, old_getpass
    text = out.getvalue().rstrip()
    lines = [l for l in log.getvalue().splitlines() if l.strip()]
    # summarise the log lines of qanteon_api.py for the individual pages
    pages = [l for l in lines if " offset " in l and l.rstrip().endswith(" entries")]
    lines = [l for l in lines if l not in pages]
    if pages:
        lines.insert(0, f"# {len(pages)} pages retrieved")
    log_text = "\n".join(lines)
    parts = []
    if text:
        parts.append(text)
    if log_text:
        parts.append("--- Log ---\n" + log_text)
    if code not in (0, None):
        parts.append(f"ERROR: {code}")
    return "\n\n".join(parts) or "(no output)"


async def _run(*args):
    return await anyio.to_thread.run_sync(lambda: _cli(*args))


def _dpid_ok(dpid):
    return bool(qa.DPID_RE.fullmatch(dpid)) and ".." not in dpid


def _start_idle_logout():
    """Background thread for the idle logout; only for the server, not for single calls."""
    seconds = _idle_minutes() * 60
    if not seconds:
        return

    def watch():
        while True:
            time.sleep(min(30, seconds))
            try:
                SESSION.logout_if_idle(seconds)
            except Exception as e:       # the thread must survive a connection problem
                _err(f"# Idle logout failed: {e}")
    threading.Thread(target=watch, daemon=True, name="idle-logout").start()


# --------------------------------------------------------------------------- MCP

mcp = FastMCP(
    "qanteon",
    instructions=(
        "Read access to a Qanteon building management system (BMS, German: GLT; Kieback&Peter). "
        "Data point IDs start with G (e.g. G15585). Typical workflow: search_datapoints -> "
        "show_datapoint -> query_trend or read_live_values. Several data points: export_trends, "
        "chart: trend_chart, time programmes: show_schedule, alarms: read_messages, buildings/properties: search_properties, energy consumption: query_consumption. "
        "Faults by building: fault_overview, comparison of two periods: compare_consumption. "
        "Plants not in automatic mode: find_manual_overrides, defective sensors and meters: check_measurements. Result files are in the folder "
        f"{HERE / 'ausgabe'}. Time formats: 01.11.2026, 01.11.2026 06:00, -7d, -12h, now."
    ),
)


@mcp.tool()
async def test_connection() -> str:
    """Script 1: show the certificate of the BMS, compare the fingerprint with qanteon.ini
    and - if it matches - retrieve the server info (stored in ausgabe/serverinfo_<glt>.json)."""
    cert = await _run("certificate")
    if "ERROR:" in cert or "DOES NOT MATCH" in cert:
        return cert
    info = await _run("--out", f"ausgabe/serverinfo_{BMS}.json", "info")
    return f"=== Certificate ===\n{cert}\n\n=== Login and server info ===\n{info}"


@mcp.tool()
async def search_datapoints(search_term: str = "", limit: int = 100, reload: bool = False,
                            unit: str = "", building: str = "") -> str:
    """Script 2: search data points. All words of `search_term` must occur, in any order and in any field
    (case-insensitive, ä = ae; the texts in the BMS are usually German, e.g. 'Atrium Zulufttemp',
    'Wärmemenge'); "text in quotation marks" is searched as an exact phrase.
    `unit`: only this unit, e.g. 'kWh' or '°C'. `building`: only this building number, e.g. '68006841'.
    Without search term and filters: the first `limit` data points. Returns a compact list with at most
    `limit` lines (dpid | std_text | bms_text | unit); the complete result is stored as JSON in the folder
    ausgabe. The search uses the stored data point list; it is fetched from the BMS if it is missing or
    older than 7 days, or with reload=True (several minutes)."""
    n = max(1, int(limit))
    filters = [x for name, v in (("--search", search_term), ("--unit", unit), ("--building", building))
               if v.strip() for x in (f"{name}={v.strip()}",)]
    if filters:
        out = "ausgabe/search.json"
        text = await _run("--out", out, "datapoints", *filters, *(["--reload"] if reload else []))
    else:
        out = "ausgabe/datapoints_page1.json"
        text = await _run("--out", out, "datapoints", "--limit", str(n))
    if "ERROR:" in text:
        return text
    try:
        data = json.loads((HERE / out).read_text(encoding="utf-8"))
    except Exception:
        return text
    entries = qa.items_of(data) if not isinstance(data, list) else data
    lines = [f"{len(entries)} data points (complete list in {HERE / out})", "dpid | std_text | bms_text | unit"]
    for e in entries[:n]:
        if isinstance(e, dict):
            lines.append(" | ".join(str(e.get(k, "") or "") for k in ("dpid", "std_text", "bms_text", "unit")))
    if len(entries) > n:
        lines.append(f"... {len(entries) - n} more - add search words or filters, or increase limit")
    return "\n".join(lines)


@mcp.tool()
async def show_datapoint(dpid: str) -> str:
    """Script 3: show a single data point incl. trend information
    (stored in ausgabe/dp_<dpid>.json). dpid starts with G, e.g. G15585."""
    dpid = dpid.strip()
    if not _dpid_ok(dpid):
        return f"Invalid data point ID: {dpid!r}"
    return await _run("--out", f"ausgabe/dp_{dpid}.json", "dp", dpid, "--with-trend")


@mcp.tool()
async def query_trend(dpid: str, from_time: str = "", to_time: str = "now") -> str:
    """Script 4: trend or meter values of one data point.
    Step 1 always determines the period of the available trend data.
    If `from_time` is given, the values from `from_time` to `to_time` are also exported as CSV
    to ausgabe/trend_<dpid>.csv. Formats: 01.11.2026 (DD.MM.YYYY) | 01.11.2026 06:00 |
    -7d | -12h | now. A date without a time for `to_time` includes the whole day."""
    dpid = dpid.strip()
    if not _dpid_ok(dpid):
        return f"Invalid data point ID: {dpid!r}"
    sections = ["=== Period of the available trend data ===",
             await _run("--out", f"ausgabe/trend_{dpid}_bounds.json", "trend", dpid, "--mode", "bounds")]
    if from_time.strip():
        csv_path = HERE / "ausgabe" / f"trend_{dpid}.csv"
        sections += ["=== CSV export ===",
                  await _run("--out", str(csv_path), "export", dpid,
                             f"--from={from_time.strip()}", f"--to={to_time.strip() or 'now'}")]
        if csv_path.exists():
            lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
            preview = lines[:21]
            if len(lines) > 21:
                preview += ["...", *lines[-5:]]
            sections += ["=== Preview (CSV, semicolon) ===", "\n".join(preview)]
    return "\n\n".join(sections)


@mcp.tool()
async def create_inventory() -> str:
    """Script 5: inventory - all data points and trend logs of the BMS as CSV (and JSON) in the
    folder ausgabe (inventar_<glt>_<time>_*.csv). Can take seconds to minutes depending on the size
    of the installation; the query runs page by page with pauses to go easy on the BMS."""
    text = await _run("inventory")
    return f"{text}\n\nFolder: {HERE / 'ausgabe'}"


@mcp.tool()
async def read_live_values(dpids: list[str] | None = None, all_properties: bool = False) -> str:
    """Script 6: read live values from the automation stations (BACnet).
    `dpids`: list of data point IDs, e.g. ["G15585", "G22830"]. Empty = data points from
    export_list.csv or export_list.txt. At most 200 per run - every value is a live query
    to the device. `all_properties`: return all BACnet properties.
    The result is also stored as CSV in the folder ausgabe."""
    ids = [d.strip() for d in (dpids or []) if d and d.strip()]
    bad = [d for d in ids if not _dpid_ok(d)]
    if bad:
        return f"Invalid data point ID(s): {', '.join(bad)}"
    extra = ["--all-properties"] if all_properties else []
    if ids:
        return await _run("live-values", *ids, *extra)
    source_list = "export_list.csv" if (HERE / "export_list.csv").exists() else "export_list.txt"
    return await _run("live-values", "--list", str(HERE / source_list), *extra)


# --------------------------------------------------------------------------- Plant images

OUTPUT = HERE / "ausgabe"
GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
IMAGE_TIMEOUT = 180          # the BMS sometimes responds very slowly for plant images
SKIP_COMPONENTS = {"statictext", "ductend", "ducttpiece", "pipetpiece", "pipeend"}


def _get(path, params=None, headers=None, binary=False):
    """Read-only GET query via the persistent session (only paths from qa.READ_ONLY_GET,
    with binary=True only files from qa.READ_ONLY_GRAPHICS, returned as bytes).
    Logs in again once on HTTP 401. Connection error -> RuntimeError."""
    if not any(r.fullmatch(path) for r in ([qa.READ_ONLY_GRAPHICS] if binary else qa.READ_ONLY_GET)):
        raise RuntimeError(f"Path not permitted: {path}")
    if binary:
        path = urllib.parse.quote(path)
    out, log = io.StringIO(), io.StringIO()
    with _lock, contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
        try:
            api = SESSION.ensure()
            api.timeout = max(api.timeout, IMAGE_TIMEOUT)
            st, p = api.request("GET", path, params, None, headers, binary)
            if st == 401:
                api = SESSION.relogin()
                api.timeout = max(api.timeout, IMAGE_TIMEOUT)
                st, p = api.request("GET", path, params, None, headers, binary)
        except SystemExit as e:
            raise RuntimeError(str(e.code)) from None
        finally:
            SESSION.last_used = time.monotonic()
    for line in log.getvalue().splitlines():
        _err(line)
    return st, p


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _image_list(reload=False):
    file_path = OUTPUT / "plantimages.json"
    if file_path.exists() and not reload:
        return _read_json(file_path)
    st, p = _get("/api/plantimages")
    if st != 200:
        raise RuntimeError(f"Plant image list: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    source_list = qa.items_of(p) if not isinstance(p, list) else p
    _write_json(file_path, source_list)
    return source_list


def _image_datapoints(guid, reload=False):
    file_path = OUTPUT / f"plantimage_{guid}_dps.json"
    if file_path.exists() and not reload:
        d = _read_json(file_path)
        return d if isinstance(d, list) else qa.items_of(d)
    st, p = _get("/api/datapoints", {"limit": 10000, "offset": 0, "filter": f'"plantimage::{guid}"'})
    if st == 204:
        dps = []
    elif st != 200:
        raise RuntimeError(f"Data points of image {guid}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    else:
        dps = qa.items_of(p)
    _write_json(file_path, dps)
    return dps


def _image(guid, reload=False):
    file_path = OUTPUT / f"plantimage_{guid}.json"
    if file_path.exists() and not reload:
        return _read_json(file_path)
    st, p = _get(f"/api/plantimages/{guid}")
    if st != 200 or not isinstance(p, dict):
        raise RuntimeError(f"Plant image {guid}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    _write_json(file_path, p)
    return p


def _components(guid, image, reload=False):
    """Mapping component ID -> data points (one query per component with filter component::<id>)."""
    file_path = OUTPUT / f"plantimage_{guid}_components.json"
    if file_path.exists() and not reload:
        return _read_json(file_path)
    res = {}
    for c in image.get("components", []):
        if c.get("type") in SKIP_COMPONENTS:
            continue
        st, p = _get("/api/datapoints", {"limit": 1000, "offset": 0, "filter": f'"component::{c["id"]}"'})
        res[c["id"]] = ([{k: e.get(k) for k in ("dpid", "bms_text", "unit", "dp_type")} for e in qa.items_of(p)]
                        if st == 200 else [])
        time.sleep(qa.PAGE_PAUSE_S)
    _write_json(file_path, res)
    return res


def _image_type(data):
    """MIME type according to the content; None if it is not a known image format."""
    for start, mime in ((b"\x89PNG", "png"), (b"\xff\xd8", "jpeg"), (b"GIF8", "gif"), (b"BM", "bmp")):
        if data.startswith(start):
            return "image/" + mime
    return "image/svg+xml" if b"<svg" in data[:2000] else None


def _data_uri(data):
    """Image file as data URI; BMP becomes PNG (smaller, and not every SVG program can display BMP)."""
    mime = _image_type(data)
    if mime == "image/bmp":
        try:
            from PIL import Image       # comes with matplotlib
            buffer = io.BytesIO()
            Image.open(io.BytesIO(data)).convert("RGB").save(buffer, "PNG", optimize=True)
            data, mime = buffer.getvalue(), "image/png"
        except (ImportError, OSError, ValueError):
            pass
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _graphics(image, reload=False):
    """Embedded graphics of a plant image: ({path: data URI}, [paths that could not be loaded]).
    The files are cached in ausgabe/graphics."""
    paths = {(image.get("background", {}).get("image") or {}).get("path")}
    paths |= {c.get("path") for c in image.get("canvas", []) if c.get("type") == "image"}
    found, missing = {}, []
    for path in sorted(p for p in paths if p):
        if not qa.READ_ONLY_GRAPHICS.fullmatch(path):
            missing.append(path)
            continue
        file_path = OUTPUT / "graphics" / path.rsplit("/", 1)[1]
        if file_path.exists() and not reload:
            data = file_path.read_bytes()
        else:
            st, data = _get(path, binary=True)
            if st != 200 or not _image_type(data):
                missing.append(path)
                continue
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(data)
        found[path] = _data_uri(data)
    return found, missing


def _check_guid(guid):
    guid = (guid or "").strip()
    if not GUID_RE.fullmatch(guid):
        raise RuntimeError(f"Invalid GUID: {guid!r} (e.g. 9190bde4-86fe-4337-a75d-95a72b590c8f)")
    return guid


def _error_text(fn):
    """Runs fn in a thread and returns a RuntimeError as text."""
    async def wrapper():
        try:
            return await anyio.to_thread.run_sync(fn)
        except RuntimeError as e:
            return f"ERROR: {e}"
    return wrapper()


@mcp.tool()
async def search_plant_images(search_term: str = "", reload: bool = False) -> str:
    """Search the plant images (schematics) of the BMS by label (case-insensitive).
    Returns label and GUID. The image list is cached in
    ausgabe/plantimages.json; reload=True fetches it again from the BMS."""
    def run():
        source_list = _image_list(reload)
        s = search_term.strip().lower()
        matches = [b for b in source_list if s in str(b.get("label", "")).lower()] if s else source_list
        lines = [f"{len(matches)} of {len(source_list)} plant images" + (f" with '{search_term}'" if s else ""),
                  "Label | GUID"]
        lines += [f'{b.get("label")} | {b.get("guid")}' for b in matches[:300]]
        if len(matches) > 300:
            lines.append(f"... {len(matches) - 300} more - narrow down the search term")
        return "\n".join(lines)
    return await _error_text(run)


@mcp.tool()
async def find_plant_images_for_datapoint(dpid: str, search_terms: list[str] | None = None,
                                      max_images: int = 60) -> str:
    """Finds plant images that contain the data point `dpid`.
    The API has no direct reverse search; therefore only candidate images are checked whose
    label contains one of the `search_terms` (e.g. ["LU010", "Atrium"]).
    Without search_terms they are derived from the plain text of the data point
    (plant codes such as LU010, HZ110 and words such as 'Atrium'). Every candidate check
    is a query to the BMS; at most `max_images` per call."""
    def run():
        d = dpid.strip()
        if not _dpid_ok(d):
            raise RuntimeError(f"Invalid data point ID: {d!r}")
        terms = [b.strip() for b in (search_terms or []) if b and b.strip()]
        derived = False
        if not terms:
            st, p = _get("/api/datapoints/" + d)
            if st != 200 or not isinstance(p, dict):
                raise RuntimeError(f"Data point {d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
            text = " ".join(str(p.get(k) or "") for k in ("bms_text", "bms_add_text", "std_text"))
            terms = sorted(set(re.findall(r"[A-Z]{2}\d{3}", text)))
            terms += [w for w in re.findall(r"[A-Za-zÄÖÜäöüß]{5,}", text)
                         if w.lower() not in {"temp", "zuluft", "fortluft", "abluft"} and not w.isupper()][:3]
            derived = True
        if not terms:
            raise RuntimeError("No search terms can be derived - please specify 'search_terms', e.g. ['LU010'].")
        source_list = _image_list()
        candidates = [b for b in source_list if any(x.lower() in str(b.get("label", "")).lower() for x in terms)]
        notes = ""
        if len(candidates) > max_images:
            notes = f"\nNote: {len(candidates)} candidates, only the first {max_images} checked - narrow down the search terms."
            candidates = candidates[:max_images]
        matches = []
        for b in candidates:
            dps = _image_datapoints(b["guid"])
            if any(isinstance(e, dict) and e.get("dpid") == d for e in dps):
                matches.append(b)
            time.sleep(qa.PAGE_PAUSE_S)
        lines = [f"Search terms{' (derived)' if derived else ''}: {', '.join(terms)}",
                  f"{len(candidates)} candidate images checked, {len(matches)} contain {d}:"]
        lines += [f'  {b.get("label")} | {b.get("guid")}' for b in matches]
        lines.append("Note: images with other labels were not checked." + notes)
        return "\n".join(lines)
    return await _error_text(run)


@mcp.tool()
async def list_plant_image_datapoints(guid: str, reload: bool = False) -> str:
    """Lists the data points of a plant image (dpid | type | unit | plain text).
    Cached in ausgabe/plantimage_<guid>_dps.json."""
    def run():
        g = _check_guid(guid)
        dps = [e for e in _image_datapoints(g, reload) if isinstance(e, dict)]
        label = next((b.get("label") for b in _image_list() if b.get("guid") == g), "?")
        lines = [f"Plant image '{label}' ({g}): {len(dps)} data points", "dpid | type | unit | plain text"]
        lines += [" | ".join(str(e.get(k) or "") for k in ("dpid", "dp_type", "unit", "bms_text")) for e in dps]
        return "\n".join(lines)
    return await _error_text(run)


@mcp.tool()
async def draw_plant_image(guid: str, highlight_dpid: str = "", reload: bool = False) -> str:
    """Redraws a plant image as SVG (ausgabe/PlantImage_<name>.svg): background graphics
    (e.g. floor plans), drawing area, ducts, pipes, texts and components with their data point IDs (tooltip with plain text).
    Optionally, the component of `highlight_dpid` is highlighted in red.
    The first time, the data point mapping is queried for each component (often 30-60 queries,
    several minutes if the BMS is slow); after that it comes from the cache.
    Component symbols are simplified because the API does not provide the original symbols."""
    def run():
        g = _check_guid(guid)
        mark = highlight_dpid.strip() or None
        if mark and not _dpid_ok(mark):
            raise RuntimeError(f"Invalid data point ID: {mark!r}")
        image = _image(g, reload)
        comps = _components(g, image, reload)
        dps = {e["dpid"]: e for e in _image_datapoints(g, reload) if isinstance(e, dict) and "dpid" in e}
        label = next((b.get("label") for b in _image_list() if b.get("guid") == g), g)
        title = f"Plant image {label}" + (f" – highlighted: {mark}" if mark else "")
        graphics, missing = _graphics(image, reload)
        svg, marked = svg_renderer.render(image, comps, dps, mark, title, graphics)
        name = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_-]+", "_", str(label)).strip("_") or g
        out = OUTPUT / f"PlantImage_{name}{'_' + mark if mark else ''}.svg"
        out.write_text(svg, encoding="utf-8")
        mapped = sum(1 for v in comps.values() if isinstance(v, list) and v)
        text = [f"SVG saved: {out}",
                f"Image '{label}': {image.get('width')}x{image.get('height')} px, {len(image.get('components', []))} components, "
                f"{mapped} with data points, {len(dps)} data points in the image."]
        if missing:
            text.append("Graphics not available, placeholder drawn: " + ", ".join(missing))
        unknown = svg_renderer.unknown_types(image)
        if unknown:
            text.append("NOT DRAWN, symbol unknown: " + ", ".join(f"{k} ({n})" for k, n in sorted(unknown.items())))
        if mark:
            text.append(f"Highlighted: {mark} = component {marked['type']} {marked['id']} at "
                        f"({marked['posX']}, {marked['posY']})" if marked
                        else f"{mark} is not assigned to any component of this image - nothing highlighted.")
        return "\n".join(text)
    return await _error_text(run)


# --------------------------------------------------------------------------- Export, chart, time programme, messages

import csv  # noqa: E402
import datetime as dt  # noqa: E402

MAX_CHART = 6
# validated categorical colours (fixed order, never cycled)
COLOURS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
OPERATING_REASONS = {"TO_OPERATION", "TO_IDLE", "TO_NORMAL", "ACKNOWLEDGED"}
MESSAGE_LIMITS = (500, 2000, 10000)      # the BMS rejects more than 10000 (HTTP 420)


def _stamp():
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def _check_ids(dpids):
    ids = list(dict.fromkeys(d.strip() for d in (dpids or []) if d and d.strip()))
    bad = [d for d in ids if not _dpid_ok(d)]
    if bad:
        raise RuntimeError(f"Invalid data point ID(s): {', '.join(bad)}")
    return ids


def _number(s):
    try:
        return float(str(s).replace(",", "."))
    except ValueError:
        return None


def _csv_series(node_path):
    """Export CSV -> {dpid: {"text", "t": [datetime], "v": [float]}}; substitute/start values (c=E/S) are dropped."""
    series = {}
    with open(node_path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            if r.get("c") in ("E", "S"):
                continue
            v = _number(r.get("wert", ""))
            if v is None:
                continue
            e = series.setdefault(r["dpid"], {"text": (r.get("bms_text") or "").strip(), "t": [], "v": []})
            e["t"].append(dt.datetime.fromtimestamp(int(r["zeitstempel_ms"]) / 1000))
            e["v"].append(v)
    return series


def _de(x, digits=3):
    return f"{x:.{digits}g}".replace(".", ",")


def _key_figures(series):
    lines = ["dpid | values | first | last | min | max | plain text"]
    for d, e in series.items():
        v = e["v"]
        lines.append(f"{d} | {len(v)} | {_de(v[0], 4)} ({e['t'][0]:%d.%m. %H:%M}) | {_de(v[-1], 4)} ({e['t'][-1]:%d.%m. %H:%M}) | "
                      f"{_de(min(v), 4)} | {_de(max(v), 4)} | {e['text']}")
    return "\n".join(lines)


def _export(ids, from_time, to_time, source_list=None, name=None):
    """Trend export via qanteon_api.py (full resolution); returns (text, path)."""
    out = OUTPUT / (name or f"export_{BMS}_{_stamp()}.csv")
    args = ["--out", str(out), "export", *ids]
    if source_list:
        args += ["--list", source_list]
    args += [f"--from={from_time.strip()}", f"--to={(to_time or 'now').strip()}"]
    return _cli(*args), out


# ---- reduced resolution (GET /api/trendvalues/<dpid>?mode=chart&res=N)
# If there are few values, the BMS returns all of them; for dense trends (e.g. every second) about
# 4*res points per period, with peaks (min/max) preserved. One query per data point.
REDUCED_RES = 1000
DENSE_FROM = 1500            # from this many points: band (min-max) + mean instead of a step curve
MAX_REDUCED = 200
RESOLUTION_ALIASES = {"voll": "full", "reduziert": "reduced"}   # German values still accepted
LEAD_MS = 7 * 24 * 3600_000


def _period(from_time, to_time):
    try:
        t0 = qa.parse_time(from_time.strip())
        t1 = qa.parse_time((to_time or "now").strip(), end=True)
    except SystemExit as e:
        raise RuntimeError(str(e.code)) from None
    except ValueError as e:
        raise RuntimeError(str(e)) from None
    if t0 >= t1:
        raise RuntimeError("'from_time' is not before 'to_time'.")
    return t0, t1


def _dp_info(d):
    st, p = _get("/api/datapoints/" + d)
    if st == 200 and isinstance(p, dict):
        return str(p.get("bms_text") or "").strip(), str(p.get("unit") or "").strip()
    return "", ""


def _trend_reduced(d, t0, t1, res=REDUCED_RES):
    """[(ms, value, c)] in the chart mode of the BMS; substitute/start values (E/S) and non-numbers are dropped."""
    st, p = _get(f"/api/trendvalues/{d}", {"mode": "chart", "from": int(t0), "to": int(t1), "res": int(res)})
    if st == 204:
        return []
    if st != 200:
        raise RuntimeError(f"{d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    values = []
    for e in qa.trend_entries(p)[0]:
        if not isinstance(e, dict) or e.get("c") in ("E", "S"):
            continue
        v = _number(e.get("v", ""))
        if v is not None and e.get("t") is not None:
            values.append((int(e["t"]), v, e.get("c", "")))
    values.sort()
    return values


def _reduced_series(ids, t0, t1, out, with_lead=True):
    """Fetches the series in reduced resolution, writes them as CSV to `out` and returns
    (series in the format of _csv_reihen, list of errors)."""
    series, errors, lines = {}, [], []
    for d in ids:
        try:
            text, _ = _dp_info(d)
            values = _trend_reduced(d, t0, t1)
            # in chart mode, the BMS sometimes includes the last value before 'from_time'
            before = [w for w in values if w[0] < t0]
            values = [w for w in values if t0 <= w[0] <= t1]
            if with_lead and (not values or values[0][0] > t0):
                if not before:
                    before = _trend_reduced(d, t0 - LEAD_MS, t0 - 1, res=20)
                if before:
                    values.insert(0, (t0, before[-1][1], "lead-in"))
        except RuntimeError as e:
            errors.append(str(e))
            continue
        for ms, v, c in values:
            lines.append([d, text, dt.datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y %H:%M:%S"),
                           ms, qa.num_de(v), c])
        if values:
            series[d] = {"text": text, "t": [dt.datetime.fromtimestamp(w[0] / 1000) for w in values],
                         "v": [w[1] for w in values]}
        time.sleep(qa.PAGE_PAUSE_S)
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = qa.CsvWriter(fh)
        # same column names as the full export of qanteon_api.py
        w.writerow(["dpid", "bms_text", "zeit", "zeitstempel_ms", "wert", "c"])
        w.writerows(lines)
    return series, errors


@mcp.tool()
async def export_trends(dpids: list[str] | None = None, from_time: str = "-24h", to_time: str = "now",
                       source_list: str = "", resolution: str = "full") -> str:
    """Script 7: export trend values of SEVERAL data points to one common CSV
    (ausgabe/export_<glt>_<time>.csv, semicolon, German number format).
    `dpids`: e.g. ["G1390", "G1702"]; alternatively/additionally `source_list`: file in the project folder
    with one dpid per line or a CSV with a dpid column (e.g. an inventory).
    `resolution`: "full" (default, every stored value) or "reduced" (chart
    mode of the BMS: complete if there are few values, approx. 4000 points per data point with peaks
    preserved for dense trends - use it for values recorded every second such as the server load
    G57041 ff., otherwise there will be hundreds of thousands of values and many queries; at most
    200 data points). Time formats as for query_trend. Returns count, first/last value, min and max
    per data point. Substitute values (column c = E or S) are included in the CSV at full resolution,
    but not in the overview."""
    def run():
        ids = _check_ids(dpids)
        lp = None
        if source_list.strip():
            p = Path(source_list.strip())
            p = (p if p.is_absolute() else HERE / p).resolve()
            if HERE not in p.parents or not p.is_file():
                raise RuntimeError(f"List not found or outside the project folder: {p}")
            lp = str(p)
        if not ids and not lp:
            raise RuntimeError("No data points: specify 'dpids' or 'source_list'.")
        mode = RESOLUTION_ALIASES.get((resolution or "full").strip().lower(), (resolution or "full").strip().lower())
        if mode not in ("full", "reduced"):
            raise RuntimeError("resolution must be 'full' or 'reduced'.")
        if mode == "reduced":
            if lp:
                ids = list(dict.fromkeys(ids + _check_ids([d for d, _ in qa.read_dp_list(lp)])))
            if len(ids) > MAX_REDUCED:
                raise RuntimeError(f"{len(ids)} data points - at most {MAX_REDUCED} with reduced resolution.")
            t0, t1 = _period(from_time, to_time)
            out = OUTPUT / f"export_{BMS}_{_stamp()}_reduced.csv"
            series, errors = _reduced_series(ids, t0, t1, out, with_lead=False)
            text = (f"Period: {qa.fmt_local(t0)} to {qa.fmt_local(t1)}, {len(ids)} data point(s), "
                    f"reduced resolution (chart mode of the BMS): "
                    f"{sum(len(e['v']) for e in series.values())} values -> {out}")
            if errors:
                text += "\nNot exported: " + "; ".join(errors)
        else:
            text, out = _export(ids, from_time, to_time, lp)
            if not out.exists():
                return text
            series = _csv_series(out)
        overview = _key_figures(series) if series else "(no valid numerical values)"
        if len(series) > 100:
            overview = "\n".join(overview.splitlines()[:101]) + f"\n... {len(series) - 100} more, see CSV"
        return f"{text}\n\n=== Overview ===\n{overview}\n\nCSV: {out}"
    return await _error_text(run)


@mcp.tool()
async def trend_chart(dpids: list[str], from_time: str = "-24h", to_time: str = "now", title: str = "",
                         resolution: str = "auto") -> str:
    """Trend chart of 1-6 data points as PNG (ausgabe/Trend_<dpids>_<time>.png)
    plus CSV of the values shown. Data points with different units each get their own subplot
    with a common time axis (never two y-axes). For a single data point, min, max and the
    current value are labelled. Time formats as for query_trend. `title` = chart title.
    `resolution`: "auto" (default) uses the chart mode of the BMS - one fast query per
    data point, complete if there are few values, reduced with peaks preserved for dense trends;
    "full" fetches every stored value (very slow for trends recorded every second).
    Infrequent values (stored on change) are drawn as a step curve, dense series
    (more than 1500 points) as a band between minimum and maximum with a mean line.
    The value at the start of the period is added by looking back up to 7 days."""
    def run():
        ids = _check_ids(dpids)
        if not ids:
            raise RuntimeError("Specify at least one data point.")
        if len(ids) > MAX_CHART:
            raise RuntimeError(f"At most {MAX_CHART} data points per chart (otherwise illegible).")
        mode = RESOLUTION_ALIASES.get((resolution or "auto").strip().lower(), (resolution or "auto").strip().lower())
        if mode not in ("auto", "full"):
            raise RuntimeError("resolution must be 'auto' or 'full'.")
        t0, t1 = _period(from_time, to_time)
        stamp = _stamp()
        start = dt.datetime.fromtimestamp(t0 / 1000)
        out = OUTPUT / f"Trend_{'_'.join(ids)}_{stamp}.csv"
        text = ""
        if mode == "auto":
            series, errors = _reduced_series(ids, t0, t1, out)
            if errors:
                text = "Errors: " + "; ".join(errors)
        else:
            # Trend logs only store on change: start 7 days earlier so that the value
            # valid at the start of the period is known.
            raw_from = dt.datetime.fromtimestamp((t0 - LEAD_MS) / 1000).strftime("%d.%m.%Y %H:%M")
            text, raw = _export(ids, raw_from, to_time, name=f"_raw_Trend_{stamp}.csv")
            if not raw.exists():
                return text
            with open(raw, encoding="utf-8-sig", newline="") as fi, \
                    open(out, "w", encoding="utf-8-sig", newline="") as fo:
                r = csv.reader(fi, delimiter=";")
                w = qa.CsvWriter(fo)
                header = next(r, None)
                if header:
                    w.writerow(header)
                    i_ms = header.index("zeitstempel_ms")
                    w.writerows(z for z in r if len(z) > i_ms and z[i_ms].isdigit() and int(z[i_ms]) >= t0)
            series = {}
            for d, e in _csv_series(raw).items():
                before = [i for i, t in enumerate(e["t"]) if t < start]
                if before:
                    k = before[-1]
                    e["t"] = [start] + e["t"][k + 1:]
                    e["v"] = e["v"][k:k + 1] + e["v"][k + 1:]
                if e["t"]:
                    series[d] = e
            raw.unlink(missing_ok=True)
            text = text.replace(str(raw), str(out))
        if not series:
            return f"{text}\n\nNo numerical values to display in this period.".strip()
        units = {d: _dp_info(d)[1] for d in ids if d in series}
        end_time = min(dt.datetime.fromtimestamp(t1 / 1000), dt.datetime.now())

        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.dates as md
        import matplotlib.pyplot as plt
        import matplotlib.ticker  # noqa: F401

        colour = {d: COLOURS[i] for i, d in enumerate(ids)}
        groups = {}
        for d in ids:
            if d in series:
                groups.setdefault(units[d], []).append(d)
        fig, axes = plt.subplots(len(groups), 1, sharex=True, squeeze=False,
                                   figsize=(11, 1.2 + 3.3 * len(groups)), dpi=130)
        dense = []
        for ax, (unit, ds) in zip(axes[:, 0], groups.items()):
            for d in ds:
                e = series[d]
                t, v = list(e["t"]), list(e["v"])
                name = f"{d} {e['text']}"[:70]
                if len(v) > DENSE_FROM:
                    dense.append(d)
                    n = 400
                    bin_width = (end_time - start) / n
                    bins = {}
                    for ti, vi in zip(t, v):
                        k = min(n - 1, max(0, int((ti - start) / bin_width)))
                        bins.setdefault(k, []).append(vi)
                    keys = sorted(bins)
                    tm = [start + bin_width * (k + 0.5) for k in keys]
                    ax.fill_between(tm, [min(bins[k]) for k in keys], [max(bins[k]) for k in keys],
                                    color=colour[d], alpha=0.2, lw=0)
                    ax.plot(tm, [sum(bins[k]) / len(bins[k]) for k in keys], color=colour[d], lw=1.5, label=name)
                else:
                    if t[-1] < end_time:
                        t.append(end_time)
                        v.append(v[-1])
                    ax.step(t, v, where="post", color=colour[d], lw=2, label=name)
            if len(ds) == 1:
                e = series[ds[0]]
                v, t = e["v"], e["t"]
                i_max, i_min = v.index(max(v)), v.index(min(v))
                for i in {i_max, i_min}:
                    ax.plot([t[i]], [v[i]], "o", ms=8, color=colour[ds[0]], mec="white", mew=2)
                span = (end_time - start).total_seconds() or 1

                def align(i):                # labels near the edge must not cover the axis
                    x = (t[i] - start).total_seconds() / span
                    return "left" if x < 0.12 else "right" if x > 0.88 else "center"
                ax.annotate(f"max {_de(v[i_max])} {unit} ({t[i_max]:%d.%m. %H:%M})", (t[i_max], v[i_max]),
                            xytext=(0, 9), textcoords="offset points", ha=align(i_max), fontsize=9, color="#191919")
                if i_min != i_max:
                    ax.annotate(f"min {_de(v[i_min])} {unit} ({t[i_min]:%d.%m. %H:%M})", (t[i_min], v[i_min]),
                                xytext=(0, -16), textcoords="offset points", ha=align(i_min), fontsize=9, color="#191919")
                ax.set_title(f"{ds[0]} {e['text']}  –  current {_de(v[-1])} {unit}", loc="left",
                             fontsize=10, color="#191919")
                lo, hi = min(v), max(v)
                margin = (hi - lo) * 0.15 or 1
                ax.set_ylim(lo - margin, hi + margin)
            else:
                ax.legend(loc="upper left", bbox_to_anchor=(0, 1.16), ncol=2, frameon=False, fontsize=8.5)
            ax.set_ylabel(unit or "Value", color="#666666")
            ax.grid(axis="y", color="#e5e5e5", lw=0.8)
            for s in ("top", "right"):
                ax.spines[s].set_visible(False)
            ax.tick_params(colors="#666666")
        ax = axes[-1, 0]
        ax.set_xlim(start, end_time)
        ax.xaxis.set_major_locator(md.AutoDateLocator(minticks=5, maxticks=10))
        ax.xaxis.set_major_formatter(md.DateFormatter("%d.%m.\n%H:%M"))
        for a in axes[:, 0]:
            a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda y, _: f"{y:g}".replace(".", ",")))
        fig.suptitle(title.strip() or f"Trend {start:%d.%m.%Y %H:%M} – {end_time:%d.%m.%Y %H:%M}",
                     x=0.01, ha="left", fontsize=11.5, color="#191919")
        if dense:
            fig.text(0.01, 0.005, "Dense series: line = mean, light area = minimum to maximum per time segment."
                     + (" Values reduced (chart mode of the BMS, peaks preserved)." if mode == "auto" else ""),
                     fontsize=7.5, color="#666666")
            fig.tight_layout(rect=(0, 0.02, 1, 1))
        else:
            fig.tight_layout()
        png = OUTPUT / f"Trend_{'_'.join(ids)}_{stamp}.png"
        fig.savefig(png)
        plt.close(fig)
        missing = [d for d in ids if d not in series]
        sections = [f"PNG: {png}", f"CSV: {out}",
                 f"Resolution: {'chart mode of the BMS (reduced for dense trends)' if mode == 'auto' else 'full'}",
                 _key_figures(series)]
        if text and mode == "auto":
            sections.append(text)
        if missing:
            sections.append("No values in this period: " + ", ".join(missing))
        return "\n\n".join(sections)
    return await _error_text(run)


def _bac_date(d):
    if not isinstance(d, dict):
        return str(d)
    day = "*" if d.get("dd", 255) == 255 else f"{d['dd']:02d}"
    mon = "*" if d.get("mm", 255) == 255 else f"{d['mm']:02d}"
    this_year = "*" if d.get("yy", 255) == 255 else str(1900 + d["yy"])
    weekday_no = d.get("day_of_week", 255)
    s = f"{day}.{mon}.{this_year}"
    if weekday_no not in (255, None) and 1 <= weekday_no <= 7:
        s = f"{WEEKDAYS[weekday_no - 1]} {s}"
    return s


def _bac_time(tv):
    ts = tv.get("ts", {})
    val = tv.get("val", {})
    hh, mm = ts.get("hh", 0), ts.get("mm", 0)
    time_text = "--:--" if hh == 255 else f"{hh:02d}:{mm:02d}"
    value_text = val.get("val_string", "") if val.get("val_type") != "NULL" else "NULL (release)"
    return f"{time_text} → {value_text}"


def _exception_period(per):
    ce = per.get("calendar_entry") if isinstance(per, dict) else None
    if not isinstance(ce, dict):
        return json.dumps(per, ensure_ascii=False), None
    if "date" in ce:
        return _bac_date(ce["date"]), ce["date"].get("yy", 255)
    if "date_range" in ce:
        a, b = ce["date_range"].get("start", {}), ce["date_range"].get("end", {})
        return f"{_bac_date(a)} – {_bac_date(b)}", b.get("yy", 255)
    if "week_n_day" in ce:
        return "Week/day " + json.dumps(ce["week_n_day"], ensure_ascii=False), None
    return json.dumps(ce, ensure_ascii=False), None


@mcp.tool()
async def show_schedule(dpid: str) -> str:
    """Shows the time programme (BACnet schedule) of a data point in readable form: weekly schedule
    Mon-Sun with switching times and values, exceptions (public holidays, vacation periods; expired ones
    are marked), default value, current value, write priority and the objects the programme writes to.
    Read-only (GET /api/values). Raw data in ausgabe/schedule_<dpid>.json."""
    def run():
        d = dpid.strip()
        if not _dpid_ok(d):
            raise RuntimeError(f"Invalid data point ID: {d!r}")
        st, p = _get("/api/values", {"filter": f'"dpid::{d}"'})
        if st == 400:
            return f"{d}: not a time programme, or not readable as one by the BMS (HTTP 400)."
        if st != 200 or not isinstance(p, dict):
            raise RuntimeError(f"{d}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
        s = p.get("bac_schedule")
        if not isinstance(s, dict):
            return f"{d} is not a time programme (response contains: {', '.join(p)})."
        _write_json(OUTPUT / f"schedule_{d}.json", p)
        st2, dp = _get("/api/datapoints/" + d)
        text = (dp.get("bms_text") or "").strip() if st2 == 200 and isinstance(dp, dict) else ""

        def value_text(k):
            x = (s.get(k) or {}).get("data")
            return x.get("val_string") if isinstance(x, dict) and "val_string" in x else x

        z = [f"Time programme {d} {text}".rstrip(),
             f"Current value: {value_text('present_value')} | Default value: {value_text('schedule_default')} | "
             f"Write priority: {value_text('priority_for_writing')} | Reliability: {value_text('reliability')} | "
             f"Out of service: {value_text('out_of_service')}"]
        ep = (s.get("effective_period") or {}).get("data") or {}
        if ep:
            z.append(f"Valid: {_bac_date(ep.get('start'))} – {_bac_date(ep.get('end'))}")
        z += ["", "Weekly schedule:"]
        week = (s.get("weekly_schedule") or {}).get("data") or []
        for i, day in enumerate(week[:7]):
            z.append(f"  {WEEKDAYS[i]}: " + (", ".join(_bac_time(tv) for tv in day) if day else "(no switching times)"))
        exceptions = (s.get("exception_schedule") or {}).get("data") or []
        z += ["", f"Exceptions ({len(exceptions)}):"]
        this_year = dt.date.today().year - 1900
        for e in exceptions:
            per, end_yy = _exception_period(e.get("period"))
            expired = "  [expired]" if isinstance(end_yy, int) and end_yy != 255 and end_yy < this_year else ""
            times = ", ".join(_bac_time(tv) for tv in e.get("timevalues") or [])
            z.append(f"  {per} (prio {e.get('event_priority')}): {times}{expired}")
        refs = (s.get("list_of_references") or {}).get("data") or []
        if refs:
            z += ["", "Writes to: " + "; ".join(
                f"device {r.get('deviceinstance')}, object {r.get('objecttyp')}:{r.get('objectinstance')}, "
                f"property {r.get('propertyid')}" for r in refs)]
        return "\n".join(z)
    return await _error_text(run)


def _local(iso):
    if not iso:
        return ""
    try:
        return dt.datetime.fromisoformat(iso).astimezone().strftime("%d.%m. %H:%M")
    except ValueError:
        return iso


def _created(message):
    return dt.datetime.fromisoformat(message["created"])


def _reasons(message):
    return {e.get("reason") for e in message.get("events", []) if e.get("type") != "USER"}


def _is_alarm(message):
    return bool(_reasons(message) - OPERATING_REASONS)


def _fetch_messages(cutoff, dpid=""):
    """Messages created since `cutoff` -> (messages, total number, period complete?, number read).
    The BMS ignores 'offset' for /api/issues (always returns the latest ones) - therefore increase
    the limit step by step until the oldest message is before the time limit."""
    messages, total, complete = [], None, False
    for limit in MESSAGE_LIMITS:
        params = {"limit": limit, "offset": 0}
        if dpid:
            params["filter"] = f'"dpid::{dpid}"'
        st, p = _get("/api/issues", params)
        if st == 204:
            messages, complete = [], True
            break
        if st != 200 or not isinstance(p, dict):
            raise RuntimeError(f"Messages: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
        total = p.get("filtered_issue_count", total)
        messages = p.get("issues") or []
        if len(messages) < limit or _created(messages[-1]) < cutoff:
            complete = True
            break
        time.sleep(qa.PAGE_PAUSE_S)
    return [m for m in messages if _created(m) >= cutoff], total, complete, len(messages)


@mcp.tool()
async def read_messages(hours: float = 24, alarms_only: bool = True, open_only: bool = False,
                          dpid: str = "", max_entries: int = 200) -> str:
    """Alarms and messages of the BMS (GET /api/issues, read-only) of the last `hours` hours.
    alarms_only=True hides pure operating messages (on/off: TO_OPERATION/TO_IDLE/TO_NORMAL)
    and only shows messages with an alarm/fault reason (e.g. TO_ALARM, TO_FAULT).
    open_only=True only shows messages that have not ended yet. `dpid` limits the result to one data point,
    `max_entries` the number of lines. Returns statistics by reason and the list (latest first); complete
    data as JSON in ausgabe/messages_<time>.json. At most the latest 10000 messages are read (about 5 days)."""
    def run():
        d = dpid.strip()
        if d and not _dpid_ok(d):
            raise RuntimeError(f"Invalid data point ID: {d!r}")
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=max(0.1, float(hours)))
        in_window, total, complete, n_read = _fetch_messages(cutoff, d)
        statistics = {}
        for i in in_window:
            for g in _reasons(i):
                statistics[g] = statistics.get(g, 0) + 1
        selection = [i for i in in_window if (not alarms_only or _is_alarm(i)) and (not open_only or not i.get("closed"))]
        _write_json(OUTPUT / f"messages_{_stamp()}.json", selection)
        z = [f"Messages since {cutoff.astimezone():%d.%m.%Y %H:%M}" + (f" for {d}" if d else "") +
             f": {len(in_window)} (with alarm reason: {sum(map(_is_alarm, in_window))}, "
             f"open: {sum(1 for i in in_window if not i.get('closed'))})",
             "By reason: " + ", ".join(f"{g} {n}" for g, n in sorted(statistics.items(), key=lambda x: -x[1]))]
        if not complete:
            z.append(f"NOTE: only the latest {n_read} of {total} messages were read - the period is not complete.")
        z += ["", f"{len(selection)} shown" + (" (alarms only)" if alarms_only else "") + (" (open only)" if open_only else ""),
              "Start | End | dpid | Plain text | Reason/value/prio | Acknowledged"]
        for i in selection[:max(1, int(max_entries))]:
            ev = [e for e in i.get("events", []) if e.get("type") != "USER"]
            first = ev[-1] if ev else {}
            ack = next((f"{e.get('username', '?')} {_local(e.get('created'))}" for e in i.get("events", [])
                          if e.get("reason") == "ACKNOWLEDGED"), "")
            reason_text = ", ".join(dict.fromkeys(f"{e.get('reason')}"
                                            f"{'/' + str(e['text']) if e.get('text') else ''}"
                                            f"={e.get('value', '')}/P{e.get('priority', '')}" for e in reversed(ev)))
            z.append(f"{_local(i.get('created'))} | {_local(i.get('closed')) or 'OPEN'} | {i.get('dpid')} | "
                     f"{(i.get('bms_text') or '').strip()} | {reason_text or first.get('reason', '')} | {ack}")
        if len(selection) > max_entries:
            z.append(f"... {len(selection) - max_entries} more, see JSON")
        return "\n".join(z)
    return await _error_text(run)


# --------------------------------------------------------------------------- Properties and buildings

FAC_TYPES = {"PROJECT": "Project", "PROPERTY": "Property", "BUILDING": "Building",
           "BUILDING_PART": "Building part", "ROOM": "Room", "UNKNOWN": "Folder"}
BUILDING_NO_RE = re.compile(r"\b(\d{8})\b")


def _properties(reload=False):
    """Property tree as a flat list [(depth, node, path)]; cached in ausgabe/facilities.json."""
    file_path = OUTPUT / "facilities.json"
    if file_path.exists() and not reload:
        tree = _read_json(file_path)
    else:
        st, tree = _get("/api/facilities")
        if st != 200 or not isinstance(tree, dict):
            raise RuntimeError(f"Properties: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
        _write_json(file_path, tree)
    nodes = []

    def walk(n, node_path, depth):
        nodes.append((depth, n, node_path))
        for c in n.get("children") or []:
            walk(c, node_path + [str(n.get("label", "")).strip()], depth + 1)
    walk(tree, [], 0)
    return nodes


def _inventory_file():
    files = sorted(OUTPUT.glob("inventar_*_datenpunkte.csv"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def _dp_per_building(numbers):
    """Counts data points per building number (the plain text starts with the number) from the latest inventory.
    -> (file, {no: {"total", "trend", "codes": {plant code: count}}})"""
    file_path = _inventory_file()
    if not file_path or not numbers:
        return file_path, {}
    res = {nr: {"total": 0, "trend": 0, "codes": {}} for nr in numbers}
    with open(file_path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            t = (r.get("bms_text") or "").strip()
            e = res.get(t[:8])
            if e is None:
                continue
            e["total"] += 1
            if str(r.get("trend_vorhanden", "")).lower() in ("ja", "true", "1"):
                e["trend"] += 1
            g = re.match(r"[A-Z]{2,3}", t[8:])
            k = g.group(0) if g else "?"
            e["codes"][k] = e["codes"].get(k, 0) + 1
    return file_path, res


def _node_text(depth, n, node_path, with_children=True):
    z = [f"{FAC_TYPES.get(n.get('type'), n.get('type'))}: {str(n.get('label', '')).strip()}"]
    if node_path[1:]:
        z.append("  Path: " + " > ".join(node_path[1:]))
    descr = " ".join(str(n.get("description") or "").split())
    if descr:
        z.append(f"  Description: {descr}")
    z.append(f"  GUID: {n.get('guid')}")
    children = n.get("children") or []
    if with_children and children:
        z.append(f"  Children ({len(children)}):")
        z += [f"    - {FAC_TYPES.get(c.get('type'), c.get('type'))}: {str(c.get('label', '')).strip()}"
              + (f" ({' '.join(str(c.get('description') or '').split())})" if c.get("description") else "")
              for c in children[:40]]
        if len(children) > 40:
            z.append(f"    ... {len(children) - 40} more")
    return z


@mcp.tool()
async def search_properties(search_term: str = "", buildings_only: bool = False,
                                with_datapoints: bool = True, reload: bool = False) -> str:
    """Properties and buildings of the BMS (tree from GET /api/facilities, read-only).
    Without `search_term`: overview of all properties (top level).
    search_term: building number (e.g. 68006841), street, name (common names such as 'Informatik' are
    usually not part of the label - better use number or street), GUID - or a data point ID (e.g. G1390):
    in that case the building is determined from the number at the start of the data point's plain text.
    Shows type, path, description, child buildings/parts and - from the latest inventory
    (create_inventory) - the number of data points per building, how many of them have a trend, and the
    number per plant code (HZ heating, LU ventilation, EL electrical ...). `buildings_only`: buildings only.
    The tree is cached in ausgabe/facilities.json."""
    def run():
        nodes = _properties(reload)
        s = search_term.strip()
        notes = []
        if s and re.fullmatch(r"[Gg]\d+", s) and _dpid_ok(s.upper()):
            s = s.upper()
            st, dp = _get("/api/datapoints/" + s)
            if st != 200 or not isinstance(dp, dict):
                raise RuntimeError(f"Data point {s}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
            text = (dp.get("bms_text") or "").strip()
            m = re.match(r"(\d{8})", text)
            if not m:
                return f"{s} {text}: no building number at the start of the plain text - building cannot be determined."
            notes.append(f"{s} {text} -> building number {m.group(1)}")
            s = m.group(1)
        if not s:
            props = [(t, n, p) for t, n, p in nodes if t == 1]
            z = [f"{len(props)} entries at the top level ({len(nodes)} nodes in total, including "
                 f"{sum(1 for _, n, _ in nodes if n.get('type') == 'BUILDING')} buildings):"]
            z += [f"  {str(n.get('label', '')).strip()} | {FAC_TYPES.get(n.get('type'), n.get('type'))} | "
                  f"{len(n.get('children') or [])} children" for _, n, _ in props]
            return "\n".join(z)
        sl = s.lower()
        matches = [(t, n, p) for t, n, p in nodes
                   if sl in str(n.get("label", "")).lower() or sl in str(n.get("description", "")).lower()
                   or sl == str(n.get("guid", "")).lower()]
        if buildings_only:
            matches = [x for x in matches if x[1].get("type") == "BUILDING"]
        if not matches:
            return "\n".join(notes + [f"No property/building with '{s}' found."])
        z = notes + [f"{len(matches)} matches for '{s}'" + (" (buildings only)" if buildings_only else "")]
        shown = matches[:25]
        numbers = set()
        for _, n, _ in shown:
            numbers.update(BUILDING_NO_RE.findall(str(n.get("label", ""))))
            for c in n.get("children") or []:
                numbers.update(BUILDING_NO_RE.findall(str(c.get("label", ""))))
        file_path, figures = _dp_per_building(numbers) if with_datapoints else (None, {})
        for t, n, p in shown:
            z.append("")
            z += _node_text(t, n, p, with_children=len(shown) <= 5)
            for nr in BUILDING_NO_RE.findall(str(n.get("label", ""))):
                e = figures.get(nr)
                if e and e["total"]:
                    codes = ", ".join(f"{k} {v}" for k, v in sorted(e["codes"].items(), key=lambda x: -x[1])[:12])
                    z.append(f"  Data points {nr}: {e['total']} (with trend: {e['trend']}) - by plant code: {codes}")
                elif with_datapoints and file_path:
                    z.append(f"  Data points {nr}: none in the inventory")
        if len(matches) > len(shown):
            z.append(f"\n... {len(matches) - len(shown)} more matches - narrow down the search term")
        if with_datapoints:
            z.append("\nData point counts from " + (f"{file_path.name} (as of {dt.datetime.fromtimestamp(file_path.stat().st_mtime):%d.%m.%Y})"
                                                if file_path else "- no inventory available, run create_inventory first"))
            z.append("To list the data points of a building: search_datapoints with the building number.")
        return "\n".join(z)
    return await _error_text(run)


# ---- fault overview

FLAPPING_COUNT = 5           # this many faults of one data point within 24 hours = flapping


def _duration(seconds):
    m = int(max(0, seconds) // 60)
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        return f"{m // 60} h {m % 60:02d} min"
    return f"{m // 1440} d {m % 1440 // 60} h"


def _most_within_24h(starts):
    """Largest number of times within any 24 hours; `starts` sorted in ascending order."""
    best = first = 0
    for i, t in enumerate(starts):
        while t - starts[first] > dt.timedelta(hours=24):
            first += 1
        best = max(best, i - first + 1)
    return best


def _group_faults(messages, now):
    """Groups fault messages by data point (or plain text, if there is none) -> list of dicts."""
    groups = {}
    for m in messages:
        text = " ".join(str(m.get("bms_text") or "").split())
        g = groups.setdefault(m.get("dpid") or text, {"dpid": m.get("dpid") or "-", "text": text, "messages": []})
        g["messages"].append(m)
    for g in groups.values():
        ms = sorted(g.pop("messages"), key=_created)
        starts = [_created(m) for m in ms]
        still_open = [m for m in ms if not m.get("closed")]
        number = re.match(r"\d{8}", g["text"])
        alarm = next((e for e in ms[-1].get("events", []) if e.get("reason") not in OPERATING_REASONS), {})
        g.update(
            building=number.group(0) if number else "",
            count=len(ms), per_day=_most_within_24h(starts), last=starts[-1],
            open_since=_created(still_open[0]) if still_open else None,
            acknowledged=bool(still_open) and any(e.get("reason") == "ACKNOWLEDGED" for m in still_open
                                                  for e in m.get("events", [])),
            active=sum(((dt.datetime.fromisoformat(m["closed"]) if m.get("closed") else now) - _created(m)).total_seconds()
                       for m in ms),
            value=next((v for v in (" ".join(str(alarm.get(k) or "").split()) for k in ("value", "text", "reason"))
                        if v.strip("-| ")), ""))
        g["flapping"] = g["per_day"] >= FLAPPING_COUNT
    return list(groups.values())


def _building_names():
    names = {}
    try:
        for _, n, _ in _properties():
            label = " ".join(str(n.get("label", "")).split())
            for number in BUILDING_NO_RE.findall(label):
                names.setdefault(number, label)
    except RuntimeError as e:
        _err(f"# building names not available: {e}")
    return names


@mcp.tool()
async def fault_overview(hours: float = 120, building: str = "", max_entries: int = 40) -> str:
    """Script 17: condensed overview of the faults of the last `hours` hours (read-only, from GET /api/issues):
    open faults grouped by building, the longest first; flapping data points (at least 5 faults
    within 24 hours) with their number instead of a line for each message; buildings with the most faults;
    leakage warnings of the EMS. Better than read_messages for 'What is broken?' or 'Where are the problems?'.
    `building`: only this building number (or its start), e.g. '68006841'. `max_entries`: lines per section.
    The BMS only returns the latest 10000 messages (about 5 days); faults that started earlier and are
    still open do not appear. Complete data as CSV in ausgabe/faults_<time>.csv."""
    def run():
        now = dt.datetime.now(dt.timezone.utc)
        cutoff = now - dt.timedelta(hours=max(0.1, float(hours)))
        messages, total, complete, n_read = _fetch_messages(cutoff)
        number = building.strip()
        alarms = [m for m in messages if _is_alarm(m) and str(m.get("bms_text") or "").strip().startswith(number)]
        leakage = [m for m in alarms if "LEAKAGE" in _reasons(m)]
        faults = _group_faults([m for m in alarms if "LEAKAGE" not in _reasons(m)], now)
        names = _building_names()
        n = max(1, int(max_entries))
        since = cutoff
        if not complete and messages:
            since = _created(messages[-1])
        open_faults = sorted((g for g in faults if g["open_since"]), key=lambda g: g["open_since"])
        flapping = sorted((g for g in faults if g["flapping"]), key=lambda g: -g["count"])
        z = [f"Faults since {since.astimezone():%d.%m.%Y %H:%M}" + (f" in building {number}" if number else "") +
             f": {sum(g['count'] for g in faults)} messages from {len(faults)} data points, "
             f"{len(open_faults)} open, {len(flapping)} flapping"]
        if not complete:
            z.append(f"NOTE: only the latest {n_read} of {total} messages can be read - the requested period is not complete.")
        z.append("Faults that started before this time and are still open are not included.")

        z += ["", f"Open faults ({len(open_faults)}), by building, longest first:"]
        by_building = {}
        for g in open_faults[:n]:
            by_building.setdefault(g["building"], []).append(g)
        for b, entries in by_building.items():
            z.append(f"  {names.get(b, b) or 'without building number'}")
            for g in entries:
                z.append(f"    since {g['open_since'].astimezone():%d.%m. %H:%M} ({_duration((now - g['open_since']).total_seconds())}) | "
                         f"{g['dpid']} | {g['text']} | {g['value']}"
                         + (f" | {g['count']} times in the period" if g["count"] > 1 else "")
                         + (" | FLAPPING" if g["flapping"] else "")
                         + (" | acknowledged" if g["acknowledged"] else ""))
        if len(open_faults) > n:
            z.append(f"  ... {len(open_faults) - n} more, see CSV")
        if not open_faults:
            z.append("  none")

        if flapping:
            z += ["", f"Flapping (at least {FLAPPING_COUNT} faults within 24 hours):",
                  "  dpid | plain text | faults | most within 24 h | total duration | last"]
            z += [f"  {g['dpid']} | {g['text']} | {g['count']} | {g['per_day']} | {_duration(g['active'])} | "
                  f"{g['last'].astimezone():%d.%m. %H:%M}" for g in flapping[:n]]
            if len(flapping) > n:
                z.append(f"  ... {len(flapping) - n} more, see CSV")

        if not number and faults:
            totals = {}
            for g in faults:
                e = totals.setdefault(g["building"], [0, 0, 0])
                e[0] += g["count"]
                e[1] += 1
                e[2] += bool(g["open_since"])
            z += ["", "Buildings with the most faults (messages / data points / open):"]
            z += [f"  {names.get(b, b) or 'without building number'}: {c} / {p} / {o}"
                  for b, (c, p, o) in sorted(totals.items(), key=lambda x: -x[1][0])[:10]]

        if leakage:
            unchecked = {str(m.get("bms_text")).strip() for m in leakage
                         if any("no measuring points" in str(e.get("text")) for e in m.get("events", []))}
            warnings = {}
            for m in leakage:                                        # latest first
                text = str(m.get("bms_text")).strip()
                if text not in unchecked:
                    warnings.setdefault(text, _created(m))
            z += ["", "Leakage check of the EMS (one message per day as long as the condition persists):"]
            z += [f"  WARNING {t} (last reported {d.astimezone():%d.%m. %H:%M})" for t, d in warnings.items()]
            if unchecked:
                z.append(f"  {len(unchecked)} meters could not be checked (no measuring points available)")

        out = OUTPUT / f"faults_{_stamp()}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = qa.CsvWriter(fh)
            w.writerow(["building", "dpid", "plain_text", "value", "faults", "most_within_24h", "flapping",
                        "open_since", "last_start", "total_duration_h"])
            for g in sorted(faults, key=lambda g: (g["building"], -g["count"])):
                w.writerow([g["building"], g["dpid"], g["text"], g["value"], g["count"], g["per_day"],
                            "yes" if g["flapping"] else "no",
                            f"{g['open_since'].astimezone():%d.%m.%Y %H:%M}" if g["open_since"] else "",
                            f"{g['last'].astimezone():%d.%m.%Y %H:%M}", qa.num_de(round(g["active"] / 3600, 2))])
        return "\n".join(z + ["", f"CSV: {out}"])
    return await _error_text(run)


# --------------------------------------------------------------------------- Building checks (live values, trends)

MAX_CHECK = 400              # data points per call: one query each, one after another
MAX_FAILURES = 5             # so many failed queries in a row -> stop, the BMS is probably overloaded
AUTO_RE = re.compile(r"(z |hand )?auto(matik|matic)?", re.I)
PLANT_CODE_RE = re.compile(r"\w{8} ?[A-Z]+[\w.]*?([A-Z]{2})\d{2,3}[A-Z]?\b")   # 12345678HZU04HV001 -> HV
SWITCH_RE = re.compile(r"schalter|hand\b|hand-|\bmanuell|\bglt\b|\bddc\b", re.I)


def _plant_code(text):
    m = PLANT_CODE_RE.match(text)
    return m.group(1) if m else ""


def _all_datapoints():
    """Complete stored data point list (fetched from the BMS if missing or older than 7 days)."""
    path = OUTPUT / f"datapoints_cache_{BMS}.json"
    if not path.exists() or time.time() - path.stat().st_mtime > qa.CACHE_MAX_AGE_D * 86400:
        text = _cli("datapoints", "--search=Schalter")          # refreshes the stored list
        if not path.exists():
            raise RuntimeError(f"Data point list not available:\n{text}")
    return _read_json(path)


def _building_points(building, search_term=""):
    number = building.strip()
    if not re.fullmatch(r"\d{5,8}", number):
        raise RuntimeError("Enter a building number, e.g. 68006841 (search_properties finds it by name or street).")
    points = [e for e in _all_datapoints() if str(e.get("bms_text") or "").strip().startswith(number)]
    if search_term.strip():
        points = qa.search_datapoints(points, search_term)
    # central plants before rooms, so that a limit cuts off the rooms
    return sorted(points, key=lambda e: (str(e["bms_text"]).strip()[8:10] in ("LR", "LA"), str(e["bms_text"]).strip()))


def _states(e):
    """State texts of a digital data point: {value: text}; binary inputs have the values 0 and 1."""
    if str(e.get("dp_type"))[:1] == "B":
        return {i: str(e.get(f"text_{i}") or "").strip() for i in (0, 1)}
    raw = e.get("state_texts") or []
    try:
        raw = json.loads(raw) if isinstance(raw, str) else raw
        return {int(s["state_num"]): str(s.get("state_text") or "").strip() for s in raw}
    except (ValueError, KeyError, TypeError):
        return {}


def _override_kind(e):
    """How a manual override can be recognised at this data point: 'switch', 'repair', 'value', 'bms value' or None."""
    text, typ = str(e.get("bms_text") or "").strip(), str(e.get("dp_type") or "")
    code = _plant_code(text)
    if typ in ("MI", "MO", "BI", "BO"):
        states = _states(e).values()
        if any(AUTO_RE.fullmatch(s) for s in states):
            return "switch" if code in ("HS", "BS", "CS", "HV") or code not in ("RM", "XI") and SWITCH_RE.search(text) else None
        return "repair" if any(s.lower().startswith("rep") for s in states) else None
    if typ in ("AI", "AO") and (code == "HV" or re.search(r"\bhand\b", text, re.I)):
        if typ == "AI" and re.search(r"\bhand\b", text, re.I):
            return "value"
        if typ == "AO" and re.search(r"\bglt\b", text, re.I):
            return "bms value"
    return None


def _override(e, kind, props):
    """Active manual override as text, '' if in automatic mode, None if not evaluable.
    props: {property: display value} of the data point (GET /api/bacprops)."""
    value = str(props.get("present-value") or "").split(" ")[0]
    number = _number(value)
    if number is None:
        return None
    if kind in ("switch", "repair"):
        state = _states(e).get(int(number))
        if kind == "repair":
            return state if state and state.lower().startswith("rep") else ""
        if not state:
            return None
        return "" if AUTO_RE.fullmatch(state) else state
    shown = f"{_de(number, 4)} {e.get('unit') or ('%' if 'percent' in str(props.get('units')) else '')}".strip()
    if kind == "value":                     # without an override, the station reports the value as 'no-sensor'
        reliability = str(props.get("reliability") or "")
        return None if not reliability else shown if reliability.startswith("0") else ""
    # value written by the BMS: only if the priority array of the output contains a value
    entries = re.findall(r"-?\d+(?:[.,]\d+)?", str(props.get("priority-array") or ""))
    return shown if entries else ""


def _bacprops(d):
    st, p = _get("/api/bacprops", {"filter": f'"dpid::{d}"'})
    props = p.get("bacprops") if isinstance(p, dict) else None
    if st == 200 and not isinstance(props, list):
        raise RuntimeError("no answer from the station")
    if st != 200:
        raise RuntimeError(f"HTTP {st} {qa.STATUS_TEXT.get(st, '')}".strip())
    return {pr.get("property"): pr.get("displayvalue") for pr in props}


def _query_each(points, query):
    """Calls query(e) for each data point, one after another with a pause.
    Returns ([(e, result)], [(e, error text)], stopped early?)."""
    results, errors, in_a_row = [], [], 0
    for e in points:
        try:
            results.append((e, query(e)))
            in_a_row = 0
        except RuntimeError as err:
            errors.append((e, str(err)))
            # a single device that does not answer is normal; only connection problems and overload count
            in_a_row = in_a_row + 1 if not re.match(r"no answer|(G\w+: )?HTTP 4(04|20|22)\b", str(err)) else in_a_row
            if in_a_row >= MAX_FAILURES:
                return results, errors, True
        time.sleep(qa.PAGE_PAUSE_S)
    return results, errors, False


def _limit(max_points):
    return max(1, min(MAX_CHECK, int(max_points)))


def _check_notes(points, checked, errors, stopped):
    z = []
    if len(points) > len(checked):
        z.append(f"NOTE: only the first {len(checked)} of {len(points)} suitable data points were checked (central plants first). "
                 "Check the rest with a search_term, e.g. LR for rooms.")
    if errors:
        z.append(f"{len(errors)} data points could not be read: " + ", ".join(e["dpid"] for e, _ in errors[:10])
                 + (" ..." if len(errors) > 10 else "") + f" ({errors[0][1]})")
    if stopped:
        z.append(f"STOPPED after {MAX_FAILURES} failed queries in a row, the result is incomplete. Try again later.")
    return z


@mcp.tool()
async def find_manual_overrides(building: str, search_term: str = "", max_points: int = MAX_CHECK) -> str:
    """Script 19: which plants of a building are not in automatic mode? (read-only, live from the stations)
    Checks switches with an 'Auto' state (plant, pump, fan switches of DDC and BMS), manual values of valves and
    dampers ('Hand', 'GLT') and repair switches, and lists those that are switched to manual, off or a fixed value.
    Manual intervention can be intentional - the API does not say who set it, when or why.
    `building`: building number, e.g. '68006841'. `search_term`: only data points with these words, e.g. 'Heizung' or 'HZ100'.
    `max_points`: at most 400 per call, one live query each (about 0.4 s, 400 take about 3 minutes).
    All checked data points as CSV in ausgabe/overrides_<building>_<time>.csv."""
    def run():
        points = [e for e in _building_points(building, search_term) if _override_kind(e)]
        if not points:
            return f"No switches or manual values found in building {building.strip()}" + (f" for '{search_term}'." if search_term.strip() else ".")
        checked = points[:_limit(max_points)]
        results, errors, stopped = _query_each(checked, lambda e: _bacprops(e["dpid"]))
        rows = [(e, _override_kind(e), _override(e, _override_kind(e), props)) for e, props in results]
        unclear = [e for e, _, state in rows if state is None]
        active = [(e, k, s) for e, k, s in rows if s]
        name = _building_names().get(building.strip(), building.strip())
        z = [f"Manual overrides in {name}: {len(active)} active, {len(rows) - len(active) - len(unclear)} in automatic mode"
             + (f", {len(unclear)} not evaluable" if unclear else "") + f" (live, {dt.datetime.now():%d.%m.%Y %H:%M})"]
        for kind, title in (("value", "Fixed manual values (station)"), ("bms value", "Fixed values written by the BMS"),
                            ("switch", "Switches not in 'Auto'"), ("repair", "Repair switches")):
            found = [(e, s) for e, k, s in active if k == kind]
            if found:
                z += ["", f"{title} ({len(found)}):"]
                z += [f"  {e['dpid']} | {str(e['bms_text']).strip()} | {s}" for e, s in found]
        z += ["", *_check_notes(points, checked, errors, stopped)]
        z.append("An override can be intentional. The API does not say who set it, when or why.")
        out = OUTPUT / f"overrides_{building.strip()}_{_stamp()}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = qa.CsvWriter(fh)
            w.writerow(["dpid", "plain_text", "kind", "override", "state"])
            for e, k, s in rows:
                w.writerow([e["dpid"], str(e["bms_text"]).strip(), k, "" if s is None else "yes" if s else "no", s or ""])
            for e, err in errors:
                w.writerow([e["dpid"], str(e["bms_text"]).strip(), _override_kind(e), "", err])
        return "\n".join(z + ["", f"CSV: {out}"])
    return await _error_text(run)


COUNTER_UNITS = {"Wh", "kWh", "MWh", "m³", "m3"}
# unit -> values that are physically possible in a building; None = no limit
SENSOR_LIMITS = {"°C": (-30, 150), "%rF": (1, 105), "ppm": (300, 5000), "Pa": (None, None), "kPa": (None, None),
                 "mbar": (None, None), "bar": (None, None), "m³/h": (None, None), "l/s": (None, None),
                 "kW": (None, None), "W": (None, None)}
ROOM_LIMITS = (5, 45)        # °C, for room temperatures
MAY_BE_CONSTANT = {"Pa", "kPa", "mbar", "bar", "m³/h", "l/s", "kW", "W"}       # constant, e.g. 0 when the plant is off
# no measured values: setpoints, limits, manual and calculated values, values of the current day/month
NOT_MEASURED_RE = re.compile(r"soll|grenzw|\bgw\b|\bhand\b|\bglt\b|rbw|vorgabe|anforderung|anf\.|freigabe|\bein\b|\baus\b|schwelle|"
                             r"\bmin\b|\bmax\b|temp\. (min|max)|korrektur|versatz|offset|hyster|parameter|berechn|förderhöhe|"
                             r"\btag|vortag|monat|vorjahr|heizgrenze|sperre", re.I)
NOT_MEASURED_CODES = {"XS", "SI", "SV", "HV", "HS", "BS", "XA", "XC", "XI", "TS", "MW", "ZI", "BQ", "TC", "XW"}


def _sensor_kind(e):
    """'counter', 'sensor' or None (not a measured value)."""
    text, unit = str(e.get("bms_text") or "").strip(), e.get("unit")
    if e.get("dp_type") not in ("AI", "AO") or _plant_code(text) in NOT_MEASURED_CODES or NOT_MEASURED_RE.search(text[8:]):
        return None
    return "counter" if unit in COUNTER_UNITS else "sensor" if unit in SENSOR_LIMITS else None


def _last_change(values):
    """Time of the last change of the trend [(ms, value, c)]; the first entry if it never changed."""
    i = len(values) - 1
    while i > 0 and values[i - 1][1] == values[-1][1]:
        i -= 1
    return values[i][0]


def _assess(e, kind, values, t0, t1, props=None):
    """Findings [(category, text)] for the trend [(ms, value, c)] of one data point. `values` may start before t0.
    props: live properties of the data point, if they were read. The BMS only records changes above the
    COV increment, so an unchanged trend alone does not prove that a sensor is frozen."""
    unit, text, props = e.get("unit"), str(e.get("bms_text") or "").strip(), props or {}
    live = _number(str(props.get("present-value") or "").split(" ")[0])
    live_text = f"live {_de(live, 6 if kind == 'counter' else 4)} {unit}" if live is not None else "live value not available"
    reliability = str(props.get("reliability") or "0")
    if not reliability.startswith("0"):
        return [("fault", f"station reports '{reliability.split('=> ')[-1]}', {live_text}")]
    if not values:
        return [("trend", f"no values recorded in the period, {live_text}")]
    when = lambda ms: f"{dt.datetime.fromtimestamp(ms / 1000):%d.%m. %H:%M}"
    last, since = values[-1][1], _last_change(values)
    resting = t1 - since >= 24 * 3600_000
    if resting and live is not None:
        tolerance = max(2 * (_number(props.get("cov-increment")) or 0), 0.02 * abs(last))
        if abs(live - last) > tolerance:
            return [("trend", f"trend unchanged at {_de(last, 4)} {unit} since {when(since)} or earlier, but {live_text}")]
    v = [w[1] for w in values if w[0] >= t0] or [last]
    if kind == "counter":
        inside = [w for w in values if w[0] >= t0] or values[-1:]
        falls = [i for i in range(1, len(v)) if v[i] < v[i - 1] - 1e-6 * abs(v[i - 1])]
        if falls:
            i = falls[-1]
            return [("counter", f"reading falls {len(falls)} time(s), last {when(inside[i][0])}: {_de(v[i - 1], 6)} -> {_de(v[i], 6)} {unit}")]
        if v[-1] == v[0]:
            return [("standstill", f"no consumption, reading unchanged at {_de(last, 6)} {unit}")]
        steps = [(v[i] - v[i - 1], i) for i in range(1, len(v)) if v[i] > v[i - 1]]
        step, i = max(steps)
        if len(steps) >= 20 and step > 0.5 * (v[-1] - v[0]):
            return [("counter", f"{_de(step, 4)} {unit} of {_de(v[-1] - v[0], 4)} {unit} in a single step, {when(inside[i][0])} "
                                "(jump or values delivered later)")]
        return []
    res = []
    low, high = ROOM_LIMITS if unit == "°C" and re.search(r"raum", text, re.I) else SENSOR_LIMITS[unit]
    if low is not None:
        outside = sum(1 for x in v if not low <= x <= high)
        if not low <= last <= high or outside > 0.05 * len(v):
            res.append(("implausible", f"{outside} of {len(v)} values outside {low} to {high} {unit}: {_de(min(v), 4)} to {_de(max(v), 4)}, {live_text}"))
    if since < t0 or all(x == last for x in v) and values[0][0] >= t0 and resting:
        if unit in MAY_BE_CONSTANT:
            res.append(("standstill", f"unchanged at {_de(last, 4)} {unit} for the whole period"))
        elif live is None or abs(live - last) <= 1e-6 * max(1, abs(last)):
            res.append(("frozen", f"unchanged at {_de(last, 4)} {unit} for the whole period, {live_text}"))
    return res


def _with_trend(points):
    """Only the data points with a trend log according to the latest inventory; without an inventory, all of them."""
    files = sorted(OUTPUT.glob("inventar_*_datenpunkte.csv"), key=lambda p: p.stat().st_mtime)
    if not files:
        return points, False
    with open(files[-1], encoding="utf-8-sig", newline="") as fh:
        ids = {r["dpid"] for r in csv.DictReader(fh, delimiter=";") if r.get("trend_vorhanden") == "ja"}
    return [e for e in points if e["dpid"] in ids], True


@mcp.tool()
async def check_measurements(building: str, days: float = 7, search_term: str = "", max_points: int = 200) -> str:
    """Script 20: find conspicuous sensors and meters of a building by their trends (read-only).
    Sensors: faulty according to the station, frozen or implausible (e.g. room temperature below 5 °C). Meters: reading
    falls, jumps or does not increase. Both: trend log that does not record. Suspicious ones are compared with the live value. Useful before evaluating consumption or trends.
    The findings are only indications: a standstill can be normal if a plant is switched off.
    `building`: building number, e.g. '68006841'. `days`: period up to now (1 to 60). `search_term`: only data points with
    these words, e.g. 'Raumtemp' or 'Energie'. `max_points`: at most 400 per call, one query each (about 0.5 s).
    Setpoints, limits and calculated values are skipped, data points without a trend log cannot be checked.
    Findings as CSV in ausgabe/measurements_<building>_<time>.csv."""
    def run():
        period = float(days)
        if not 1 <= period <= 60:
            raise RuntimeError("'days' must be between 1 and 60.")
        measured = [e for e in _building_points(building, search_term) if _sensor_kind(e)]
        points, inventory = _with_trend(measured)
        if not points:
            return (f"No sensors or meters with a trend log found in building {building.strip()}"
                    + (f" for '{search_term}'" if search_term.strip() else "") + f" ({len(measured)} without a trend log).")
        checked = points[:_limit(max_points)]
        t1 = int(time.time() * 1000)
        t0 = int(t1 - period * 86400_000)

        def trend(e):
            values = _trend_reduced(e["dpid"], t0, t1, res=500)       # may start with the last value before t0
            props = {}
            if not values or t1 - _last_change(values) >= 24 * 3600_000 or _assess(e, _sensor_kind(e), values, t0, t1):
                try:                                                   # suspicious -> compare with the live value
                    props = _bacprops(e["dpid"])
                except RuntimeError as err:
                    if not str(err).startswith("no answer"):
                        raise
            return values, props
        results, errors, stopped = _query_each(checked, trend)
        findings, silent = [], 0
        for e, (values, props) in results:
            if not values and not inventory:        # probably no trend log at all
                silent += 1
                continue
            findings += [(cat, e, text) for cat, text in _assess(e, _sensor_kind(e), values, t0, t1, props)]
        name = _building_names().get(building.strip(), building.strip())
        n_points = len({e["dpid"] for _, e, _ in findings})
        z = [f"Sensors and meters in {name}, last {period:g} days: {len(results)} checked, {n_points} conspicuous"]
        for cat, title in (("fault", "Sensor or meter faulty according to the station"), ("implausible", "Implausible values"),
                           ("frozen", "Frozen values"), ("counter", "Meters with falling or jumping readings"),
                           ("trend", "Trend differs from the live value or is empty (evaluations may be wrong)"),
                           ("standstill", "Standstill (normal if the plant is switched off or nothing is consumed)")):
            found = [(e, text) for c, e, text in findings if c == cat]
            if found:
                z += ["", f"{title} ({len(found)}):"]
                z += [f"  {e['dpid']} | {str(e['bms_text']).strip()} | {text}" for e, text in found[:40]]
                if len(found) > 40:
                    z.append(f"  ... {len(found) - 40} more, see CSV")
        z += ["", *_check_notes(points, checked, errors, stopped)]
        if inventory and len(measured) > len(points):
            z.append(f"{len(measured) - len(points)} more sensors and meters have no trend log and cannot be checked.")
        if silent:
            z.append(f"{silent} data points returned no values, probably without a trend log.")
        z.append("The findings are indications from the trend, not a proof of a defect.")
        out = OUTPUT / f"measurements_{building.strip()}_{_stamp()}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = qa.CsvWriter(fh)
            w.writerow(["dpid", "plain_text", "unit", "category", "finding"])
            for cat, e, text in findings:
                w.writerow([e["dpid"], str(e["bms_text"]).strip(), e.get("unit") or "", cat, text])
        return "\n".join(z + ["", f"CSV: {out}"])
    return await _error_text(run)


# --------------------------------------------------------------------------- Consumption (EMS)

INTERVALS = {"VIERTELSTUNDE": "QUARTERHOUR", "QUARTERHOUR": "QUARTERHOUR", # German values still accepted
              "STUNDE": "HOUR", "HOUR": "HOUR", "TAG": "DAY", "DAY": "DAY", "WOCHE": "WEEK", "WEEK": "WEEK",
              "MONAT": "MONTH", "MONTH": "MONTH", "JAHR": "YEAR", "YEAR": "YEAR"}
INTERVAL_FMT = {"QUARTERHOUR": "%d.%m.%Y %H:%M", "HOUR": "%d.%m.%Y %H:%M", "DAY": "%a %d.%m.%Y",
                 "WEEK": "CW %V/%G", "MONTH": "%m/%Y", "YEAR": "%Y"}


# German search terms -> part of the (German) name of the medium in the EMS
MEDIUM_SYNONYMS = {"electricity": "elektro", "heating": "wärme", "heat": "wärme",
                   "district heating": "fernwärme", "water": "wasser", "cooling": "kälte", "gas": "gas",
                   "strom": "elektro", "elektrizitaet": "elektro", "elektrizität": "elektro",
                   "heizung": "wärme", "waerme": "wärme", "fernwaerme": "fernwärme", "kaelte": "kälte"}


def _quantity(x):
    """Readable number in German format: large values with a point as thousands separator, small ones with up to 3 decimals."""
    if not isinstance(x, (int, float)):
        return "-"
    if abs(x) >= 1000:
        return f"{x:,.0f}".replace(",", ".")
    return f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".") or "0"


def _interval_start(ms, iv):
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


def _ems_list(node_path, file_path, reload=False):
    d = OUTPUT / file_path
    if d.exists() and not reload:
        return _read_json(d)
    st, p = _get(node_path)
    if st != 200 or not isinstance(p, list):
        raise RuntimeError(f"{node_path}: HTTP {st} {qa.STATUS_TEXT.get(st, '')}")
    _write_json(d, p)
    return p


def _media_cache():
    d = OUTPUT / "ems_media.json"
    return _read_json(d) if d.exists() else {}


def _consumption_get(item, utility_id, t0, t1, interval, with_costs):
    param = {"from": dt.datetime.fromtimestamp(t0 / 1000).astimezone().isoformat(timespec="seconds"),
             "to": dt.datetime.fromtimestamp(t1 / 1000).astimezone().isoformat(timespec="seconds"),
             "utility_id": int(utility_id), "interval": interval, "climate_corrected": False,
             "items": [item], "include_costs": bool(with_costs)}
    st, p = _get("/api/consumptions", None, {"x-kup-param": json.dumps(param)})
    if st == 209:
        return None
    if st != 200 or not isinstance(p, dict):
        msg = json.dumps(p, ensure_ascii=False)[:300] if p else ""
        raise RuntimeError(f"Consumption {item}/medium {utility_id}: HTTP {st} {qa.STATUS_TEXT.get(st, '')} {msg}")
    u = p.get("utility") or {}
    if u.get("id") is not None:
        cache = _media_cache()
        cache[str(u["id"])] = {"name": u.get("name"), "unit": u.get("unit")}
        _write_json(OUTPUT / "ems_media.json", cache)
    return p


def _consumption_target(o, reload=False):
    """Resolves building number, name, GUID, data point ID or consumption point (V65) for the EMS.
    -> ((EMS item, name), [media], notes, message); message is set if the target is not clear."""
    consumption_points = _ems_list("/api/consumption-datapoints", "ems_consumption_points.json", reload)
    notes = []
    if re.fullmatch(r"[Vv]\d+", o):
        v = next((x for x in consumption_points if x.get("id", "").upper() == o.upper()), None)
        if not v:
            raise RuntimeError(f"Consumption point {o} not found.")
        resolved = (v["id"], v.get("name", ""))
        media = [v.get("utility_id")]
    else:
        nodes = _properties(reload)
        if re.fullmatch(r"[Gg]\d+", o) and _dpid_ok(o.upper()):
            text, _ = _dp_info(o.upper())
            mt = re.match(r"(\d{8})", text)
            if not mt:
                raise RuntimeError(f"{o.upper()} {text}: no building number in the plain text.")
            notes.append(f"{o.upper()} {text} -> building {mt.group(1)}")
            o = mt.group(1)
        ol = o.lower()
        matches = [(t, n) for t, n, _ in nodes if ol == str(n.get("guid", "")).lower()]
        if not matches:
            matches = [(t, n) for t, n, _ in nodes if ol in str(n.get("label", "")).lower()]
        if not matches:
            return None, [], notes, "\n".join(notes + [f"No building/property found for '{o}'."])
        if len(matches) > 1:
            exact = [x for x in matches if str(x[1].get("label", "")).lower().startswith(ol)]
            matches = exact if len(exact) == 1 else matches
        if len(matches) > 1:
            return None, [], notes, "\n".join(notes + [f"{len(matches)} matches for '{o}' - please be more specific "
                                        "(building number or GUID):"] +
                             [f"  {FAC_TYPES.get(n.get('type'), n.get('type'))}: {str(n.get('label')).strip()} | {n.get('guid')}"
                              for _, n in matches[:30]])
        _, n = matches[0]
        ids = set()

        def collect(k):
            ids.add(k.get("guid"))
            for c in k.get("children") or []:
                collect(c)
        collect(n)
        resolved = (n["guid"], str(n.get("label", "")).strip())
        media = sorted({x.get("utility_id") for x in consumption_points if x.get("facility_id") in ids and x.get("utility_id")})
        if not media:
            return None, [], notes, "\n".join(notes + [f"{resolved[1]}: no EMS consumption points configured."])
    return resolved, media, notes, None


def _consumption_values(item, media, medium, t0, t1, iv, with_costs=False):
    """Queries the consumption per medium -> [(medium, unit, [(time stamp, value, costs)])]."""
    cache = _media_cache()
    ml = medium.strip().lower()
    ml = MEDIUM_SYNONYMS.get(ml, ml)
    if ml:
        known = [m_ for m_ in media if str(m_) in cache]
        matching = [m_ for m_ in known if ml in str(cache[str(m_)].get("name", "")).lower()]
        media = matching + [m_ for m_ in media if str(m_) not in cache]
    results = []
    for mid in media:
        p = _consumption_get(item, mid, t0, t1, iv, with_costs)
        time.sleep(qa.PAGE_PAUSE_S)
        if not p:
            continue
        u = p.get("utility") or {}
        if ml and ml not in str(u.get("name", "")).lower():
            continue
        values = [(w.get("timestamp"), w.get("value"), w.get("costs", w.get("cost")))
                 for it in p.get("items") or [] for w in it.get("values") or []]
        results.append((u, p.get("unit") or u.get("unit") or "", values))
    return results


@mcp.tool()
async def query_consumption(target: str, from_time: str = "-7d", to_time: str = "now", interval: str = "day",
                             medium: str = "", with_costs: bool = False, reload: bool = False) -> str:
    """Consumption from the energy management system (EMS) of the BMS, read-only (GET /api/consumptions).
    The BMS calculates the values from the meters itself (scaling, formulas, totals across buildings).
    `target`: building number (e.g. 54003015), building/property name or street, property GUID,
    data point ID of a building (e.g. G3683 -> Haus 6) or an EMS consumption point (V65).
    For buildings/properties, all consumption points below them are totalled, separately for each
    medium (electricity, district heating, water ...).
    `interval`: quarter-hour, hour, day (default), week, month, year.
    `medium`: optional, e.g. 'electricity', 'district heating', 'water', 'cooling', or part of the
    (German) name of the medium in the EMS.
    `with_costs`: also request costs (if configured in the BMS).
    Time formats as for query_trend. Result as a table plus CSV in ausgabe/consumption_<target>_<time>.csv.
    The list of EMS consumption points is cached in ausgabe/ems_consumption_points.json."""
    def run():
        o = target.strip()
        if not o:
            raise RuntimeError("Specify target, e.g. 54003015, 'Haus 6', V65 or G3683.")
        iv = INTERVALS.get(interval.strip().upper().replace("-", "").replace("_", "").replace(" ", ""))
        if not iv:
            raise RuntimeError("interval: quarter-hour, hour, day, week, month or year.")
        t0, t1 = _period(from_time, to_time)
        t0 = _interval_start(t0, iv)
        points = (t1 - t0) / {"QUARTERHOUR": 9e5, "HOUR": 3.6e6, "DAY": 8.64e7, "WEEK": 6.048e8,
                              "MONTH": 2.6e9, "YEAR": 3.15e10}[iv]
        if points > 3000:
            raise RuntimeError(f"Too many values ({points:.0f}) - choose a larger interval or a shorter period.")
        resolved, media, notes, message = _consumption_target(o, reload)
        if message:
            return message
        results = [(u, unit, values) for u, unit, values in
                   _consumption_values(resolved[0], media, medium, t0, t1, iv, with_costs)]
        if not results:
            return "\n".join(notes + [f"{resolved[1]}: no consumption values" + (f" for medium '{medium}'" if medium else "") + "."])
        stamp = _stamp()
        name = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_-]+", "_", resolved[1])[:40].strip("_") or "target"
        out = OUTPUT / f"consumption_{name}_{stamp}.csv"
        z = notes + [f"Consumption {resolved[1]} ({resolved[0]}), {qa.fmt_local(t0)} to {qa.fmt_local(t1)}, interval {interval}"]
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = qa.CsvWriter(fh)
            w.writerow(["target", "medium", "unit", "time", "consumption", "costs"])
            for u, unit, values in results:
                figures = [v for _, v, _ in values if isinstance(v, (int, float))]
                total_sum = sum(figures)
                z += ["", f"{u.get('name')} [{unit}]: total {_quantity(total_sum)} {unit}"
                      + (f", mean {_quantity(total_sum / len(figures))} {unit} per interval" if figures else "")]
                if any(k is not None for _, _, k in values):
                    z[-1] += (f", costs {_quantity(sum(k for _, _, k in values if isinstance(k, (int, float))))} "
                              "(currency/unit according to EMS prices - check plausibility)")
                if values and figures:
                    last = max((ts for ts, v, _ in values if isinstance(v, (int, float)) and v), default=None)
                    if last and dt.datetime.fromisoformat(last).timestamp() * 1000 < t1 - 35 * 86400_000:
                        z.append(f"  CAUTION: last consumption > 0 on {dt.datetime.fromisoformat(last):%d.%m.%Y} - "
                                 "data collection probably interrupted since then.")
                for ts, v, k in values:
                    w.writerow([resolved[1], u.get("name"), unit, ts, qa.num_de(v) if v is not None else "",
                                qa.num_de(k) if isinstance(k, (int, float)) else ""])
                for ts, v, k in values[:60]:
                    try:
                        tl = dt.datetime.fromisoformat(ts).strftime(INTERVAL_FMT[iv])
                    except (TypeError, ValueError):
                        tl = str(ts)
                    z.append(f"  {tl}: {_quantity(v)} {unit}"
                             + (f" | costs {_quantity(k)}" if isinstance(k, (int, float)) else ""))
                if len(values) > 60:
                    z.append(f"  ... {len(values) - 60} more, see CSV")
        z += ["", f"CSV: {out}",
              "Note: the current interval is incomplete (value up to now)." if t1 >= int(time.time() * 1000) - 60_000 else ""]
        return "\n".join(x for x in z if x is not None).rstrip()
    return await _error_text(run)


# ---- comparison of two periods

def _floor(t, hourly):
    return t.replace(minute=0, second=0, microsecond=0) if hourly else t.replace(hour=0, minute=0, second=0, microsecond=0)


def _comparison_periods(t0, t1, compare_with="previous"):
    """t0/t1 (ms) -> (start, end, start of the comparison, hourly); `end` is exclusive.
    Up to 31 days hourly values are used, so that a period up to now is compared up to the same time of day;
    beyond that, whole days. 'previous' and 'last year' shift by whole weeks, so the weekdays match."""
    start = dt.datetime.fromtimestamp(t0 / 1000)
    end = dt.datetime.fromtimestamp(t1 / 1000) + dt.timedelta(seconds=1)      # 23:59:59 -> 00:00
    hourly = end - start <= dt.timedelta(days=31, hours=1)
    start, end = _floor(start, hourly), _floor(end, hourly)
    if end <= start:
        raise RuntimeError("The period is too short: at least one full hour (over 31 days: one full day).")
    how = (compare_with or "previous").strip().lower().replace("_", " ")
    if how in ("previous", "previous period", "vorwoche", "vorher"):
        weeks = -(-(end - start) // dt.timedelta(weeks=1))                     # rounded up
        other = start - dt.timedelta(weeks=weeks)
    elif how in ("last year", "year", "vorjahr"):
        other = start - dt.timedelta(weeks=52)
        if other + (end - start) > start:
            raise RuntimeError("The period is longer than a year.")
    else:
        try:
            other = _floor(dt.datetime.fromtimestamp(qa.parse_time(how) / 1000), hourly)
        except (ValueError, SystemExit):
            raise RuntimeError("compare_with: 'previous', 'last year' or the start of the comparison period, "
                               "e.g. 01.12.2025.") from None
    return start, end, other, hourly


def _change(a, b):
    """Change from b (comparison) to a (period) in percent."""
    if not b:
        return "-"
    return f"{(a - b) / abs(b) * 100:+.1f} %".replace(".", ",")


@mcp.tool()
async def compare_consumption(target: str, from_time: str = "-7d", to_time: str = "now",
                              compare_with: str = "previous", medium: str = "", reload: bool = False) -> str:
    """Script 18: compare the consumption of a period with an earlier one of the same length (EMS, read-only).
    `target` and `medium` as for query_consumption, time formats as for query_trend.
    `compare_with`: 'previous' (default; the same weekdays directly before, shifted by whole weeks,
    e.g. this week against last week), 'last year' (52 weeks earlier, same weekdays) or the start of the
    comparison period, e.g. '01.12.2025'. A period up to now is compared up to the same time of day.
    Only hours (over 31 days: days) with values in both periods are compared, because EMS meter values
    often arrive with a delay. Returns totals, difference and percentage per medium and a daily table; complete data as CSV in
    ausgabe/comparison_<target>_<time>.csv. The values are NOT corrected for weather or public holidays -
    say so when interpreting heat consumption."""
    def run():
        o = target.strip()
        if not o:
            raise RuntimeError("Specify target, e.g. 54003015, 'Haus 6', V65 or G3683.")
        t0, t1 = _period(from_time, to_time)
        start, end, other, hourly = _comparison_periods(t0, t1, compare_with)
        resolved, media, notes, message = _consumption_target(o, reload)
        if message:
            return message
        iv = "HOUR" if hourly else "DAY"
        length = end - start
        step = dt.timedelta(hours=1) if hourly else dt.timedelta(days=1)
        steps = round(length / step)

        def fetch(begin):
            values = _consumption_values(resolved[0], media, medium, int(begin.timestamp() * 1000),
                                         int((begin + length).timestamp() * 1000) - 1000, iv)
            result = {}
            for u, unit, entries in values:
                by_step = {}                                 # step (hour or day) since the start -> value
                for ts, v, _ in entries:
                    if not isinstance(v, (int, float)):
                        continue
                    t = dt.datetime.fromisoformat(ts)
                    t = t.astimezone().replace(tzinfo=None) if t.tzinfo else t
                    if begin <= t < begin + length:
                        i = (t - begin) // step
                        by_step[i] = by_step.get(i, 0) + v
                result[u.get("id") or u.get("name")] = (u.get("name"), unit, by_step)
            return result

        now_values, before = fetch(start), fetch(other)
        if not now_values and not before:
            return "\n".join(notes + [f"{resolved[1]}: no consumption values" + (f" for medium '{medium}'" if medium else "") + "."])
        fmt = "%a %d.%m.%Y %H:%M"
        z = notes + [f"Comparison {resolved[1]}",
                     f"  A period:     {start:{fmt}} to {end:{fmt}}",
                     f"  B comparison: {other:{fmt}} to {other + length:{fmt}}"]
        name = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_-]+", "_", resolved[1])[:40].strip("_") or "target"
        out = OUTPUT / f"comparison_{name}_{_stamp()}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        n_days = (end - dt.timedelta(seconds=1)).date().toordinal() - start.date().toordinal() + 1
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = qa.CsvWriter(fh)
            w.writerow(["target", "medium", "unit", "date_a", "consumption_a", "date_b", "consumption_b", "difference"])
            for key in dict.fromkeys([*now_values, *before]):
                medium_name, unit, _ = now_values.get(key) or before[key]
                steps_a = now_values.get(key, (None, None, {}))[2]
                steps_b = before.get(key, (None, None, {}))[2]
                z += ["", f"{medium_name} [{unit}]"]
                common = sorted(steps_a.keys() & steps_b.keys())      # only compare what both periods have
                if not common:
                    z.append("  no comparison possible: no values in "
                             + ("A and B" if not steps_a and not steps_b else "A" if not steps_a else
                                "B" if not steps_b else "the same hours of A and B"))
                    continue
                days_a, days_b = {}, {}
                for i in common:
                    day = ((start + i * step).date() - start.date()).days
                    days_a[day] = days_a.get(day, 0) + steps_a[i]
                    days_b[day] = days_b.get(day, 0) + steps_b[i]
                a, b = sum(days_a.values()), sum(days_b.values())
                z.append(f"  A {_quantity(a)} | B {_quantity(b)} | difference {'+' if a > b else ''}{_quantity(a - b)} {unit} ({_change(a, b)})")
                if len(common) < steps:
                    last = start + (common[-1] + 1) * step
                    z.append(f"  NOTE: values for both periods exist for {len(common)} of {steps} {'hours' if hourly else 'days'} "
                             f"(A up to {last:%d.%m. %H:%M}); only these are compared.")
                if not a or not b:
                    z.append("  CAUTION: total is 0 - meter without consumption or data collection interrupted.")
                for i in range(n_days):
                    da, db = start.date() + dt.timedelta(days=i), other.date() + dt.timedelta(days=i)
                    va, vb = days_a.get(i), days_b.get(i)
                    diff = va - vb if va is not None and vb is not None else None
                    w.writerow([resolved[1], medium_name, unit, f"{da:%d.%m.%Y}", "" if va is None else qa.num_de(va),
                                f"{db:%d.%m.%Y}", "" if vb is None else qa.num_de(vb), "" if diff is None else qa.num_de(diff)])
                    if i < 31:
                        z.append(f"  {da:%a %d.%m.}: {_quantity(va)} | {db:%a %d.%m.}: {_quantity(vb)}"
                                 + (f" | {_change(va, vb)}" if diff is not None else ""))
                if n_days > 31:
                    z.append(f"  ... {n_days - 31} more days, see CSV")
        z += ["", "Not corrected for weather or public holidays.", f"CSV: {out}"]
        return "\n".join(z)
    return await _error_text(run)


# --------------------------------------------------------------------------- Start

def _convert(text, annotation):
    """Converts a command line value to the type of the tool parameter."""
    a = str(annotation)
    if "list" in a:
        return [x for x in re.split(r"[,;\s]+", text) if x]
    if "bool" in a:
        if text.strip().lower() not in ("1", "true", "yes", "y", "0", "false", "no", "n", ""):
            raise ValueError(f"yes or no expected: {text!r}")
        return text.strip().lower() in ("1", "true", "yes", "y")
    if "int" in a:
        return int(text)
    if "float" in a:
        return float(text.replace(",", "."))
    return text


def call(argv):
    """Runs one tool directly: call <tool> [name=value ...]. Returns the exit code."""
    tools = {t.name: globals()[t.name] for t in anyio.run(mcp.list_tools)}
    if not argv or argv[0] not in tools:
        _err("Usage: qanteon_mcp.py call <tool> [name=value ...]\nTools: " + ", ".join(tools))
        return 2
    fn = tools[argv[0]]
    params = inspect.signature(fn).parameters
    kwargs = {}
    for arg in argv[1:]:
        name, sep, text = arg.partition("=")
        if not sep or name not in params:
            _err(f"Invalid parameter {arg!r}. Parameters of {argv[0]}: " + ", ".join(params))
            return 2
        try:
            kwargs[name] = _convert(text, params[name].annotation)
        except ValueError as e:
            _err(f"Invalid value for {name}: {e}")
            return 2
    required = [n for n, p in params.items() if p.default is p.empty and n not in kwargs]
    if required:
        _err("Missing parameter(s): " + ", ".join(required))
        return 2
    atexit.register(SESSION.logout)
    try:
        ini = qa.read_ini(BMS)
        if not (ini.get("passwort") or os.environ.get("QANTEON_PASSWORD")) and sys.stdin.isatty():
            os.environ["QANTEON_PASSWORD"] = qa.getpass.getpass(f"Password for {ini.get('benutzer')}@{ini.get('host')}: ")
        SESSION.login()
        text = anyio.run(functools.partial(fn, **kwargs))
    except (RuntimeError, SystemExit) as e:
        text = f"ERROR: {e}"
    print(text, flush=True)
    return 1 if "ERROR:" in text else 0


def _terminate(signum, frame):
    """SIGTERM (e.g. docker stop): log out of the BMS. A normal exit would wait for the blocked stdin."""
    try:
        SESSION.logout()
    finally:
        os._exit(0)


def main():
    signal.signal(signal.SIGTERM, _terminate)
    try:
        SESSION.login()
        _err(f"# Qanteon-MCP: logged in to BMS [{BMS}]")
    except Exception as e:
        # Start the server anyway; the tools try to log in again and report the error.
        _err(f"# Qanteon-MCP: login at startup failed: {e}")
    atexit.register(SESSION.logout)
    _start_idle_logout()
    mcp.run()


if __name__ == "__main__":
    if sys.argv[1:2] == ["call"]:
        sys.exit(call(sys.argv[2:]))
    main()
