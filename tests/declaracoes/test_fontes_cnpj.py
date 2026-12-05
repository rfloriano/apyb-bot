import logging

import pytest

from apyb.declaracoes.fontes_cnpj import FonteIndisponivel, formatar_endereco, normalizar, titulo

from .cnpj_falso import LINHA_ATUAL, CnpjFalso


def test_normalizar_e_titulo():
    assert normalizar("  Rua  José Tovazzi ") == "RUA JOSE TOVAZZI"  # ignora acento, caixa e espaços
    assert normalizar(None) == ""
    assert titulo("RUA DAS FLORES DE SAO JOAO") == "Rua das Flores de Sao Joao"


def test_brasilapi_e_depois_o_cnpjws():
    cnpj = CnpjFalso()
    dados = cnpj.fontes().consultar("09.344.485/0001-05")
    assert dados.fonte == "brasilapi"
    assert (dados.situacao, dados.tipo_logradouro, dados.logradouro, dados.numero) == (
        "ATIVA",
        "RUA",
        "JOSE TOVAZZI",
        "417",
    )
    assert (dados.bairro, dados.municipio, dados.uf, dados.cep) == (
        "BELA VISTA",
        "CAXIAS DO SUL",
        "RS",
        "95072342",
    )
    cnpj.brasilapi = 500
    dados = cnpj.fontes().consultar("09344485000105")
    assert dados.fonte == "cnpjws"
    assert (dados.situacao, dados.logradouro, dados.municipio, dados.cep) == (
        "ATIVA",
        "JOSE TOVAZZI",
        "CAXIAS DO SUL",
        "95072342",
    )


def test_resposta_sem_campos_conta_como_falha():
    cnpj = CnpjFalso()
    cnpj.brasilapi["logradouro"] = ""
    assert cnpj.fontes().consultar("09344485000105").fonte == "cnpjws"
    cnpj.brasilapi = ["não é um objeto"]  # JSON válido, mas uma lista
    assert cnpj.fontes().consultar("09344485000105").fonte == "cnpjws"
    cnpj.cnpjws["estabelecimento"]["cidade"] = None
    with pytest.raises(FonteIndisponivel):
        cnpj.fontes().consultar("09344485000105")
    cnpj.fora_do_ar()
    with pytest.raises(FonteIndisponivel) as erro:
        cnpj.fontes().consultar("09344485000105")
    assert "brasilapi" in str(erro.value) and "cnpjws" in str(erro.value)


def test_viacep():
    cnpj = CnpjFalso()
    assert cnpj.fontes().viacep("95072-342")["logradouro"] == "Rua José Tovazzi"
    assert cnpj.fontes().viacep("01001999") is None
    cnpj.viacep = 502
    with pytest.raises(FonteIndisponivel):
        cnpj.fontes().viacep("95072342")


def test_formatar_endereco(caplog):
    fontes = CnpjFalso().fontes()
    dados = fontes.consultar("09344485000105")
    assert formatar_endereco(dados, fontes.viacep(dados.cep)).linha() == LINHA_ATUAL  # com a grafia do ViaCEP
    with caplog.at_level(logging.WARNING):
        sem_viacep = formatar_endereco(dados, None)  # a Receita em título
    assert sem_viacep.linha() == "Rua Jose Tovazzi, 417, Bela Vista - Caxias do Sul - RS, CEP 95.072-342"
    assert "ViaCEP" in caplog.text
    outro = {"logradouro": "Avenida Outra", "bairro": "Centro", "localidade": "Caxias do Sul", "uf": "RS"}
    assert (
        formatar_endereco(dados, outro).logradouro == "Rua Jose Tovazzi"
    )  # ViaCEP de outro logradouro: ignorado
