"""Monta o serviço com as peças da AWS, a partir do ambiente. Usado pela Lambda e pelos comandos."""

import functools
import json
import logging
import os
from collections.abc import Callable
from datetime import datetime
from typing import Any

import boto3
from botocore.config import Config as ConfigBotocore
from botocore.exceptions import BotoCoreError, ClientError
from decouple import config as ambiente

from .assinatura import Assinador, AssinadorEcnpj
from .aws import ArquivosS3, DespachanteLambda, RegistrosDynamo, ler_ecnpj, ler_segredo
from .captcha import verificar_turnstile
from .config import Config
from .entrega import CarteiroSmtp
from .fontes_cnpj import FontesCnpj
from .legado import LegadoRegistros
from .servico import Servico
from .stripe_fonte import StripeFonte

log = logging.getLogger(__name__)

FUNCAO_PADRAO = "apyb-declaracoes-funcao"


class ConfiguracaoAusente(Exception):
    """Faltam TABELA/BUCKET e não foi possível ler a configuração da função implantada."""


class AssinadorPreguicoso:
    """Só lê o e-CNPJ do Secrets Manager na primeira assinatura: pedidos públicos não precisam dele."""

    def __init__(self, carregar: Callable[[], Assinador]) -> None:
        self._carregar = carregar
        self._assinador: Assinador | None = None

    def _carregado(self) -> Assinador:
        if self._assinador is None:
            self._assinador = self._carregar()
        return self._assinador

    @property
    def valido_ate(self) -> datetime:
        return self._carregado().valido_ate

    def assinar(self, pdf: bytes, local: str, quando: datetime) -> bytes:
        return self._carregado().assinar(pdf, local, quando)


class SegredoPreguicoso:
    """Lê o segredo (ambiente ou SSM) no primeiro uso e guarda o valor enquanto o contêiner viver.

    Ausente, é lido de novo no uso seguinte: um parâmetro criado depois do deploy passa a valer sem
    reiniciar a função, e um parâmetro que falta não derruba as rotas que não precisam dele.
    """

    def __init__(self, nome: str) -> None:
        self._nome = nome
        self._valor: str | None = None

    def __call__(self) -> str | None:
        if self._valor is None:
            self._valor = ler_segredo(self._nome)
        return self._valor


def _cliente_lambda() -> Any:
    return boto3.client("lambda")


def _cliente_lambda_sincrono() -> Any:
    """Para a emissão pela função: sem nova tentativa (repetir emitiria outra declaração) e esperando mais
    que o Timeout da função (120 s no template.yaml)."""
    return boto3.client("lambda", config=ConfigBotocore(read_timeout=150, retries={"total_max_attempts": 1}))


def _ambiente_da_funcao() -> None:
    """Fora da Lambda (comandos da diretoria), usa o ambiente da função implantada como padrão."""
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return
    funcao = ambiente("DECLARACOES_FUNCAO", default=FUNCAO_PADRAO)
    try:
        configuracao = _cliente_lambda().get_function_configuration(FunctionName=funcao)
    except (ClientError, BotoCoreError) as erro:
        if not (ambiente("TABELA", default="") and ambiente("BUCKET", default="")):
            raise ConfiguracaoAusente(
                f"Não consegui ler a configuração da função {funcao}. Defina DECLARACOES_FUNCAO com o nome da "
                "função, ou então TABELA, BUCKET, PRESIDENTE_NOME e as variáveis *_SSM (ver README)."
            ) from erro
        log.info("configuração da função %s indisponível; usando só o ambiente local", funcao)
        return
    for nome, valor in configuracao.get("Environment", {}).get("Variables", {}).items():
        os.environ.setdefault(nome, valor)


def emitir_na_funcao() -> bool:
    """No modo ecnpj, a CLI emite pela função na AWS: a chave privada do e-CNPJ nunca chega a um notebook."""
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return False
    _ambiente_da_funcao()
    return ambiente("SIGNING_MODE", default="manual") == "ecnpj"


def invocar_emissao(email: str) -> dict[str, Any]:
    """Chama a função com {"acao": "emitir"} e espera: {"status", "emitida_em"} ou {"erro"}."""
    funcao = ambiente("DECLARACOES_FUNCAO", default=FUNCAO_PADRAO)
    resposta = _cliente_lambda_sincrono().invoke(
        FunctionName=funcao,
        InvocationType="RequestResponse",
        Payload=json.dumps({"acao": "emitir", "email": email}).encode(),
    )
    try:
        corpo = json.loads(resposta["Payload"].read() or b"null")
    except ValueError:
        corpo = None
    if resposta.get("FunctionError") or not isinstance(corpo, dict):
        # A mensagem de erro da função pode citar o e-mail: só o tipo vai para a tela.
        tipo = corpo.get("errorType") if isinstance(corpo, dict) else None
        return {
            "erro": f"A função {funcao} falhou ({tipo or 'resposta inválida'}). Veja os logs dela e confira "
            "com apyb-bot declaracoes:buscar --email ... antes de tentar de novo: a declaração pode "
            "ter sido gravada."
        }
    return corpo


def nome_da_tabela() -> str:
    """A tabela configurada; vale depois de registros_padrao() ou servico_padrao()."""
    return ambiente("TABELA")


def registros_padrao() -> RegistrosDynamo:
    """Os registros na tabela configurada (ambiente local ou função implantada)."""
    _ambiente_da_funcao()
    return RegistrosDynamo(nome_da_tabela())


@functools.cache
def servico_padrao() -> Servico:
    """O serviço com as peças da AWS, montado uma vez por processo (na Lambda, por contêiner)."""
    _ambiente_da_funcao()
    config = Config.do_ambiente()
    arquivos = ArquivosS3(ambiente("BUCKET"))
    assinador = None
    if config.signing_mode == "ecnpj":
        assinador = AssinadorPreguicoso(lambda: AssinadorEcnpj(*ler_ecnpj(ambiente("ECNPJ_SECRET_ID"))))
    # Os segredos são lidos no primeiro uso: um parâmetro que falta só afeta quem precisa dele
    # (sem Turnstile, os pedidos são recusados; sem Stripe ou SMTP, o processamento falha e avisa).
    segredo_turnstile = SegredoPreguicoso("TURNSTILE_SECRET")
    funcao = os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    if funcao and not (os.environ.get("TURNSTILE_SECRET") or os.environ.get("TURNSTILE_SECRET_SSM")):
        log.error("TURNSTILE_SECRET ausente: todos os pedidos serão recusados")

    def captcha(resposta: str, ip: str | None) -> bool:
        segredo = segredo_turnstile()
        if not segredo:
            return False
        return verificar_turnstile(resposta, segredo, ip)

    registros = RegistrosDynamo(nome_da_tabela())
    return Servico(
        config=config,
        registros=registros,
        arquivos=arquivos,
        stripe=StripeFonte(SegredoPreguicoso("STRIPE_KEY")),
        legado=LegadoRegistros(registros),
        carteiro=CarteiroSmtp(SegredoPreguicoso("EMAIL_NO_REPLY_PASSWORD")),
        captcha=captcha,
        assinador=assinador,
        despachar=DespachanteLambda(funcao) if funcao else None,
        fontes=FontesCnpj(),
    )
