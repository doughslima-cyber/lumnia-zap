"""Serve o MCP do Lumnia Zap por HTTP (streamable) com OAuth para o conector do Claude.

Travas:
  1. OAuth 2.1 (auth_zap.py): /mcp exige token Bearer; o token só sai depois
     da senha do dono na página /login.
  2. IP de origem: pedido que chega pelo Cloudflare (header CF-Connecting-IP)
     precisa vir das faixas de LUMNIA_ZAP_IPS (saída da Anthropic) — exceto
     /authorize e /login, que são abertos pelo navegador do dono.
  3. Host: só os nomes de LUMNIA_ZAP_HOSTS (proteção do SDK contra DNS rebinding).
  4. /login só abre com o JWT do Cloudflare Access emitido para o e-mail do dono
     (segundo fator). Com LUMNIA_ZAP_IPS vazio, a trava 2 fica desligada.
"""
import asyncio
import ipaddress
import os
import sys

import jwt

import uvicorn
from mcp.server.auth.provider import ProviderTokenVerifier
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# O main.py anota List[Dict] mas devolve dataclasses (Chat, Message...). A 1.6
# não validava; a 1.30 gera outputSchema e recusa. Força saída não-estruturada.
_tool_original = FastMCP.tool
FastMCP.tool = lambda self, *a, **k: _tool_original(self, *a, **{**k, "structured_output": False})

from main import mcp  # registra todas as ferramentas (main.py guarda o run em __main__)
from auth_zap import ProvedorZap
from transcription_tools import register_transcription_tools

# transcribe_audio / transcribe_chat_audios (faster-whisper local). São async e o
# embrulho do sinal.py (mcp.tool na instância) é síncrono: registra pelo decorador
# da classe e devolve o embrulho depois.
_tool_sinal = mcp.__dict__.pop("tool", None)
register_transcription_tools(mcp)
if _tool_sinal:
    mcp.tool = _tool_sinal

URL = os.environ.get("LUMNIA_ZAP_URL_PUBLICA", "https://zap.devsrun.com").rstrip("/")
SENHA_HASH = os.environ.get("LUMNIA_ZAP_SENHA_HASH", "").strip()
if not SENHA_HASH.startswith("scrypt:"):
    sys.exit("LUMNIA_ZAP_SENHA_HASH ausente — rode vps/trocar-senha.sh")

REDES = [ipaddress.ip_network(r.strip())
         for r in os.environ.get("LUMNIA_ZAP_IPS", "").split(",") if r.strip()]
ABERTOS_AO_NAVEGADOR = ("/authorize", "/login")

# Segundo fator: a página de senha só abre para quem passou pelo Cloudflare Access
# (aplicação só em zap.devsrun.com/login, liberada para o e-mail do dono).
ACCESS_EQUIPE = os.environ.get("LUMNIA_ZAP_ACCESS_EQUIPE", "").strip().removeprefix("https://").rstrip("/")
ACCESS_AUD = os.environ.get("LUMNIA_ZAP_ACCESS_AUD", "").strip()
ACCESS_EMAIL = os.environ.get("LUMNIA_ZAP_ACCESS_EMAIL", "").strip().lower()
if not (ACCESS_EQUIPE and ACCESS_AUD and ACCESS_EMAIL):
    sys.exit("LUMNIA_ZAP_ACCESS_EQUIPE / _AUD / _EMAIL ausentes no .env")
_jwks = jwt.PyJWKClient(f"https://{ACCESS_EQUIPE}/cdn-cgi/access/certs")


def _access_ok(token: str) -> bool:
    try:
        chave = _jwks.get_signing_key_from_jwt(token).key
        dados = jwt.decode(token, chave, algorithms=["RS256"], audience=ACCESS_AUD,
                           issuer=f"https://{ACCESS_EQUIPE}")
        return str(dados.get("email", "")).lower() == ACCESS_EMAIL
    except Exception as e:
        print(f"JWT do Access recusado: {e.__class__.__name__}", file=sys.stderr)
        return False

HOSTS = [h.strip() for h in os.environ.get(
    "LUMNIA_ZAP_HOSTS", "zap.devsrun.com,lumnia-zap:8765,127.0.0.1:8765,localhost:8765"
).split(",") if h.strip()]

provedor = ProvedorZap(
    os.path.join(os.environ.get("LUMNIA_ZAP_STORE", "."), "oauth.json"), SENHA_HASH, URL)

mcp.settings.streamable_http_path = "/mcp"
mcp.settings.stateless_http = True
mcp.settings.transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=HOSTS,
    allowed_origins=["https://claude.ai", "https://claude.com"],
)
mcp.settings.auth = AuthSettings(
    issuer_url=URL,
    resource_server_url=f"{URL}/mcp",
    validate_token_resource=False,
    client_registration_options=ClientRegistrationOptions(enabled=True),
    revocation_options=RevocationOptions(enabled=True),
)
# O FastMCP já foi criado em main.py sem auth; ligamos o provedor aqui
# (atributos do SDK 1.30, versão fixada no Dockerfile).
mcp._auth_server_provider = provedor
mcp._token_verifier = ProviderTokenVerifier(provedor)
mcp.custom_route("/login", methods=["GET", "POST"])(provedor.pagina_login)

app_mcp = mcp.streamable_http_app()


def _ip_ok(ip: str) -> bool:
    if not REDES:
        return True
    try:
        end = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(end in r for r in REDES)


async def app(scope, receive, send):
    if scope["type"] == "http":
        caminho = scope.get("path", "")
        cf_ip = dict(scope.get("headers") or []).get(b"cf-connecting-ip", b"").decode()
        if REDES and cf_ip and caminho not in ABERTOS_AO_NAVEGADOR and not _ip_ok(cf_ip):
            print(f"recusado: IP {cf_ip} fora da lista em {caminho}", file=sys.stderr)
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b""})
            return
        if caminho == "/login":
            token = dict(scope.get("headers") or []).get(b"cf-access-jwt-assertion", b"").decode()
            if not token or not await asyncio.to_thread(_access_ok, token):
                print(f"recusado: /login sem Cloudflare Access válido (IP {cf_ip or 'local'})", file=sys.stderr)
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body", "body": "Acesso negado.".encode()})
                return
    await app_mcp(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8765, proxy_headers=False, log_level="info")
