import io
import json
import logging
import os
import tempfile
from datetime import datetime, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from click.testing import CliRunner

from apyb.cli import cli
from apyb.declaracoes import handler, montagem
from apyb.declaracoes.aws import DespachanteLambda, RegistrosDynamo
from apyb.declaracoes.entrega import ErroEnvio, Mensagem
from apyb.declaracoes.legado import LegadoRegistros, exportar
from apyb.declaracoes.stripe_fonte import ErroStripe

from .conftest import BUCKET, TABELA, criar_tabela_e_bucket
from .exemplos import declaracao
from .legado_falso import LegadoFalso


@pytest.fixture
def ambiente_aws(aws, monkeypatch, tmp_path):
    criar_tabela_e_bucket()
    variaveis = {
        "TABELA": TABELA,
        "BUCKET": BUCKET,
        "PRESIDENTE_NOME": "Juliana Teste",
        "STRIPE_KEY": "rk_teste",
        "TURNSTILE_SECRET": "segredo-teste",
        "EMAIL_NO_REPLY_PASSWORD": "senha-teste",
    }
    for nome, valor in variaveis.items():
        monkeypatch.setenv(nome, valor)
    for nome in ("AWS_LAMBDA_FUNCTION_NAME", "SIGNING_MODE"):
        monkeypatch.delenv(nome, raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    antes = dict(os.environ)
    montagem.servico_padrao.cache_clear()
    yield tmp_path
    montagem.servico_padrao.cache_clear()
    for nome in set(os.environ) - set(antes):  # o que a configuração da função deixou no ambiente
        del os.environ[nome]


def test_monta_com_as_pecas_da_aws_e_a_base_legada_da_tabela(ambiente_aws):
    origem = LegadoFalso(ambiente_aws / "origem.db")
    origem.membro(
        "ana@exemplo.org",
        "Ana",
        "Souza",
        pagamentos=[
            ("2016-03-10 15:00:00", "2017-03-10 15:00:00", [("2016-03-10 15:00:00", "3")]),
        ],
    )
    exportar(origem.con, montagem.registros_padrao(), datetime(2026, 12, 4, tzinfo=timezone.utc))
    servico = montagem.servico_padrao()
    assert isinstance(servico.registros, RegistrosDynamo) and isinstance(servico.legado, LegadoRegistros)
    assert servico.assinador is None
    assert montagem.servico_padrao() is servico
    assert servico.legado.buscar("ana@exemplo.org").nome == "Ana Souza"
    assert servico.legado.buscar("outra@exemplo.org") is None


class LambdaFalsa:
    def __init__(self, variaveis=None, erro=None, resposta=None, erro_da_funcao=False):
        self.variaveis, self.erro, self.chamadas = variaveis, erro, []
        self.resposta, self.erro_da_funcao, self.invocacoes = resposta, erro_da_funcao, []

    def get_function_configuration(self, FunctionName):
        self.chamadas.append(FunctionName)
        if self.erro:
            raise self.erro
        return {"Environment": {"Variables": self.variaveis}}

    def invoke(self, **argumentos):
        self.invocacoes.append(argumentos)
        resposta = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(self.resposta).encode())}
        if self.erro_da_funcao:
            resposta["FunctionError"] = "Unhandled"
        return resposta


NAO_ENCONTRADA = ClientError(
    {"Error": {"Code": "ResourceNotFoundException", "Message": "x"}}, "GetFunctionConfiguration"
)
DA_FUNCAO = {
    "TABELA": TABELA,
    "BUCKET": BUCKET,
    "PRESIDENTE_NOME": "Outra Pessoa",
    "SIGNING_MODE": "ecnpj",
    "CATEGORIAS_POR_PRECO": "price_a=Efetivo",
    "ECNPJ_SECRET_ID": "apyb/declaracoes/ecnpj",
}


