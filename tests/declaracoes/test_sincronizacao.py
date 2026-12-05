import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest

from apyb.declaracoes.armazenamento import RegistrosMemoria
from apyb.declaracoes.config import Config
from apyb.declaracoes.entrega import CarteiroMemoria
from apyb.declaracoes.instituicao import (
    FALHAS_PARA_ALERTA,
    CadastroInstituicao,
    InstituicaoNaoConfigurada,
    SemEnderecoPendente,
    SituacaoCadastralIrregular,
)
from apyb.declaracoes.modelo import Endereco

from .cnpj_falso import LINHA_ATUAL, LINHA_FLORES, CnpjFalso
from .exemplos import ENDERECO

AGORA = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


@dataclass
class Bancada:
    cnpj: CnpjFalso = field(default_factory=CnpjFalso)
    registros: RegistrosMemoria = field(default_factory=RegistrosMemoria)
    carteiro: CarteiroMemoria = field(default_factory=CarteiroMemoria)
    agora: datetime = AGORA
    auto: bool = False

    def cadastro(self, carteiro=None) -> CadastroInstituicao:
        config = Config(presidente_nome="Juliana Teste", endereco_auto_aplicar=self.auto)
        return CadastroInstituicao(
            self.registros, carteiro or self.carteiro, config, lambda: self.agora, self.cnpj.fontes()
        )

    def avisos(self):
        assuntos = [m.assunto for m in self.carteiro.enviadas]
        self.carteiro.enviadas.clear()
        return assuntos


@pytest.fixture
def bancada():
    b = Bancada()
    assert b.cadastro().sincronizar().resultado == "aplicado"  # sem endereço: aplica direto
    b.avisos()
    return b


def test_sem_mudanca(bancada):
    assert bancada.cadastro().atual().endereco.linha() == LINHA_ATUAL
    registro = bancada.cadastro().registro()
    assert (registro["fonte"], registro["manual"], registro["situacao_cadastral"]) == (
        "brasilapi",
        False,
        "ATIVA",
    )
    bancada.agora = AGORA + timedelta(days=7)
    assert bancada.cadastro().sincronizar().resultado == "igual"
    assert bancada.avisos() == []
    assert bancada.cadastro().registro()["consultado_em"] == bancada.agora.isoformat()
    # Mudança só de acento ou de caixa não conta.
    bancada.cnpj.viacep["95072342"]["logradouro"] = "RUA JOSE TOVAZZI"
    assert bancada.cadastro().sincronizar().resultado == "igual"
    assert bancada.cadastro().atual().endereco.linha() == LINHA_ATUAL


def test_mudanca_fica_pendente_ate_aprovar(bancada):
    with pytest.raises(SemEnderecoPendente):
        bancada.cadastro().aprovar_endereco("diretoria")
    bancada.cadastro().definir_complemento("Loja 5, sala 025", "diretoria")
    bancada.avisos()
    bancada.cnpj.mudar_para_flores()
    resultado = bancada.cadastro().sincronizar()
    assert (resultado.resultado, resultado.encontrado.linha()) == ("pendente", LINHA_FLORES)
    [aviso] = bancada.carteiro.enviadas
    assert "aguardando aprovação" in aviso.assunto
    assert "Rua das Flores, 10" in aviso.html and "instituicao:aprovar-endereco" in aviso.html
    assert "complemento" in aviso.html.lower()
    bancada.avisos()
    texto = bancada.cadastro().descrever()
    assert "Situação cadastral: ATIVA" in texto and "Pendente de aprovação: Rua das Flores, 10" in texto
    assert (
        bancada.cadastro().atual().endereco.linha().startswith("Rua José Tovazzi")
    )  # o PDF fica com o aprovado
    assert bancada.cadastro().sincronizar().resultado == "pendente"
    assert bancada.avisos() == []  # mesma pendência, sem novo e-mail
    bancada.cadastro().aprovar_endereco("arn:aws:iam::123456789012:user/diretoria")
    atual = bancada.cadastro().atual().endereco
    assert atual.linha().startswith("Rua das Flores, 10")
    assert atual.complemento == "Loja 5, sala 025"  # o complemento manual sobrevive
    registro = bancada.cadastro().registro()
    assert "pendente" not in registro
    assert registro["historico"][-1]["acao"] == "aprovar-endereco"


