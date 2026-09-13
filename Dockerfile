FROM python:3.12-slim-bookworm

WORKDIR /app

# collision_mesh.py (carrier hull hits + turret line of sight) needs numpy.
RUN pip install --no-cache-dir numpy

# All Python lives in src/ (gs_stub imports its sibling modules from there).
COPY src/ ./src/
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8080 9090 9091

ENTRYPOINT ["/entrypoint.sh"]
