import base64
from datetime import date

import httpx
import pytest

from apyb.declaracoes.stripe_fonte import ErroStripe, StripeFonte

from .stripe_falsa import PRECO_ESTUDANTE, StripeFalsa, ts


def _autorizacao(stripe):
    cabecalho = stripe.requisicoes[0].headers["authorization"]
    assert cabecalho.startswith("Basic ")
    return base64.b64decode(cabecalho.removeprefix("Basic ")).decode()


def test_associacao_ativa_simples_com_caixa_diferente():
    stripe = StripeFalsa()
    assert stripe.fonte().buscar("ninguem@exemplo.org") is None
    stripe.cliente("cus_1", "Ana@Exemplo.org", "Ana Souza")
    stripe.assinatura("cus_1", preco=PRECO_ESTUDANTE, fim=ts(2027, 12, 4))
    stripe.fatura("cus_1", ts(2025, 3, 10))
    stripe.fatura("cus_1", ts(2024, 3, 10))
    fatos = stripe.fonte().buscar(" ana@exemplo.org ")
    assert fatos.nome == "Ana Souza"
    assert fatos.primeira_fatura_paga == date(2024, 3, 10)
    assert fatos.assinatura_ativa.precos == (PRECO_ESTUDANTE,)
    assert fatos.assinatura_ativa.fim_periodo == date(2027, 12, 4)
    # Autentica com a chave restrita e lista as assinaturas expandindo a última fatura.
    assert _autorizacao(stripe) == "sk_test_falsa:"
    [lista] = [r for r in stripe.requisicoes if r.url.path == "/v1/subscriptions"]
    assert lista.url.params["expand[]"] == "data.latest_invoice"


def test_varios_clientes_com_o_mesmo_email():
    stripe = StripeFalsa()
    stripe.cliente("cus_antigo", "bia@exemplo.org", "Beatriz L.")
    stripe.assinatura("cus_antigo", status="canceled", fim=ts(2023, 1, 1))
    stripe.assinatura("cus_antigo", fim=ts(2027, 1, 1))
    stripe.fatura("cus_antigo", ts(2022, 1, 1))
    stripe.cliente("cus_novo", "BIA@exemplo.org", "Beatriz Lima")
    stripe.assinatura("cus_novo", fim=ts(2027, 6, 1))
    stripe.fatura("cus_novo", ts(2024, 6, 1))
    fatos = stripe.fonte().buscar("bia@exemplo.org")
    assert fatos.primeira_fatura_paga == date(2022, 1, 1)
    # A assinatura ativa que vale até mais tarde, e o nome do cliente dela.
    assert fatos.assinatura_ativa.fim_periodo == date(2027, 6, 1)
    assert fatos.nome == "Beatriz Lima"


def test_assinatura_cancelada_ou_past_due_nao_e_ativa():
    stripe = StripeFalsa()
    stripe.cliente("cus_1", "carla@exemplo.org", "Carla Dias")
    stripe.assinatura("cus_1", status="canceled")
    stripe.assinatura("cus_1", status="past_due")
    stripe.fatura("cus_1", ts(2023, 5, 5), com_paid_at=False)  # sem paid_at, vale a criação
    fatos = stripe.fonte().buscar("carla@exemplo.org")
    assert fatos.assinatura_ativa is None
    assert fatos.primeira_fatura_paga == date(2023, 5, 5)


def test_cliente_com_outro_email_devolvido_pela_busca_e_ignorado():
    corpo = {
        "object": "search_result",
        "has_more": False,
        "data": [{"id": "cus_1", "email": "outra@exemplo.org"}, {"id": "cus_2", "email": None}],
    }
    fonte = StripeFonte(
        "sk_test_falsa", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=corpo))
    )
    assert fonte.buscar("ana@exemplo.org") is None


# Na renovação, enquanto a fatura nova não é paga, vale o início do período (um ano antes do fim).
@pytest.mark.parametrize("fim_no_item", [True, False], ids=["itens", "formato-antigo-da-api"])
@pytest.mark.parametrize("paga, quitado_ate", [(True, date(2027, 12, 4)), (False, date(2026, 12, 4))])
def test_fim_do_periodo_quitado(fim_no_item, paga, quitado_ate):
    stripe = StripeFalsa()
    stripe.cliente("cus_1", "diego@exemplo.org")
    stripe.assinatura("cus_1", fim=ts(2027, 12, 4), fim_no_item=fim_no_item, fatura_atual_paga=paga)
    assert stripe.fonte().buscar("diego@exemplo.org").assinatura_ativa.fim_periodo == quitado_ate


def test_paginacao():
    stripe = StripeFalsa(tamanho_pagina=2)
    for i in range(3):
        stripe.cliente(f"cus_{i}", "fabio@exemplo.org")
    for ano in (2025, 2024, 2023, 2022, 2021):
        stripe.fatura("cus_2", ts(ano, 1, 1))
    stripe.assinatura("cus_2")
    fatos = stripe.fonte().buscar("fabio@exemplo.org")
    assert fatos.primeira_fatura_paga == date(2021, 1, 1)
    assert fatos.assinatura_ativa is not None


def _falha_de_conexao(request):
    raise httpx.ConnectError("falhou", request=request)


@pytest.mark.parametrize(
    "transporte, esperado",
    [
        (httpx.MockTransport(lambda r: httpx.Response(401, json={})), "401"),
        (httpx.MockTransport(lambda r: httpx.Response(500, json={})), "500"),
        (httpx.MockTransport(_falha_de_conexao), "ConnectError"),
    ],
)
def test_erro_nao_vaza_o_email(transporte, esperado):
    with pytest.raises(ErroStripe) as info:
        StripeFonte("sk_test_falsa", transport=transporte).buscar("ana.souza@exemplo.org")
    erro = info.value
    assert esperado in str(erro)
    assert "ana.souza" not in str(erro) and "ana.souza" not in repr(erro)
    assert erro.__cause__ is None and erro.__suppress_context__ is True


@pytest.mark.parametrize("chave", ["", None, lambda: None])
def test_chave_ausente_falha_so_na_primeira_requisicao(chave):
    fonte = StripeFonte(chave)  # construir sem chave não pode falhar
    with pytest.raises(ErroStripe, match="não configurada"):
        fonte.buscar("ana@exemplo.org")


def test_chave_lida_so_na_primeira_requisicao():
    lidas = []
    stripe = StripeFalsa()
    fonte = StripeFonte(lambda: lidas.append(1) or "rk_preguicosa", transport=httpx.MockTransport(stripe))
    assert lidas == []
    fonte.buscar("x@exemplo.org")
    assert _autorizacao(stripe) == "rk_preguicosa:"