def test_auto_aplicar_nunca_troca_o_endereco_definido_a_mao(bancada):
    bancada.auto = True
    bancada.cnpj.mudar_para_flores()
    assert bancada.cadastro().sincronizar().resultado == "aplicado"
    assert bancada.cadastro().atual().endereco.logradouro == "Rua das Flores"
    assert len(bancada.avisos()) == 1
    bancada.cadastro().atualizar_endereco(ENDERECO, "diretoria", "conferido no cartão CNPJ")
    bancada.avisos()
    assert bancada.cadastro().sincronizar().resultado == "divergente_do_manual"
    assert bancada.cadastro().atual().endereco.logradouro == "Rua José Tovazzi"
    assert len(bancada.avisos()) == 1
    assert bancada.cadastro().sincronizar().resultado == "divergente_do_manual"
    assert bancada.avisos() == []  # mesma divergência, um aviso só
    assert bancada.cadastro().sincronizar(aplicar=True, autor="diretoria").resultado == "aplicado"
    registro = bancada.cadastro().registro()
    assert registro["manual"] is False and registro["endereco"]["logradouro"] == "Rua das Flores"
    assert registro["historico"][-1]["autor"] == "diretoria"


def test_falhas_seguidas_geram_um_aviso_so(bancada):
    bancada.cnpj.fora_do_ar()
    for _ in range(FALHAS_PARA_ALERTA - 1):
        assert bancada.cadastro().sincronizar().resultado == "falha"
    assert bancada.avisos() == []
    bancada.cadastro().sincronizar()
    assert len(bancada.avisos()) == 1
    bancada.cadastro().sincronizar()
    assert bancada.avisos() == []
    assert bancada.cadastro().atual().endereco.linha() == LINHA_ATUAL  # segue com o último conhecido
    bancada.cnpj = CnpjFalso()
    bancada.cadastro().sincronizar()
    registro = bancada.cadastro().registro()
    assert registro["falhas_seguidas"] == 0 and registro["alerta_de_falha_enviado"] is False


def test_situacao_nao_ativa_suspende_e_avisa(bancada):
    bancada.cnpj.brasilapi["descricao_situacao_cadastral"] = "BAIXADA"
    bancada.cadastro().sincronizar()
    [assunto] = bancada.avisos()
    assert assunto.startswith("[declarações] URGENTE")
    with pytest.raises(SituacaoCadastralIrregular):
        bancada.cadastro().atual()
    bancada.cadastro().sincronizar()
    assert bancada.avisos() == []  # mesma situação, sem repetir o aviso


class CarteiroQuebrado:
    def enviar(self, mensagem):
        raise ConnectionError("smtp fora do ar")


def test_falha_no_email_nao_desfaz_a_alteracao_e_dispara_o_alarme(bancada, caplog):
    bancada.cadastro(CarteiroQuebrado()).definir_complemento("Sala 1", "diretoria")
    assert bancada.registros.instituicao()["complemento_manual"] == "Sala 1"
    # "falha ao" no começo: o filtro do alarme pega o aviso perdido (o URGENTE, por exemplo).
    assert "falha ao avisar a diretoria (ConnectionError): instituição: complemento" in caplog.text
    bancada.cnpj.brasilapi["descricao_situacao_cadastral"] = "BAIXADA"
    bancada.cadastro(CarteiroQuebrado()).sincronizar()
    assert bancada.registros.instituicao()["situacao_cadastral"] == "BAIXADA"
    [registro] = [r for r in caplog.records if "URGENTE" in r.getMessage()]
    assert registro.getMessage().startswith("falha ao avisar a diretoria (ConnectionError)")
    assert registro.levelno == logging.ERROR


