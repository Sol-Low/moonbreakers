FROM python:3.12-slim-bookworm

WORKDIR /app

COPY gs_stub.py ubernet_stub.py mbdata.py ./
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8080 9090 9091

ENTRYPOINT ["/entrypoint.sh"]
