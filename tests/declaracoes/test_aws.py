import base64
import json
import logging
from dataclasses import replace
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from apyb.declaracoes.aws import (
    ArquivosS3,
    DespachanteLambda,
    RegistrosDynamo,
    identidade_aws,
    ler_ecnpj,
    ler_segredo,
)
from apyb.declaracoes.modelo import Ajuste, hash_email

from .conftest import BUCKET, TABELA, criar_tabela_e_bucket
from .contrato import verificar_arquivos, verificar_registros
from .exemplos import declaracao


@pytest.fixture
def registros(aws):
    criar_tabela_e_bucket()
    return RegistrosDynamo(TABELA)


def test_registros_no_dynamodb(registros):
    tabela = boto3.resource("dynamodb").Table(TABELA)
    verificar_registros(registros, lambda pk: tabela.get_item(Key={"pk": pk}, ConsistentRead=True)["Item"])
    # o índice por_email não alcança itens do legado (não têm e-mail)
    legados = [i for i in tabela.scan()["Items"] if i["pk"].startswith("legado#")]
    assert legados and all("email" not in i for i in legados)


def test_arquivos_no_s3(aws, monkeypatch):
    criar_tabela_e_bucket()
    arquivos = ArquivosS3(BUCKET)
    verificar_arquivos(arquivos)
    url = arquivos.url_temporaria("pdf/x.pdf", 300, "declaracao-apyb-2026-12-04.pdf")
    parametros = parse_qs(urlparse(url).query)
    assert parametros["X-Amz-Expires"] == ["300"]
    assert parametros["response-content-disposition"] == [
        'attachment; filename="declaracao-apyb-2026-12-04.pdf"'
    ]
    # A URL é regional e virtual-hosted.
    monkeypatch.setenv("AWS_DEFAULT_REGION", "sa-east-1")
    boto3.client("s3").create_bucket(
        Bucket="apyb-sp", CreateBucketConfiguration={"LocationConstraint": "sa-east-1"}
    )
    url = ArquivosS3("apyb-sp").url_temporaria("pdf/x.pdf", 300, "declaracao-apyb-2026-12-04.pdf")
    assert url.startswith("https://apyb-sp.s3.sa-east-1.amazonaws.com/pdf/x.pdf?")


def test_ler_segredo_do_ambiente_ou_do_ssm(aws, monkeypatch, caplog):
    monkeypatch.setenv("STRIPE_KEY", "rk_direto")
    assert ler_segredo("STRIPE_KEY") == "rk_direto"
    monkeypatch.delenv("STRIPE_KEY")
    monkeypatch.delenv("STRIPE_KEY_SSM", raising=False)
    assert ler_segredo("STRIPE_KEY") is None
    monkeypatch.setenv("STRIPE_KEY_SSM", "/apyb/declaracoes/stripe-key")
    with caplog.at_level(logging.ERROR):  # parâmetro ausente é segredo ausente
        assert ler_segredo("STRIPE_KEY") is None
    assert "falha ao ler o parâmetro /apyb/declaracoes/stripe-key" in caplog.text
    # Sem espaços nas pontas: um arquivo usado em --value file://... costuma terminar com quebra de linha.
    boto3.client("ssm").put_parameter(
        Name="/apyb/declaracoes/stripe-key", Value="rk_ssm\n", Type="SecureString"
    )
    assert ler_segredo("STRIPE_KEY") == "rk_ssm"


def test_ecnpj_do_secrets_manager_e_identidade(aws):
    segredo = {"pkcs12_b64": base64.b64encode(b"bytes-do-p12").decode(), "senha": "s3nha"}
    boto3.client("secretsmanager").create_secret(
        Name="apyb/declaracoes/ecnpj", SecretString=json.dumps(segredo)
    )
    assert ler_ecnpj("apyb/declaracoes/ecnpj") == (b"bytes-do-p12", b"s3nha")
    assert identidade_aws().startswith("arn:aws:")


def test_despachante_invoca_a_propria_lambda_sem_esperar():
    chamadas = []

    class LambdaFalsa:
        def invoke(self, **argumentos):
            chamadas.append(argumentos)

    DespachanteLambda("apyb-declaracoes-funcao", LambdaFalsa())(
        {"acao": "processar", "email": "ana@exemplo.org"}
    )
    assert chamadas == [
        {
            "FunctionName": "apyb-declaracoes-funcao",
            "InvocationType": "Event",
            "Payload": b'{"acao": "processar", "email": "ana@exemplo.org"}',
        }
    ]


