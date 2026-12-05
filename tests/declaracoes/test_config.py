import decouple
import pytest

from apyb.declaracoes.config import Config, ler_mapa

OPCIONAIS = (
    "PRESIDENTE_CARGO",
    "DIRETORIA_EMAIL",
    "VERIFICAR_URL",
    "SIGNING_MODE",
    "LEGACY_FIRST_PAYMENT",
    "CATEGORIAS_POR_PRECO",
    "RETENCAO_ANOS",
    "LIMITE_POR_EMAIL_DIA",
    "LIMITE_POR_IP_DIA",
    "URL_PDF_SEGUNDOS",
    "ENDERECO_AUTO_APLICAR",
)


def test_ler_mapa():
    assert ler_mapa("") == {}
    assert ler_mapa(" price_a=Efetivo , price_b = Estudante ,") == {
        "price_a": "Efetivo",
        "price_b": "Estudante",
    }
    with pytest.raises(ValueError):
        ler_mapa("price_a")
    with pytest.raises(ValueError):
        ler_mapa("price_a=Efetivo,price_a=Estudante")


@pytest.mark.parametrize(
    "mudanca",
    [
        {"presidente_nome": " "},
        {"signing_mode": "token"},
        {"legacy_first_payment": "paid"},
        {"retencao_anos": 0},
        {"retencao_anos": -1},
        {"limite_por_email_dia": -1},
        {"limite_por_ip_dia": -1},
        {"url_pdf_segundos": 0},
    ],
)
def test_config_recusa_valores_invalidos(mudanca):
    with pytest.raises(ValueError, match=next(iter(mudanca)).upper()):  # a mensagem diz qual variável
        Config(**{"presidente_nome": "Juliana Teste", **mudanca})


@pytest.mark.parametrize(
    "variaveis, esperado",
    [
        # A data do legado segue o sistema legado (Member.get_first_payment) por padrão.
        (
            {
                "PRESIDENTE_NOME": " Juliana Teste ",
                "SIGNING_MODE": "ecnpj",
                "CATEGORIAS_POR_PRECO": "price_a=Efetivo",
                "RETENCAO_ANOS": "7",
            },
            {"signing_mode": "ecnpj", "categorias_por_preco": {"price_a": "Efetivo"}, "retencao_anos": 7},
        ),
        (
            {
                "PRESIDENTE_NOME": "Juliana Teste",
                "URL_PDF_SEGUNDOS": "120",
                "LIMITE_POR_EMAIL_DIA": "2",
                "LIMITE_POR_IP_DIA": "30",
                "DIRETORIA_EMAIL": "outra@exemplo.org",
                "VERIFICAR_URL": "https://exemplo.org/verificar/",
                "RETENCAO_ANOS": "6",
            },
            {
                "url_pdf_segundos": 120,
                "limite_por_email_dia": 2,
                "limite_por_ip_dia": 30,
                "retencao_anos": 6,
                "diretoria_email": "outra@exemplo.org",
                "verificar_url": "https://exemplo.org/verificar/",
            },
        ),
        # 0 desliga o contador.
        (
            {"PRESIDENTE_NOME": "Juliana Teste", "LIMITE_POR_EMAIL_DIA": "0", "LIMITE_POR_IP_DIA": "0"},
            {"limite_por_email_dia": 0, "limite_por_ip_dia": 0},
        ),
    ],
)
def test_config_do_ambiente(monkeypatch, variaveis, esperado):
    monkeypatch.setattr("apyb.declaracoes.config.ambiente", decouple.Config(decouple.RepositoryEmpty()))
    for nome in OPCIONAIS:
        monkeypatch.delenv(nome, raising=False)
    for nome, valor in variaveis.items():
        monkeypatch.setenv(nome, valor)
    assert Config.do_ambiente() == Config(presidente_nome="Juliana Teste", **esperado)


def test_padroes():
    padrao = Config(presidente_nome="Juliana Teste")
    assert (padrao.legacy_first_payment, padrao.limite_por_email_dia, padrao.limite_por_ip_dia) == (
        "confirmed",
        1,
        20,
    )
    assert (padrao.verificar_url, padrao.url_pdf_segundos) == (
        "https://apyb.python.org.br/declaracoes/verificar/",
        300,
    )