@pytest.mark.parametrize(
    "locais, chamada, modo, presidente",
    [
        # Sem o ambiente local, os comandos usam a configuração da função implantada.
        (
            {"TABELA": None, "BUCKET": None, "PRESIDENTE_NOME": None},
            "apyb-declaracoes-funcao",
            "ecnpj",
            "Outra Pessoa",
        ),
        # O ambiente local vence a configuração da função.
        (
            {"SIGNING_MODE": "manual", "DECLARACOES_FUNCAO": "minha-funcao"},
            "minha-funcao",
            "manual",
            "Juliana Teste",
        ),
    ],
)
def test_comandos_usam_a_configuracao_da_funcao(ambiente_aws, monkeypatch, locais, chamada, modo, presidente):
    for nome, valor in locais.items():
        monkeypatch.delenv(nome) if valor is None else monkeypatch.setenv(nome, valor)
    falsa = LambdaFalsa(DA_FUNCAO)
    monkeypatch.setattr(montagem, "_cliente_lambda", lambda: falsa)
    servico = montagem.servico_padrao()
    assert falsa.chamadas == [chamada]
    assert (servico.config.signing_mode, servico.config.presidente_nome) == (modo, presidente)
    assert (servico.assinador is None) is (modo == "manual")
    assert servico.config.categorias_por_preco == {"price_a": "Efetivo"}
    assert servico.registros._tabela.name == TABELA
    assert montagem.emitir_na_funcao() is (modo == "ecnpj")  # fora da Lambda, só no modo ecnpj


def test_sem_a_funcao_vale_o_ambiente_local_completo(ambiente_aws, monkeypatch):
    monkeypatch.setattr(montagem, "_cliente_lambda", lambda: LambdaFalsa(erro=NAO_ENCONTRADA))
    assert montagem.servico_padrao().registros is not None
    for faltando in ("TABELA", "BUCKET"):  # sem função e sem ambiente, explica o que fazer
        with monkeypatch.context() as m:
            m.delenv(faltando)
            montagem.servico_padrao.cache_clear()
            with pytest.raises(
                montagem.ConfiguracaoAusente, match="apyb-declaracoes-funcao.*DECLARACOES_FUNCAO.*BUCKET"
            ):
                montagem.servico_padrao()


def test_dentro_da_lambda_nao_consulta_a_funcao(ambiente_aws, monkeypatch, caplog):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "apyb-declaracoes-funcao")
    monkeypatch.setattr(montagem, "_cliente_lambda", lambda: pytest.fail("não deve consultar"))
    monkeypatch.delenv("TURNSTILE_SECRET")
    assert montagem.emitir_na_funcao() is False  # já é a função
    with caplog.at_level(logging.ERROR, logger=montagem.log.name):
        servico = montagem.servico_padrao()
    assert isinstance(servico.despachar, DespachanteLambda)
    assert "TURNSTILE_SECRET ausente" in caplog.text  # registrado na Lambda
    assert servico.captcha("qualquer", None) is False


def test_assinador_so_carrega_o_ecnpj_quando_precisa(ambiente_aws, monkeypatch):
    monkeypatch.setenv("SIGNING_MODE", "ecnpj")
    monkeypatch.setenv("ECNPJ_SECRET_ID", "apyb/declaracoes/ecnpj")
    carregados = []

    class AssinadorFalso:
        valido_ate = "fim do certificado"

        def __init__(self, pkcs12, senha):
            carregados.append((pkcs12, senha))

        def assinar(self, pdf, local, quando):
            return b"assinado:" + pdf

    monkeypatch.setattr(montagem, "ler_ecnpj", lambda segredo_id: (segredo_id.encode(), b"senha"))
    monkeypatch.setattr(montagem, "AssinadorEcnpj", AssinadorFalso)
    servico = montagem.servico_padrao()
    assert servico.assinador is not None and carregados == []
    assert servico.assinador.valido_ate == "fim do certificado"  # consultar a validade carrega
    assert servico.assinador.assinar(b"pdf", "local", None) == b"assinado:pdf"
    servico.assinador.assinar(b"pdf", "local", None)
    assert carregados == [(b"apyb/declaracoes/ecnpj", b"senha")]


PARAMETROS = {
    "STRIPE_KEY": "/apyb/declaracoes/stripe-key",
    "TURNSTILE_SECRET": "/apyb/declaracoes/turnstile-secret",
    "EMAIL_NO_REPLY_PASSWORD": "/apyb/declaracoes/email-no-reply-password",
}


@pytest.fixture
def sem_parametros(ambiente_aws, monkeypatch):
    """Como na Lambda recém-implantada: as variáveis *_SSM apontam para parâmetros que ainda não existem."""
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "apyb-declaracoes-funcao")
    for nome, parametro in PARAMETROS.items():
        monkeypatch.delenv(nome)
        monkeypatch.setenv(f"{nome}_SSM", parametro)


