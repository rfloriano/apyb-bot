"""Limites diários de pedidos (por rede, no pedido; por e-mail, no processamento): 0 desliga o contador,
uma falha do nosso lado avisa a diretoria e devolve as duas cotas, e sem associação ativa volta só a do e-mail."""

import hashlib
import json
import logging
from datetime import timedelta

import pytest

from apyb.declaracoes.modelo import hash_email
from apyb.declaracoes.servico import LimiteExcedido

from .certificado import pkcs12_de_teste
from .conftest import AGORA, CAPTCHA_OK, IP, CarteiroFora, StripeQueFalha

DIA = "2026-12-04"
CHAVE_IP = f"ip#{hashlib.sha256(IP.encode()).hexdigest()}#{DIA}"
CHAVE_EMAIL = f"email#{hash_email('ana@exemplo.org')}#{DIA}"


def _limites(ambiente, tipo):
    return [chave for chave in ambiente.registros.itens if chave.startswith(f"limite#{tipo}")]


def _cota(ambiente):
    """Usos do dia de ana@exemplo.org: (rede, e-mail); 0 se o contador nem existe."""
    itens = ambiente.registros.itens
    return tuple(itens.get(f"limite#{chave}", {}).get("n", 0) for chave in (CHAVE_IP, CHAVE_EMAIL))


@pytest.mark.parametrize(
    "por_email, por_rede, pedidos, contadores",
    [
        (0, 20, ["ana@exemplo.org"] * 5, {"ip#": 1, "email#": 0}),  # o limite da rede continua valendo
        (1, 0, [f"pessoa{i}@exemplo.org" for i in range(25)], {"ip#": 0, "email#": 25}),
        (0, 0, ["ana@exemplo.org"] * 3, {"ip#": 0, "email#": 0}),
    ],
)
def test_limite_zero_deixa_pedir_varias_vezes_e_nao_grava_contador(
    ambiente, por_email, por_rede, pedidos, contadores
):
    ambiente.limite_por_email_dia, ambiente.limite_por_ip_dia = por_email, por_rede
    if not (por_email or por_rede):
        ambiente.registros.consumir_limite = lambda *args: pytest.fail("não deveria contar nada")
    eventos = []
    s = ambiente.servico(despachar=eventos.append)
    for email in pedidos:
        s.pedir(email, CAPTCHA_OK, IP)
    assert len(eventos) == len(pedidos)
    for evento in eventos:
        s.processar(evento["email"], evento["limites"])
    assert {tipo: len(_limites(ambiente, tipo)) for tipo in contadores} == contadores


def test_o_evento_leva_as_chaves_dos_limites_consumidos(ambiente):
    eventos = []
    ambiente.servico(despachar=eventos.append).pedir(" Ana@Exemplo.org", CAPTCHA_OK, IP)
    assert eventos == [{"acao": "processar", "email": "ana@exemplo.org", "limites": [CHAVE_IP]}]
    assert IP not in json.dumps(eventos)  # só o hash da rede
    assert ambiente.carteiro.enviadas == [] and _cota(ambiente) == (1, 0)  # o e-mail conta ao processar
    ambiente.servico(despachar=eventos.append).pedir("bia@exemplo.org", CAPTCHA_OK, None)
    assert eventos[-1]["limites"] == []
    ambiente.limite_por_email_dia = ambiente.limite_por_ip_dia = 0
    ambiente.servico(despachar=eventos.append).pedir("cris@exemplo.org", CAPTCHA_OK, IP)
    assert eventos[-1]["limites"] == []


def test_despacho_que_falha_devolve_a_cota_e_o_pedido_seguinte_e_processado(ambiente):
    ambiente.associada()

    def despacho_fora(evento):
        raise RuntimeError("Lambda indisponível")

    with pytest.raises(RuntimeError):
        ambiente.servico(despachar=despacho_fora).pedir("ana@exemplo.org", CAPTCHA_OK, IP)
    assert _cota(ambiente) == (0, 0)
    eventos = []
    ambiente.servico(despachar=eventos.append).pedir("ana@exemplo.org", CAPTCHA_OK, IP)
    assert [e["email"] for e in eventos] == ["ana@exemplo.org"]
    assert _cota(ambiente) == (1, 0)


# Falha do nosso lado ----------------------------------------------------------------------------------------


def _mudar_nome(ambiente, nome):
    [cliente] = [c for c in ambiente.stripe.clientes if c["email"] == "ana@exemplo.org"]
    cliente["name"] = nome


def _quebrar(ambiente, caso):
    """Quebra o ambiente do jeito do caso e devolve o serviço que vai receber o pedido."""
    s = ambiente.servico()
    if caso == "Stripe fora do ar":
        s.stripe = StripeQueFalha()
    elif (
        caso == "SMTP fora do ar antes de gravar"
    ):  # dados incompletos: o aviso falha antes de qualquer gravação
        _mudar_nome(ambiente, None)
        s.carteiro = CarteiroFora()
    elif caso == "certificado vencido":
        ambiente.certificado = pkcs12_de_teste(AGORA - timedelta(days=1))
        s = ambiente.servico()
    elif caso == "dados incompletos":
        _mudar_nome(ambiente, None)
    elif caso == "nome sem glifo":
        _mudar_nome(ambiente, "田中 太郎")
    elif caso == "nome longo demais":
        _mudar_nome(ambiente, "Maria da Silva " * 60)
    elif caso == "instituição não configurada":
        ambiente.registros.itens.pop("instituicao#apyb")
    else:
        registro = ambiente.registros.instituicao()
        registro["situacao_cadastral"] = "SUSPENSA"
        ambiente.registros.salvar_instituicao(registro)
    return s


