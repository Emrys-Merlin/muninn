# Multi-stage build: uv resolves and installs into /app/.venv in the builder, the runtime stage
# only gets that venv plus git and Node.js (for `muninn sync`, which installs Obsidian Headless at
# run time; the image must not contain it). Builds with podman and docker:
#   podman build -f Containerfile -t muninn .
#
# The package version normally comes from the git tag, but .git is not in the build context. CI
# passes it in instead:
#   podman build -f Containerfile --build-arg VERSION=1.2.3 --build-arg REVISION=<sha> -t muninn .
# Without the build args (local builds) the version is the placeholder 0.0.0+unknown.

FROM docker.io/library/node:24-trixie-slim AS node

FROM python:3.14-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_DEV=1
WORKDIR /app

# Dependencies first, so this layer is cached while only the source changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# Declared here, not at the top, so a new version does not invalidate the dependency layer.
ARG VERSION=0.0.0+unknown
RUN --mount=type=cache,target=/root/.cache/uv \
    SETUPTOOLS_SCM_PRETEND_VERSION_FOR_MUNINN="$VERSION" uv sync --locked --no-editable


FROM python:3.14-slim-trixie
# git, git-lfs and ssh for the Git sync. ca-certificates for HTTPS.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git git-lfs openssh-client \
    && rm -rf /var/lib/apt/lists/*
# Node.js and npm, from the official image of the same Debian release (amd64 and arm64).
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
RUN groupadd --system --gid 1000 muninn \
    && useradd --system --uid 1000 --gid muninn --home-dir /app --no-create-home muninn \
    && mkdir -p /config /state /status /vault \
    && chown muninn:muninn /state /status /vault
COPY --from=builder --chown=muninn:muninn /app/.venv /app/.venv
# /config: the TOML config (read-only mount). /vault: the Obsidian vault. /state: everything else
# that must survive a restart, never inside the vault. /status: status files, shared by all jobs.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
VOLUME ["/config", "/state", "/status", "/vault"]
USER muninn
WORKDIR /app
# Last, so a new version only changes the metadata, not the cached layers above.
ARG VERSION=0.0.0+unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.title="muninn" \
      org.opencontainers.image.description="Keeps an Obsidian vault in sync with Git and imports literature notes from Zotero" \
      org.opencontainers.image.source="https://github.com/Emrys-Merlin/muninn" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION"
# One image, one command per container: there is no default job.
ENTRYPOINT ["muninn"]
CMD ["--help"]
