#!/bin/bash
# Troca a senha do login OAuth do Lumnia Zap e reinicia o container.
# Uso: ./trocar-senha.sh            (pede a senha)
#      ./trocar-senha.sh --sair     (também desloga todos os clientes)
set -euo pipefail
cd "$(dirname "$0")"

read -rsp "Nova senha (mín. 12 caracteres): " S1; echo
read -rsp "Repita: " S2; echo
[ "$S1" = "$S2" ] || { echo "As senhas não batem." >&2; exit 1; }
[ ${#S1} -ge 12 ] || { echo "Curta demais." >&2; exit 1; }

HASH=$(printf '%s' "$S1" | docker run --rm -i --entrypoint python -v "$PWD/auth_zap.py:/a/auth_zap.py:ro" -w /a lumnia-zap:vps \
  -c 'import sys; from auth_zap import gerar_hash_senha; print(gerar_hash_senha(sys.stdin.read()))')

grep -v '^LUMNIA_ZAP_SENHA_HASH=' .env > .env.tmp || true
echo "LUMNIA_ZAP_SENHA_HASH=$HASH" >> .env.tmp
chmod 600 .env.tmp && mv .env.tmp .env

if [ "${1:-}" = "--sair" ]; then docker exec lumnia-zap rm -f /app/whatsapp-bridge/store/oauth.json; echo "Sessões apagadas."; fi
docker compose up -d --force-recreate
echo "Senha trocada."
