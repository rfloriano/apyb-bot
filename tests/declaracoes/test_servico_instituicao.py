from datetime import timedelta

from apyb.declaracoes.modelo import Status

from .cnpj_falso import CnpjFalso
from .conftest import AGORA
from .test_documento import texto


def test_endereco_pendente_nao_entra_no_pdf(ambiente):
    cnpj = CnpjFalso()
    cnpj.mudar_para_flores()
    ambiente.fontes = cnpj.fontes()
    ambiente.associada()
    # A fixture definiu o endereço à mão; o cadastro diverge, mas o PDF usa o endereço em uso.
    pdf = texto(ambiente.arquivos.ler(ambiente.emitir().pdf_chave))
    assert "Rua José Tovazzi, 417" in pdf and "Rua das Flores" not in pdf


def test_cnpj_irregular_nao_emite_e_avisa(ambiente):
    cnpj = CnpjFalso()
    cnpj.brasilapi["descricao_situacao_cadastral"] = "SUSPENSA"
    ambiente.fontes = cnpj.fontes()
    ambiente.associada()
    assert ambiente.servico().processar("ana@exemplo.org") is None
    assert ambiente.carteiro.para("ana@exemplo.org") == []
    assuntos = [m.assunto for m in ambiente.avisos()]
    assert any("URGENTE" in a for a in assuntos) and any("não emitida" in a for a in assuntos)


def test_emissao_sem_fontes_continua_como_antes(ambiente):
    # Sem fontes configuradas, a emissão não tenta sincronizar, mesmo sem consultado_em no registro.
    ambiente.associada()
    ambiente.agora = AGORA + timedelta(days=30)
    assert "consultado_em" not in ambiente.registros.instituicao()
    assert ambiente.emitir().status == Status.EMITIDA
