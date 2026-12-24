==============================================================================
  Qanteon API Client  -  Quick Guide
  Read access to the REST API of Qanteon building management systems
  (Kieback&Peter)
  Version 1.5.0, as of 24 December 2026
==============================================================================

What is this?
-------------
A small program that logs in to a Qanteon building management system (BMS;
German: GLT) and retrieves data points, values and trend/meter data via the
REST API. It does not change anything in the BMS. Scripts 1 to 7 only need
Python 3.8 or newer and no additional packages; scripts 8 to 16 need uv.

The program is not tied to a specific installation. For each BMS, only the
address, the user and the certificate fingerprint are entered in qanteon.ini.
Several BMSs are possible (see "Several BMSs").

The detailed API description is in  API-Documentation.md. This file is not
part of the public repository because it is derived from the vendor's source
code. Without it, the permitted read paths are listed under READ_ONLY_GET in
qanteon_api.py.

The adapter for AI assistants (qanteon_mcp.py) is described in README_MCP.md.

Note on language: the settings in qanteon.ini, the CSV column names and the names
of the result files are German because existing evaluations depend on them.
The former German commands and options (e.g. "istwert", --von, --bis) still work.


Contents of the folder
----------------------
  1_test_connection.sh        check certificate, test login, server info
  2_search_datapoints.sh      find data points by search term
  3_show_datapoint.sh         show one data point with all details
  4_query_trend.sh            retrieve trend/meter values of one data point
  5_create_inventory.sh       ALL data points and trend logs as CSV for Excel
  6_read_live_values.sh       current values live from the automation stations
  7_create_export.sh          trend/meter values of several data points as CSV
  8_create_chart.sh           trend chart of 1 to 6 data points (PNG)       *
  9_show_schedule.sh          weekly schedule/exceptions of a time programme *
  10_read_messages.sh         alarms and messages                           *
  11_search_properties.sh     find properties and buildings                 *
  12_query_consumption.sh     energy and water consumption (EMS)            *
  13_search_plant_images.sh   find plant images (schematics) by name        *
  14_find_plant_images.sh     find plant images containing a data point     *
  15_list_plant_image_datapoints.sh   data points of a plant image          *
  16_draw_plant_image.sh      redraw a plant image as SVG                   *
                              * needs uv, see step 1
  export_list.txt             list of data points for export and live values
  qanteon.sh                  call with your own parameters (advanced)
  qanteon.ini.default         template for the settings
  qanteon.ini                 SETTINGS: address, user name, password
                              (you create this file in step 2)
  qanteon_api.py              the actual program
  qanteon_mcp.py              MCP adapter for AI assistants
  ausgabe/                    output folder: results are stored here
  certificate/                optional, normally not needed
  tools/                      helper scripts


------------------------------------------------------------------------------
STEP 1: Check Python (once)
------------------------------------------------------------------------------
In a terminal, enter:

    python3 --version

Version 3.8 or newer is required. If Python is missing, install it from
https://www.python.org or with your system's package manager.
If the project folder contains a virtual environment named "venv", the scripts
use that one first.

Scripts 8 to 16 use the functions of the MCP adapter and need uv, which installs
the required packages automatically on first use (internet access needed once):

    brew install uv          or see https://docs.astral.sh/uv/


------------------------------------------------------------------------------
STEP 2: Enter address, user name and password   <-- IMPORTANT
------------------------------------------------------------------------------
Copy the template and restrict access to the file:

    cp qanteon.ini.default qanteon.ini
    chmod 600 qanteon.ini

Open  qanteon.ini  in a text editor. The section [glt] contains these lines:

    host =
    benutzer =
    passwort =
    fingerabdruck =

ADDRESS ("host"):
  After "host =" enter the IP address (or the name) of the BMS, without https://

    host = 10.1.2.3

USER NAME ("benutzer"):
  After "benutzer =" enter the BMS user name, i.e. the same one you use to log
  in to the Qanteon web interface of this BMS:

    benutzer = jdoe

PASSWORD ("passwort") - two options:

  a) RECOMMENDED: leave "passwort =" empty.
     The program then asks for it in the terminal at every start:

        Password for jdoe@10.1.2.3:

     Type the password and press Enter. The input is INVISIBLE
     (no asterisks appear) - this is normal.

  b) Only for automatic queries without user input (e.g. scheduled jobs):
     enter the password directly:

        passwort = MySecretPassword

     CAUTION: It is then stored in the file as plain text. Set the file
     permissions so that only authorised persons can read it, and preferably
     use a separate BMS user with read-only rights.

  (Alternative for experts: set the environment variable QANTEON_PASSWORD.)

FINGERPRINT ("fingerabdruck"):  leave empty - it is entered automatically in
step 3.

Save and close the file.
Leading/trailing spaces are ignored. Do NOT use quotation marks.


------------------------------------------------------------------------------
STEP 3: Test the connection and confirm the certificate (once per BMS)
------------------------------------------------------------------------------
Requirement: the computer can reach the BMS (e.g. via VPN).

