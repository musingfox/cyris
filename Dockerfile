# syntax=docker/dockerfile:1
# No node, no wrangler. Publishing used to shell out to `wrangler pages deploy`,
# which intermittently exited 0 with its output truncated mid-upload having
# deployed nothing — the silent no-op that cost the 2026-08-18 evening and
# 2026-08-20 morning digests their Discord links. It now speaks the Pages
# direct-upload REST protocol itself (adapters/output/pages_deploy.py), which
# also removes the one thing in the pipeline that needed a subprocess at all.
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim

# supercronic: container-aware cron — logs to stdout, respects TZ + inherits env vars
ARG TARGETARCH
ARG SUPERCRONIC_VERSION=v0.2.52
RUN set -eux; \
    case "$TARGETARCH" in \
      amd64) SHA=e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f ;; \
      arm64) SHA=24b5a952bd025cb4d49f900b9c68e3d7c525e155296b08457cb9bc6514be2a1d ;; \
      *) echo "unsupported arch: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates; \
    curl -fsSLo /usr/local/bin/supercronic \
      "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${TARGETARCH}"; \
    echo "${SHA}  /usr/local/bin/supercronic" | sha256sum -c -; \
    chmod +x /usr/local/bin/supercronic; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH"

# deps layer — cached unless manifest/lock change
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# uv writes no .pyc by default, and a fresh instance then compiles every dependency it imports
# before the run starts, on a fraction of a vCPU.
ENV UV_COMPILE_BYTECODE=1
# uv would otherwise leave its cache, a second copy of every dependency, in the image.
ENV UV_NO_CACHE=1
RUN uv sync --frozen --no-dev
# What uv does not compile: cyris itself, which is installed editable, and the stdlib, which
# the base image ships as source only.
RUN python -m compileall -q -j 0 src "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"

COPY docker/crontab /app/crontab
COPY docker/entrypoint.sh /app/entrypoint.sh

# The hosted Worker's policy file, which a hosted tenant's run pins its settings to; at the
# path `adapters/hosted.py` reads it from, beside `src` as in the repository (ADR-0040).
COPY workers/app/src/hosted_settings_policy.json /app/workers/app/src/hosted_settings_policy.json

# Every role's commands name this path (`--sources`), and `read_config_files` still
# parses it, so bake the tracked example: no run takes a source from it. No cyris.toml
# is baked: a D1 container reads its runtime settings and sources from D1 and its
# identity from the environment,
# while a compose install bind-mounts a copy of cyris.toml.example, because its
# identity is that file: its runtime settings live in the SQLite file in its volume.
COPY sources.example.yaml /app/sources.yaml

# grade A: the release workflow supplies it; a local docker build legitimately leaves it empty.
ARG GIT_SHA
ENV CYRIS_GIT_SHA=${GIT_SHA}

# CYRIS_ROLE picks the role: `run` for the Workers Cron tick, `prefilter` for its early pass,
# `ui` for the triage server, and the default `cron` for a local compose install's supercronic loop.
CMD ["/app/entrypoint.sh"]