AVISOS = {  # caso: o que o aviso à diretoria diz (None: o aviso também se perde)
    "Stripe fora do ar": ["RuntimeError"],
    "SMTP fora do ar antes de gravar": None,
    "certificado vencido": ["CertificadoVencido"],
    "dados incompletos": ["tem associação ativa, mas falta: nome"],
    "nome sem glifo": [
        "田",
        "Corrija o nome na Stripe e emita com apyb-bot declaracoes:emitir --email ana@exemplo.org",
    ],
    "nome longo demais": [
        "o nome é longo demais",
        "Corrija o nome na Stripe e emita com apyb-bot declaracoes:emitir --email ana@exemplo.org",
    ],
    "instituição não configurada": ["instituicao:atualizar-endereco"],
    "situação cadastral irregular": ["A situação cadastral do CNPJ é SUSPENSA; emissão suspensa"],
}


@pytest.mark.parametrize("caso", AVISOS)
def test_falha_do_nosso_lado_avisa_a_diretoria_e_devolve_a_cota_do_dia(ambiente, caplog, caso):
    caplog.set_level(logging.DEBUG)
    ambiente.associada()
    ambiente.pedir(servico=_quebrar(ambiente, caso))
    assert ambiente.declaracoes() == [] and ambiente.carteiro.para("ana@exemplo.org") == []
    assert _cota(ambiente) == (0, 0)  # a rede e o e-mail: a pessoa pode pedir de novo no mesmo dia
    assert "limites do dia devolvidos: ip,email" in caplog.text
    for segredo in ("ana@exemplo.org", IP, CHAVE_IP, hash_email("ana@exemplo.org")):
        assert segredo not in caplog.text
    if AVISOS[caso] is None:
        assert ambiente.carteiro.enviadas == []
        assert "falha ao avisar a diretoria (ConnectionError)" in caplog.text
    else:
        [aviso] = ambiente.avisos()
        assert "ana@exemplo.org" in aviso.html  # para a diretoria emitir depois de resolver
        for trecho in AVISOS[caso]:
            assert trecho in aviso.html


def test_sem_associacao_ativa_volta_so_a_cota_do_email(ambiente, caplog):
    caplog.set_level(logging.INFO)
    ambiente.pedir()  # a busca da Stripe ainda não enxerga quem acabou de assinar
    assert ambiente.declaracoes() == [] and _cota(ambiente) == (1, 0)
    assert "limites do dia devolvidos: email" in caplog.text
    ambiente.associada()  # no mesmo dia, a Stripe passa a enxergar a assinatura
    ambiente.pedir()
    assert len(ambiente.declaracoes()) == 1 and len(ambiente.carteiro.para("ana@exemplo.org")) == 1
    assert _cota(ambiente) == (2, 1)  # emitida: nada volta


def test_pedido_repetido_no_dia_segue_o_mesmo_caminho_e_para_no_processamento(ambiente, caplog):
    caplog.set_level(logging.INFO)
    ambiente.associada()
    eventos = []
    s = ambiente.servico(despachar=eventos.append)
    for _ in range(2):
        s.pedir("ana@exemplo.org", CAPTCHA_OK, IP)
    assert len(eventos) == 2  # o pedido não sabe que é repetido: mesmo trabalho, mesmo tempo de resposta
    for evento in eventos:
        s.processar(evento["email"], evento["limites"])
    assert len(ambiente.declaracoes()) == 1 and len(ambiente.carteiro.para("ana@exemplo.org")) == 1
    # O contador registra cada tentativa (também a que passa do limite), na memória e no DynamoDB.
    assert _cota(ambiente) == (2, 2) and "pedido repetido no dia" in caplog.text


def test_a_cota_da_rede_tambem_volta(ambiente):
    ambiente.limite_por_ip_dia = 1
    ambiente.associada()
    ambiente.associada(email="bia@exemplo.org", nome="Bia Lima", cliente="cus_bia")
    ambiente.pedir(servico=_quebrar(ambiente, "Stripe fora do ar"))
    ambiente.pedir("bia@exemplo.org")  # a mesma rede, com limite 1
    assert len(ambiente.carteiro.para("bia@exemplo.org")) == 1
    with pytest.raises(LimiteExcedido):
        ambiente.pedir("cris@exemplo.org")


def test_chaves_estranhas_no_evento_sao_ignoradas(ambiente, caplog):
    ambiente.registros.itens["limite#qualquer"] = {"n": 3}
    for limites in (["qualquer", 42, None, "ip#abc#2026-12-04", "limite#qualquer"], "qualquer", 7, None):
        _quebrar(ambiente, "Stripe fora do ar").processar("ana@exemplo.org", limites)
    assert ambiente.registros.itens["limite#qualquer"] == {"n": 3}
    assert "chave de limite inválida" in caplog.text


def test_falha_ao_devolver_vai_para_o_log_sem_derrubar_o_processamento(ambiente, caplog):
    def falhar(chave):
        raise RuntimeError(f"DynamoDB fora para {chave} e ana@exemplo.org")

    ambiente.registros.devolver_limite = falhar
    ambiente.pedir(servico=_quebrar(ambiente, "Stripe fora do ar"))
    assert "falha ao devolver o limite do dia (RuntimeError)" in caplog.text
    assert "ana@exemplo.org" not in caplog.text and CHAVE_IP not in caplog.text
