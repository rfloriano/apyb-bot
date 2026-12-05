import base64
import json
import logging
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from apyb.declaracoes.handler import tratar
from apyb.declaracoes.montagem import AssinadorPreguicoso

from .certificado import pkcs12_de_teste
from .cnpj_falso import CnpjFalso
from .conftest import AGORA, CAPTCHA_OK, CarteiroQuePerdeAPrimeira, StripeQueFalha

POST = {"routeKey": "POST /declaracoes", "requestContext": {"http": {"sourceIp": "1.1.1.1"}}}


def pedido(email, captcha=CAPTCHA_OK, ip="203.0.113.7", em_base64=False):
    corpo = json.dumps({"email": email, "captcha": captcha})
    if em_base64:
        corpo = base64.b64encode(corpo.encode()).decode()
    return {
        "routeKey": "POST /declaracoes",
        "body": corpo,
        "isBase64Encoded": em_base64,
        "requestContext": {"http": {"sourceIp": ip}},
    }


def consulta(rota, captcha=None, **parametros):
    evento = {
        "routeKey": rota,
        "pathParameters": parametros,
        "requestContext": {"http": {"sourceIp": "203.0.113.7"}},
    }
    if captcha is not None:
        evento["queryStringParameters"] = {"captcha": captcha}
    return evento


def verificacao(token, captcha=CAPTCHA_OK):
    return consulta("GET /declaracoes/{token}", captcha=captcha, token=token)


@pytest.mark.parametrize("modulo", ["apyb.declaracoes.handler", "apyb.declaracoes.cli"])
def test_so_o_aviso_de_dsa_do_pyhanko_e_silenciado(modulo):
    """Na Lambda e nos comandos: depois do import, dois avisos que não podem sumir."""
    codigo = textwrap.dedent(f"""
        import warnings
        from cryptography.utils import CryptographyDeprecationWarning
        import {modulo}
        warnings.warn("Outro aviso do cryptography", CryptographyDeprecationWarning)
        warnings.warn("DSA is deprecated, mas noutra categoria", UserWarning)
    """)
    r = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "DSA is deprecated and support will be removed" not in r.stderr
    assert "Outro aviso do cryptography" in r.stderr and "DSA is deprecated, mas noutra categoria" in r.stderr


def test_mesma_resposta_para_associado_nao_associado_e_pedido_repetido(ambiente):
    ambiente.associada()
    eventos = []
    s = ambiente.servico(despachar=eventos.append)
    associado = tratar(pedido("ana@exemplo.org", ip="203.0.113.1"), s)
    assert associado["statusCode"] == 202
    assert json.loads(associado["body"]) == {
        "mensagem": "Se houver uma associação ativa com esse e-mail, a declaração chegará nele em alguns minutos."
    }
    assert tratar(pedido("ninguem@exemplo.org", ip="203.0.113.2"), s) == associado
    # O segundo pedido do dia também (aqui com o corpo em base64), e pelo mesmo caminho: quem o descarta é
    # o processamento. Um 429, ou uma resposta mais rápida, revelaria que alguém já pediu.
    assert tratar(pedido("ANA@exemplo.org", em_base64=True), s) == associado
    assert [e["email"] for e in eventos] == ["ana@exemplo.org", "ninguem@exemplo.org", "ana@exemplo.org"]


@pytest.mark.parametrize(
    "extras",
    [
        {"body": "não é json"},
        {"body": "[]"},
        {"body": "[" * 200000},
        {"body": "!!!", "isBase64Encoded": True},
        {"body": base64.b64encode(b"\xff\xfe").decode(), "isBase64Encoded": True},
        {},
    ],
)
def test_corpo_invalido_e_400(ambiente, extras):
    resposta = tratar({**POST, **extras}, ambiente.servico())
    assert resposta["statusCode"] == 400 and json.loads(resposta["body"]) == {"erro": "corpo_invalido"}


def test_o_21o_email_do_mesmo_ip_cai_no_limite(ambiente):
    s = ambiente.servico(despachar=lambda evento: None)
    for i in range(20):
        assert tratar(pedido(f"pessoa{i}@exemplo.org"), s)["statusCode"] == 202
    resposta = tratar(pedido("pessoa20@exemplo.org"), s)
    assert resposta["statusCode"] == 429 and json.loads(resposta["body"]) == {"erro": "limite"}
    assert resposta["headers"]["Cache-Control"] == "no-store"


