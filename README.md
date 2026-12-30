# Qanteon API Client

**Read-only access to the REST API of Qanteon building management systems (Kieback&Peter)**

Version 1.7.0 · 30 December 2026 · [GPL-3.0](LICENSE)

> [!IMPORTANT]
> **Looking for the MCP adapter for AI assistants? → [README_MCP.md](README_MCP.md)**
>
> The adapter `qanteon_mcp.py` is the main part of this project. Its setup, its tools and an
> [example chat](README_MCP.md#example-chat) are described there. This page only describes the
> interface to the BMS that the adapter is based on: the client `qanteon_api.py`, its settings and the
> start scripts.

The client is a small program that logs in to a Qanteon building management system (BMS; German: GLT) and
retrieves data points, values and trend/meter data via the REST API. It **does not change anything
in the BMS**.

- **Start scripts** for the most common tasks: search, live values, trends, charts, alarms, consumption
- **Results as CSV, JSON, PNG or SVG**; the CSV files open directly in (German) Excel
- **Works with any Qanteon BMS:** only address, user and certificate fingerprint are configured,
  [several BMSs](#several-bmss) are possible

> [!NOTE]
> The settings in `qanteon.ini`, the CSV column names and the names of the result files are German
> because existing evaluations depend on them. The former German commands and options
> (e.g. `istwert`, `--von`, `--bis`) still work.

## Contents

1. [Quick start](#quick-start)
2. [Scripts at a glance](#scripts-at-a-glance)
3. [Setup](#setup)
4. [Using the scripts](#using-the-scripts)
5. [Time specifications](#time-specifications)
6. [Columns of the export CSV](#columns-of-the-export-csv)
7. [Your own calls with qanteon.sh](#your-own-calls-with-qanteonsh)
8. [Several BMSs](#several-bmss)
9. [Security and effects on the running BMS](#security-and-effects-on-the-running-bms)
10. [Files in this folder](#files-in-this-folder)

---

## Quick start

```bash
cp qanteon.ini.default qanteon.ini    # create the settings file
chmod 600 qanteon.ini                 # only you can read it
# enter "host" and "benutzer" (user name) in qanteon.ini, then:
./1_test_connection.sh                # check the certificate, test the login
./2_search_datapoints.sh              # find data points
```

The individual steps are explained under [Setup](#setup).

## Scripts at a glance

| Script | Purpose | Needs |
|---|---|---|
| **Basic functions** | | |
| [`1_test_connection.sh`](1_test_connection.sh) | Check certificate, test login, server info | Python |
| [`2_search_datapoints.sh`](2_search_datapoints.sh) | Find data points by search term | Python |
| [`3_show_datapoint.sh`](3_show_datapoint.sh) | Show one data point with all details | Python |
| [`4_query_trend.sh`](4_query_trend.sh) | Trend/meter values of one data point | Python |
| [`5_create_inventory.sh`](5_create_inventory.sh) | **All** data points and trend logs as CSV for Excel | Python |
| [`6_read_live_values.sh`](6_read_live_values.sh) | Current values live from the automation stations | Python |
| **Evaluations** | | |
| [`7_create_export.sh`](7_create_export.sh) | Trend/meter values of several data points as CSV | Python |
| [`8_create_chart.sh`](8_create_chart.sh) | Trend chart of 1 to 6 data points (PNG) | uv |
| [`9_show_schedule.sh`](9_show_schedule.sh) | Weekly schedule and exceptions of a time programme | uv |
| [`10_read_messages.sh`](10_read_messages.sh) | Alarms and messages | uv |
| [`11_search_properties.sh`](11_search_properties.sh) | Find properties and buildings | uv |
| [`12_query_consumption.sh`](12_query_consumption.sh) | Energy and water consumption (EMS) | uv |
| **Plant images (schematics)** | | |
| [`13_search_plant_images.sh`](13_search_plant_images.sh) | Find plant images by name | uv |
| [`14_find_plant_images.sh`](14_find_plant_images.sh) | Find plant images containing a data point | uv |
| [`15_list_plant_image_datapoints.sh`](15_list_plant_image_datapoints.sh) | Data points of a plant image | uv |
| [`16_draw_plant_image.sh`](16_draw_plant_image.sh) | Redraw a plant image as SVG | uv |
| **Overview and comparison** | | |
| [`17_show_faults.sh`](17_show_faults.sh) | Open and flapping faults by building | uv |
| [`18_compare_consumption.sh`](18_compare_consumption.sh) | Compare the consumption of two periods | uv |
| **Building checks** | | |
| [`19_find_manual_overrides.sh`](19_find_manual_overrides.sh) | Plants, pumps and valves that are not in automatic mode | uv |
| [`20_check_measurements.sh`](20_check_measurements.sh) | Faulty sensors, meters and trend logs of a building | uv |

---

## Setup

### Step 1: Check Python (once)

```bash
python3 --version
```

Version **3.8 or newer** is required; scripts 1 to 7 need no additional packages. If Python is
missing, install it from <https://www.python.org> or with your system's package manager. If the
project folder contains a virtual environment named `venv`, the scripts use that one first.

Scripts 8 to 20 use the functions of the MCP adapter and need **uv**. It installs the required
packages automatically on first use (internet access needed once):

```bash
brew install uv      # or see https://docs.astral.sh/uv/
```

### Step 2: Enter address, user name and password

Copy the template and restrict access to the file:

```bash
cp qanteon.ini.default qanteon.ini
chmod 600 qanteon.ini
```

Open `qanteon.ini` in a text editor and fill in the section `[glt]`:

```ini
[glt]
host = 10.1.2.3
benutzer = jdoe
passwort =
fingerabdruck =
```

| Key | Meaning |
|---|---|
| `host` | IP address or name of the BMS, without `https://` |
| `benutzer` | BMS user name, the same one you use for the Qanteon web interface |
| `passwort` | Password; it is best to leave it empty (see below) |
| `fingerabdruck` | Certificate fingerprint; leave it empty, it is entered automatically in step 3 |

Leading and trailing spaces are ignored. Do **not** use quotation marks.

**Three ways to provide the password:**

1. **Recommended:** leave `passwort =` empty. The program then asks for it at every start. The
   input is invisible (no asterisks appear), this is normal.
2. **Environment variable:** set `QANTEON_PASSWORD`.
3. **In the file:** only for automatic queries without user input, e.g. scheduled jobs.

> [!CAUTION]
> A password in `qanteon.ini` is stored as plain text. Make sure that only authorised persons can
> read the file, and preferably use a separate BMS user with read-only rights.

### Step 3: Test the connection and confirm the certificate (once per BMS)

The computer must be able to reach the BMS, e.g. via VPN.

```bash
./1_test_connection.sh
```

**Part 1** shows the certificate of the BMS, including its fingerprint:

```text
SHA-256          : 4A:7C:...:E1
```

Every BMS has its own certificate. To be sure that you are really talking to *your* BMS, compare
this value once with the value shown by the BMS itself. Log in to the BMS via SSH and enter:

```bash
openssl s_client -connect 127.0.0.1:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256
```

Without SSH access: click the padlock or certificate warning in the browser, show the certificate
and compare the SHA-256 fingerprint.

If both values match, type `y` and press Enter. The fingerprint is stored in `qanteon.ini` and
checked on every connection. You will not be asked again.

**Part 2** logs in and shows the server info:

```text
# logged in as jdoe (userid=..., session_id=...)
# HTTP 200 OK
{ ...version information... }
```

#### Typical errors

| Message | Cause and solution |
|---|---|
| `Login failed: HTTP 403` | Wrong user name or password |
| `Login failed: HTTP 420` | Password must be changed in the web interface |
| `Login failed: HTTP 421` | Too many open sessions, wait a moment |
| `Login failed: HTTP 423` | User is locked |
| `No connection to ...` | BMS not reachable: VPN active? Correct IP address? |
| `No certificate stored yet` | Repeat step 3 and confirm with `y` |
| `Fingerprint does not match` | A different BMS is answering at this address, the certificate was renewed, or someone is intercepting the connection. **Clarify first**, then if appropriate run `./qanteon.sh certificate --accept` |

---

## Using the scripts

All results are stored in the folder `ausgabe`. Data point IDs (`dpid`) start with `G`, e.g. `G15585`.

### Inventory: get an overview (5)

`5_create_inventory.sh` retrieves all data points with trend and message information:

| File | Content |
|---|---|
| `inventar_<glt>_<date>_datenpunkte.csv` | One line per data point |
| `inventar_<glt>_<date>_trends.csv` | Only data points with a trend |
| `inventar_<glt>_<date>_datenpunkte.json` | Raw data |

**Important columns:** `dpid` (the ID for all further queries), `std_text` (plant designation),
`dp_type`, `bacnet_objekttyp`, `device_id`, `object_instance`.

**Trend columns:**

| Column | Meaning |
|---|---|
| `trend_art` | `GLT-Trend` = recorded by the BMS, `extern` = BACnet TrendLog object in the automation device |
| `trend_aufzeichnung_ab` | Start of recording; `kein Zeitfenster` (no time window) = records continuously (observed on the BMS) |
| `trend_aufzeichnung_bis` | End of recording; `unbegrenzt` (unlimited) = continues, empty = not set |

> [!TIP]
> Open the CSV file in Excel with a double click, switch on *Data → Filter* right away and filter by
> text, type or device.

The query runs page by page with short pauses and puts hardly any load on the BMS.

### Search and details (2, 3)

**`2_search_datapoints.sh`** finds data points by one or more words, e.g. `Zähler` or `Atrium Zulufttemp`
(the texts in the BMS are usually German). All words must occur, in any order; `ä` matches `ae`. The result
can be limited to a building number and a unit. Complete result: `ausgabe/search.json`.

The first search fetches the complete data point list from the BMS, which can take several minutes.
The list is then used for 7 days, so further searches are fast. To fetch it again:

```bash
./qanteon.sh datapoints --search kWh --reload
```

On the command line, `--unit` and `--building` are the filters; quotation marks search for an exact phrase:

```bash
./qanteon.sh datapoints --search "Zulufttemp Atrium" --unit °C --building 12345678
./qanteon.sh datapoints --search '"Atrium Zulufttemp"'
```

**`3_show_datapoint.sh`** shows all details of a data point including trend information.
Result: `ausgabe/dp_<ID>.json`.

### Live values (6)

`6_read_live_values.sh` reads the current values directly from the BACnet devices, like the
properties window of the web interface: value, unit, status flags, reliability, out of service.
Enter IDs or use the export list. Result: `ausgabe/istwerte_<glt>_<date>.csv`.

Every value is a live query to the device. Therefore a run is limited to 200 data points (can be
changed with `--max`), with short pauses in between. All BACnet properties of one data point:

```bash
./qanteon.sh live-values G15585 --all-properties
```

### Trends, exports and charts (4, 7, 8)

**`4_query_trend.sh`** first shows the period for which trend data of a data point is available, then
asks for the period to export. Result: `ausgabe/trend_<ID>.csv`.

**`7_create_export.sh`** exports several data points at once:

1. Define the data points in one of two ways:
   - Enter one `dpid` per line in `export_list.txt`, e.g. `G22830`.
   - Filter the inventory CSV in Excel (e.g. all meters) and save it as `export_list.csv` in the
     project folder (*Save as → CSV UTF-8* or *CSV (delimited)*). If this file exists, it takes
     precedence.
2. Run the script and enter the period.
3. Result: `ausgabe/export_<glt>_<date>.csv`, see [columns](#columns-of-the-export-csv).

**`8_create_chart.sh`** draws up to 6 data points and opens the chart automatically. Data points with
different units each get their own subplot. Result: `ausgabe/Trend_<IDs>_<time>.png` and `.csv`.

### Time programmes, messages, buildings, consumption (9 to 12)

- **`9_show_schedule.sh`:** switching times for Monday to Sunday and exceptions of a time programme.
- **`10_read_messages.sh`:** alarms and messages of the last hours with start, end and
  acknowledgement. Complete list: `ausgabe/messages_<time>.json`.
- **`11_search_properties.sh`:** search by building number, street or name, or enter a data point ID
  to find its building. The data point counts come from the latest inventory (script 5).
- **`12_query_consumption.sh`:** consumption of a building or an EMS consumption point, separately for
  each medium. Result: `ausgabe/consumption_<building>_<time>.csv`.

### Plant images (13 to 16)

1. Find the image by name (**13**) or by data point (**14**). Both show its GUID.
2. With the GUID, list the data points (**15**) or redraw the image as SVG (**16**).
   Background graphics such as floor plans are included.

### Overview and comparison (17, 18)

- **`17_show_faults.sh`:** open faults by building with their duration, flapping data points and the buildings
  with the most faults. Covers about the last 5 days. Result: `ausgabe/faults_<time>.csv`.
- **`18_compare_consumption.sh`:** consumption of a period compared with the previous one, last year or any start
  date. Not corrected for weather. Result: `ausgabe/comparison_<building>_<time>.csv`.

### Building checks (19, 20)

Both check one building per run and query its data points one after another, which takes a few minutes.

- **`19_find_manual_overrides.sh`:** switches that are not in "Auto", manually set valves and repair switches, read
  live. An override can be intentional. Result: `ausgabe/overrides_<building>_<time>.csv`.
- **`20_check_measurements.sh`:** sensors and meters that are faulty, frozen or implausible, and trends that differ
  from the live value. Useful before an evaluation. Result: `ausgabe/measurements_<building>_<time>.csv`.

## Time specifications

For the prompts *From* and *To* and for `--from` and `--to` on the command line:

| Input | Meaning |
|---|---|
| `01.11.2026` | Start of day, 00:00 (format DD.MM.YYYY) |
| `01.11.2026 06:00` | With time |
| `-7d`, `-12h`, `-30m` | 7 days, 12 hours, 30 minutes ago |
| `now` | Current time (default for *To*) |

*To* with a date only includes the whole day: from `01.11.2026` to `30.11.2026` is the entire month
of November.

## Columns of the export CSV

One line per stored value. The file opens in Excel with a double click and can be used directly for
pivot tables or Power BI.

| Column | Meaning |
|---|---|
| `dpid`, `std_text`, `bms_text` | Data point and designation |
| `zeit` | Local time of the computer (DD.MM.YYYY hh:mm:ss) |
| `zeit_utc` | The same time in UTC |
| `zeitstempel_ms` | Raw value of the BMS (Unix time in milliseconds) |
| `wert` | Measured value or meter reading (decimal comma) |
| `differenz` | Change from the previous value of the same data point; for meters, this is the consumption |
| `typ`, `p`, `g`, `r`, `c` | Raw fields of the BMS. The meaning of `p`, `g`, `r`, `c` is not documented; `c` is `S` for the first value, otherwise usually `N` |

## Your own calls with qanteon.sh

```bash
./qanteon.sh --help
./qanteon.sh datapoints --limit 20
./qanteon.sh --out ausgabe/alle.json datapoints --all
./qanteon.sh datapoints --filter "plantimage::<guid>"      # data points of a plant image
./qanteon.sh inventory
./qanteon.sh live-values G15585 G22830
./qanteon.sh export G22830 G22831 --from 01.11.2026 --to 30.11.2026
./qanteon.sh export --list export_list.txt --from=-30d
./qanteon.sh trend G0000123 --mode bounds
./qanteon.sh get /api/trendlogs --param limit=50
```

Always write relative values such as `-30d` with an equals sign: `--from=-30d`.

## Several BMSs

Create a separate section in `qanteon.ini` for each additional BMS. The template `[testplant]` is at
the bottom of the file; remove the semicolons:

```ini
[testplant]
host = 10.1.2.4
benutzer = jdoe
fingerabdruck =
```

Then call the scripts with the section name:

```bash
./1_test_connection.sh testplant
./qanteon.sh --glt testplant info
```

Without a name, the section `[glt]` is always used.

---

## Security and effects on the running BMS

### The program only reads

Writing calls are not implemented. It sends exclusively:

| Call | Purpose |
|---|---|
| `POST /api/login` | Login |
| `PUT /api/sessions/<no>` | Logout of its own session |
| `GET /api/...` | Queries. Live values (`GET /api/bacprops`) are read from the device, like in the web interface |
| `PUT /api/datapoints` | Only the command `spec`: according to the BMS code a pure multiple query, without a data point ID in the path |

> [!WARNING]
> In this API, GET calls can also trigger actions, e.g. restarting a BACnet device. The command `get`
> therefore only allows a fixed list of read paths and rejects everything else before anything is sent.

As additional protection, use a BMS user with **read-only rights**.

### Certificate and credentials

- User name and password are only transmitted encrypted (HTTPS) and only after the fingerprint has been
  checked successfully. They are not stored anywhere, unless you enter the password in `qanteon.ini`.
- Instead of the fingerprint, a CA file can be used for verification (`zertifikat = ...` in
  `qanteon.ini`), see [certificate/README.txt](certificate/README.txt).
- **Never** copy `.key` files from the BMS or pass them on.
- The connection to the BMS is always direct; a proxy configured in the system is deliberately not used.

### Load on the BMS

- Every login opens a session with its own worker process. The program logs out after every call. If
  the output ends with `WARNING: logout not confirmed`, the session stays open until it times out.
  Check with `./qanteon.sh sessions` whether sessions are accumulating.
- Run automatic queries (scheduled jobs) at most every few minutes, and never start several calls at
  the same time.
- Long lists are retrieved page by page with a short pause. If the BMS returns conspicuous responses,
  paging stops by itself.

### Other software versions

The API was determined on a Qanteon BMS from 2026. With other software versions, individual endpoints may
differ. Login, data points and trend values are basic functions and should be the same everywhere.

---

## Files in this folder

| File or folder | Content |
|---|---|
| `1_…` to `20_….sh` | Start scripts, see [Scripts at a glance](#scripts-at-a-glance) |
| `qanteon.sh` | Call with your own parameters (advanced) |
| `qanteon.ini.default` | Template for the settings |
| `qanteon.ini` | **Your settings:** address, user name, password (you create this file in step 2) |
| `export_list.txt` | List of data points for export and live values |
| `qanteon_api.py` | The actual program |
| `qanteon_mcp.py` | MCP adapter for AI assistants, see [README_MCP.md](README_MCP.md) |
| `ausgabe/` | Output folder for all results |
| `certificate/` | Optional CA files, normally not needed |
| `tools/` | Helper scripts |
| `Dockerfile`, `.dockerignore` | Container image of the MCP adapter, see [README_docker.md](README_docker.md) |
| `docs/` | Images for the documentation |
| `tests/` | Automatic tests with fictitious data |

> [!NOTE]
> The detailed API description `API-Documentation.md` is not part of the public repository because it is
> derived from the vendor's source code. The permitted read paths are listed under `READ_ONLY_GET` in
> [qanteon_api.py](qanteon_api.py).
