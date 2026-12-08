# Multi-arch friendly: python:3.12-slim is published for amd64 and arm64 and all
# dependencies are pure-Python or ship manylinux wheels, so nothing is compiled.
#   docker buildx build --platform linux/amd64,linux/arm64 -t napdock:0.4.1 .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Non-root user. It reaches /var/run/docker.sock through a supplementary group
# (see `group_add` in docker-compose.yml), not by being root.
RUN groupadd --system --gid 10001 napdock \
 && useradd --system --uid 10001 --gid napdock --no-create-home --shell /usr/sbin/nologin napdock \
 && mkdir /data && chown napdock:napdock /data

COPY napdock ./napdock
# Logo and favicon of the web page (served at /napdock-emblem.png)
COPY assets/napdock-emblem.png ./napdock/static/napdock-emblem.png
# Source files must be readable by the non-root user, whatever their mode on the host.
RUN chmod -R a+rX /app

USER napdock
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"]

CMD ["python", "-m", "napdock"]