Run  ./1_test_connection.sh

Part 1 shows the certificate of the BMS, including:

    SHA-256          : 4A:7C:...:E1

Every BMS has its own certificate. To be sure that you are really talking to
YOUR BMS, compare this value once with the value shown by the BMS itself.
To do so, log in to the BMS via SSH and enter:

    openssl s_client -connect 127.0.0.1:443 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256

If both values match, type  y  in the terminal and press Enter.
The fingerprint is then stored in qanteon.ini and checked on every connection.
You will not be asked again.

(Without SSH access: click the padlock/certificate warning in the browser
 -> show certificate -> compare the SHA-256 fingerprint.)

Part 2 logs in and shows the server info:

    # logged in as jdoe (userid=..., session_id=...)
    # HTTP 200 OK
    { ...version information... }

Typical errors:
  "Login failed: HTTP 403"  -> wrong user name or password
  "Login failed: HTTP 420"  -> password must be changed in the web interface
  "Login failed: HTTP 421"  -> too many open sessions, wait a moment
  "Login failed: HTTP 423"  -> user is locked
  "No connection to ..."            -> BMS not reachable (VPN? correct IP?)
  "No certificate stored yet"       -> repeat step 3 and confirm with y
  "Fingerprint does not match"      -> a different BMS is answering at this
                                       address, the certificate was renewed - or
                                       someone is intercepting the connection.
                                       Clarify first, then if appropriate
                                       ./qanteon.sh certificate --accept


------------------------------------------------------------------------------
STEP 4: Get an overview - inventory
------------------------------------------------------------------------------
5_create_inventory.sh
    Retrieves all data points (with trend and message information) and writes
    to the folder "ausgabe":
      inventar_<glt>_<date>_datenpunkte.csv   one line per data point
      inventar_<glt>_<date>_trends.csv        only data points with a trend
      inventar_<glt>_<date>_datenpunkte.json  raw data
    Trend columns:
      trend_art              type: "GLT-Trend" (recorded by the BMS) or
                             "extern" (BACnet TrendLog object in the
                             automation device)
      trend_aufzeichnung_ab  start of recording; "kein Zeitfenster" (no time
                             window) = records continuously (observed on the BMS)
      trend_aufzeichnung_bis end of recording; "unbegrenzt" (unlimited) =
                             continues, empty = not set
    The CSV files open in Excel with a double click. It is best to switch on
    "Data -> Filter" right away and filter by text, type or device.
    Important columns: dpid (the ID for all further queries), std_text
    (plant designation), dp_type, bacnet_objekttyp, device_id,
    object_instance. For data points with a trend, the trend information is in
    a separate column.
    The query runs page by page with short pauses and puts hardly any load on
    the BMS.


------------------------------------------------------------------------------
STEP 5: Targeted queries
------------------------------------------------------------------------------
2_search_datapoints.sh
    Enter a search term (e.g. Zähler, kWh, Wärmemenge - the texts in the BMS are
    usually German). The result is shown in the terminal and stored completely
    in  ausgabe/search.json . There you find the ID of each data point
    (starts with G).
    The first search fetches the complete data point list from the BMS, which can
    take several minutes. The list is stored in ausgabe/ and used for 7 days, so
    further searches are fast. To fetch it again:
        ./qanteon.sh datapoints --search kWh --reload

3_show_datapoint.sh
    Enter a data point ID -> all details including trend information.
    Result in  ausgabe/dp_<ID>.json

4_query_trend.sh
    Enter a data point ID. First, the period for which trend data is available
    is shown. Then enter the period -> CSV file  ausgabe/trend_<ID>.csv

6_read_live_values.sh
    Reads the current values directly from the BACnet devices (like the
    properties window of the web interface): value, unit, status flags,
    reliability, out of service. Enter IDs or use the export list.
    Result: ausgabe/istwerte_<glt>_<date>.csv
    Every value is a live query to the device. Therefore at most 200 data
    points per run (can be changed with --max) and short pauses in between.
    All BACnet properties of one point:
        ./qanteon.sh live-values G15585 --all-properties

7_create_export.sh   (several data points at once)
    1. Define which data points are exported - one of the two:
       a) Open export_list.txt in an editor, enter one dpid per line
          (e.g. G22830), save.
       b) Filter the inventory CSV in Excel (e.g. all meters) and save it as
          export_list.csv in the project folder
          (Save as -> "CSV UTF-8" or "CSV (delimited)").
          If export_list.csv exists, it takes precedence.
    2. Run 7_create_export.sh and enter the period.
    3. Result: ausgabe/export_<glt>_<date>.csv

8_create_chart.sh
    Enter up to 6 data point IDs and a period. The chart opens automatically.
    Data points with different units each get their own subplot.
    Result: ausgabe/Trend_<IDs>_<time>.png and .csv

9_show_schedule.sh
    Enter the ID of a time programme -> switching times for Mon-Sun, exceptions.

