"""Validação do Cloudflare Turnstile no servidor."""

import httpx

SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def verificar_turnstile(
    resposta: str, segredo: str, ip: str | None = None, transport: httpx.BaseTransport | None = None
) -> bool:
    """Pergunta ao Cloudflare se a resposta do Turnstile vale; qualquer falha na consulta é False."""
    if not resposta:
        return False
    dados = {"secret": segredo, "response": resposta}
    if ip:
        dados["remoteip"] = ip
    try:
        with httpx.Client(timeout=5.0, transport=transport) as cliente:
            retorno = cliente.post(SITEVERIFY, data=dados)
        corpo = retorno.json()
        return retorno.status_code == 200 and isinstance(corpo, dict) and corpo.get("success") is True
    except (httpx.HTTPError, ValueError):
        return False
