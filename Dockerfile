FROM python:3.12-slim-bookworm

WORKDIR /app

# collision_mesh.py (carrier hull hits + turret line of sight) needs numpy.
RUN pip install --no-cache-dir numpy

# gs_stub imports its sibling modules (turret_ballistics, secondary_sim, lobby_vote, ...).
COPY *.py ./
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8080 9090 9091

ENTRYPOINT ["/entrypoint.sh"]
