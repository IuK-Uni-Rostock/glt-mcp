"""Tests with fictitious data; no BMS and no qanteon.ini needed.

Run:  uv run --no-project --python 3.12 --with 'mcp<2' --with matplotlib python -m unittest discover -s tests
"""
import asyncio
import contextlib
import datetime as dt
import io
import json
import re
import sys
import tempfile
import time
import unittest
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
