FROM python:3.12-slim

ARG USER_HOME=/root

WORKDIR /app
COPY collect.py template.html entrypoint.py sites.json ./

# The host's ~/Projects is a symlink to its (SMB) projects volume. Bake the same
# alias into the image so recorded ~/Projects/... session paths resolve without
# any runtime write; the volume is mounted at /Volumes/Projects.
RUN mkdir -p "$USER_HOME" && ln -sfn /Volumes/Projects "$USER_HOME/Projects"

# git supplies the project's GitHub origin URL (git config --get remote.origin.url).
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Paths default to $HOME/.hermes, $HOME/.codex, $HOME/Documents (configurable via
# AGENT_DASHBOARD_* env vars). Scratch + output live in writable volumes.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_DASHBOARD_CACHE_DIR=/cache \
    OUT_DIR=/out \
    PORT=8787 \
    DAYS=7 \
    INTERVAL=15

EXPOSE 8787
ENTRYPOINT ["python3", "/app/entrypoint.py"]