def test_eventos_internos_de_processamento_e_sincronizacao(ambiente):
    ambiente.associada()
    eventos = []
    assert tratar(pedido("ana@exemplo.org"), ambiente.servico(despachar=eventos.append))["statusCode"] == 202
    [evento] = eventos

    def contadores():
        return sorted(v["n"] for k, v in ambiente.registros.itens.items() if k.startswith("limite#"))

    assert contadores() == [1]  # a rede; o e-mail conta no processamento
    quebrado = ambiente.servico()
    quebrado.stripe = StripeQueFalha()
    # O evento passa por JSON, como na invocação assíncrona da Lambda; processar nunca levanta e, quando falha,
    # devolve o limite que o pedido consumiu e o que ele mesmo consumiu.
    assert tratar(json.loads(json.dumps(evento)), quebrado) == {"ok": True}
    assert contadores() == [0, 0]
    # Um evento sem "limites" (pedido feito antes desta versão) continua aceito.
    assert tratar({"acao": "processar", "email": "ana@exemplo.org"}, quebrado) == {"ok": True}
    assert tratar({"acao": "processar", "email": "ana@exemplo.org", "limites": None}, quebrado) == {
        "ok": True
    }
    assert ambiente.carteiro.para("ana@exemplo.org") == []
    assert tratar({"acao": "processar", "email": "ana@exemplo.org"}, ambiente.servico()) == {"ok": True}
    assert len(ambiente.carteiro.para("ana@exemplo.org")) == 1
    ambiente.fontes = CnpjFalso().fontes()
    assert tratar({"acao": "sincronizar_instituicao"}, ambiente.servico()) == {"resultado": "igual"}


def test_consulta_por_token_e_cache_control_em_todas_as_respostas(ambiente, emitida):
    s = ambiente.servico()
    respostas = [
        tratar(pedido("ana@exemplo.org"), s),
        tratar(verificacao(emitida.token), s),
        tratar(verificacao("y" * 32), s),
        tratar({"routeKey": "POST /declaracoes", "body": "x", "requestContext": {"http": {}}}, s),
    ]
    assert [r["statusCode"] for r in respostas] == [202, 200, 404, 400]
    assert all(r["headers"]["Cache-Control"] == "no-store" for r in respostas)
    corpo = json.loads(respostas[1]["body"])
    assert corpo["nome"] == "Ana Souza" and corpo["situacao"] == "emitida"
    assert emitida.pdf_chave in corpo["pdf_url"]
    assert "codigo" not in corpo
    assert json.loads(respostas[2]["body"]) == {"erro": "nao_encontrada"}


def test_captcha_invalido_e_400_sem_ler_o_armazenamento(ambiente, emitida):
    s = ambiente.servico()
    ambiente.registros.por_token = lambda _: pytest.fail("não deveria ler o armazenamento")
    for evento in (
        verificacao(emitida.token, captcha=None),
        verificacao(emitida.token, captcha="errado"),
        verificacao(emitida.token, captcha=""),
        {**verificacao(emitida.token), "queryStringParameters": None},
        verificacao("nao-existe", captcha=None),
        pedido("ana@exemplo.org", captcha="errado"),
    ):
        resposta = tratar(evento, s)
        assert resposta["statusCode"] == 400 and json.loads(resposta["body"]) == {"erro": "captcha_invalido"}
    # O captcha recebe o IP da requisição.
    vistos = []
    s.captcha = lambda resposta, ip: vistos.append((resposta, ip)) or False
    tratar(verificacao(emitida.token, captcha="tok"), s)
    assert vistos == [("tok", "203.0.113.7")]


@pytest.mark.parametrize(
    "rota",
    [
        "GET /declaracoes/{token}/pdf",
        "GET /declaracoes/hash/{sha256}",
        "GET /declaracoes",
        "GET /",
        "GET /declaracoes/hash",
        "DELETE /declaracoes/{token}",
    ],
)
def test_nenhuma_rota_baixa_o_pdf_busca_por_hash_lista_ou_apaga(ambiente, emitida, rota):
    evento = consulta(rota, captcha=CAPTCHA_OK, token=emitida.token, sha256=emitida.sha256)
    assert tratar(evento, ambiente.servico())["statusCode"] == 404


def test_evento_interno_nao_e_alcancavel_por_http(ambiente):
    ambiente.associada()
    s = ambiente.servico(despachar=lambda evento: None)
    for acao in ("emitir", "processar"):
        corpo = json.dumps({"acao": acao, "email": "ana@exemplo.org", "captcha": CAPTCHA_OK})
        for rota in ("POST /declaracoes", "GET /declaracoes/{token}", "POST /emitir", "$default"):
            # Mesmo com "acao" no topo do evento (a API HTTP nunca produz isso), quem tem routeKey é HTTP.
            evento = {
                "routeKey": rota,
                "acao": acao,
                "email": "ana@exemplo.org",
                "body": corpo,
                "requestContext": {"http": {"sourceIp": "203.0.113.9"}},
            }
            assert "statusCode" in tratar(evento, s)
    sem_rota = {"body": corpo, "requestContext": {"http": {"sourceIp": "1.1.1.1"}}}
    assert tratar(sem_rota, ambiente.servico())["statusCode"] == 404
    assert ambiente.carteiro.enviadas == []
    assert ambiente.declaracoes() == []