def test_devolver_limite_no_dynamodb(registros):
    tabela = boto3.resource("dynamodb").Table(TABELA)
    registros.devolver_limite("email#nunca-usada#2026-12-04")  # a condição falha e é ignorada
    assert "Item" not in tabela.get_item(Key={"pk": "limite#email#nunca-usada#2026-12-04"})
    assert registros.consumir_limite("ip#h#2026-12-04", 20, 1765000000) is True
    registros.devolver_limite("ip#h#2026-12-04")
    registros.devolver_limite("ip#h#2026-12-04")
    item = tabela.get_item(Key={"pk": "limite#ip#h#2026-12-04"})["Item"]
    assert item["n"] == 0 and item["expira_em"] == 1765000000  # a expiração fica
    with pytest.raises(ClientError, match="ResourceNotFoundException"):  # outros erros não são engolidos
        RegistrosDynamo("tabela-que-nao-existe").devolver_limite("ip#h#2026-12-04")


def _no_indice(email):
    tabela = boto3.resource("dynamodb").Table(TABELA)
    itens = tabela.query(IndexName="por_email", KeyConditionExpression=Key("email").eq(email))["Items"]
    return sorted(item["pk"] for item in itens)


def test_retencao_tira_a_declaracao_do_indice_por_email(registros):
    emitida = declaracao(token="tok1")
    registros.salvar_declaracao(emitida)
    registros.salvar_ajuste(
        Ajuste(
            email="ana@exemplo.org",
            desde=date(2019, 1, 1),
            autor="diretoria",
            feito_em=datetime(2026, 12, 4, tzinfo=timezone.utc),
            evidencia="evidencias/x",
        )
    )
    ajuste = f"ajuste#{hash_email('ana@exemplo.org')}"
    assert _no_indice("ana@exemplo.org") == [ajuste, "declaracao#tok1"]
    assert registros.declaracoes_por_email("ana@exemplo.org") == [emitida]
    registros.salvar_declaracao(
        replace(emitida, nome=None, email=None, retida_em=datetime(2032, 12, 6, tzinfo=timezone.utc))
    )
    assert _no_indice("ana@exemplo.org") == [ajuste]
    assert registros.declaracoes_por_email("ana@exemplo.org") == []
    assert registros.por_token("tok1").retida_em is not None


class TabelaComIndiceAtrasado:
    """Uma Query no índice que devolve uma página por vez e ainda vê o e-mail de uma declaração já retida."""

    def __init__(self, tabela, atrasada):
        self.tabela, self.atrasada = tabela, atrasada
        self.consultas, self.leituras = [], []

    def query(self, **argumentos):
        self.consultas.append(argumentos)
        resposta = self.tabela.query(Limit=1, **argumentos)
        if "ExclusiveStartKey" not in argumentos:
            resposta["Items"] = [*resposta["Items"], {"pk": self.atrasada, "email": "ana@exemplo.org"}]
        return resposta

    def get_item(self, **argumentos):
        self.leituras.append(argumentos)
        return self.tabela.get_item(**argumentos)

    def scan(self, **argumentos):
        raise AssertionError("declaracoes_por_email não deveria varrer a tabela")


def test_declaracoes_por_email_consulta_o_indice_e_rele_pela_chave(registros):
    for i, token in enumerate(("tok1", "tok2", "tok3")):
        registros.salvar_declaracao(
            declaracao(token=token, emitida_em=datetime(2026, 12, 1 + i, tzinfo=timezone.utc))
        )
    registros.salvar_declaracao(declaracao(token="tok_bia", email="bia@exemplo.org"))
    registros.salvar_declaracao(
        declaracao(
            token="retida", email=None, nome=None, retida_em=datetime(2032, 12, 6, tzinfo=timezone.utc)
        )
    )
    falsa = TabelaComIndiceAtrasado(registros._tabela, "declaracao#retida")
    registros._tabela = falsa
    assert [d.token for d in registros.declaracoes_por_email(" Ana@Exemplo.org")] == ["tok1", "tok2", "tok3"]
    assert len(falsa.consultas) >= 3  # paginou
    assert all(c["IndexName"] == "por_email" for c in falsa.consultas)
    assert all(leitura["ConsistentRead"] is True for leitura in falsa.leituras)
    assert {leitura["Key"]["pk"] for leitura in falsa.leituras} >= {"declaracao#retida", "declaracao#tok1"}
