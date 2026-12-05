from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from apyb.declaracoes.modelo import Ajuste, Declaracao, Status, hash_email, normalizar_email

from .exemplos import ENDERECO, INSTITUICAO, declaracao


def test_email_normalizado_e_hash():
    assert normalizar_email("  Ana@Exemplo.ORG ") == "ana@exemplo.org"
    assert hash_email(" Ana@Exemplo.ORG") == hash_email("ana@exemplo.org")
    assert len(hash_email("ana@exemplo.org")) == 64


def test_endereco_e_instantaneo_da_instituicao():
    assert ENDERECO.linha() == "Rua José Tovazzi, 417, Bela Vista - Caxias do Sul - RS, CEP 95.072-342"
    assert replace(ENDERECO, complemento="Loja 5, sala 025").linha() == (
        "Rua José Tovazzi, 417, Loja 5, sala 025, Bela Vista - Caxias do Sul - RS, CEP 95.072-342"
    )
    for ruim in ("9507234", "95.072-342", "950723421", "abcdefgh", ""):  # o CEP tem exatamente 8 dígitos
        with pytest.raises(ValueError):
            replace(ENDERECO, cep=ruim)
    assert INSTITUICAO.instantaneo() == {
        "endereco": ENDERECO.linha(),
        "presidente": "Juliana Teste",
        "cargo": "Presidente",
    }
    assert replace(INSTITUICAO, consultado_em="2026-12-01T00:00:00+00:00").instantaneo()["consultado_em"]


def test_declaracao_vai_e_volta_como_dicionario_sem_nulos():
    original = declaracao(revogada_em=None, motivo_revogacao=None)
    como_dict = original.para_dict()
    assert None not in como_dict.values()
    assert "revogada_por" not in como_dict
    assert Declaracao.de_dict(como_dict) == original
    revogada = declaracao(
        status=Status.REVOGADA,
        revogada_em=datetime(2027, 1, 2, 10, tzinfo=timezone.utc),
        motivo_revogacao="estorno",
        revogada_por="Fulana (via arn:aws:iam::123456789012:user/diretoria)",
    )
    assert Declaracao.de_dict(revogada.para_dict()) == revogada
    # Sem código, e lê os itens gravados quando havia um.
    assert "codigo" not in como_dict and not hasattr(original, "codigo")
    assert Declaracao.de_dict({**como_dict, "codigo": "APYB-2026-000001"}) == original
    # para_dict devolve uma cópia da instituição.
    como_dict["instituicao"]["presidente"] = "Outra Pessoa"
    assert original.instituicao["presidente"] == "Juliana Teste"


def test_chaves_e_nome_do_pdf():
    d = declaracao(token="abc")
    assert (d.pdf_chave, d.original_chave) == ("pdf/abc.pdf", "pdf/abc.original.pdf")
    assert d.nome_pdf == "declaracao-apyb-2026-12-04.pdf"
    noite_de_31 = declaracao(emitida_em=datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc))  # 22:00 em Brasília
    assert noite_de_31.nome_pdf == "declaracao-apyb-2026-12-31.pdf"


def test_situacao_e_publico_sem_email_nem_status_atual():
    d = declaracao(valida_ate=date(2027, 12, 4))
    assert d.situacao(date(2027, 12, 4)) == "emitida"
    assert d.situacao(date(2027, 12, 5)) == "vencida"
    assert declaracao(status=Status.REVOGADA).situacao(date(2026, 12, 5)) == "revogada"
    pendente = declaracao(status=Status.AGUARDANDO_ASSINATURA, sha256=None)
    assert pendente.situacao(date(2026, 12, 5)) == "aguardando_assinatura"
    publico = d.publico(date(2026, 12, 5))
    assert set(publico) == {
        "nome",
        "categoria",
        "desde",
        "valida_ate",
        "emitida_em",
        "situacao",
        "revogada_em",
        "pdf_disponivel",
    }
    assert (publico["emitida_em"], publico["pdf_disponivel"]) == ("2026-12-04", True)
    retida = declaracao(nome=None, email=None, retida_em=datetime(2033, 1, 1, tzinfo=timezone.utc))
    assert retida.publico(date(2033, 1, 2))["pdf_disponivel"] is False


def test_ajuste_vai_e_volta():
    anterior = {
        "email": "ana@exemplo.org",
        "desde": "2012-05-05",
        "autor": "d",
        "feito_em": "2026-01-01T00:00:00+00:00",
        "evidencia": "evidencias/x",
        "motivo": "",
    }
    a = Ajuste(
        email="ana@exemplo.org",
        desde=date(2011, 1, 1),
        autor="arn:aws:iam::123456789012:user/diretoria",
        feito_em=datetime(2026, 2, 1, tzinfo=timezone.utc),
        evidencia="evidencias/y",
        motivo="e-mail antigo confirmando a associação",
        anteriores=(anterior,),
    )
    dados = a.para_dict()
    assert dados["anteriores"] == [anterior] and isinstance(dados["anteriores"], list)
    assert Ajuste.de_dict(dados) == a
    sem_historico = {k: v for k, v in dados.items() if k != "anteriores"}
    assert Ajuste.de_dict(sem_historico) == replace(a, anteriores=())