def test_evento_interno_de_emissao_com_erro(ambiente):
    ambiente.stripe.cliente("cus_sem", "sem@exemplo.org", None)
    ambiente.stripe.assinatura("cus_sem", preco="price_desconhecido")
    ambiente.associada(email="jp@exemplo.org", nome="田中 太郎", cliente="cus_jp")
    s = ambiente.servico()
    # O sucesso e a pessoa sem assinatura passam pela função em test_cli (emitir no modo ecnpj).
    assert "erro" in tratar({"acao": "emitir"}, s)
    assert tratar({"acao": "emitir", "email": "sem@exemplo.org"}, s) == {
        "erro": "Associação ativa, mas falta: data de entrada, nome, categoria"
    }
    erro = tratar({"acao": "emitir", "email": "jp@exemplo.org"}, s)["erro"]
    assert "田" in erro and "Stripe" in erro
    ambiente.associada(email="longo@exemplo.org", nome="Maria da Silva " * 60, cliente="cus_longo")
    erro = tratar({"acao": "emitir", "email": "longo@exemplo.org"}, s)["erro"]
    assert "longo demais" in erro and "Stripe" in erro


def test_evento_de_emissao_com_falha_nao_vaza(ambiente, caplog):
    s = ambiente.servico()
    s.stripe = StripeQueFalha()
    resposta = tratar({"acao": "emitir", "email": "ana@exemplo.org"}, s)
    assert set(resposta) == {"erro"} and "RuntimeError" in resposta["erro"]
    assert "ana@exemplo.org" not in resposta["erro"] and "Stripe caiu" not in resposta["erro"]
    assert "falha ao emitir pela diretoria" in caplog.text and "ana@exemplo.org" not in caplog.text
    # Falha depois de gravar: a mensagem diz a data, para não emitir outra.
    ambiente.associada()
    ambiente.carteiro = CarteiroQuePerdeAPrimeira()
    erro = tratar({"acao": "emitir", "email": "ana@exemplo.org"}, ambiente.servico())["erro"]
    assert erro.startswith("falha ao enviar e-mail: SMTPServerDisconnected. ")
    assert "A declaração desse e-mail, emitida em 04/12/2026 12:00, já foi gravada e assinada" in erro
    assert "apyb-bot declaracoes:reenviar --email ... --emitida-em 2026-12-04T12:00" in erro
    assert "ana@exemplo.org" not in erro


@pytest.mark.parametrize(
    "vence_em, alerta, alarme",
    [
        (AGORA + timedelta(days=30), "alerta: certificado e-CNPJ vence em 30 dias", None),
        (AGORA + timedelta(days=31), None, None),
        (AGORA - timedelta(seconds=1), None, "falha ao assinar: certificado e-CNPJ vencido"),
    ],
)
def test_evento_diario_confere_o_vencimento_do_ecnpj(ambiente, caplog, vence_em, alerta, alarme):
    caplog.set_level(logging.INFO)
    ambiente.certificado = pkcs12_de_teste(vence_em)
    assert tratar({"acao": "retencao"}, ambiente.servico()) == {"retidas": 0}
    for esperado, prefixo in ((alerta, "alerta:"), (alarme, "falha ao")):
        assert (prefixo in caplog.text) is (esperado is not None)
        assert esperado is None or esperado in caplog.text


def test_evento_diario_no_modo_manual_nao_carrega_certificado(ambiente, caplog):
    caplog.set_level(logging.INFO)
    ambiente.signing_mode = "manual"
    s = ambiente.servico()
    assert s.assinador is None
    assert tratar({"acao": "retencao"}, s) == {"retidas": 0}
    assert "certificado" not in caplog.text


def test_evento_diario_sem_o_ecnpj_registra_a_falha_e_aplica_a_retencao(ambiente, emitida, caplog):
    tentativas = []

    def segredo_ausente():
        tentativas.append(1)
        raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "x"}}, "GetSecretValue")

    ambiente.agora = datetime(2032, 12, 6, 12, 0, tzinfo=timezone.utc)  # passou da retenção
    s = ambiente.servico()
    s.assinador = AssinadorPreguicoso(segredo_ausente)
    assert tratar({"acao": "retencao"}, s) == {"retidas": 1}
    assert tentativas == [1]
    assert "falha ao carregar o certificado e-CNPJ (ClientError)" in caplog.text
    assert ambiente.registros.por_token(emitida.token).email is None
