#!/usr/bin/env python3
"""
qanteon_api.py - read client for the REST API of Qanteon building management systems
(BMS, German: GLT; Kieback&Peter).

Python standard library only. The client does not change anything in the BMS:
  - all queries are GET, except "spec": according to dp.php, PUT /api/datapoints WITHOUT
    a dpid is a pure query (get_specified_dps).
  - The client deliberately does not offer writing calls (PUT/POST/DELETE on individual
    data points, shutdown etc.).

The settings are in qanteon.ini next to this script, one section per BMS
(default: [glt], others with --glt NAME). Command line options override the INI file.

TLS verification (one of the two):
  fingerabdruck = SHA-256 of the server certificate  (recommended, determine it with "certificate")
  zertifikat    = file with trusted CA certificates

Password order: INI "passwort" -> environment variable QANTEON_PASSWORD -> prompt.
See README.md and API-Documentation.md (the latter is not part of the public repository).

German on purpose, because existing settings, exports and evaluations depend on it: the INI
keys and the column names, fixed values and file names of the CSV files. The former German
commands and options (zertifikat, inventar, istwert, --von, --bis, --liste ...) still work.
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

VERSION = "1.6.0"
BASE_DIR = Path(__file__).resolve().parent
INI_FILE = BASE_DIR / "qanteon.ini"
DEFAULT_SECTION = "glt"

# Go easy on the BMS when paging through long lists
PAGE_PAUSE_S = 0.2      # pause between two pages
MAX_PAGES = 1000        # hard limit against endless loops
LIST_PAGE_SIZE = 2000   # entries per page for complete lists (100 per page takes about 6 times as long)
CACHE_MAX_AGE_D = 7     # the search uses the stored data point list up to this age (days)

# The command "get" may only query these paths. Reason: in this API, GET calls can also
# trigger actions (e.g. /api/reinitdev -> backend command GETBACREINITDEV,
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
# Graphics embedded in plant images (floor plans, diagrams): single files of this folder only.
# Separate from the list above because the command "get" outputs text, not image files.
READ_ONLY_GRAPHICS = re.compile(r"/be_images/[^/\\?#%\x00-\x1f]+\.(bmp|gif|jpe?g|png|svg)", re.I)

STATUS_TEXT = {
    200: "OK",
    201: "created",
    301: "redirect - not followed for security reasons, check 'host' in qanteon.ini",
    302: "redirect - not followed for security reasons, check 'host' in qanteon.ini",
    303: "redirect - not followed for security reasons, check 'host' in qanteon.ini",
    307: "redirect - not followed for security reasons, check 'host' in qanteon.ini",
    308: "redirect - not followed for security reasons, check 'host' in qanteon.ini",
    400: "Bad Request (wrong parameter or body)",
    401: "no session or invalid session",
    403: "access denied (wrong user name/password?)",
    404: "not found",
    405: "method not allowed",
    416: "Range Not Satisfiable",
    420: "security policy not met (e.g. password expired)",
    421: "too many open sessions",
    423: "user locked",
    500: "internal error",
    503: "service unavailable",
    504: "BMS backend does not respond",
}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- INI

def ini_text():
    raw = INI_FILE.read_bytes()
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:  # the editor saved the file as ANSI (e.g. umlauts in the password)
        return raw.decode("cp1252"), "cp1252"


def read_ini(section):
    if not INI_FILE.exists():
        return {}
    text, _ = ini_text()
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(text)
    if not cfg.has_section(section):
        known = ", ".join(cfg.sections()) or "-"
        sys.exit(f"Section [{section}] is missing in qanteon.ini (available: {known})")
    return dict(cfg[section])


def write_ini_value(section, key, value):
    """Sets key = value in the section; comments and the rest of the file are preserved."""
    text, enc = ini_text()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    sec_re = re.compile(r"^\s*\[(.+?)\]\s*$")
    start = next((i for i, l in enumerate(lines)
                  if (m := sec_re.match(l)) and m.group(1).strip().lower() == section.lower()), None)
    if start is None:
        sys.exit(f"Section [{section}] not found - value not saved")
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
    """Fetches the server certificate WITHOUT verification (only for display/comparison)."""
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Does not follow redirects: urllib would send the session token to the new address as well,
    even to another host or without encryption. The 3xx status is returned like any other error."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_opener(fingerprint=None, cafile=None, verify=True):
    """urllib opener without the system proxy, with fingerprint or CA verification."""
    # always contact the BMS directly: never via a proxy, never at another address
    handlers = [urllib.request.ProxyHandler({}), NoRedirect()]

    if not verify:
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    elif fingerprint:
        pin = norm_fp(fingerprint)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # trust is based on the fingerprint

        class PinnedConnection(http.client.HTTPSConnection):
            def connect(self):
                http.client.HTTPSConnection.connect(self)
                got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
                if got != pin:
                    self.sock.close()
                    raise FingerprintMismatch(
                        f"Fingerprint does not match: expected {pretty_fp(pin)}, received {pretty_fp(got)}")

        class PinnedHandler(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(PinnedConnection, req, context=ctx)

        handlers.append(PinnedHandler())
    else:
        ctx = ssl.create_default_context(cafile=cafile)
        # Appliance certificates are often self-signed without CA extensions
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

    def request(self, method, path, params=None, body=None, extra_headers=None, binary=False):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json"}
        if extra_headers:          # e.g. {"x-kup-param": json} for EMS queries (/api/consumptions)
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
                sys.exit(f"ABORTED - {reason.args[0] if reason.args else reason}\n"
                         "-> Wrong BMS, new certificate or an attack. Check with  ./qanteon.sh certificate")
            if isinstance(reason, ssl.SSLCertVerificationError):
                sys.exit(f"The TLS certificate of the BMS is not accepted: {reason.verify_message}\n"
                         "-> Determine and accept the fingerprint with  ./qanteon.sh certificate")
            sys.exit(f"No connection to {self.base}: {reason}")
        except (socket.timeout, TimeoutError):
            sys.exit(f"Timeout for {self.base}")
        if binary:
            return status, raw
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
            sys.exit(f"Login failed: HTTP {status} {STATUS_TEXT.get(status, '')}")
        self.token = p["token"]
        self.session_id = p.get("session_id")
        log(f"# logged in as {user} (userid={p.get('userid')}, session_id={self.session_id})")

    def logout(self):
        if not self.token:
            return
        # Like the Qanteon web interface (recorded in the browser):
        #   PUT /api/sessions/{id}   (-> session.php?sessionid={id}), header X-KuP-Session,
        #   body {"is_active": false}. Without is_active, the backend responds with 400.
        try:
            sid = int(self.session_id)
        except (TypeError, ValueError):
            log("# WARNING: no session number received at login - logout not possible.")
            self.token = None
            return
        status, _ = self.request("PUT", f"/api/sessions/{sid}", body={"is_active": False})
        if status in (200, 204):
            log(f"# Logout: HTTP {status} OK")
        else:
            log(f"# WARNING: logout not confirmed (HTTP {status} {STATUS_TEXT.get(status, '')}).\n"
                f"#          Session {self.session_id} may stay open until it times out.")
        self.token = None


# --------------------------------------------------------------------------- Output

def items_of(payload):
    """Gets the list of entries from a response (the list itself or the first list in an object)."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for v in payload.values():
            if isinstance(v, list):
                return v
    return []


