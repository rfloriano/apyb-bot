import hashlib
import logging
from datetime import timedelta

import pytest

from apyb.declaracoes.assinatura import assinatura_intacta
from apyb.declaracoes.documento import url_verificacao
from apyb.declaracoes.modelo import Status, hash_email
from apyb.declaracoes.servico import CaptchaInvalido, LimiteExcedido, Servico

from .certificado import pkcs12_de_teste
from .conftest import AGORA, DIRETORIA, IP, CarteiroQuePerdeAPrimeira, StripeQueFalha
from .stripe_falsa import ts
from .test_documento import BASE, qr, texto


def test_pedido_valido_emite_assina_e_envia(ambiente):
    ambiente.associada()
    ambiente.pedir(" Ana@Exemplo.org ")
    [mensagem] = ambiente.carteiro.para("ana@exemplo.org")  # o texto da mensagem está em test_entrega
    [(_, pdf, _)] = mensagem.anexos
    assert assinatura_intacta(pdf)
    [d] = ambiente.declaracoes()
    assert d.status == Status.EMITIDA
    assert d.sha256 == hashlib.sha256(pdf).hexdigest()
    assert d.instituicao["presidente"] == "Juliana Teste"
    assert ambiente.arquivos.ler(d.pdf_chave) == pdf
    assert qr(pdf) == [url_verificacao(BASE, d.token)]
    assert "desde 10/03/2024" in texto(pdf)
    assert url_verificacao(BASE, d.token) in mensagem.html


def test_caminho_manual_aguarda_assinatura(ambiente):
    ambiente.signing_mode = "manual"
    ambiente.associada()
    ambiente.pedir()
    assert ambiente.carteiro.para("ana@exemplo.org") == []
    [aviso] = ambiente.avisos()  # o PDF para a diretoria assinar (o texto está em test_entrega)
    [d] = ambiente.declaracoes()
    assert d.status == Status.AGUARDANDO_ASSINATURA and d.sha256 is None
    assert d.token not in aviso.html
    assert aviso.anexos[0][1] == ambiente.arquivos.ler(d.original_chave)
    assert not assinatura_intacta(aviso.anexos[0][1])


def test_modo_ecnpj_exige_certificado(ambiente):
    with pytest.raises(ValueError):
        Servico(
            config=ambiente.config(),
            registros=ambiente.registros,
            arquivos=ambiente.arquivos,
            stripe=ambiente.stripe.fonte(),
            legado=ambiente.legado,
            carteiro=ambiente.carteiro,
            captcha=lambda resposta, ip: True,
        )


@pytest.mark.parametrize("email", ["ninguem@exemplo.org", "ex@exemplo.org", "nao-e-email"])
def test_sem_associacao_ativa_ou_email_invalido_tem_a_mesma_resposta(ambiente, email):
    ambiente.stripe.cliente("cus_ex", "ex@exemplo.org", "Ex Associada")
    ambiente.stripe.assinatura("cus_ex", status="canceled")
    ambiente.stripe.fatura("cus_ex", ts(2020, 1, 1))
    assert ambiente.pedir(email) is None
    assert ambiente.carteiro.enviadas == []


def test_limite_por_rede(ambiente):
    s = ambiente.servico(despachar=lambda evento: None)
    for _ in range(25):  # captcha inválido não consome o limite
        with pytest.raises(CaptchaInvalido):
            s.pedir("ana@exemplo.org", "errado", IP)
    # IPv4: o endereço inteiro.
    for i in range(20):
        ambiente.pedir(f"pessoa{i}@exemplo.org", IP, s)
    with pytest.raises(LimiteExcedido):
        ambiente.pedir("pessoa20@exemplo.org", IP, s)
    ambiente.pedir("outra@exemplo.org", "203.0.113.8", s)
    # IPv6: o /64 inteiro divide o limite.
    for i in range(20):
        ambiente.pedir(f"pessoa{i}@exemplo.org", f"2001:db8:1:2::{i + 1:x}", s)
    with pytest.raises(LimiteExcedido):
        ambiente.pedir("pessoa20@exemplo.org", "2001:db8:1:2:ffff:ffff:ffff:ffff", s)
    ambiente.pedir("pessoa21@exemplo.org", "2001:db8:1:3::1", s)  # outro /64
    ambiente.pedir("pessoa22@exemplo.org", "nao-e-ip", s)  # texto cru vira a própria chave


