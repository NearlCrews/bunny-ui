FROM docker.io/library/node@sha256:4efb752c7d33702f7c9411ee09342c53b41dacc97fa06620593b20c33521bc7c AS web
WORKDIR /build
COPY package.json package-lock.json ./
RUN if [ "$(npm --version)" != "12.2.3" ]; then npm install --global --ignore-scripts npm@12.2.3; fi \
    && test "$(npm --version)" = "12.2.3"
RUN npm ci --ignore-scripts
COPY apps/web ./apps/web
COPY contracts/foundation-client ./contracts/foundation-client
RUN npm run build:web

FROM docker.io/library/python@sha256:8548aabd3961a19911cca28aabb3791b9301a018a99af27e5105b49db1b15b12 AS dependencies
COPY --from=ghcr.io/astral-sh/uv@sha256:5e83ebcb04b0fe28e3107164df56ad3aac19530f4bc9cb95a60ab5ccf82a929e /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --python /usr/local/bin/python --no-dev --no-group protocol --no-install-project

FROM docker.io/library/python@sha256:8548aabd3961a19911cca28aabb3791b9301a018a99af27e5105b49db1b15b12 AS runtime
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
USER 10001:10001
EXPOSE 4180
ENTRYPOINT ["python", "-m", "bunnyui.runtime.cli"]
CMD ["app"]