def paginate(q, path, base_params=None, limit=100, start=0):
    """Pages gently through a list. Returns (entries, status, payload_on_error)."""
    import time
    params = dict(base_params or {})
    params["limit"] = limit
    collected, offset, last_first, pages, last_len, total = [], start, None, 0, 0, None
    while True:
        params["offset"] = offset
        status, payload = q.request("GET", path, params)
        if status == 204:                             # no (more) entries
            break
        if status != 200:
            return collected, status, payload
        page = items_of(payload)
        if isinstance(payload, dict) and isinstance(payload.get("total_count"), int):
            total = payload["total_count"]
        if not page:                                  # end of the list
            break
        first = json.dumps(page[0], sort_keys=True)
        if first == last_first:                       # server ignores offset -> do not ask forever
            if pages == 1 and last_len < limit:
                log("# Note: the BMS returns the list without pages - complete in one call")
            else:
                log(f"# WARNING: {path} ignores 'offset' - the list is INCOMPLETE "
                    f"({len(collected)} entries retrieved)")
            break
        last_len = len(page)
        last_first = first
        collected.extend(page)
        pages += 1
        log(f"# {path} offset {offset}: {len(page)} entries")
        if pages >= MAX_PAGES:
            log(f"# WARNING: limit of {MAX_PAGES} pages reached - the list may be incomplete")
            break
        offset += len(page)                           # also works if the BMS caps the limit
        time.sleep(PAGE_PAUSE_S)
    if total is not None:
        if len(collected) + start >= total:
            log(f"# {path}: complete ({len(collected)} of total_count {total})")
        else:
            log(f"# WARNING: {path}: only {len(collected)} of total_count {total} retrieved")
    return collected, 200, None


