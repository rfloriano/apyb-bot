"""Entrada da Lambda: rotas da API HTTP e eventos internos (processamento, retenção e sincronização)."""

import base64
import binascii
import json
import logging
import warnings
from typing import Any

from cryptography.utils import CryptographyDeprecationWarning

# O pyHanko (servico -> assinatura) importa as classes de DSA do cryptography, que avisa da descontinuação a
# cada carga da função. Só esse aviso é silenciado, antes dos imports abaixo (daí a exceção ao E402).
# ruff: noqa: E402
warnings.filterwarnings("ignore", message="DSA is deprecated", category=CryptographyDeprecationWarning)

from .entrega import ErroEnvio
from .servico import CaptchaInvalido, LimiteExcedido, OperacaoInvalida, Servico
from .stripe_fonte import ErroStripe

log = logging.getLogger(__name__)
logging.getLogger().setLevel(logging.INFO)
for barulhento in ("botocore", "boto3", "urllib3", "httpx", "httpcore"):
    # Em DEBUG essas bibliotecas registram URLs e corpos de requisição, que podem ter e-mail.
    logging.getLogger(barulhento).setLevel(logging.WARNING)

MENSAGEM_PEDIDO = (
    "Se houver uma associação ativa com esse e-mail, a declaração chegará nele em alguns minutos."
)


def _resposta(
    status: int, corpo: dict[str, Any] | None = None, cabecalhos: dict[str, str] | None = None
) -> dict[str, Any]:
    resposta = {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            **(cabecalhos or {}),
        },
    }
    if corpo is not None:
        resposta["body"] = json.dumps(corpo, ensure_ascii=False)
    return resposta


def _nao_encontrada() -> dict[str, Any]:
    return _resposta(404, {"erro": "nao_encontrada"})


def _json(evento: dict[str, Any]) -> dict[str, Any] | None:
    try:
        corpo = evento.get("body") or ""
        if evento.get("isBase64Encoded"):
            corpo = base64.b64decode(corpo).decode("utf-8")
        dados = json.loads(corpo)
    except (ValueError, RecursionError, UnicodeDecodeError, binascii.Error):
        return None
    return dados if isinstance(dados, dict) else None


def _emitir(servico: Servico, email: object) -> dict[str, Any]:
    """Evento interno "emitir": a CLI no modo ecnpj emite por aqui, e o e-CNPJ não sai da AWS."""
    try:
        declaracao = servico.emitir_pela_diretoria(str(email or ""))
    except (OperacaoInvalida, ErroStripe, ErroEnvio) as erro:
        return {"erro": str(erro)}  # mensagens feitas para não levar o e-mail
    except Exception as erro:
        log.error("falha ao emitir pela diretoria erro=%s", type(erro).__name__)
        return {"erro": f"Falha inesperada ({type(erro).__name__}); veja os logs da função."}
    return {"status": str(declaracao.status), "emitida_em": declaracao.emitida_em.isoformat()}


def tratar(evento: dict[str, Any], servico: Servico) -> dict[str, Any]:
    """Responde a um evento da Lambda: interno (com "acao") ou de uma rota da API HTTP (com "routeKey")."""
    # Eventos internos vêm do agendador, da própria função ou de lambda:InvokeFunction (IAM). Os da API HTTP
    # sempre têm routeKey e nunca chegam aqui, mesmo que alguém consiga pôr "acao" no topo do evento.
    acao = None if "routeKey" in evento else evento.get("acao")
    if acao == "emitir":
        return _emitir(servico, evento.get("email"))
    if acao == "processar":
        servico.processar(evento["email"], evento.get("limites"))
        return {"ok": True}
    if acao == "retencao":  # diário
        servico.conferir_certificado()  # não levanta
        return {"retidas": servico.aplicar_retencao()}
    if acao == "sincronizar_instituicao":
        return {"resultado": servico.instituicao.sincronizar().resultado}

    rota = evento.get("routeKey")
    parametros = evento.get("pathParameters") or {}
    if rota == "POST /declaracoes":
        dados = _json(evento)
        if dados is None:
            return _resposta(400, {"erro": "corpo_invalido"})
        ip = evento.get("requestContext", {}).get("http", {}).get("sourceIp")
        try:
            servico.pedir(str(dados.get("email") or ""), str(dados.get("captcha") or ""), ip)
        except CaptchaInvalido:
            return _resposta(400, {"erro": "captcha_invalido"})
        except LimiteExcedido:
            return _resposta(429, {"erro": "limite"})
        return _resposta(202, {"mensagem": MENSAGEM_PEDIDO})
    if rota == "GET /declaracoes/{token}":
        captcha = str((evento.get("queryStringParameters") or {}).get("captcha") or "")
        ip = evento.get("requestContext", {}).get("http", {}).get("sourceIp")
        try:
            dados = servico.verificar_token(parametros.get("token", ""), captcha, ip)
        except CaptchaInvalido:
            return _resposta(400, {"erro": "captcha_invalido"})
        return _resposta(200, dados) if dados else _nao_encontrada()
    return _nao_encontrada()


def lambda_handler(evento: dict[str, Any], contexto: object) -> dict[str, Any]:
    """Entrada da Lambda: o serviço é montado uma vez por contêiner (servico_padrao)."""
    from .montagem import servico_padrao

    return tratar(evento, servico_padrao())
