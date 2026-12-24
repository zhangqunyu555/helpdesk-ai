FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS server
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHON_DOTENV_DISABLED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 APP_ENV=production
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --only-binary=:all: -r requirements.txt && pip check
RUN groupadd --gid 10001 desk && useradd --no-create-home --uid 10001 --gid desk desk
COPY helpdesk/ ./helpdesk/
COPY migrations/ ./migrations/
COPY main.py alembic.ini ./
COPY --from=web /web/dist ./frontend/dist
# Build contexts can come from a checkout with umask 077. Keep code owned by
# root, but let the runtime group read it and traverse its directories.
RUN chgrp -R desk helpdesk migrations main.py alembic.ini frontend \
    && chmod -R g=rX,o= helpdesk migrations main.py alembic.ini frontend
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000","--no-proxy-headers","--no-access-log","--timeout-graceful-shutdown","25"]
