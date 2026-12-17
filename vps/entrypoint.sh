#!/bin/bash
# Sobe a ponte, o repasse do painel e o MCP HTTP. Se qualquer um cair, o
# container sai e o Docker (restart: unless-stopped) sobe tudo de novo.
set -u

cd /app/whatsapp-bridge
./whatsapp-bridge &

# A ponte só escuta em 127.0.0.1:8080 dentro do container; isto expõe o painel
# na interface do container para o Docker mapear em 127.0.0.1:8090 do host.
socat TCP-LISTEN:8081,fork,reuseaddr TCP:127.0.0.1:8080 &

cd /app/whatsapp-mcp-server
python serve_http.py &

wait -n
echo "um dos processos saiu; encerrando para o Docker reiniciar" >&2
exit 1
