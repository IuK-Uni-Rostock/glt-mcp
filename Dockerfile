# Qanteon MCP adapter (read-only access to the BMS), stdio transport.
#
# Build:  docker build -t qanteon-mcp .
# Run:    see "Docker" in README_MCP.md
#
# The image contains no credentials: qanteon.ini is mounted at runtime.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    TZ=Europe/Berlin

# Same versions as in the header of qanteon_mcp.py
RUN pip install --no-cache-dir "mcp>=1.2,<2" "matplotlib>=3.7"

WORKDIR /app
COPY qanteon_api.py qanteon_mcp.py export_list.txt ./
COPY tools/plant_image_svg.py tools/

# Unprivileged user; any other user ID (docker run --user) may also write results
RUN useradd --uid 1000 --no-create-home app \
 && mkdir ausgabe \
 && chmod 1777 ausgabe
USER app
VOLUME /app/ausgabe

ENTRYPOINT ["python", "qanteon_mcp.py"]
