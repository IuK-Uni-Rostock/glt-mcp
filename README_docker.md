# Qanteon MCP adapter with Docker

Runs the MCP adapter in a container, without uv and Python on the host. The adapter itself, its tools and
settings are described in **[README_MCP.md](README_MCP.md)**.

> [!IMPORTANT]
> The image contains **no credentials**. `qanteon.ini` is mounted read-only when the container starts. Never
> copy it into the image.

## Contents

1. [Requirements](#requirements)
2. [Build the image](#build-the-image)
3. [Register with the AI client](#register-with-the-ai-client)
4. [Single call without an AI client](#single-call-without-an-ai-client)
5. [Mounted files and folders](#mounted-files-and-folders)
6. [Settings](#settings)
7. [Linux](#linux)
8. [Updating](#updating)
9. [Troubleshooting](#troubleshooting)

---

## Requirements

- Docker, e.g. Docker Desktop. It must be running.
- Network access from the container to the BMS (HTTPS, port 443), including via the VPN of the host if applicable.
- A completed `qanteon.ini` with the password and the fingerprint of the BMS certificate, see
  [Setup, steps 1 and 2](README_MCP.md#setup). `./1_test_connection.sh` stores the fingerprint; run it on the
  host, because the container cannot write to `qanteon.ini`.

## Build the image

In the project folder:

```bash
docker build -t qanteon-mcp .
```

The image takes up about 500 MB. `.dockerignore` only lets the required program files in – no credentials,
no retrieved BMS data.

## Register with the AI client

Entry for `.mcp.json` (Claude Code) or `claude_desktop_config.json` (Claude Desktop), with the full paths of
your own folder:

```json
{
  "mcpServers": {
    "qanteon": {
      "command": "docker",
      "args": ["run", "--rm", "-i",
               "-v", "/path/to/qanteon.ini:/app/qanteon.ini:ro",
               "-v", "/path/to/ausgabe:/app/ausgabe",
               "qanteon-mcp"]
    }
  }
}
```

The AI client starts and stops the container itself. `-i` is required: the server communicates via
stdin/stdout and opens no network port. When it is stopped, it logs out of the BMS.

## Single call without an AI client

```bash
docker run --rm -v "$PWD/qanteon.ini:/app/qanteon.ini:ro" -v "$PWD/ausgabe:/app/ausgabe" \
  qanteon-mcp call fault_overview hours=24
docker run --rm -v "$PWD/qanteon.ini:/app/qanteon.ini:ro" -v "$PWD/ausgabe:/app/ausgabe" \
  qanteon-mcp call find_manual_overrides building=12345678
```

Tools and parameters: [README_MCP.md](README_MCP.md#tools-at-a-glance).

## Mounted files and folders

| In the container | Purpose |
|---|---|
| `/app/qanteon.ini` | Settings and credentials, read-only (`:ro`) |
| `/app/ausgabe` | Results (CSV, PNG, SVG, JSON) and the cached data point list |
| `/app/certificate` | Only if a CA file is used (`zertifikat`): `-v /path/to/certificate:/app/certificate:ro` |
| `/app/export_list.txt` | Optional: your own data point list instead of the one in the image |

- The tools report paths such as `/app/ausgabe/…`; the files are in the mounted folder on the host.
- Without the mount for `ausgabe`, the results are lost when the container ends, and the data point list has
  to be fetched again (several minutes).

## Settings

Pass environment variables with `-e`, before the image name:

| Variable | Effect |
|---|---|
| `QANTEON_GLT` | INI section of the BMS to be used (default `glt`) |
| `QANTEON_PASSWORD` | Password, if not in the INI file |
| `QANTEON_IDLE_MINUTES` | Log out after this many minutes without a query (default `15`, `0` = stay logged in) |
| `TZ` | Time zone for all times (default `Europe/Berlin`) |

`-e QANTEON_PASSWORD` without a value passes on the variable of the host, so the password does not appear in
the command line.

## Linux

The container runs as an unprivileged user (ID 1000). If your own IDs are different, add them, so that the
container may read `qanteon.ini` and write to `ausgabe`:

```bash
docker run --rm --user "$(id -u):$(id -g)" …
```

In the JSON entry, use the numbers, e.g. `"--user", "1001:1001"`. Create the folder `ausgabe` before the first
start; otherwise Docker creates it as `root`.

## Updating

After changes to the Python files or a `git pull`, build the image again and reconnect the AI client:

```bash
docker build --pull -t qanteon-mcp .
```

## Troubleshooting

| Message | Cause and solution |
|---|---|
| `Cannot connect to the Docker daemon` | Docker is not running – start Docker Desktop. |
| `host/benutzer missing in qanteon.ini` | `qanteon.ini` is not mounted or not filled in; check the path after `-v`. |
| `Is a directory: '/app/qanteon.ini'` | The path on the host does not exist, so Docker created a folder there. Delete the folder and correct the path. |
| `Permission denied` | Linux: add `--user`, see [Linux](#linux). |
| Timeout during login | The container cannot reach the BMS – check the network and VPN. |

Other messages: [README_MCP.md](README_MCP.md#troubleshooting).
