"""OAuth 2.1 do Lumnia Zap: um único dono, entrada por senha.

O SDK MCP cuida do protocolo (descoberta, registro dinâmico, PKCE, /token,
refresh, revogação). Aqui fica só a política:
  - clientes só podem registrar o callback do Claude (claude.ai / claude.com)
    ou um loopback http local (Codex e outros apps instalados);
  - /authorize manda o navegador para /login, onde só a senha do dono libera;
  - tokens são guardados como hash SHA-256 em store/oauth.json (sobrevivem a
    reinícios); apagar esse arquivo desloga todo mundo.
"""
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

CALLBACKS_PERMITIDOS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}
MAX_CLIENTES = 50
REGISTROS_POR_HORA = 10


def _callback_ok(uri: str) -> bool:
    """Callback do Claude, ou loopback http de app local (Codex etc., RFC 8252).
    O loopback é seguro aqui porque /authorize sempre exige a senha do dono."""
    chatgpt_callback = os.getenv("CHATGPT_OAUTH_REDIRECT_URI", "").strip()
    if chatgpt_callback and str(uri) == chatgpt_callback:
        return True
    if uri in CALLBACKS_PERMITIDOS:
        return True
    u = urlsplit(uri)
    return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and not u.username and not u.password
VIDA_CODIGO = 300            # 5 min
VIDA_ACESSO = 24 * 3600      # 24 h
VIDA_REFRESH = 90 * 86400    # 90 dias
VIDA_PENDENTE = 600          # 10 min para digitar a senha
FALHAS_MAX = 5
JANELA_BLOQUEIO = 900        # 15 min


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def gerar_hash_senha(senha: str) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.scrypt(senha.encode(), salt=sal, n=2**15, r=8, p=1, maxmem=2**26)
    return f"scrypt:{sal.hex()}:{dk.hex()}"


def conferir_senha(senha: str, guardado: str) -> bool:
    try:
        tipo, sal, dk = guardado.split(":")
        if tipo != "scrypt":
            return False
        calc = hashlib.scrypt(senha.encode(), salt=bytes.fromhex(sal), n=2**15, r=8, p=1, maxmem=2**26)
        return hmac.compare_digest(calc.hex(), dk)
    except Exception:
        return False