10_read_messages.sh
    Alarms and messages of the last hours, with start, end and acknowledgement.
    Complete list: ausgabe/messages_<time>.json

11_search_properties.sh
    Search by building number, street or name, or enter a data point ID to find
    its building. The data point counts come from the latest inventory
    (5_create_inventory.sh).

12_query_consumption.sh
    Consumption of a building or an EMS consumption point, separately for each
    medium. Result: ausgabe/consumption_<building>_<time>.csv

13_search_plant_images.sh, 14_find_plant_images.sh,
15_list_plant_image_datapoints.sh, 16_draw_plant_image.sh
    Plant images: search by name (13) or by data point (14), list the data
    points (15) or redraw the image as SVG (16). Scripts 15 and 16 need the
    GUID from script 13 or 14.

Time specifications (From/To; --from/--to on the command line):
    01.11.2026            start of day, 00:00 (format DD.MM.YYYY)
    01.11.2026 06:00      with time
    -7d / -12h / -30m     relative: 7 days / 12 hours / 30 minutes ago
    now                   current time (default for "To")
    "To" with a date only includes the whole day:
    From 01.11.2026 to 30.11.2026 = the entire month of November.

Columns of the export CSV (one line per stored value):
    dpid, std_text, bms_text   data point and designation
    zeit                       local time of the computer (DD.MM.YYYY hh:mm:ss)
    zeit_utc                   the same time in UTC
    zeitstempel_ms             raw value of the BMS (Unix time in milliseconds)
    wert                       measured value or meter reading (decimal comma)
    differenz                  change from the previous value of the same
                               data point = consumption in the case of meters
    typ, p, g, r, c            raw fields of the BMS (the meaning of p/g/r/c is
                               not documented; c is "S" for the first value,
                               otherwise usually "N")
    The file opens in Excel with a double click and can be used directly for
    pivot tables or Power BI.

qanteon.sh  (your own calls: open a terminal and change to the folder)
    ./qanteon.sh --help
    ./qanteon.sh datapoints --limit 20
    ./qanteon.sh --out ausgabe/alle.json datapoints --all
    ./qanteon.sh inventory
    ./qanteon.sh live-values G15585 G22830
    ./qanteon.sh datapoints --filter plantimage::<guid>   (data points of a plant image)
    ./qanteon.sh export G22830 G22831 --from 01.11.2026 --to 30.11.2026
    ./qanteon.sh export --list export_list.txt --from=-30d
        (always write relative values such as -30d with = )
    ./qanteon.sh trend G0000123 --mode bounds
    ./qanteon.sh get /api/trendlogs --param limit=50
    More examples: API-Documentation.md, section 9 (not in the repository).


------------------------------------------------------------------------------
Several BMSs
------------------------------------------------------------------------------
Create a separate section in qanteon.ini for each additional BMS
(the template [testplant] is at the bottom of the file, remove the semicolons):

    [testplant]
    host = 10.1.2.4
    benutzer = jdoe
    fingerabdruck =

Call with the section name:
    Start scripts:  ./1_test_connection.sh testplant
    qanteon.sh:     ./qanteon.sh --glt testplant info
Without this, the section [glt] is always used.


------------------------------------------------------------------------------
Effects on the running BMS / security
------------------------------------------------------------------------------
- The program only reads. It sends exclusively:
    POST /api/login             login
    PUT  /api/sessions/<no>     logout of its own session
    GET  /api/...               queries (live values: GET /api/bacprops reads
                                live from the device, like the web interface)
    PUT  /api/datapoints        only the command "spec": according to the BMS
                                code a pure multiple query (without a data
                                point ID in the path)
  Writing calls are not implemented.
- In this API, GET calls can also trigger actions (e.g. restarting a BACnet
  device). The command "get" therefore only allows a fixed list of read paths
  and rejects everything else before anything is sent.
- Additional protection: use a BMS user with READ-ONLY RIGHTS.
- Every login opens a session on the BMS (with its own worker process).
  The program logs out after every call. If the output ends with
  "WARNING: logout not confirmed", the session
  stays open until it times out. Use  ./qanteon.sh sessions  to check whether
  sessions are accumulating.
- For automatic queries (scheduled jobs): not more often than every few minutes,
  and never start several calls at the same time.
- Long lists (search, --all) are retrieved page by page with a short pause.
  If the BMS returns conspicuous responses, paging stops by itself.
- The connection to the BMS is always direct; a proxy configured in the system
  is deliberately not used.
- User name and password are only transmitted to the BMS encrypted (HTTPS) and
  only after the fingerprint has been checked successfully. They are not stored
  anywhere - unless you enter the password in qanteon.ini yourself.
- The API was determined on a Qanteon BMS from 2026. With other software
  versions, individual endpoints may differ; login, data points and trend
  values are basic functions and should be the same everywhere.
- Instead of the fingerprint, a CA file can also be used for verification
  ("zertifikat = ..." in qanteon.ini, see certificate/README.txt).
  NEVER copy .key files from the BMS or pass them on.
