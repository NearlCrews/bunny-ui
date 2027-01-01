FROM docker.io/library/node@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS web
WORKDIR /build
COPY package.json package-lock.json ./
RUN if [ "$(npm --version)" != "12.2.3" ]; then npm install --global --ignore-scripts npm@12.2.3; fi \
    && test "$(npm --version)" = "12.2.3"
RUN npm ci --ignore-scripts
COPY apps/web ./apps/web
COPY contracts/foundation-client ./contracts/foundation-client
RUN npm run build:web

FROM docker.io/library/python@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS dependencies
COPY --from=ghcr.io/astral-sh/uv@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --python /usr/local/bin/python --no-dev --no-group protocol --no-install-project

FROM docker.io/library/python@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS runtime
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONPATH=/app/backend/src:/app/plugins/fixture:/app/plugins/meshtastic_mqtt:/app/plugins/meshtastic:/app/plugins/meshtastic_direct:/app/plugins/radio_io:/app/plugins/meshcore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUNNY_UI_STATIC_DIR=/app/web \
    BUNNY_UI_LISTEN_HOST=0.0.0.0 \
    BUNNY_UI_LISTEN_PORT=4180
WORKDIR /app
COPY --from=dependencies /app/.venv /app/.venv
COPY backend/src /app/backend/src
COPY backend/migrations /app/backend/migrations
COPY plugins/fixture /app/plugins/fixture
COPY plugins/meshtastic_mqtt /app/plugins/meshtastic_mqtt
COPY plugins/meshtastic /app/plugins/meshtastic
COPY plugins/meshtastic_direct /app/plugins/meshtastic_direct
COPY plugins/radio_io /app/plugins/radio_io
COPY plugins/meshcore /app/plugins/meshcore
COPY --from=web /build/apps/web/dist /app/web
# Only the publishing workflow names a release. Without one, the page says that this is a local build.
ARG BUNNY_UI_RELEASE=""
ENV BUNNY_UI_RELEASE=$BUNNY_UI_RELEASE
USER 10001:10001
EXPOSE 4180
ENTRYPOINT ["python", "-m", "bunnyui.runtime.cli"]
CMD ["app"]
