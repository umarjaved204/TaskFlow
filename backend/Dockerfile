# Built from the repository root, because it also needs frontend/.
FROM node:24-slim AS dashboard
WORKDIR /dashboard
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend .
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never PATH="/app/.venv/bin:$PATH"

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/alembic.ini ./
COPY backend/migrations migrations
COPY backend/src src
RUN uv sync --frozen --no-dev

COPY --from=dashboard /dashboard/dist dashboard

RUN useradd --system taskflow
USER taskflow
ENV TASKFLOW_API_HOST=0.0.0.0 TASKFLOW_DASHBOARD_DIR=/app/dashboard
CMD ["python", "-m", "taskflow.api"]
