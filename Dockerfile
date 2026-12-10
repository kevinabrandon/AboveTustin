# AboveTustin in a container: Python 3.12, the package with its locked
# dependencies, and the headless chromium that Playwright downloads, with the
# system libraries it needs. deploy/README.md says how to run it.
#
#   docker build -t abovetustin .
#   docker run --rm -v ./config:/config:ro -v abovetustin-data:/data abovetustin check

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/abovetustin UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /src
# The dependencies first, so a change to the package does not reinstall them.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim-bookworm
LABEL org.opencontainers.image.source="https://github.com/kevinabrandon/AboveTustin" \
      org.opencontainers.image.description="Posts a note and a map whenever an aircraft passes overhead, using a local ADS-B receiver." \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/abovetustin/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    ABOVETUSTIN_CONFIG=/config/config.toml \
    XDG_DATA_HOME=/data \
    PYTHONUNBUFFERED=1
COPY --from=build /opt/abovetustin /opt/abovetustin
# The headless shell is the chromium build Playwright uses for headless pages;
# --with-deps adds its shared libraries and fonts through apt. Playwright's
# bundled node needs libatomic1, which the slim image lacks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium-headless-shell \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home abovetustin \
    && mkdir -p /config /data \
    && chown abovetustin:abovetustin /data
USER abovetustin
# The config is mounted read-only at /config; the log, images and airline list
# default to /data/abovetustin/ through XDG_DATA_HOME (see deploy/README.md).
VOLUME /data
ENTRYPOINT ["abovetustin"]
CMD ["run"]
