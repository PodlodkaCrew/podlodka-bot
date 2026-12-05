FROM docker.io/library/python:3.11-slim-bookworm AS runtime

RUN useradd --uid 10001 --create-home app \
    && install -d -m 0700 -o app -g app /state/notebooklm /state/usage

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY __init__.py __main__.py formatting.py handlers.py knowledge.py limits.py routing.py /app/bot/

ENV HOME=/home/app \
    PYTHONUNBUFFERED=1 \
    NOTEBOOKLM_MCP_CLI_PATH=/state/notebooklm \
    NOTEBOOKLM_DISABLE_HEADLESS_REFRESH=1
USER app
CMD ["python", "-m", "bot"]

FROM runtime AS login
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium novnc websockify x11vnc xvfb fonts-liberation \
    && install -d -m 1777 /tmp/.X11-unix \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 cloud-login.sh /usr/local/bin/podlodka-login
COPY --chmod=755 cloud-chromium.sh /usr/local/bin/podlodka-chromium
ENV NLM_BROWSER_PATH=/usr/local/bin/podlodka-chromium
USER app
CMD ["/usr/local/bin/podlodka-login"]