class ProvedorZap:
    def __init__(self, arquivo: str, senha_hash: str, url_publica: str):
        self.arquivo = arquivo
        self.senha_hash = senha_hash
        self.url = url_publica.rstrip("/")
        self._trava = threading.Lock()
        self.codigos: dict[str, AuthorizationCode] = {}
        self.pendentes: dict[str, tuple[str, AuthorizationParams, float]] = {}
        self.falhas: list[float] = []
        self.registros: list[float] = []
        self.clientes: dict[str, dict] = {}
        self.acessos: dict[str, dict] = {}     # hash -> AccessToken (dict)
        self.refreshes: dict[str, dict] = {}   # hash -> RefreshToken (dict)
        self._carregar()

    # ---------- persistência ----------
    def _carregar(self):
        try:
            with open(self.arquivo) as f:
                d = json.load(f)
            self.clientes = d.get("clientes", {})
            self.acessos = d.get("acessos", {})
            self.refreshes = d.get("refreshes", {})
        except FileNotFoundError:
            pass

    def _salvar(self):
        agora = time.time()
        self.acessos = {k: v for k, v in self.acessos.items() if (v.get("expires_at") or 0) > agora}
        self.refreshes = {k: v for k, v in self.refreshes.items() if (v.get("expires_at") or 0) > agora}
        tmp = self.arquivo + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"clientes": self.clientes, "acessos": self.acessos, "refreshes": self.refreshes}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.arquivo)

    # ---------- clientes ----------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        c = self.clientes.get(client_id)
        return OAuthClientInformationFull.model_validate(c) if c else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = {str(u) for u in (client_info.redirect_uris or [])}
        if not uris or not all(_callback_ok(u) for u in uris):
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="este servidor só aceita o callback do Claude ou de app local (127.0.0.1)",
            )
        with self._trava:
            agora = time.time()
            self.registros = [t for t in self.registros if t > agora - 3600]
            if len(self.registros) >= REGISTROS_POR_HORA:
                raise RegistrationError(error="invalid_client_metadata",
                                        error_description="muitos registros na última hora; tente mais tarde")
            if len(self.clientes) >= MAX_CLIENTES:
                # descarta o mais antigo SEM token ativo (nunca derruba o Claude conectado)
                em_uso = {v.get("client_id") for v in (*self.acessos.values(), *self.refreshes.values())
                          if (v.get("expires_at") or 0) > agora}
                livres = [k for k in self.clientes if k not in em_uso]
                if not livres:
                    raise RegistrationError(error="invalid_client_metadata",
                                            error_description="limite de clientes atingido")
                mais_antigo = min(livres, key=lambda k: self.clientes[k].get("client_id_issued_at") or 0)
                self.clientes.pop(mais_antigo, None)
            self.registros.append(agora)
            self.clientes[client_info.client_id] = client_info.model_dump(mode="json")
            self._salvar()

    # ---------- autorização ----------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        agora = time.time()
        self.pendentes = {k: v for k, v in self.pendentes.items() if v[2] > agora}
        pid = secrets.token_urlsafe(24)
        self.pendentes[pid] = (client.client_id, params, agora + VIDA_PENDENTE)
        return f"{self.url}/login?p={quote(pid)}"

    def _bloqueado(self) -> bool:
        agora = time.time()
        self.falhas = [t for t in self.falhas if t > agora - JANELA_BLOQUEIO]
        return len(self.falhas) >= FALHAS_MAX

    async def pagina_login(self, request: Request) -> Response:
        form = await request.form() if request.method == "POST" else None
        pid = str(form.get("p", "")) if form is not None else request.query_params.get("p", "")
        pend = self.pendentes.get(pid)
        if not pend or pend[2] < time.time():
            return _html("Pedido expirado", "<p>Este pedido de acesso expirou. Volte ao Claude e conecte de novo.</p>", 400)
        client_id, params, _ = pend
        cli = self.clientes.get(client_id, {})
        nome = html.escape(cli.get("client_name") or "Claude")

        erro = ""
        if request.method == "POST":
            if self._bloqueado():
                return _html("Bloqueado", "<p>Muitas tentativas erradas. Espere 15 minutos.</p>", 429)
            if conferir_senha(str(form.get("senha", "")), self.senha_hash):
                self.pendentes.pop(pid, None)
                code = secrets.token_urlsafe(32)
                self.codigos[code] = AuthorizationCode(
                    code=code,
                    scopes=params.scopes or [],
                    expires_at=time.time() + VIDA_CODIGO,
                    client_id=client_id,
                    code_challenge=params.code_challenge,
                    redirect_uri=params.redirect_uri,
                    redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                    resource=params.resource,
                    subject="dono",
                )
                destino = construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)
                return RedirectResponse(destino, status_code=302)
            self.falhas.append(time.time())
            erro = '<p class="erro">Senha incorreta.</p>'

        corpo = f"""
<p><b>{nome}</b> quer acessar o seu WhatsApp pelo Lumnia Zap.</p>
{erro}
<form method="post" autocomplete="off">
  <input type="hidden" name="p" value="{html.escape(pid)}">
  <label>Senha<br><input type="password" name="senha" autofocus required></label>
  <button type="submit">Autorizar</button>
</form>"""
        return _html("Lumnia Zap", corpo)

    # ---------- códigos e tokens ----------
    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        c = self.codigos.get(authorization_code)
        if not c or c.client_id != client.client_id or c.expires_at < time.time():
            return None
        return c

    def _emitir(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        agora = int(time.time())
        acesso = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        self.acessos[_h(acesso)] = AccessToken(
            token="", client_id=client_id, scopes=scopes, expires_at=agora + VIDA_ACESSO,
            resource=resource, subject="dono").model_dump(mode="json")
        self.refreshes[_h(refresh)] = RefreshToken(
            token="", client_id=client_id, scopes=scopes, expires_at=agora + VIDA_REFRESH,
            resource=resource, subject="dono").model_dump(mode="json")
        self._salvar()
        return OAuthToken(access_token=acesso, token_type="Bearer", expires_in=VIDA_ACESSO,
                          refresh_token=refresh, scope=" ".join(scopes) or None)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        with self._trava:
            self.codigos.pop(authorization_code.code, None)
            return self._emitir(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        d = self.refreshes.get(_h(refresh_token))
        if not d or d["client_id"] != client.client_id or (d.get("expires_at") or 0) < time.time():
            return None
        return RefreshToken.model_validate({**d, "token": refresh_token})

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        with self._trava:
            self.refreshes.pop(_h(refresh_token.token), None)   # rotação
            return self._emitir(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        d = self.acessos.get(_h(token))
        if not d or (d.get("expires_at") or 0) < time.time():
            return None
        return AccessToken.model_validate({**d, "token": token})

    async def revoke_token(self, token) -> None:
        with self._trava:
            self.acessos.pop(_h(token.token), None)
            self.refreshes.pop(_h(token.token), None)
            self._salvar()


def _form_action() -> str:
    """Destinos do form de /login. O navegador aplica form-action também ao 302
    que leva o código ao callback, então o callback do ChatGPT precisa constar."""
    destinos = "'self' https://claude.ai https://claude.com http://127.0.0.1:* http://localhost:*"
    chatgpt_callback = os.getenv("CHATGPT_OAUTH_REDIRECT_URI", "").strip()
    if chatgpt_callback and not any(c in chatgpt_callback for c in " \t\r\n;,'\""):
        destinos += f" {chatgpt_callback}"
    return destinos


def _html(titulo: str, corpo: str, status: int = 200) -> HTMLResponse:
    pagina = f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{titulo}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:380px;margin:12vh auto;padding:0 16px;color:#222}}
h1{{font-size:1.3rem}}input[type=password]{{width:100%;padding:10px;margin:6px 0 14px;font-size:1rem;box-sizing:border-box}}
button{{padding:10px 18px;font-size:1rem;cursor:pointer}}.erro{{color:#b00020}}</style></head>
<body><h1>{titulo}</h1>{corpo}</body></html>"""
    return HTMLResponse(pagina, status_code=status, headers={
        "X-Frame-Options": "DENY", "Cache-Control": "no-store",
        "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; form-action {_form_action()}",
        "Referrer-Policy": "no-referrer",
    })
