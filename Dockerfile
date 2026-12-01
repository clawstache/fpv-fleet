# Optional container image. Web Serial and paste import work as usual; a host snapshot tool
# (FLEET_TOOL) does not, because the container has no USB access.
#
#   docker build -t fleet-app .
#   docker run -d --name fleet-app -p 127.0.0.1:8787:8787 \
#     --user "$(id -u):$(id -g)" -v ~/fleet-vault:/vault \
#     -e FLEET_TOKEN=<long random string>        fleet-app
#
# A container has to listen on 0.0.0.0, and the app refuses to do that without a login unless you
# say so. Pass ONE of:
#   -e FLEET_TOKEN=...            require a login (recommended)
#   -e FLEET_ALLOW_NO_TOKEN=1     no login: anyone who can reach the published port can edit the vault
# With neither, the container exits at once with a one-line explanation (see `docker logs`).
# compose.yaml wires the same variables up.
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 fleet \
 && install -d -o fleet -g fleet /vault
WORKDIR /srv/fleet-app
COPY pyproject.toml README.md LICENSE ./
COPY app ./app
# Installs the newest releases that pyproject.toml allows. (uv.lock records the versions the test
# suite ran with; it is for `uv sync` in a checkout and is not used here.)
RUN pip install --no-cache-dir .
# Not root: files and commits in the vault belong to an ordinary user (uid 1000 unless you pass --user).
# /vault is created owned by that user, so a named or anonymous volume mounted there starts out
# writable by the app. A bind-mounted host directory keeps its host owner: run the container as that
# owner (--user above; compose does it with FLEET_UID/FLEET_GID), otherwise git refuses the repository.
USER fleet
VOLUME /vault
ENV FLEET_VAULT=/vault FLEET_HOST=0.0.0.0 FLEET_PORT=8787 FLEET_DB=/tmp/fleet-app/index.sqlite HOME=/tmp
EXPOSE 8787
# GET /healthz from inside the container with the standard library only (no curl in the image). It follows
# FLEET_PORT, HTTPS (FLEET_SSL_*) and FLEET_ALLOWED_HOSTS; /healthz needs no token.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["python", "-m", "app.healthcheck"]
CMD ["python", "-m", "app"]