def test_consulta_vencida_e_refeita_na_emissao(bancada):
    bancada.cnpj.chamadas.clear()
    bancada.agora = AGORA + timedelta(days=6)
    bancada.cadastro().atual()
    assert bancada.cnpj.chamadas == []
    bancada.agora = AGORA + timedelta(days=8)
    bancada.cadastro().atual()
    assert "brasilapi.com.br" in bancada.cnpj.chamadas
    # Com as fontes fora do ar, emite com o último endereço conhecido.
    bancada.cnpj.fora_do_ar()
    bancada.agora = AGORA + timedelta(days=16)
    assert bancada.cadastro().atual().endereco.linha() == LINHA_ATUAL


def test_conferir_cep(bancada):
    cadastro = bancada.cadastro()
    assert cadastro.conferir_cep(ENDERECO) == []
    errado = Endereco("Rua Errada", "1", "Bela Vista", "Caxias do Sul", "RS", "95072342")
    assert "Rua José Tovazzi" in cadastro.conferir_cep(errado)[0]
    inexistente = Endereco("Rua X", "1", "Y", "Caxias do Sul", "RS", "01001999")
    assert "não existe" in cadastro.conferir_cep(inexistente)[0]
    bancada.cnpj.viacep = 503
    assert "ViaCEP" in bancada.cadastro().conferir_cep(ENDERECO)[0]


def test_mudanca_manual_mostra_o_complemento_mantido(bancada):
    bancada.cadastro().definir_complemento("Loja 5, sala 025", "diretoria")
    bancada.avisos()
    paulista = Endereco("Avenida Paulista", "1000", "Bela Vista", "São Paulo", "SP", "01310100")
    bancada.cadastro().atualizar_endereco(paulista, "diretoria", "mudança")
    [aviso] = bancada.carteiro.enviadas
    assert "Avenida Paulista, 1000, Loja 5, sala 025" in aviso.html  # o que o PDF vai imprimir
    assert bancada.cadastro().registro()["historico"][-1]["depois"]["complemento"] == "Loja 5, sala 025"


def test_registro_incompleto_e_erro_claro(bancada):
    registro = bancada.registros.instituicao()
    del registro["endereco"]["bairro"]
    registro["endereco"]["complemento"] = "chave a mais vinda de fora"
    bancada.registros.salvar_instituicao(registro)
    bancada.cnpj.fora_do_ar()
    with pytest.raises(InstituicaoNaoConfigurada, match="bairro"):
        bancada.cadastro().atual()
    assert "inválido" in bancada.cadastro().descrever()


def test_simular_nao_grava_nao_avisa_e_nao_aplica(bancada):
    bancada.auto = True  # nem com ENDERECO_AUTO_APLICAR
    antes = bancada.registros.instituicao()
    bancada.agora = AGORA + timedelta(days=8)
    assert bancada.cadastro().sincronizar(simular=True).resultado == "igual"
    bancada.cnpj.mudar_para_flores()
    resultado = bancada.cadastro().sincronizar(simular=True)
    assert (resultado.resultado, resultado.fonte, resultado.situacao) == ("diferente", "brasilapi", "ATIVA")
    assert (resultado.em_uso.linha(), resultado.encontrado.linha()) == (LINHA_ATUAL, LINHA_FLORES)
    bancada.cnpj.brasilapi["descricao_situacao_cadastral"] = "BAIXADA"
    assert bancada.cadastro().sincronizar(simular=True).situacao == "BAIXADA"  # mostra, sem suspender
    bancada.cnpj.fora_do_ar()
    for _ in range(FALHAS_PARA_ALERTA + 1):  # sem contar falha
        assert bancada.cadastro().sincronizar(simular=True).resultado == "falha"
    assert bancada.registros.instituicao() == antes  # nem consultado_em: a emissão ainda vai conferir
    assert bancada.avisos() == []
    with pytest.raises(ValueError):
        bancada.cadastro().sincronizar(aplicar=True, simular=True)