def datapoint_list(q, section, page_size, reload=False):
    """Complete data point list for the search, stored in ausgabe/datapoints_cache_<section>.json.
    It is fetched from the BMS if it is missing, older than CACHE_MAX_AGE_D days or on reload.
    Returns (entries, status, payload_on_error)."""
    import time
    path = BASE_DIR / "ausgabe" / f"datapoints_cache_{section}.json"
    if not reload and path.exists() and time.time() - path.stat().st_mtime < CACHE_MAX_AGE_D * 86400:
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            log(f"# data point list as of {fmt_local(path.stat().st_mtime * 1000)} (fetch again with --reload)")
            return entries, 200, None
        except (OSError, ValueError):
            pass                                      # unreadable -> fetch again
    log("# fetching the complete data point list - this can take several minutes")
    entries, status, payload = paginate(q, "/api/datapoints", None, page_size)
    if status == 200 and entries:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    return entries, status, payload


# BACnet object types (ASHRAE 135) for the plain text column in the inventory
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

LOG_END_UNLIMITED = 4294967295   # 0xFFFFFFFF = recording without an end


def trend_info(dp):
    """Readable trend information from the field 'trending' of a data point (with_trend=true).
    log_start/log_end are Unix seconds; 4294967295 = unlimited; 0 = not set."""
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

    start = ts(tr.get("log_start"))
    end = ts(tr.get("log_end"), end=True)
    if not start and not tr.get("is_external"):
        start = "kein Zeitfenster"    # no time window; observed: still records continuously (e.g. G13493)
    return {
        "trend_vorhanden": "ja",
        "trend_art": "extern (BACnet-TrendLog im Geraet)" if tr.get("is_external") else "GLT-Trend",
        "trend_aufzeichnung_ab": start,
        "trend_aufzeichnung_bis": end,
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


NUMBER_RE = re.compile(r"[+-]?[\d.,]+([eE][+-]?\d+)?")


def csv_safe(value):
    """Texts that Excel would run as a formula (= + - @ at the start) get a leading apostrophe; numbers stay."""
    if isinstance(value, str) and len(value) > 1 and value.lstrip()[:1] in ("=", "+", "-", "@") \
            and not NUMBER_RE.fullmatch(value.strip()):
        return "'" + value
    return value


class CsvWriter:
    """csv.writer with a semicolon as separator and protection against formulas in texts from the BMS."""
    def __init__(self, fh):
        import csv
        self._writer = csv.writer(fh, delimiter=";")

    def writerow(self, row):
        self._writer.writerow([csv_safe(v) for v in row])

    def writerows(self, rows):
        for row in rows:
            self.writerow(row)


def write_csv(rows, path):
    """CSV for German Excel: semicolon, UTF-8 with BOM, preferred columns first."""
    flat = []
    for r in rows:
        f = flatten(r) if isinstance(r, dict) else {"wert": r}
        ot = f.get("bacnet_addr_detail.object_type")
        if ot not in (None, ""):
            try:
                f["bacnet_objekttyp"] = BACNET_OBJECT_TYPES.get(int(ot), f"Type {ot}")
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
        w = CsvWriter(fh)
        w.writerow(cols)
        w.writerows([f.get(c, "") for c in cols] for f in flat)
    return path, len(flat), len(cols)


# --------------------------------------------------------------------------- Time and trend export

DPID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*")


def parse_time(s, end=False):
    """Time specification -> Unix milliseconds (local time of the computer).
    Allowed: 01.11.2026 | 01.11.2026 06:00[:00] | 2026-11-01[ 06:00[:00]] | now | jetzt | -7d / -12h / -30m
    | Unix seconds | Unix milliseconds. With end=True and a date only: end of that day (inclusive)."""
    import datetime as dt
    s = (s or "").strip()
    if not s:
        raise ValueError("empty time specification")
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
            t = t + dt.timedelta(days=1)      # "to 30.11.2026" includes the whole of 30 November
            return int(t.timestamp() * 1000) - 1
        return int(t.timestamp() * 1000)
    raise ValueError(f"Time specification not recognised: {s!r} (e.g. 01.11.2026 or 01.11.2026 06:00)")


def fmt_local(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y %H:%M:%S")


def fmt_utc(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def num_de(x):
    """Number for German Excel (decimal comma), without unnecessary decimal places."""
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
    """All trend values in the period, section by section.
    - If 'limit' is too large, the BMS responds with HTTP 204 instead of returning fewer values
      (observed at 5000). Therefore the limit is halved on 204 until data arrives; the working
      value is remembered in state['limit'] (applies to all further queries/data points).
    - 204 with a limit that has already worked = no (more) values in the period.
    - Works with ascending and descending order."""
    import time
    path = "/api/trendvalues/" + urllib.parse.quote(dpid, safe="")
    lo, hi = t_from, t_to
    seen, out, typ, pages = set(), [], None, 0
    while lo < hi:
        status, payload = q.request("GET", path, {"mode": "table", "from": lo, "to": hi, "limit": state["limit"]})
        if status == 204:
            if not state.get("proven") and state["limit"] > MIN_TABLE_LIMIT:
                state["limit"] = max(MIN_TABLE_LIMIT, state["limit"] // 2)
                log(f"# the BMS returns nothing for this query size (HTTP 204) - trying limit={state['limit']}")
                time.sleep(PAGE_PAUSE_S)
                continue
            break                                        # no (more) values in the period
        if status != 200:
            return out, typ, status
        page, ptyp = trend_entries(payload)
        typ = typ or ptyp
        if page and not state.get("proven"):
            state["proven"] = True
            log(f"# query size limit={state['limit']} works")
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
            # Diagnosis for unexpected responses (e.g. time stamps in a different format)
            if not out:
                log(f"# Note {dpid}: {len(page)} values received, but none in the period "
                    f"(first t={ts[0]}, period {t_from}..{t_to})")
        if not ts or new == 0 or pages >= MAX_PAGES:     # finished or no new values
            if pages >= MAX_PAGES:
                log(f"# WARNING: {dpid}: limit of {MAX_PAGES} sections reached")
            break
        if ts[0] <= ts[-1]:
            lo = max(ts) + 1                             # ascending: continue towards the end
        else:
            hi = min(ts) - 1                             # descending: continue towards the start
        time.sleep(PAGE_PAUSE_S)
    out.sort(key=lambda e: int(e["t"]))
    return out, typ, 200


def read_dp_list(path):
    """dpids from a text file (one per line, # = comment) or a CSV with a dpid column
    (e.g. a filtered inventory CSV, also saved from Excel; a single column is sufficient)."""
    import csv
    import io
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith(("#", ";"))]
    header = [c.strip().strip('"').lower() for c in re.split(r"[;,\t]", lines[0])] if lines else []
    if "dpid" in header:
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
        result.append((re.split(r"[\s;,]+", l.strip())[0], {}))
    return result


def contains(obj, needle):
    if isinstance(obj, dict):
        return any(contains(v, needle) for v in obj.values())
    if isinstance(obj, list):
        return any(contains(v, needle) for v in obj)
    return needle in fold(str(obj))


def fold(text):
    """Lower case, umlauts written out: 'Zähler' and 'Zaehler' are the same for the search."""
    return (str(text).lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss"))


def search_words(text):
    """Search text -> words that must all occur (in any order); "text in quotation marks" stays together."""
    return [fold(phrase or word) for phrase, word in re.findall(r'"([^"]+)"|([^\s"]+)', text or "")]


def search_datapoints(entries, search="", unit="", building=""):
    """Filters a data point list: all search words, unit (exact, without regard to case) and
    building number (start of the plain text bms_text)."""
    words = search_words(search)
    unit, building = fold(unit or "").strip(), (building or "").strip()
    return [e for e in entries
            if all(contains(e, w) for w in words)
            and (not unit or fold(e.get("unit") or "").strip() == unit)
            and (not building or str(e.get("bms_text") or "").strip().startswith(building))]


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
        log(f"# saved in {path}")
        preview = text if len(text) <= 3000 else text[:3000] + "\n... (shortened, complete in the file)"
        print(preview)
    else:
        print(text)


def show(status, payload, out=None):
    log(f"# HTTP {status} {STATUS_TEXT.get(status, '')}".rstrip())
    output(payload, out)


# --------------------------------------------------------------------------- Certificate command

def cmd_certificate(a, section, configured_fp, cafile):
    try:
        fp, info = fetch_server_cert(a.host, a.timeout)
    except OSError as e:
        sys.exit(f"No connection to {a.host}: {e}")
    fmt = lambda rdns: ", ".join(f"{k}={v}" for rdn in rdns for k, v in rdn)
    print(f"BMS              : {a.host}   (section [{section}] in qanteon.ini)")
    print(f"Issued to        : {fmt(info.get('subject', ()))}")
    print(f"Issuer           : {fmt(info.get('issuer', ()))}")
    print(f"Alternative names: {', '.join(v for _, v in info.get('subjectAltName', ())) or '-'}")
    print(f"Valid until      : {info.get('notAfter', '?')}")
    print(f"SHA-256          : {pretty_fp(fp)}")
    print()

    if configured_fp:
        if norm_fp(configured_fp) == fp:
            print("Fingerprint in qanteon.ini: MATCHES - the connection is trustworthy.")
            return
        print("!!! The fingerprint in qanteon.ini DOES NOT MATCH !!!")
        print(f"    entered: {pretty_fp(configured_fp)}")
        print("    Possible reasons: a different BMS at this address, a renewed certificate - or an attack.")
        if not a.accept:
            print("    Only if you are sure that the new certificate is correct:  ./qanteon.sh certificate --accept")
            sys.exit(2)
    elif cafile and not a.accept:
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
            print(f"Verification against certificate file {cafile}: OK")
            return
        except ssl.SSLError as e:
            print(f"Verification against certificate file {cafile}: FAILED ({e.reason or e})")
            print("-> Easier: use the fingerprint (see below).")
            print()

    print("Compare the fingerprint: log in to the BMS via SSH and run there:")
    print("  openssl s_client -connect 127.0.0.1:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256")
    print("The output must match the SHA-256 value above.")
    print()
    if a.accept:
        ok = True
    elif sys.stdin.isatty():
        ok = input("Does the value match? Then store it in qanteon.ini (y/n): ").strip().lower() in ("y", "yes", "j", "ja")
    else:
        ok = False
    if ok:
        write_ini_value(section, "fingerabdruck", pretty_fp(fp))
        print(f"-> Fingerprint stored in qanteon.ini, section [{section}].")
    else:
        print("-> Not stored.")


# --------------------------------------------------------------------------- main
# former German command names, still accepted
COMMAND_ALIASES = {"zertifikat": "certificate", "inventar": "inventory", "istwert": "live-values"}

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
        description=f"Read client for the Qanteon BMS REST API (v{VERSION}). "
                    "Default values come from qanteon.ini.")
    ap.add_argument("--glt", default=DEFAULT_SECTION,
                    help="section in qanteon.ini (default: glt), e.g. --glt testplant")
    ap.add_argument("--host", default=ini.get("host"), help="IP or name of the BMS (optional :port)")
    ap.add_argument("-u", "--user", default=ini.get("benutzer"), help="BMS user name")
    ap.add_argument("--fingerprint", default=ini.get("fingerabdruck"),
                    help="SHA-256 fingerprint of the server certificate")
    ap.add_argument("--cafile", default=ini.get("zertifikat"),
                    help="alternatively: file with CA certificates (path relative to the project folder)")
    ap.add_argument("--insecure", action="store_true", help="switch off TLS verification (only for tests)")
    ap.add_argument("--timeout", type=int, default=int(ini.get("timeout") or 60))
    ap.add_argument("--out", help="also save the result as a file (e.g. ausgabe/x.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("certificate", aliases=["zertifikat"],
                       help="show the server certificate, check/accept the fingerprint")
    p.add_argument("--accept", "--uebernehmen", action="store_true",
                   help="store the fingerprint in qanteon.ini without asking")
    sub.add_parser("info", help="server info (/api/server-infos) - a good connection test")
    sub.add_parser("sessions", help="active sessions")

    p = sub.add_parser("datapoints", help="data point list")
    p.add_argument("--limit", type=int,
                   help=f"entries per page (default 100, for --all and --search {LIST_PAGE_SIZE})")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--with-trend", action="store_true")
    p.add_argument("--all", action="store_true", help="retrieve all pages")
    p.add_argument("--search", help="search words, all must occur (any order, all fields, case-insensitive; "
                                    '"in quotation marks" = exact phrase); uses the stored data point list, '
                                    f"which is fetched again after {CACHE_MAX_AGE_D} days")
    p.add_argument("--reload", action="store_true", help="with --search: fetch the data point list again")
    p.add_argument("--unit", help="only data points with this unit, e.g. kWh or °C")
    p.add_argument("--building", help="only data points of this building number (start of the plain text)")
    p.add_argument("--filter", help='server-side filter of the BMS, e.g. plantimage::<guid> or component::<id>')

    p = sub.add_parser("inventory", aliases=["inventar"],
                       help="all data points and trend logs as CSV (for Excel) in the folder ausgabe")
    p.add_argument("--limit", type=int, default=LIST_PAGE_SIZE,
                   help=f"entries per page (default {LIST_PAGE_SIZE})")

    p = sub.add_parser("live-values", aliases=["istwert"],
                       help="read current values live from the BACnet devices (via /api/bacprops)")
    p.add_argument("dpids", nargs="*", help="data point IDs, e.g. G15585 G22830")
    p.add_argument("--list", "--liste", help="file with dpids (one per line) or CSV with a dpid column")
    p.add_argument("--all-properties", "--alle-eigenschaften", action="store_true",
                   help="output all BACnet properties instead of only value/status")
    p.add_argument("--max", type=int, default=200, help="maximum number of data points per run (default 200)")

    p = sub.add_parser("dp", help="single data point")
    p.add_argument("dpid", help="data point ID, starts with G")
    p.add_argument("--with-trend", action="store_true")
    p.add_argument("--with-event", action="store_true")

    p = sub.add_parser("trend", help="trend values of one data point")
    p.add_argument("dpid")
    p.add_argument("--mode", choices=["bounds", "table", "chart", "carpetplot"], default="bounds")
    p.add_argument("--from", dest="from_", help="start, e.g. 01.11.2026 or 01.11.2026 06:00")
    p.add_argument("--to", help="end, e.g. 30.11.2026 (date only = whole day)")
    p.add_argument("--limit")
    p.add_argument("--res")
    p.add_argument("--interval")
    p.add_argument("--tlm-index")

    p = sub.add_parser("export", help="export trend values of one or more data points as CSV")
    p.add_argument("dpids", nargs="*", help="data point IDs, e.g. G22830 G22831")
    p.add_argument("--list", "--liste", help="file with dpids (one per line) or CSV with a dpid column (e.g. inventory)")
    p.add_argument("--from", "--von", dest="from_", required=True,
                   help="start, e.g. 01.11.2026 | 01.11.2026 06:00 | relative: --from=-30d")
    p.add_argument("--to", "--bis", default="now", help="end, e.g. 30.11.2026 (whole day) | now (default)")
    p.add_argument("--limit", type=int, default=1000, help="initial query size; reduced automatically on HTTP 204")

    p = sub.add_parser("spec", help="query several data points via PUT /api/datapoints (read-only)")
    p.add_argument("body", help="JSON body, e.g. [{\"dpid\": \"G0000123\"}] or @file.json")

    p = sub.add_parser("get", help="query any permitted GET path")
    p.add_argument("path", help="e.g. /api/trendlogs")
    p.add_argument("--param", action="append", default=[], help="key=value, can be repeated")

    a = ap.parse_args()
    a.cmd = COMMAND_ALIASES.get(a.cmd, a.cmd)

    if not a.host:
        ap.error(f"Host missing: enter it in qanteon.ini, section [{section}], under 'host' or use --host")

    cafile = None
    if a.cafile:
        cafile = Path(a.cafile)
        if not cafile.is_absolute():
            cafile = BASE_DIR / cafile
        if not cafile.exists():
            sys.exit(f"Certificate file not found: {cafile}")
        cafile = str(cafile)

    if a.cmd == "certificate":
        cmd_certificate(a, section, a.fingerprint, cafile)
        return

    if not a.user:
        ap.error(f"User missing: enter it in qanteon.ini, section [{section}], under 'benutzer' or use -u")

    verify = not a.insecure and (ini.get("tls_pruefung") or "ja").strip().lower() not in ("nein", "no", "0", "false")
    if not verify:
        log("# WARNING: TLS verification is switched off")
    elif not a.fingerprint and not cafile:
        sys.exit("No certificate stored yet. Please run  ./1_test_connection.sh  first\n"
                 "(or  ./qanteon.sh certificate ) and accept the fingerprint.")

    opener = build_opener(fingerprint=a.fingerprint, cafile=cafile, verify=verify)
    q = Qanteon(a.host, opener, timeout=a.timeout)

    # Check all input BEFORE a session is opened on the BMS
    get_path = None
    if a.cmd == "get":
        if "?" in a.path:
            sys.exit("Please specify parameters with --param key=value, not with ? in the path.")
        get_path = "/" + a.path.lstrip("/")
        if ".." in get_path or "%" in get_path or "\\" in get_path or \
                not any(r.fullmatch(get_path) for r in READ_ONLY_GET):
            sys.exit(f"Rejected: {get_path} is not on the list of pure read functions.\n"
                     "In this API, GET calls can also trigger actions (e.g. restarting a device).\n"
                     "Permitted paths: see READ_ONLY_GET in qanteon_api.py.")
        if any("=" not in kv for kv in a.param):
            sys.exit("Please specify --param as key=value")
    spec_body = None
    if a.cmd == "spec":
        raw = a.body
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8-sig")
        try:
            spec_body = json.loads(raw)
        except json.JSONDecodeError as e:
            sys.exit(f"spec: invalid JSON ({e})")

    # Data point IDs become part of the URL path -> only allow harmless characters (no .., /, ? etc.)
    if a.cmd in ("dp", "trend") and (not DPID_RE.fullmatch(a.dpid) or ".." in a.dpid):
        sys.exit(f"Invalid data point ID: {a.dpid!r} (expected e.g. G0000123)")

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
            export_range = (parse_time(a.from_), parse_time(a.to, end=True))
        except ValueError as e:
            sys.exit(str(e))
        if export_range[0] >= export_range[1]:
            sys.exit("--to must be after --from")
    if a.cmd in ("export", "live-values"):
        export_dps = [(d, {}) for d in a.dpids]
        if a.list:
            lp = Path(a.list)
            if not lp.is_absolute():
                lp = Path.cwd() / lp if (Path.cwd() / lp).exists() else BASE_DIR / lp
            if not lp.exists():
                sys.exit(f"List not found: {lp}")
            export_dps += read_dp_list(lp)
        bad = [d for d, _ in export_dps if not DPID_RE.fullmatch(d) or ".." in d]
        if bad:
            sys.exit(f"Invalid data point ID(s) in the list: {', '.join(bad[:10])}")
        uniq = {}
        for d, meta in export_dps:
            uniq.setdefault(d, meta)
        export_dps = list(uniq.items())
        if not export_dps:
            print("No data points specified. Give dpids as parameters or use --list <file>.")
            sys.exit(3)
        if a.cmd == "live-values" and len(export_dps) > a.max:
            sys.exit(f"{len(export_dps)} data points - more than --max {a.max}. Every live value is a query "
                     "to the automation device; shorten the list or increase --max deliberately.")

    password = (ini.get("passwort") or "").strip() or os.environ.get("QANTEON_PASSWORD") \
        or getpass.getpass(f"Password for {a.user}@{a.host}: ")
    q.login(a.user, password)
    try:
        if a.cmd == "info":
            show(*q.request("GET", "/api/server-infos"), a.out)

        elif a.cmd == "sessions":
            show(*q.request("GET", "/api/sessions", {"filter": "is_active::true"}), a.out)

        elif a.cmd == "datapoints":
            params = {"limit": a.limit or 100, "offset": a.offset}
            if a.with_trend:
                params["with_trend"] = "true"
            if a.filter:
                params["filter"] = '"' + a.filter.strip('"') + '"'
            searching = a.search or a.unit or a.building
            if not a.all and not searching:
                show(*q.request("GET", "/api/datapoints", params), a.out)
            else:
                base = {k: v for k, v in params.items() if k not in ("limit", "offset")}
                size = a.limit or LIST_PAGE_SIZE
                if searching and not base and not a.offset:
                    collected, status, payload = datapoint_list(q, section, size, a.reload)
                else:
                    collected, status, payload = paginate(q, "/api/datapoints", base, size, a.offset)
                if status != 200:
                    show(status, payload)
                if searching:
                    collected = search_datapoints(collected, a.search, a.unit, a.building)
                log(f"# {len(collected)} entries found")
                output(collected, a.out)

        elif a.cmd == "inventory":
            stamp = __import__("datetime").datetime.now().strftime("%Y-%m-%d_%H%M")
            prefix = f"ausgabe/inventar_{section}_{stamp}"
            # 1) all data points incl. trend and event information
            dps, status, payload = paginate(q, "/api/datapoints",
                                            {"with_trend": "true", "with_event": "true"}, a.limit)
            if status != 200:
                show(status, payload)
            (BASE_DIR / "ausgabe").mkdir(exist_ok=True)
            (BASE_DIR / (prefix + "_datenpunkte.json")).write_text(
                json.dumps(dps, indent=2, ensure_ascii=False), encoding="utf-8")
            enriched = [dict(d, **trend_info(d)) for d in dps if isinstance(d, dict)]
            p, n, c = write_csv(enriched, prefix + "_datenpunkte.csv")
            print(f"Data points : {n:6d} rows, {c} columns -> {p}")
            # Overview by data point type and object type
            from collections import Counter
            by_type = Counter(str(d.get("dp_type", "?")) for d in dps if isinstance(d, dict))
            by_obj = Counter(BACNET_OBJECT_TYPES.get((d.get("bacnet_addr_detail") or {}).get("object_type"), "-")
                             for d in dps if isinstance(d, dict))
            if by_type:
                print("  by dp_type     : " + ", ".join(f"{k} {v}" for k, v in by_type.most_common()))
            if by_obj:
                print("  by BACnet type : " + ", ".join(f"{k} {v}" for k, v in by_obj.most_common()))
            # 2) Trends: from the data points with the field 'trending' (complete, with designation).
            #    /api/trendlogs is not used - it ignores 'offset' and only returns one page.
            keep = ["dpid", "std_text", "bms_text", "dp_type", "unit", "bacnet_addr_detail",
                    "trending", "transfer_to_odbc_trend"]
            trends = [dict({k: d[k] for k in keep if k in d}, **trend_info(d))
                      for d in enriched if d.get("trend_vorhanden") == "ja"]
            p, n, c = write_csv(trends, prefix + "_trends.csv")
            print(f"Trends      : {n:6d} rows, {c} columns -> {p}")
            by_kind = Counter(t["trend_art"] for t in trends)
            if by_kind:
                print("  by kind        : " + ", ".join(f"{k} {v}" for k, v in by_kind.most_common()))
            nowin = sum(1 for t in trends if t["trend_aufzeichnung_ab"] == "kein Zeitfenster")
            print(f"  BMS trends without a time window (record continuously): {nowin}")
            print("The CSV files open in Excel with a double click (separator: semicolon).")

        elif a.cmd == "live-values":
            import time
            stamp = __import__("datetime").datetime.now()
            out = Path(a.out or f"ausgabe/istwerte_{section}_{stamp:%Y-%m-%d_%H%M}.csv")
            if not out.is_absolute():
                out = BASE_DIR / out
            out.parent.mkdir(parents=True, exist_ok=True)
            pick = {"present-value": "wert", "units": "einheit", "status-flags": "status_flags",
                    "reliability": "zuverlaessigkeit", "out-of-service": "ausser_betrieb",
                    "event-state": "ereigniszustand", "object-name": "objektname", "description": "beschreibung"}
            if a.all_properties:
                cols = ["dpid", "std_text", "bms_text", "zeit", "property_id", "property", "displayvalue", "epicsvalue"]
            else:
                cols = ["dpid", "std_text", "bms_text", "zeit", "wert", "einheit", "status_flags",
                        "zuverlaessigkeit", "ausser_betrieb", "ereigniszustand", "objektname", "beschreibung", "fehler"]
            ok = 0
            with open(out, "w", encoding="utf-8-sig", newline="") as fh:
                w = CsvWriter(fh)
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
                    if a.all_properties:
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
            print(f"Live values: {ok} of {len(export_dps)} read -> {out}")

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
                label = "Trend data available" if a.mode == "bounds" else f"{len(stamps)} values"
                print(f"\n{label} from {fmt_local(min(stamps))} to {fmt_local(max(stamps))}"
                      + (f"  (type {typ})" if typ else ""))

        elif a.cmd == "export":
            import time
            t_from, t_to = export_range
            stamp = __import__("datetime").datetime.now().strftime("%Y-%m-%d_%H%M")
            out = Path(a.out or f"ausgabe/export_{section}_{stamp}.csv")
            if not out.is_absolute():
                out = BASE_DIR / out
            out.parent.mkdir(parents=True, exist_ok=True)
            print(f"Period: {fmt_local(t_from)} to {fmt_local(t_to)}, {len(export_dps)} data point(s)")
            cols = ["dpid", "std_text", "bms_text", "zeit", "zeit_utc", "zeitstempel_ms", "wert",
                    "differenz", "typ", "p", "g", "r", "c"]
            total, failed = 0, []
            table_state = {"limit": max(MIN_TABLE_LIMIT, a.limit)}
            with open(out, "w", encoding="utf-8-sig", newline="") as fh:
                w = CsvWriter(fh)
                w.writerow(cols)
                for i, (dpid, meta) in enumerate(export_dps, 1):
                    std_text = meta.get("std_text", "")
                    bms_text = meta.get("bms_text", "")
                    if not std_text and not bms_text:          # look up the designation
                        st, d = q.request("GET", "/api/datapoints/" + urllib.parse.quote(dpid, safe=""))
                        if st == 200 and isinstance(d, dict):
                            d = d if "dpid" in d else next((v for v in d.values() if isinstance(v, dict)), d)
                            std_text, bms_text = d.get("std_text", ""), d.get("bms_text", "")
                    rows, typ, st = fetch_trend_table(q, dpid, t_from, t_to, table_state)
                    if st != 200:
                        failed.append(f"{dpid} (HTTP {st})")
                        log(f"# {dpid}: query failed, HTTP {st} {STATUS_TEXT.get(st, '')}")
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
                    log(f"# [{i}/{len(export_dps)}] {dpid}: {len(rows)} values")
                    time.sleep(PAGE_PAUSE_S)
            print(f"Export: {total} values -> {out}")
            if failed:
                print("Not exported: " + ", ".join(failed))

        elif a.cmd == "spec":
            show(*q.request("PUT", "/api/datapoints", body=spec_body), a.out)

        elif a.cmd == "get":
            params = dict(kv.split("=", 1) for kv in a.param)
            show(*q.request("GET", get_path, params), a.out)
    finally:
        q.logout()


if __name__ == "__main__":
    main()
