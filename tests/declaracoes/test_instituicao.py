from datetime import datetime, timezone

import pytest

from apyb.declaracoes.armazenamento import RegistrosMemoria
from apyb.declaracoes.config import Config
from apyb.declaracoes.entrega import CarteiroMemoria
from apyb.declaracoes.instituicao import HISTORICO_MAXIMO, CadastroInstituicao, InstituicaoNaoConfigurada

from .cnpj_falso import LINHA_ATUAL
from .exemplos import ENDERECO

AGORA = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def cadastro():
    return CadastroInstituicao(
        RegistrosMemoria(), CarteiroMemoria(), Config(presidente_nome="Juliana Teste"), lambda: AGORA
    )


def test_atualizar_endereco(cadastro):
    with pytest.raises(InstituicaoNaoConfigurada):  # sem endereço não emite
        cadastro.atual()
    assert "(não configurado)" in cadastro.descrever()
    cadastro.atualizar_endereco(ENDERECO, "arn:aws:iam::1:user/diretoria", "cadastro da Receita")
    atual = cadastro.atual()
    assert atual.endereco == ENDERECO
    assert (atual.presidente, atual.cnpj) == ("Juliana Teste", "09.344.485/0001-05")
    registro = cadastro.registro()
    assert registro["fonte"] == "manual" and registro["manual"] is True
    assert registro["historico"][-1]["acao"] == "atualizar-endereco"
    assert registro["historico"][-1]["motivo"] == "cadastro da Receita"
    aviso = cadastro._carteiro.enviadas[-1]
    assert aviso.para == "diretoria@python.org.br"
    assert "Rua José Tovazzi, 417" in aviso.html
    texto = cadastro.descrever()
    assert f"Endereço em uso: {LINHA_ATUAL}" in texto
    assert "atualizar-endereco por arn:aws:iam::1:user/diretoria" in texto


def test_complemento_manual_e_historico_limitado(cadastro):
    cadastro.atualizar_endereco(ENDERECO, "diretoria", "inicial")
    cadastro.definir_complemento("Loja 5, sala 025", "diretoria")
    assert cadastro.atual().endereco.linha().startswith("Rua José Tovazzi, 417, Loja 5, sala 025, Bela Vista")
    cadastro.definir_complemento("", "diretoria")
    assert cadastro.atual().endereco.complemento == ""
    for i in range(HISTORICO_MAXIMO + 5):
        cadastro.definir_complemento(f"sala {i}", "diretoria")
    assert len(cadastro.registro()["historico"]) == HISTORICO_MAXIMO
