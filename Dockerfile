# ReportBox container images. Two targets from one file:
#
#   studio  DEV/UAT authoring studio (LLM agents, RAG, workflow)   docker build --target studio -t reportbox-studio .
#   prod    PROD catalog app (frozen reports, NO LLM packages)      docker build --target prod   -t reportbox-prod .
#
# Customer data is never baked into an image: config/, knowledge/, reports/ and the state folders
# (logs, audit, exports, vector_store) are mounted as volumes (see docker-compose.yml and docs/deployment.md).
# Secrets come from the environment (.env) and .streamlit/secrets.toml, mounted at run time.

# --------------------------------------------------------------------------- shared base
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg
WORKDIR /app
RUN groupadd --system reportbox && useradd --system --gid reportbox --home /app reportbox

# --------------------------------------------------------------------------- PROD: no LLM, RAG or agent packages
FROM base AS prod
COPY requirements-prod.txt .
RUN pip install -r requirements-prod.txt
COPY --chown=reportbox:reportbox src ./src
COPY --chown=reportbox:reportbox config ./config
COPY --chown=reportbox:reportbox .streamlit/config.toml ./.streamlit/config.toml
RUN mkdir -p logs audit exports reports && chown -R reportbox:reportbox logs audit exports reports \
    && rm -f config/active_app.local config/users.local.yaml
USER reportbox
ENV RB__SETTINGS__ENVIRONMENT=prod \
    RB__LLM__ENABLED=false
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4).read() == b'ok' else 1)"
CMD ["streamlit", "run", "src/ui/prod_app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]

# --------------------------------------------------------------------------- studio: full authoring stack
FROM base AS studio
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY --chown=reportbox:reportbox src ./src
COPY --chown=reportbox:reportbox config ./config
COPY --chown=reportbox:reportbox prompts ./prompts
COPY --chown=reportbox:reportbox .streamlit/config.toml ./.streamlit/config.toml
RUN mkdir -p logs audit exports reports knowledge vector_store \
    && chown -R reportbox:reportbox logs audit exports reports knowledge vector_store \
    && rm -f config/active_app.local config/users.local.yaml
USER reportbox
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4).read() == b'ok' else 1)"
CMD ["streamlit", "run", "src/ui/app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
