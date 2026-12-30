"""Tests with fictitious data; no BMS and no qanteon.ini needed.

Run:  uv run --no-project --python 3.12 --with 'mcp<2' --with matplotlib python -m unittest discover -s tests
"""
import asyncio
import contextlib
import datetime as dt
import http.server
import io
import json
import re
import sys
import tempfile
import threading
import time
import unittest
import xml.dom.minidom
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import qanteon_api as qa  # noqa: E402
import qanteon_mcp as q  # noqa: E402

UTC = dt.timezone.utc
POINTS = [
    {"dpid": "G900001", "bms_text": "12345678LU001TI001 Hörsaal Raumtemp.", "std_text": "/1/a", "unit": "°C"},
    {"dpid": "G900002", "bms_text": "12345678LU001TI002 Hörsaal Zulufttemp.", "std_text": "/1/b", "unit": "°C"},
    {"dpid": "G900004", "bms_text": "87654321EL001ZQ001 Zähler Hörsaal", "std_text": "/2/a", "unit": "kWh"},
]


def ids(entries):
    return [e["dpid"] for e in entries]


def message(dpid, start, end=None, text="12345678LU001XA001 Test fault", reason="TO_ALARM", event_text="Störung", value="Ausgelöst"):
    events = [{"type": "AUTO", "reason": reason, "text": event_text, "value": value, "created": start.isoformat()}]
    if end:
        events.insert(0, {"type": "AUTO", "reason": "TO_IDLE", "value": "i.O.", "created": end.isoformat()})
    m = {"dpid": dpid, "bms_text": text, "created": start.isoformat(), "events": events}
    if end:
        m["closed"] = end.isoformat()
    return m


class Search(unittest.TestCase):
    def test_words_in_any_order(self):
        self.assertEqual(ids(qa.search_datapoints(POINTS, "Zulufttemp 12345678")), ["G900002"])
        self.assertEqual(ids(qa.search_datapoints(POINTS, "hörsaal")), ["G900001", "G900002", "G900004"])

    def test_phrase(self):
        self.assertEqual(ids(qa.search_datapoints(POINTS, '"Hörsaal Zulufttemp"')), ["G900002"])
        self.assertEqual(qa.search_datapoints(POINTS, '"Zulufttemp Hörsaal"'), [])

    def test_umlauts(self):
        self.assertEqual(ids(qa.search_datapoints(POINTS, "Zaehler Hoersaal")), ["G900004"])

    def test_unit_and_building(self):
        self.assertEqual(ids(qa.search_datapoints(POINTS, unit="KWH")), ["G900004"])
        self.assertEqual(ids(qa.search_datapoints(POINTS, building="12345678")), ["G900001", "G900002"])
        self.assertEqual(qa.search_datapoints(POINTS, building="12345678", unit="kWh"), [])


