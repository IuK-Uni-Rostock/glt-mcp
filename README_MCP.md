# Qanteon MCP Adapter

`qanteon_mcp.py` makes a Qanteon building management system (BMS, German: GLT;
Kieback&Peter) available as an **MCP server**. AI assistants such as Claude Code or
Claude Desktop can use it to search data points, evaluate trends and consumption, read
alarms, create charts and check buildings for manual overrides and defective sensors – **strictly read-only**. The adapter does not change anything in
the BMS.

It builds on the command-line client `qanteon_api.py` and uses the same configuration
(`qanteon.ini`), the same certificate check and the same list of permitted read paths.

> **Note on language:** the adapter is in English. The INI keys, the CSV column names and the
> names of some result files are German because existing evaluations depend on them. German input values such as `jetzt`, `Tag` or `voll` are still accepted.

---

## Contents

1. [Requirements](#requirements)
2. [Setup](#setup)
3. [Example chat](#example-chat)
4. [Tools at a glance](#tools-at-a-glance)
5. [Tools in detail](#tools-in-detail)
6. [Time specifications](#time-specifications)
7. [Output files and cache](#output-files-and-cache)
8. [Security](#security)
9. [BMS peculiarities](#bms-peculiarities)
10. [Troubleshooting](#troubleshooting)
11. [Extending](#extending)

---

## Requirements

- **uv** (Python package manager): `brew install uv` or <https://docs.astral.sh/uv/>.
  On first start, uv automatically installs Python ≥ 3.10 and the dependencies
  `mcp` and `matplotlib` (declared in the script header, no separate virtual environment needed).
- Network access to the BMS (HTTPS, port 443).
- A BMS user account with read rights; a dedicated API user is recommended.

## Setup

### 1. Fill in `qanteon.ini`

Template without a password: copy `qanteon.ini.default` to `qanteon.ini` and adapt it.

Section `[glt]` (name can be chosen freely, see `QANTEON_GLT`):

| Key | Meaning |
|---|---|
| `host` | Address of the BMS, e.g. `10.x.x.x` or host name |
| `benutzer` | BMS user name |
| `passwort` | Password – alternatively leave empty and set `QANTEON_PASSWORD` |
| `fingerabdruck` | SHA-256 fingerprint of the server certificate (step 2) |
| `zertifikat` | optional: CA file instead of a fingerprint |
| `timeout` | optional, seconds (default 60) |

The MCP server **cannot ask for the password interactively**; it must be in the INI file or
in the environment variable.

### 2. Check the certificate (once)

```bash
./1_test_connection.sh
```

Shows the certificate of the BMS and, after confirmation, stores the fingerprint in the INI file.
Without a stored fingerprint (or CA file), the adapter does not start.

### 3. Register with the AI client

**Claude Code** – the project folder already contains `.mcp.json`:

```json
{
  "mcpServers": {
    "qanteon": {
      "command": "uv",
      "args": ["run", "--quiet", "--script", "./qanteon_mcp.py"]
    }
  }
}
```

Start Claude Code in the project folder and approve the server.
After changes to `qanteon_mcp.py`: `/mcp` → `qanteon` → *Reconnect*.

**Claude Desktop** – add the same block to `claude_desktop_config.json` under
`mcpServers`, but with the full path to `qanteon_mcp.py`, and if necessary with
`"env": {"QANTEON_PASSWORD": "…"}`.

### Environment variables

| Variable | Effect |
|---|---|
| `QANTEON_GLT` | INI section of the BMS to be used (default `glt`) |
| `QANTEON_PASSWORD` | Password, if not in the INI file |
| `QANTEON_IDLE_MINUTES` | Log out after this many minutes without a query (default `15`, `0` = stay logged in) |

### Manual test

```bash
uv run --script qanteon_mcp.py      # starts the server (stdio); stop with Ctrl+C
```

`# Qanteon-MCP: logged in to BMS [glt]` appears on stderr.

### Docker

The adapter also runs in a container, without uv and Python on the host:
see **[README_docker.md](README_docker.md)**.

### Running a tool without an AI client

```bash
uv run --script qanteon_mcp.py call trend_chart dpids=G1390,G650 from_time=-24h
```

Parameters are given as `name=value`, lists separated by commas or spaces, yes/no values as
`yes`/`no`. The start scripts `8_create_chart.sh` to `20_check_measurements.sh` use this and ask
for the input interactively. In this mode, a missing password is asked for in the terminal.

---

## Example chat

Ask questions in your own words, in any language the assistant understands. It chooses the
matching tools itself; you do not need to know any data point IDs.

> [!NOTE]
> Building, data points and values in this example are fictitious. The lines marked with 🔧 show
> which tools the assistant calls in the background.

> **👤 You:** The lecture hall in building 12345678 was too cold this morning. What happened?
>
> 🔧 `search_datapoints(search_term="Hörsaal")`<br>
> 🔧 `export_trends(dpids=["G900001", "G900002"], from_time="-24h")`<br>
> 🔧 `show_schedule(dpid="G900003")`
>
> **🤖 Assistant:** The ventilation started too late for the first lecture:
>
> | Time | Room temperature (G900001) | Supply air (G900002) |
> |---|---|---|
> | 06:00 | 16.8 °C | 17.1 °C |
> | 08:00 | 16.9 °C | 24.5 °C |
> | 10:00 | 20.7 °C | 23.0 °C |
>
> According to the time programme G900003, the system only switches on at **07:45** from Monday to
> Friday. The room therefore took until about 10:00 to warm up.

> **👤 You:** Draw me a small chart of this.
>
> 🔧 `trend_chart(dpids=["G900001", "G900002"], from_time="21.12.2026 04:00", to_time="21.12.2026 12:00", title="Lecture hall, Monday morning")`
>
> **🤖 Assistant:** Here is the chart. The supply air temperature jumps at 07:45, the room follows
> slowly:
>
> <img src="docs/example_chart.png" alt="Line chart from 04:00 to 12:00: supply air jumps from 17 to about 25 °C at 07:45, room temperature rises from 17 to 21 °C by noon" width="700">
>
> The image and a CSV file with the values are stored in the folder `ausgabe`.

> **👤 You:** Is it warm enough now?
>
> 🔧 `read_live_values(dpids=["G900001"])`
>
> **🤖 Assistant:** Yes, the room is currently at **21.2 °C** (read live, no fault reported).

> **👤 You:** Then switch the system on at 6 a.m. from tomorrow.
>
> **🤖 Assistant:** I cannot do that, because I only have read access to the BMS. Someone with
> write permission can change it in the Qanteon web interface: time programme **G900003**, first
> switching time Monday to Friday from 07:45 to 06:00.

> **👤 You:** How much heat did the building use last week, day by day?
>
> 🔧 `query_consumption(target="12345678", from_time="14.12.2026", to_time="20.12.2026", interval="day", medium="Fernwärme")`
>
> **🤖 Assistant:** **2,450 kWh** of district heating in total. Monday was highest with 450 kWh,
> Sunday lowest with 230 kWh. The other days were between 310 and 390 kWh.

**More questions to try**

- “What is broken at the moment, and since when?”
- “Is anything in this building switched to manual?”
- “Can I trust the sensors and meters of this building?”
- “Did the building use less electricity this week than last week?”
- “Which building does G900001 belong to?”
- “Show me the schematic of the ventilation system and highlight G900002.”
- “Export the outdoor temperature for November as CSV.”

---

## Tools at a glance

| Tool | Purpose |
|---|---|
| `test_connection` | Check certificate/fingerprint, login, server version |
| `search_datapoints` | Find data points by words, building number and unit |
| `show_datapoint` | Show one data point with trend information |
| `query_trend` | Period of the trend data + CSV export of one data point |
| `export_trends` | Trend values of several data points in one CSV |
| `trend_chart` | Trend chart of 1–6 data points as PNG |
| `read_live_values` | Current values live from the automation stations |
| `create_inventory` | All data points and trend logs as CSV |
| `show_schedule` | Weekly schedule and exceptions of a time programme |
| `read_messages` | Alarms and messages of the last hours |
| `search_properties` | Properties/buildings, including the building of a data point |
| `query_consumption` | Energy/water consumption from the EMS by building and medium |
| `search_plant_images` | Search plant images (schematics) by name |
| `find_plant_images_for_datapoint` | Find plant images that contain a data point |
| `list_plant_image_datapoints` | List the data points of a plant image |
| `draw_plant_image` | Redraw a plant image as SVG, highlight a data point |
| `fault_overview` | Open and flapping faults, grouped by building |
| `compare_consumption` | Consumption of a period compared with an earlier one |
| `find_manual_overrides` | Plants, pumps and valves of a building that are not in automatic mode |
| `check_measurements` | Faulty, frozen or implausible sensors and meters of a building |

Data point IDs start with **G** (e.g. `G1390`). A typical workflow:
`search_properties` or `search_datapoints` → `show_datapoint` →
`trend_chart` / `read_live_values`.

---

## Tools in detail

### `test_connection()`
Reads the server certificate, compares the fingerprint with the INI file and only logs in
if they match. Result: versions of BMS, EMS and database; stored in
`ausgabe/serverinfo_<glt>.json`.

### `search_datapoints(search_term="", limit=100, reload=False, unit="", building="")`
Searches all fields of all data points. **All words must occur, in any order**, e.g.
`"Atrium Zulufttemp"` or `"68006841 Außentemperatur"`. Upper/lower case does not matter, and `ä`
matches `ae`. Text in quotation marks is searched as an exact phrase. `unit` (e.g. `kWh`, `°C`) and
`building` (building number) narrow down the result and also work without a search term. At most
`limit` entries are shown; the complete result is in `ausgabe/search.json`. Without a search term and
filters: the first `limit` data points. The search uses the stored data point list
(`ausgabe/datapoints_cache_<glt>.json`). It is fetched from the BMS if it is missing or older than
7 days, or with `reload=True`; on large installations this takes several minutes.

### `show_datapoint(dpid)`
All properties of a data point including the trend log configuration.

### `query_trend(dpid, from_time="", to_time="now")`
Always determines the period of the available trend data; with `from_time` also a CSV export
(`ausgabe/trend_<dpid>.csv`) and a preview.

### `export_trends(dpids=None, from_time="-24h", to_time="now", source_list="", resolution="full")`
Several data points in one common CSV. `source_list` = file in the project folder with one
dpid per line, or a CSV with a `dpid` column (e.g. an inventory).

- `resolution="full"`: every stored value.
- `resolution="reduced"`: chart mode of the BMS – complete if there are few values;
  for dense trends approx. 4000 points per data point with peaks preserved. **Mandatory for
  values recorded every second** (e.g. server load G57041 ff.), otherwise there will be
  hundreds of thousands of values and hundreds of queries. At most 200 data points.

### `trend_chart(dpids, from_time="-24h", to_time="now", title="", resolution="auto")`
PNG (`ausgabe/Trend_<dpids>_<time>.png`) plus CSV of the values shown.

- Different units → separate subplots with a common time axis (no second y-axis).
- Infrequent values (stored on change) as a step curve; dense series (> 1500 points)
  as a minimum–maximum band with a mean line.
- The value valid at the start of the period is added (looking back up to 7 days).
- A single data point gets min/max markers and the current value in the title.
- `resolution="auto"` (chart mode, fast) or `"full"`.

### `read_live_values(dpids=None, all_properties=False)`
Live values directly from the BACnet devices (max. 200 per run – every value is a query
to the device). Without `dpids`, `export_list.csv` or `export_list.txt` is read.
The BMS refuses live access to the data points of the BMS server itself (G57037 ff., HTTP 420) –
use `trend_chart` for these.

### `create_inventory()`
All data points and trend logs as CSV/JSON (`ausgabe/inventar_<glt>_<time>_*.csv`).
Used by `search_properties` for the number of data points per building.

### `show_schedule(dpid)`
Reads a BACnet schedule: current value, default value, write priority, weekly schedule
Mon–Sun, exceptions (expired ones are marked) and target objects. Raw data in
`ausgabe/schedule_<dpid>.json`.

### `read_messages(hours=24, alarms_only=True, open_only=False, dpid="", max_entries=200)`
Alarms and messages. `alarms_only` hides pure on/off operating messages.
Returns statistics by reason, start/end, value, priority and acknowledgement.
Complete data in `ausgabe/messages_<time>.json`.

At most the latest 10,000 messages can be read (about 5 days, depending on the BMS).

### `fault_overview(hours=120, building="", max_entries=40)`
Condensed answer to “What is broken?” instead of a long list of messages:

- **Open faults** by building, the longest first, with start, duration, number and acknowledgement.
- **Flapping data points:** at least 5 faults within 24 hours, as one line with their number and total
  duration.
- **Buildings with the most faults** and **leakage warnings** of the EMS. Leakage checks that were not
  possible for lack of measuring points are only counted.

Faults that started before the readable period (about 5 days) and are still open do not appear. All
faulty data points as CSV: `ausgabe/faults_<time>.csv`.

### `search_properties(search_term="", buildings_only=False, with_datapoints=True, reload=False)`
Searches the property tree (property → building → building part/room).
Search term: building number, street, name, GUID – or a data point ID; in that case the
building is determined from the number at the start of the data point's plain text.
The numbers of data points per building and plant code (HZ heating, LU ventilation,
EL electrical …) come from the latest inventory.

### `query_consumption(target, from_time="-7d", to_time="now", interval="day", medium="", with_costs=False, reload=False)`
Consumption from the energy management system (EMS); the BMS does the calculations itself
(scaling, formulas, totals across buildings).

- `target`: building number (`54003015`), name/street, GUID, data point ID of a building
  or EMS consumption point (`V65`). Ambiguous names return a list to choose from.
- `interval`: `quarter-hour`, `hour`, `day`, `week`, `month`, `year`. The start is moved to
  the beginning of the interval.
- `medium`: e.g. `electricity`, `district heating`, `water`, `cooling`, or part of the German
  name of the medium in the EMS (e.g. `Elektroenergie`).
- Warns if data collection has apparently stopped (last consumption > 35 days old).
- Costs: the values returned appear to be too high by a factor of 1000 – check the unit in the
  EMS price configuration.

### `compare_consumption(target, from_time="-7d", to_time="now", compare_with="previous", medium="", reload=False)`
Compares the consumption of a period with an earlier one of the same length, separately for each medium:
totals, difference, percentage and a daily table. `target` and `medium` as for `query_consumption`.

| `compare_with` | Comparison period |
|---|---|
| `previous` | The same weekdays before, shifted by whole weeks – e.g. this week against last week |
| `last year` | 52 weeks earlier, therefore also the same weekdays |
| `01.12.2025` | Any start date |

- Up to 31 days, hourly values are compared, beyond that daily values. EMS meter values often arrive with
  a delay of several hours, so **only hours or days with values in both periods** are compared; the result
  states how many.
- The values are **not corrected for weather or public holidays**. Keep this in mind for heat consumption.
- Result as CSV: `ausgabe/comparison_<target>_<time>.csv`.

### `find_manual_overrides(building, search_term="", max_points=400)`
Lists what is **not in automatic mode** in a building, read live from the automation stations:

- **Switches** with an "Auto" state (plant, pump, fan; DDC and BMS) that are set to off, on, day, night or a fixed pump.
- **Manual values** of valves and dampers (data points "… Hand"; "… GLT" if the BMS writes a value).
- **Repair switches** that are switched on.

Data points are recognised by their plain text, plant code and state texts (Kieback&Peter naming). An override can
be intentional; the API does not say who set it, when or why. All checked data points as CSV:
`ausgabe/overrides_<building>_<time>.csv`.

### `check_measurements(building, days=7, search_term="", max_points=200)`
Finds sensors and meters whose values should not be trusted. Suspicious trends are compared with the live value:

- **Faulty** according to the station (e.g. `open-loop`), **implausible** (e.g. room below 5 °C) or **frozen** sensors.
- **Meters** whose reading falls or rises by more than half of the total in a single step.
- **Trend differs from the live value** or is empty: evaluations of this data point may be wrong.
- **Standstill**, listed separately because it is normal when a plant is switched off.

The BMS only records changes above a threshold (often 0.5 °C), so an unchanged trend alone is not reported as a
defect. Only data points with a trend log and with the building number in their plain text can be checked. Findings
as CSV: `ausgabe/measurements_<building>_<time>.csv`.

Both tools send one or two queries for each data point, **one after another**, at most 400 data points per call. They stop
after five failed queries in a row. Use `search_term` for the rest of a large building.

### Plant images
- `search_plant_images(search_term)` – name and GUID.
- `find_plant_images_for_datapoint(dpid, search_terms=None, max_images=60)` – the API has
  no reverse search; candidates whose name contains a search term are checked
  (if not specified, derived from the data point's plain text, e.g. `LU010`).
- `list_plant_image_datapoints(guid)` – data points of an image.
- `draw_plant_image(guid, highlight_dpid="")` – simplified SVG redrawing
  (`ausgabe/PlantImage_<name>.svg`); the first creation sends a query for each component and
  can take several minutes if the BMS is slow. Background graphics of the image (floor plans, diagrams)
  are loaded from the BMS and embedded; files that cannot be loaded are shown as a placeholder.
  Component types without a symbol are not drawn; they are named in the result and below the image.
  The SVG can therefore contain floor plans – only pass it on accordingly.

---

## Time specifications

| Form | Meaning |
|---|---|
| `01.11.2026` | Start of day (DD.MM.YYYY); for `to_time` the whole day |
| `01.11.2026 06:00` | Date with time |
| `-7d`, `-12h`, `-30m` | relative to now |
| `2026-11-01 06:00` | ISO notation |
| `now` | current time |

All times are in the computer's local time; internally, the API works with UTC milliseconds.

---

## Output files and cache

Everything is stored in the folder `ausgabe/` (output):

| File | Contents |
|---|---|
| `Trend_*.png`, `Trend_*.csv` | Charts and their values |
| `export_<glt>_<time>[_reduced].csv` | Exports of several data points |
| `consumption_<target>_<time>.csv` | EMS consumption |
| `comparison_<target>_<time>.csv` | Comparison of two periods, by day |
| `faults_<time>.csv` | Faulty data points of the fault overview |
| `overrides_<building>_<time>.csv` | All checked switches and manual values with their state |
| `measurements_<building>_<time>.csv` | Conspicuous sensors, meters and trend logs |
| `messages_<time>.json`, `schedule_<dpid>.json` | Raw data |
| `datapoints_cache_<glt>.json` | Data point list for the search (cache, 7 days) |
| `facilities.json` | Property tree (cache, refreshed with `reload=True`) |
| `plantimages*.json` | Plant images (cache) |
| `graphics/` | Background graphics of the plant images (cache) |
| `ems_consumption_points.json`, `ems_media.json` | EMS master data (cache) |
| `inventar_*` | Inventory |

CSV files: semicolon, UTF-8 with BOM, German number format – open directly in Excel
(with German regional settings).
Column `c` for trend values: `N` normal, `E`/`S` substitute or start value (ignored in evaluations).

---

## Security

- **Read-only.** Queries use either fixed read paths in the code or the list `READ_ONLY_GET` in
  `qanteon_api.py`, which rejects other paths. Graphics of plant images may only be loaded as single
  image files from `/be_images/` (`READ_ONLY_GRAPHICS`). The adapter does not offer writing methods (PUT/POST/DELETE).
  The only exceptions are internal: login (POST) and logout.
- **Certificate pinning.** Connections are only made if the SHA-256 fingerprint matches.
- **No redirects.** They are not followed, so the session token never reaches another address.
- **Texts from the BMS are not trusted.** CSV texts that Excel would run as a formula get a leading
  apostrophe; plant images only take over valid colours and numbers.
- **One session.** The server logs in once at startup, logs in again automatically on
  HTTP 401 and logs out when it exits. After 15 minutes without a query, it logs out and logs in again
  on the next query (`QANTEON_IDLE_MINUTES`), because the BMS only allows a limited number of sessions. If the process is killed (e.g. on reconnect), the
  session remains on the BMS until it expires.
- **Gentle.** Queries page by page with pauses; live values limited to 200 per run,
  building checks to 400 data points; they stop after five failed queries in a row.
- **Password** never in any output; the INI file does not belong in version control or chats.

---

## BMS peculiarities

Observed on Qanteon 1.14 and taken into account here:

- Trend logs usually store **on change** – an infrequent value is valid until the next one.
  Changes below the threshold of the data point (BACnet property `cov-increment`, often 0.5 °C) are not
  stored, so a trend can stay flat for days although the sensor works.
- Trend and live value can differ permanently (seen: trend at 0 bar, live 1.0 bar). `check_measurements` finds this.
- **Manual overrides:** switches have a state text such as `Auto`, `Hand` or `Aus`. The analogue inputs "… Hand"
  report `reliability` = `no-sensor` when there is no override; then their value has no effect. For the outputs "… GLT",
  a value only counts if `priority-array` contains an entry.
- At the end of the period, the export additionally returns the **current value**.
- `GET /api/trendvalues/<dpid>?mode=chart&res=N` returns all values if there are few; for
  dense trends approx. 4·N points (min/max preserved) and sometimes the last value **before** `from`.
- `GET /api/issues` (messages) **ignores `offset`** – it always returns the latest ones; the
  adapter increases `limit` step by step instead (up to 10,000 ≈ 5 days; the BMS rejects larger queries with HTTP 420).
- Data points **cannot be filtered by property**; the assignment is made via the
  8-digit building number at the start of the plain text (`bms_text`).
- EMS consumption (`/api/consumptions`, `/api/costs`) expects the parameters as JSON in the
  HTTP header **`x-kup-param`**: `{from, to, utility_id, interval, climate_corrected,
  items:[V-ID or property GUID], include_costs}`. Calculated values (B…) and meters (D…)
  are rejected there.
- Licence usage: `GET /api/licensing/info`; server load: `GET /api/sysmonitor` returns
  the data point IDs of the server metrics (CPU, RAM, disk, network), whose values are
  available as trends.

---

## Troubleshooting

| Message | Cause / remedy |
|---|---|
| `No certificate stored yet` | Run `./1_test_connection.sh` |
| `fingerprint … DOES NOT MATCH` | Certificate renewed – or wrong server. Check, then accept again |
| `No password` | Set `passwort` in the INI file or `QANTEON_PASSWORD` |
| `HTTP 420` | Security policy (password expired) – or live reading not permitted (server data points) |
| `HTTP 421` | Too many sessions – stop old MCP instances, wait for expiry |
| `HTTP 400` for a time programme | The data point is not a time programme |
| `Path not permitted` | Path is not in `READ_ONLY_GET` (intentional) |
| Tool missing after a change | Reconnect the MCP server (`/mcp` → Reconnect) |
| Very slow export | Trends recorded every second → `resolution="reduced"` or `trend_chart` |

Log lines (`# …`) go to stderr and appear in the logs of the AI client.

---

## Extending

Create new tools as `async` functions with `@mcp.tool()` in `qanteon_mcp.py`. The AI
assistant sees the docstring – it should state the purpose, parameters and limitations.
Building blocks:

- `_get(path, params=None, headers=None, binary=False)` – read query via the persistent session
  (only paths from `READ_ONLY_GET`, new login on 401; `binary=True`: image files from `READ_ONLY_GRAPHICS`).
- `_cli(*args)` / `_run(*args)` – run commands of `qanteon_api.py` in-process.
- `_error_text(fn)` – runs `fn` in a thread and returns a `RuntimeError` as text.
- `_period(from_time, to_time)`, `_dp_info(dpid)`, `_trend_reduced(...)`, `_properties()`.

- `_fetch_messages(cutoff, dpid="")`, `_consumption_target(...)`, `_consumption_values(...)` – messages and
  EMS consumption for your own evaluations.

Each tool has a number and a start script `<number>_….sh`; add it to the header of `qanteon_mcp.py`, the table
above and `README.md`. The tests check that these match.

**Tests** use fictitious data and need neither a BMS nor `qanteon.ini`. GitHub also runs them on every push:

```bash
uv run --no-project --python 3.12 --with 'mcp<2' --with matplotlib python -m unittest discover -s tests
```

Only add new API paths to `READ_ONLY_GET` after checking them in `API-Documentation.md`
(not part of the public repository because it is derived from the vendor's source code).
Caution: in Qanteon, some GET calls can also trigger actions
(e.g. `/api/reinitdev`, network scans).