@pytest.mark.parametrize("modo", ["ecnpj", "manual"])
def test_falha_no_envio_depois_de_gravar_leva_a_data_a_diretoria(ambiente, caplog, modo):
    caplog.set_level(logging.INFO)
    ambiente.signing_mode = modo
    ambiente.associada()
    ambiente.carteiro = CarteiroQuePerdeAPrimeira()
    ambiente.pedir()
    [gravada] = ambiente.declaracoes()
    [perdida] = ambiente.carteiro.perdidas  # a declaração, ou o PDF para a diretoria assinar
    assert perdida.para == ("ana@exemplo.org" if modo == "ecnpj" else DIRETORIA)
    pessoa = f"pessoa={hash_email('ana@exemplo.org')[:12]}"
    assert f"declaração gravada {pessoa} emitida_em=2026-12-04T12:00" in caplog.text  # antes do envio
    assert f"falha ao processar pedido {pessoa} erro=ErroEnvio emitida_em=2026-12-04T12:00" in caplog.text
    assert "ana@exemplo.org" not in caplog.text and gravada.token not in caplog.text
    [aviso] = ambiente.avisos()
    assert (
        aviso.assunto
        == "[declarações] falha ao processar um pedido de declaração (a declaração já foi gravada)"
    )
    assert "ErroEnvio" in aviso.html and gravada.token not in aviso.html
    if modo == "ecnpj":
        assert (
            "A declaração de ana@exemplo.org, emitida em 04/12/2026 12:00, já foi gravada e assinada: "
            "não emita outra."
        ) in aviso.html
        assert (
            "apyb-bot declaracoes:reenviar --email ana@exemplo.org --emitida-em 2026-12-04T12:00"
            in aviso.html
        )
    else:
        assert gravada.status == Status.AGUARDANDO_ASSINATURA
        assert (
            "A declaração de ana@exemplo.org, emitida em 04/12/2026 12:00, já foi gravada e aguarda "
            "assinatura"
        ) in aviso.html
        assert (
            "apyb-bot declaracoes:revogar --email ana@exemplo.org --emitida-em 2026-12-04T12:00 --motivo "
            "&quot;PDF para assinar não chegou&quot;"
        ) in aviso.html
    # A cota do dia não volta: repetir emitiria outra declaração (a diretoria reenvia).
    ambiente.pedir()
    assert ambiente.declaracoes() == [gravada]


@pytest.mark.parametrize("modo", ["ecnpj", "manual"])
def test_registro_que_falha_nao_deixa_pdf_orfao(ambiente, modo):
    ambiente.signing_mode = modo
    ambiente.associada()

    def banco_fora(declaracao):
        raise RuntimeError("DynamoDB indisponível")

    ambiente.registros.salvar_declaracao = banco_fora
    s = ambiente.servico()
    with pytest.raises(RuntimeError):
        s.emitir(s.resolver("ana@exemplo.org"))
    assert ambiente.arquivos.objetos == {}


def test_declaracao_de_um_pedido_nao_vaza_para_o_aviso_do_seguinte(ambiente):
    ambiente.limite_por_email_dia = 0  # dois processamentos do mesmo e-mail no dia
    ambiente.associada()
    s = ambiente.servico()
    assert s.processar("ana@exemplo.org") is not None
    s.stripe = StripeQueFalha()
    assert s.processar(" Ana@exemplo.org") is None
    [aviso] = ambiente.avisos()
    assert aviso.assunto == "[declarações] falha ao processar um pedido de declaração"
    assert "já foi gravada" not in aviso.html and "04/12/2026 12:00" not in aviso.html
    assert "RuntimeError" in aviso.html and "Stripe caiu" not in aviso.html
    assert "apyb-bot declaracoes:buscar --email ana@exemplo.org" in aviso.html
    assert "apyb-bot declaracoes:reenviar --email ana@exemplo.org" in aviso.html


@pytest.mark.parametrize("dias, alerta", [(30, True), (31, False)])
def test_alerta_quando_o_certificado_esta_perto_de_vencer(ambiente, caplog, dias, alerta):
    caplog.set_level(logging.INFO)
    ambiente.certificado = pkcs12_de_teste(AGORA + timedelta(days=dias))
    ambiente.associada()
    assert ambiente.emitir().status == Status.EMITIDA
    assert (f"alerta: certificado e-CNPJ vence em {dias} dias" in caplog.text) is alerta
    assert ("alerta:" in caplog.text) is alerta