def test_turnstile_ausente_recusa_pedido_e_verificacao(sem_parametros, caplog):
    RegistrosDynamo(TABELA).salvar_declaracao(declaracao(token="t" * 32))
    origem = {"requestContext": {"http": {"sourceIp": "203.0.113.7"}}}
    verificacao = {
        "routeKey": "GET /declaracoes/{token}",
        "pathParameters": {"token": "t" * 32},
        "queryStringParameters": {"captcha": "x"},
        **origem,
    }
    pedido = {
        "routeKey": "POST /declaracoes",
        "body": json.dumps({"email": "ana@exemplo.org", "captcha": "x"}),
        **origem,
    }
    with caplog.at_level(logging.INFO):
        for evento in (verificacao, pedido):
            resposta = handler.lambda_handler(evento, None)
            assert resposta["statusCode"] == 400 and json.loads(resposta["body"]) == {
                "erro": "captcha_invalido"
            }
    assert "falha ao ler o parâmetro /apyb/declaracoes/turnstile-secret" in caplog.text
    assert "ana@exemplo.org" not in caplog.text


def test_segredos_ausentes_falham_so_no_uso_e_sao_lidos_de_novo(sem_parametros, caplog):
    servico = montagem.servico_padrao()
    with pytest.raises(ErroStripe, match="não configurada"):
        servico.stripe.buscar("ana@exemplo.org")
    with pytest.raises(ErroEnvio, match="não configurada"):
        servico.carteiro.enviar(Mensagem("diretoria@python.org.br", "teste", "<p>teste</p>"))
    assert "falha ao ler o parâmetro /apyb/declaracoes/stripe-key" in caplog.text
    assert "falha ao ler o parâmetro /apyb/declaracoes/email-no-reply-password" in caplog.text
    # Lido uma vez; ausente, é lido de novo no uso seguinte.
    segredo = montagem.SegredoPreguicoso("STRIPE_KEY")
    assert segredo() is None
    ssm = boto3.client("ssm")
    ssm.put_parameter(Name=PARAMETROS["STRIPE_KEY"], Value="rk_criada_depois", Type="SecureString")
    assert segredo() == "rk_criada_depois"
    ssm.put_parameter(Name=PARAMETROS["STRIPE_KEY"], Value="rk_trocada", Type="SecureString", Overwrite=True)
    assert segredo() == "rk_criada_depois"  # até o contêiner reiniciar (README: rotação)


def test_comando_que_nao_usa_segredo_nao_le_o_ssm(sem_parametros, monkeypatch):
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME")
    monkeypatch.setattr(montagem, "_cliente_lambda", lambda: LambdaFalsa(erro=NAO_ENCONTRADA))
    lidos = []
    monkeypatch.setattr(montagem, "ler_segredo", lambda nome: lidos.append(nome))
    resultado = CliRunner().invoke(cli, ["instituicao:mostrar"])
    assert resultado.exit_code == 0, resultado.output
    assert "Endereço em uso" in resultado.output
    assert lidos == []


def test_invocar_emissao_espera_a_resposta_sem_mostrar_o_erro_da_funcao(ambiente_aws, monkeypatch):
    falsa = LambdaFalsa(resposta={"status": "emitida", "emitida_em": "2026-12-04T15:00:00+00:00"})
    monkeypatch.setattr(montagem, "_cliente_lambda_sincrono", lambda: falsa)
    monkeypatch.setenv("DECLARACOES_FUNCAO", "minha-funcao")
    assert montagem.invocar_emissao("ana@exemplo.org") == {
        "status": "emitida",
        "emitida_em": "2026-12-04T15:00:00+00:00",
    }
    [chamada] = falsa.invocacoes
    assert (chamada["FunctionName"], chamada["InvocationType"]) == ("minha-funcao", "RequestResponse")
    assert json.loads(chamada["Payload"]) == {"acao": "emitir", "email": "ana@exemplo.org"}
    falsa.resposta = {"errorType": "RuntimeError", "errorMessage": "caiu para ana@exemplo.org"}
    falsa.erro_da_funcao = True
    erro = montagem.invocar_emissao("ana@exemplo.org")["erro"]
    assert "RuntimeError" in erro and "ana@exemplo.org" not in erro
    assert "declaracoes:buscar" in erro


def test_cliente_da_emissao_nao_repete_e_espera_a_funcao(aws):
    configuracao = montagem._cliente_lambda_sincrono().meta.config
    assert configuracao.retries["total_max_attempts"] == 1  # repetir emitiria outra declaração
    assert configuracao.read_timeout > 120  # o Timeout da função
