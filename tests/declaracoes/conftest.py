"""Ambiente de teste do serviço: tudo em memória, Stripe falsa, certificado autoassinado."""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest
from cfnlint.decode import cfn_yaml
from moto import mock_aws

from apyb.declaracoes.armazenamento import ArquivosMemoria, RegistrosMemoria
from apyb.declaracoes.assinatura import AssinadorEcnpj
from apyb.declaracoes.config import Config
from apyb.declaracoes.entrega import CarteiroMemoria, ErroEnvio
from apyb.declaracoes.legado import LegadoRegistros
from apyb.declaracoes.servico import Servico

from .certificado import SENHA, pkcs12_de_teste
from .exemplos import ENDERECO
from .stripe_falsa import PRECO_EFETIVO, PRECO_ESTUDANTE, StripeFalsa, ts

AGORA = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)  # 04/12/2026 12:00 em Brasília
CAPTCHA_OK = "captcha-ok"
IP = "203.0.113.7"
DIRETORIA = "diretoria@python.org.br"


@dataclass
class Ambiente:
    stripe: StripeFalsa = field(default_factory=StripeFalsa)
    registros: RegistrosMemoria = field(default_factory=RegistrosMemoria)
    arquivos: ArquivosMemoria = field(default_factory=ArquivosMemoria)
    carteiro: CarteiroMemoria = field(default_factory=CarteiroMemoria)
    legado: object = field(default_factory=lambda: LegadoRegistros(RegistrosMemoria()))
    agora: datetime = AGORA
    signing_mode: str = "ecnpj"
    fontes: object = None
    certificado: bytes | None = None  # PKCS#12; padrão: pkcs12_de_teste()
    limite_por_email_dia: int = 1
    limite_por_ip_dia: int = 20

    def config(self) -> Config:
        return Config(
            presidente_nome="Juliana Teste",
            signing_mode=self.signing_mode,
            categorias_por_preco={PRECO_EFETIVO: "Efetivo", PRECO_ESTUDANTE: "Estudante"},
            limite_por_email_dia=self.limite_por_email_dia,
            limite_por_ip_dia=self.limite_por_ip_dia,
        )

    def servico(self, **extras) -> Servico:
        assinador = None
        if self.signing_mode == "ecnpj":
            assinador = AssinadorEcnpj(self.certificado or pkcs12_de_teste(), SENHA)
        return Servico(
            config=self.config(),
            registros=self.registros,
            arquivos=self.arquivos,
            stripe=self.stripe.fonte(),
            legado=self.legado,
            carteiro=self.carteiro,
            captcha=lambda resposta, ip: resposta == CAPTCHA_OK,
            assinador=assinador,
            agora=lambda: self.agora,
            fontes=self.fontes,
            **extras,
        )

    def associada(self, email="ana@exemplo.org", nome="Ana Souza", cliente="cus_ana", pago_em=None, fim=None):
        self.stripe.cliente(cliente, email, nome)
        self.stripe.assinatura(cliente, fim=ts(2027, 12, 4) if fim is None else fim)
        self.stripe.fatura(cliente, ts(2024, 3, 10) if pago_em is None else pago_em)

    def emitir(self, email="ana@exemplo.org", agora=None):
        """Emite pela regra da associação, como a diretoria; `agora` muda o relógio antes."""
        self.agora = agora or self.agora
        s = self.servico()
        return s.emitir(s.resolver(email))

    def pedir(self, email="ana@exemplo.org", ip=IP, servico=None):
        """Um pedido pelo site, com captcha válido (o processamento roda em seguida, no despachante padrão)."""
        return (servico or self.servico()).pedir(email, CAPTCHA_OK, ip)

    def declaracoes(self, email="ana@exemplo.org"):
        return self.registros.declaracoes_por_email(email)

    def avisos(self):
        """Os e-mails para a diretoria."""
        return self.carteiro.para(DIRETORIA)


@pytest.fixture
def ambiente():
    amb = Ambiente()
    amb.servico().instituicao.atualizar_endereco(ENDERECO, "teste", "cadastro inicial")
    amb.carteiro.enviadas.clear()
    return amb


@pytest.fixture
def emitida(ambiente):
    ambiente.associada()
    return ambiente.emitir()


@pytest.fixture
def pendente(ambiente):
    """Aguardando assinatura (o e-mail com o PDF para a diretoria assinar fica de fora do carteiro)."""
    ambiente.signing_mode = "manual"
    ambiente.associada()
    declaracao = ambiente.emitir()
    ambiente.carteiro.enviadas.clear()
    return declaracao


def assinar_no_govbr(pdf: bytes) -> bytes:
    """Faz o papel do assinador do gov.br nos testes."""
    return AssinadorEcnpj(pkcs12_de_teste(), SENHA).assinar(pdf, "Brasília, DF", AGORA)


class StripeQueFalha:
    def __getattr__(self, nome):
        def falhar(*args, **kwargs):
            raise RuntimeError("Stripe caiu para ana@exemplo.org")

        return falhar


class CarteiroFora:
    def enviar(self, mensagem):
        raise ConnectionError("SMTP fora do ar para ana@exemplo.org")


class CarteiroQuePerdeAPrimeira(CarteiroMemoria):
    """Perde a primeira mensagem (a declaração, ou o PDF para a diretoria assinar) e entrega as seguintes."""

    def __init__(self):
        super().__init__()
        self.perdidas = []

    def enviar(self, mensagem):
        if not self.perdidas:
            self.perdidas.append(mensagem)
            raise ErroEnvio("falha ao enviar e-mail: SMTPServerDisconnected")
        super().enviar(mensagem)


TABELA = "apyb-declaracoes-teste"
BUCKET = "apyb-declaracoes-teste"
TEMPLATE = Path(__file__).parents[2] / "template.yaml"


@pytest.fixture
def aws(monkeypatch):
    """AWS falsa (moto). Nunca alcança uma conta real."""
    for variavel in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
        monkeypatch.delenv(variavel, raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    with mock_aws():
        yield


def criar_tabela_e_bucket():
    """A tabela é criada com o esquema lido do template.yaml (chave, atributos e índices)."""
    propriedades = json.loads(json.dumps(cfn_yaml.load(str(TEMPLATE))["Resources"]["Tabela"]["Properties"]))
    boto3.client("dynamodb").create_table(
        TableName=TABELA,
        BillingMode=propriedades["BillingMode"],
        AttributeDefinitions=propriedades["AttributeDefinitions"],
        KeySchema=propriedades["KeySchema"],
        GlobalSecondaryIndexes=propriedades["GlobalSecondaryIndexes"],
    )
    boto3.client("s3").create_bucket(Bucket=BUCKET)
