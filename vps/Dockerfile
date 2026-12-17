# Lumnia Zap na VPS: ponte Go + servidor MCP via HTTP (conector remoto).
# Build a partir da raiz do repo:  docker compose -f vps/docker-compose.yml build

FROM golang:1.26-bookworm AS ponte
WORKDIR /src
COPY whatsapp-bridge/ ./
RUN CGO_ENABLED=1 go build -trimpath -ldflags "-s -w" -o /out/whatsapp-bridge .

FROM python:3.11-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends socat ca-certificates ffmpeg tini tzdata \
 && rm -rf /var/lib/apt/lists/*
ENV TZ=America/Sao_Paulo PYTHONUNBUFFERED=1
# O lock do projeto fixa mcp 1.6.0 (só stdio); HTTP streamable exige versão nova.
RUN pip install --no-cache-dir "mcp[cli]==1.30.0" "httpx>=0.28.1" "requests>=2.32.3" "uvicorn>=0.30"
# Transcrição de áudio (faster-whisper). O modelo fica no volume /models.
COPY vps/requirements-transcricao.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements-transcricao.txt "mcp[cli]==1.30.0"
ENV LUMNIAZAP_WHISPER_MODEL_DIR=/models

WORKDIR /app
COPY whatsapp-bridge/panel.html whatsapp-bridge/
COPY --from=ponte /out/whatsapp-bridge whatsapp-bridge/whatsapp-bridge
COPY whatsapp-mcp-server/ whatsapp-mcp-server/
COPY vps/serve_http.py vps/auth_zap.py vps/transcription.py vps/transcription_tools.py whatsapp-mcp-server/
COPY vps/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV LUMNIA_ZAP_STORE=/app/whatsapp-bridge/store
VOLUME /app/whatsapp-bridge/store
EXPOSE 8081 8765
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