class Client(unittest.TestCase):
    def dp_list(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "list.csv"
            p.write_text(text, encoding="utf-8")
            return [x[0] for x in qa.read_dp_list(p)]

    def test_export_lists(self):
        self.assertEqual(self.dp_list("dpid\nG1\nG2\n"), ["G1", "G2"])
        self.assertEqual(self.dp_list("# comment\nG1  Heat meter\nG2\n"), ["G1", "G2"])
        self.assertEqual(self.dp_list("std_text;dpid\na;G1\n"), ["G1"])

    def test_time_specifications(self):
        day = qa.parse_time("01.11.2026")
        self.assertEqual(dt.datetime.fromtimestamp(day / 1000), dt.datetime(2026, 11, 1))
        self.assertGreater(qa.parse_time("01.11.2026", end=True), day + 23 * 3600_000)
        with self.assertRaises((ValueError, SystemExit)):
            qa.parse_time("yesterday-ish")

    def test_paging_ends_on_204(self):
        api = mock.Mock()
        api.request.side_effect = [(200, {"items": [{"dpid": "G1"}, {"dpid": "G2"}]}), (204, None)]
        with mock.patch.object(qa, "PAGE_PAUSE_S", 0), contextlib.redirect_stderr(io.StringIO()):
            entries, status, _ = qa.paginate(api, "/api/datapoints", None, 2)
        self.assertEqual((ids(entries), status), (["G1", "G2"], 200))

    def test_only_read_paths(self):
        allowed = lambda p: any(r.fullmatch(p) for r in qa.READ_ONLY_GET)
        self.assertTrue(allowed("/api/datapoints/G1"))
        for path in ("/api/reinitdev", "/api/bacdelobject", "/api/shutdown", "/api/timesync", "/api/datapoints/G1/x"):
            self.assertFalse(allowed(path), path)
            with self.assertRaises(RuntimeError):
                q._get(path)
        graphic = lambda p: bool(qa.READ_ONLY_GRAPHICS.fullmatch(p))
        self.assertTrue(graphic("/be_images/GR_0EG.bmp"))
        for path in ("/be_images/", "/be_images/../api/reinitdev", "/be_images/a/b.png", "/be_images/x.php",
                     "/be_images/%2e%2e.png", "/be_images/x.png?a=b", "/api/reinitdev", "/be_images/x.php/y.png"):
            self.assertFalse(graphic(path), path)
            with self.assertRaises(RuntimeError):
                q._get(path, binary=True)


class Session(unittest.TestCase):
    def setUp(self):
        self.session = q.Session("test")
        self.api = mock.Mock(token="t")
        self.session.api = self.api

    def test_idle_logout(self):
        self.session.last_used = time.monotonic() - 100
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(self.session.logout_if_idle(200))
            self.assertTrue(self.session.logout_if_idle(50))
            self.assertFalse(self.session.logout_if_idle(50))
        self.api.logout.assert_called_once()
        with mock.patch.object(self.session, "login") as login:
            self.session.ensure()
            login.assert_called_once()

    def test_no_logout_during_a_query(self):
        self.session.last_used = time.monotonic() - 100
        with q._lock:
            self.assertFalse(self.session.logout_if_idle(50))
        self.api.logout.assert_not_called()

    def test_logout_on_sigterm(self):
        with mock.patch.object(q, "SESSION", self.session), mock.patch.object(q.os, "_exit") as leave, \
                contextlib.redirect_stderr(io.StringIO()):
            q._terminate(15, None)
        self.api.logout.assert_called_once()
        leave.assert_called_once_with(0)

    def test_setting(self):
        for value, minutes in (("5", 5), ("0", 0), ("abc", 15), ("-1", 0)):
            with mock.patch.dict("os.environ", {"QANTEON_IDLE_MINUTES": value}):
                self.assertEqual(q._idle_minutes(), minutes)


class ToolTest(unittest.TestCase):
    """Runs tools against a fake `_get`, with a temporary output folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in (("OUTPUT", Path(folder.name)), ("_get", self.get)):
            p = mock.patch.object(q, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(qa, "PAGE_PAUSE_S", 0)
        p.start()
        self.addCleanup(p.stop)
        self.queries = []
        self.messages = []

    def get(self, path, params=None, headers=None):
        self.queries.append((path, params))
        if path == "/api/issues":
            if params["limit"] > 10000:
                return 420, None
            return 200, {"filtered_issue_count": len(self.messages), "issues": self.messages[:params["limit"]]}
        if path == "/api/facilities":
            return 200, {"label": "Test", "type": "PROJECT", "guid": "p", "children": [
                {"label": "12345678 Lecture building", "type": "BUILDING", "guid": "b", "children": []}]}
        if path == "/api/consumption-datapoints":
            return 200, [{"id": "V1", "name": "Meter", "utility_id": 1, "facility_id": "b"}]
        if path == "/api/consumptions":
            return self.consumption(json.loads(headers["x-kup-param"]))
        raise AssertionError(path)

    def consumption(self, param):
        """1 kWh per hour; the last 4 hours of the later period have not arrived yet."""
        t, end = dt.datetime.fromisoformat(param["from"]), dt.datetime.fromisoformat(param["to"])
        if t.month == 12 and t.day >= 14:
            end -= dt.timedelta(hours=4)
        values = []
        while t < end:
            values.append({"timestamp": t.isoformat(), "value": 1.0})
            t += dt.timedelta(hours=1)
        return 200, {"unit": "kWh", "utility": {"id": 1, "name": "Elektro", "unit": "kWh"}, "items": [{"values": values}]}


class Faults(ToolTest):
    def test_overview(self):
        now = dt.datetime.now(UTC)
        h = lambda n: now - dt.timedelta(hours=n)
        self.messages = [message("G900010", h(n), h(n - 0.5)) for n in range(1, 7)]              # flapping
        self.messages += [message("G900011", h(8), text="12345678LU001XA002 Pump")]              # open
        self.messages += [message(None, h(9), text="12345678WUA Water", reason="LEAKAGE",
                                  event_text="Leakage not detected because there are no measuring points available.")]
        self.messages += [message("G900012", h(10), reason="TO_OPERATION")]                      # not a fault
        text = asyncio.run(q.fault_overview(hours=24))
        self.assertIn("7 messages from 2 data points, 1 open, 1 flapping", text)
        self.assertIn("12345678 Lecture building", text)
        self.assertIn("G900011 | 12345678LU001XA002 Pump | Ausgelöst", text)
        self.assertIn("1 meters could not be checked", text)
        self.assertNotIn("G900012", text)
        self.assertIn("0 messages", asyncio.run(q.fault_overview(hours=24, building="99999999")))

    def test_query_limit(self):
        """The BMS rejects more than 10000 messages per query (HTTP 420)."""
        now = dt.datetime.now(UTC)
        self.messages = [message("G900010", now - dt.timedelta(seconds=i), now) for i in range(10500)]
        text = asyncio.run(q.read_messages(hours=100, max_entries=1))
        self.assertIn("only the latest 10000 of 10500", text)

    def test_most_within_24h(self):
        t = dt.datetime(2026, 12, 1)
        starts = [t, t + dt.timedelta(hours=30), t + dt.timedelta(hours=31), t + dt.timedelta(hours=54)]
        self.assertEqual(q._most_within_24h(starts), 3)
        self.assertEqual(q._most_within_24h([]), 0)


class Comparison(ToolTest):
    def periods(self, start, end, how="previous"):
        return q._comparison_periods(start.timestamp() * 1000, end.timestamp() * 1000, how)

    def test_periods(self):
        start = dt.datetime(2026, 12, 14)
        s, e, other, hourly = self.periods(start, dt.datetime(2026, 12, 16, 10, 30))
        self.assertEqual((s, e, other, hourly), (start, dt.datetime(2026, 12, 16, 10), dt.datetime(2026, 12, 7), True))
        s, e, other, _ = self.periods(start, dt.datetime(2026, 12, 20, 23, 59, 59), "last year")
        self.assertEqual(e, dt.datetime(2026, 12, 21))
        self.assertEqual((s - other).days, 364)
        self.assertEqual(s.weekday(), other.weekday())
        self.assertFalse(self.periods(dt.datetime(2026, 9, 1), start)[3])
        self.assertEqual(self.periods(start, dt.datetime(2026, 12, 15), "01.12.2025")[2], dt.datetime(2025, 12, 1))
        with self.assertRaises(RuntimeError):
            self.periods(start, start + dt.timedelta(minutes=10))
        with self.assertRaises(RuntimeError):
            self.periods(start, dt.datetime(2026, 12, 15), "whenever")

    def test_only_common_hours(self):
        text = asyncio.run(q.compare_consumption("12345678", "14.12.2026", "14.12.2026"))
        self.assertIn("A 20 | B 20 | difference 0 kWh (+0,0 %)", text)
        self.assertIn("20 of 24 hours", text)

    def test_unclear_target(self):
        self.assertIn("No building/property found", asyncio.run(q.compare_consumption("nowhere", "14.12.2026", "14.12.2026")))


class Security(unittest.TestCase):
    def test_redirect_is_not_followed(self):
        received = []

        class Target(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        class Redirect(Target):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target.server_port}/other")
                self.end_headers()

        target, source = (http.server.HTTPServer(("127.0.0.1", 0), h) for h in (Target, Redirect))
        for server in (target, source):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        for options in ({"fingerprint": "00" * 32}, {"verify": False}, {}):
            api = qa.Qanteon("bms", qa.build_opener(**options), timeout=5)
            api.base, api.token = f"http://127.0.0.1:{source.server_port}", "secret"
            self.assertEqual(api.request("GET", "/api/x")[0], 302)
        self.assertEqual(received, [])

    def test_csv_formulas(self):
        for text in ("=1+1", "+cmd|x", "-A1", "@SUM(A1)", " =1+1"):
            self.assertEqual(qa.csv_safe(text), "'" + text)
        for value in ("-5,3", "+7", "-1.5e-3", "-", "", "Zähler = 1", -5.3, None):
            self.assertEqual(qa.csv_safe(value), value)

    def test_svg_injection(self):
        bad = '1"/><script>alert(1)</script><rect x="0'
        prop = {"text": bad, "text_width": bad, "text_height": bad, "text_color": "#" + bad, "fill_color": "#" + bad,
                "d1": "#" + bad, "direction": bad, "label_text": bad, "plantimage_link": bad,
                "connection_is_plantimage": "True"}
        types = ["statictext", "sensor", "guardian", "setpoint", "fan", "valve", "ducttpiece", "pipeend", "airregister"]
        image = {"width": bad, "height": bad, "background": {"color": "#" + bad},
                 "canvas": [{"type": "rectangle", "posX": bad, "posY": bad, "width": "5", "height": "5",
                             "line_width": bad, "line_color": "#" + bad, "fill_color": "#" + bad},
                            {"type": "path", "points": [bad, "1,2"]},
                            {"type": "image", "path": bad, "posX": 0, "posY": 0, "width": 90, "height": 9}],
                 "connectors": [{"type": "pipe", "color": "#" + bad, "lines": [[bad, "1,2"]]}],
                 "components": [{"id": bad + t, "type": t, "posX": bad, "posY": 1, "properties": prop,
                                 "textarea": {"posX": bad, "posY": bad, "properties": {"textarea_width": bad}}}
                                for t in types]}
        comps = {bad + t: [{"dpid": bad, "bms_text": bad, "unit": bad}] for t in types}
        svg, _ = q.svg_renderer.render(image, comps, {}, bad, bad)
        elements = {e.tagName for e in xml.dom.minidom.parseString(svg).getElementsByTagName("*")}
        self.assertNotIn("script", elements)

    def test_plant_image_graphics(self):
        """Graphics are embedded, unknown files get a placeholder, foreign paths are not queried."""
        png, asked = b"\x89PNG....", []
        image = {"width": 100, "height": 100, "canvas": [
                     {"type": "image", "path": "/api/reinitdev", "posX": 0, "posY": 0, "width": 9, "height": 9},
                     {"type": "image", "path": "/be_images/b.jpg", "posX": 0, "posY": 0, "width": 9, "height": 9}],
                 "background": {"image": {"path": "/be_images/a.png", "posX": 0, "posY": 0, "width": 99, "height": 99}}}

        def get(path, params=None, headers=None, binary=False):
            asked.append(path)
            return (200, png) if path.endswith("a.png") else (200, b"<html>login</html>")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(q, "OUTPUT", Path(d)), mock.patch.object(q, "_get", get):
            found, missing = q._graphics(image)
            self.assertEqual(q._graphics(image)[0], found)
        self.assertEqual(asked, ["/be_images/a.png", "/be_images/b.jpg", "/be_images/b.jpg"])
        self.assertEqual(missing, ["/api/reinitdev", "/be_images/b.jpg"])
        svg, _ = q.svg_renderer.render(image, graphics=found)
        self.assertEqual(svg.count("<image "), 1)
        self.assertIn("data:image/png;base64,", svg)

    def test_svg_labels(self):
        """Labels sit opposite the symbol, status symbols stay small, data point lists cover nothing."""
        r = q.svg_renderer
        part = lambda typ, x=100, **p: {"type": typ, "id": typ, "posX": x, "posY": 200, "properties": p}
        self.assertEqual(r.label_x(part("sensor", alignment="LEFT", text_width=80)), 120)
        self.assertEqual(r.symbol_x(part("sensor", alignment="LEFT", text_width=80)), 100)
        self.assertEqual(r.label_x(part("sensor", alignment="RIGHT", text_width=80)), 100)
        self.assertEqual(r.symbol_x(part("sensor", alignment="RIGHT", text_width=80)), 180)
        self.assertEqual(r.boxes(part("actualdigitalvalue", show_mode="SYMBOL")), [(100, 200, 20, 20)])
        turned = lambda a: r.boxes(part("statictext", text="Control", text_width=140, text_height=20, rotate=a))
        self.assertEqual(turned(-90), [(100, 60, 20, 140)])
        self.assertEqual(turned(90), [(80, 200, 20, 140)])
        self.assertEqual(r.free_place(50, 50, 80, 20, [], 500, 500), (50, 50))
        x, y = r.free_place(50, 50, 80, 20, [(60, 55, 80, 20)], 500, 500)
        self.assertTrue(x + 80 <= 60 or x >= 140 or y + 20 <= 55 or y >= 75)

    def test_svg_geometry(self):
        """Pipe components occupy 40x40 pixels, T-pieces and valves point upwards in their basic form."""
        part = lambda typ, **p: q.svg_renderer.symbol({"type": typ, "posX": 100, "posY": 200, "properties": p})
        self.assertIn("translate(120.0,220.0) rotate(0)", part("pump", direction="RIGHT"))
        self.assertIn("translate(140.0,240.0) rotate(0)", part("fan", direction="RIGHT"))
        for typ in ("pipetpiece", "valve"):
            self.assertIn("translate(120.0,220.0) rotate(0)", part(typ, direction="UP"))
            self.assertIn("rotate(270)", part(typ, direction="LEFT"))
        # INPUT: pipe continues in the direction of the arrow, OUTPUT: pipe comes from behind
        self.assertIn('<rect x="0" y="-3" width="20"', part("pipeend", direction="UP", inout_type="INPUT"))
        self.assertIn('<rect x="-20" y="-3" width="20"', part("pipeend", direction="UP", inout_type="OUTPUT"))

    def test_svg_colours(self):
        self.assertEqual(q.svg_renderer.col("#80FF0000"), ("#FF0000", 0.502))
        self.assertEqual(q.svg_renderer.pts(["1, 2", "-3.5,4"]), "1,2 -3.5,4")


class BuildingChecks(unittest.TestCase):
    DAY = 86400_000
    AUTO = [{"state_num": 1, "state_text": "Auto "}, {"state_num": 2, "state_text": "Aus"}, {"state_num": 3, "state_text": "Ein"}]

    def point(self, typ, text, **more):
        return {"dpid": "G900001", "dp_type": typ, "bms_text": "12345678" + text, **more}

    def test_override_kind(self):
        kind = lambda *a, **k: q._override_kind(self.point(*a, **k))
        self.assertEqual(kind("MI", "HZ100HS001 Pumpe Schalter DDC", state_texts=self.AUTO), "switch")
        self.assertEqual(kind("BI", "KA101HS001 Pumpe Schalter DDC", text_0="Hand", text_1="Auto"), "switch")
        self.assertEqual(kind("BI", "KA110HS001 Pumpe Rep.-Schalter", text_0="", text_1="Rep.-Schalter"), "repair")
        self.assertEqual(kind("AI", "HZU04HV001 HK Regelventil Hand"), "value")
        self.assertEqual(kind("AO", "HZU04HV001 HK Regelventil GLT"), "bms value")
        self.assertIsNone(kind("MO", "HZ101XI098 HK Pumpe Betriebsart", state_texts=self.AUTO))
        self.assertIsNone(kind("AI", "HZ101TI001 HK Vorlauftemperatur"))

    def test_override_state(self):
        sw = self.point("MI", "HZ100HS001 Pumpe Schalter DDC", state_texts=self.AUTO)
        state = lambda v: q._override(sw, "switch", {"present-value": v})
        self.assertEqual([state("1"), state("2"), state("7"), state(None)], ["", "Aus", None, None])
        hand = self.point("BI", "KA101HS001 Pumpe Schalter", text_0="Hand", text_1="Auto")
        self.assertEqual(q._override(hand, "switch", {"present-value": "0 => inactive"}), "Hand")
        self.assertEqual(q._override(hand, "switch", {"present-value": "1 => active"}), "")
        valve = self.point("AI", "HZU04HV001 HK Regelventil Hand", unit="%")
        self.assertEqual(q._override(valve, "value", {"present-value": "30.0", "reliability": "0 => no-fault-detected"}), "30 %")
        self.assertEqual(q._override(valve, "value", {"present-value": "30.0", "reliability": "1 => no-sensor"}), "")
        out = self.point("AO", "HZU04HV001 HK Regelventil GLT", unit="%")
        self.assertEqual(q._override(out, "bms value", {"present-value": "70", "priority-array": "(null,null)"}), "")
        self.assertEqual(q._override(out, "bms value", {"present-value": "70", "priority-array": "(null,70.0)"}), "70 %")

    def assess(self, kind, unit, values, text="HZ100TI001 Vorlauftemperatur", **props):
        e = self.point("AI", text, unit=unit)
        return [c for c, _ in q._assess(e, kind, values, 0, 7 * self.DAY, props)]

    def test_sensors(self):
        flat = [(-self.DAY, 21.5, "N"), (7 * self.DAY, 21.5, "N")]
        ok = {"reliability": "0 => no-fault-detected", "cov-increment": "0.5"}
        self.assertEqual(self.assess("sensor", "°C", flat, **ok, **{"present-value": "21.5"}), ["frozen"])
        self.assertEqual(self.assess("sensor", "°C", flat, **ok, **{"present-value": "21.8"}), [])        # below the COV threshold
        self.assertEqual(self.assess("sensor", "°C", flat, **ok, **{"present-value": "35"}), ["trend"])
        self.assertEqual(self.assess("sensor", "°C", flat, reliability="4 => open-loop"), ["fault"])
        self.assertEqual(self.assess("sensor", "°C", []), ["trend"])
        busy = [(i * 3600_000, 21 + i % 3, "N") for i in range(168)]
        self.assertEqual(self.assess("sensor", "°C", busy), [])
        cold = [(i * 3600_000, i % 3, "N") for i in range(168)]
        self.assertEqual(self.assess("sensor", "°C", cold, "LR101TI001 Raumtemperatur"), ["implausible"])
        self.assertEqual(self.assess("sensor", "bar", [(-1, 0, "N"), (7 * self.DAY, 0, "N")], **{"present-value": "0"}), ["standstill"])

    def test_counters(self):
        rising = [(i * 3600_000, 100 + i, "N") for i in range(168)]
        self.assertEqual(self.assess("counter", "kWh", rising), [])
        self.assertEqual(self.assess("counter", "kWh", rising[:80] + [(t, 5, c) for t, _, c in rising[80:]]), ["counter"])
        self.assertEqual(self.assess("counter", "kWh", rising[:80] + [(t, v + 900, c) for t, v, c in rising[80:]]), ["counter"])
        self.assertEqual(self.assess("counter", "kWh", [(0, 7, "N"), (7 * self.DAY, 7, "N")]), ["standstill"])

    def test_setpoints_are_skipped(self):
        kind = lambda text, unit: q._sensor_kind(self.point("AI", text, unit=unit))
        self.assertEqual(kind("HZ100TI001 Vorlauftemperatur", "°C"), "sensor")
        self.assertEqual(kind("HZ100QI001 WMZ Energie", "kWh"), "counter")
        for text in ("HZ100XS001 Sollwert", "HZ100TI001 VL-Temp. Sollwert", "LR1XA099 Raum-Temp. min"):
            self.assertIsNone(kind(text, "°C"))

    def test_stops_when_the_bms_is_overloaded(self):
        def query(e):
            calls.append(e)
            raise RuntimeError(error)
        with mock.patch.object(q.qa, "PAGE_PAUSE_S", 0):
            for error, n in (("HTTP 503", q.MAX_FAILURES), ("no answer from the station", 20)):
                calls = []
                _, errors, stopped = q._query_each(list(range(20)), query)
                self.assertEqual((len(calls), len(errors), stopped), (n, n, n < 20))

    def test_unknown_symbols(self):
        part = lambda typ, i: {"type": typ, "id": i, "posX": 0, "posY": 0, "properties": {}}
        image = {"width": 400, "height": 300, "components": [part("pump", "a"), part("newtype", "b"), part("newtype", "c")]}
        self.assertEqual(q.svg_renderer.unknown_types(image), {"newtype": 2})
        self.assertIn("newtype (2)", q.svg_renderer.render(image)[0])


class Consistency(unittest.TestCase):
    """Tools, numbered scripts and documentation must match."""

    def setUp(self):
        self.tools = {t.name for t in asyncio.run(q.mcp.list_tools())}
        self.numbered = {int(n): t for n, t in re.findall(r"^ +(\d+) (\w+) ", q.__doc__, re.M)}
        self.scripts = {int(p.name.split("_")[0]): p.read_text(encoding="utf-8") for p in ROOT.glob("[0-9]*_*.sh")}

    def test_numbers(self):
        self.assertEqual(set(self.numbered.values()), self.tools)
        self.assertEqual(set(self.numbered), set(self.scripts))
        self.assertEqual(sorted(self.numbered), list(range(1, len(self.tools) + 1)))

    def test_scripts_call_their_tool(self):
        for n, text in self.scripts.items():
            for tool in re.findall(r"run_tool (\w+)", text):
                self.assertEqual(tool, self.numbered[n])

    def test_documentation(self):
        mcp, readme = ((ROOT / f).read_text(encoding="utf-8") for f in ("README_MCP.md", "README.md"))
        for tool in self.tools:
            self.assertIn(f"| `{tool}` |", mcp)
        for p in ROOT.glob("[0-9]*_*.sh"):
            self.assertIn(p.name, readme)


if __name__ == "__main__":
    unittest.main()
