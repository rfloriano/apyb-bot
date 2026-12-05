"""Contrato das implementações de Registros e Arquivos (memória e AWS)."""

from dataclasses import replace
from datetime import date, datetime, timezone

from apyb.declaracoes.legado import RegistroLegado
from apyb.declaracoes.modelo import Ajuste, Status, hash_email

from .exemplos import declaracao


def verificar_registros(registros, item_bruto=None):
    """`item_bruto(pk)` devolve o item como está guardado (memória e DynamoDB)."""
    assert not hasattr(registros, "proximo_numero") and not hasattr(registros, "por_codigo")

    emitida = declaracao(token="tok1", sha256="a" * 64)
    registros.salvar_declaracao(emitida)
    assert registros.por_token("tok1") == emitida
    assert registros.por_token("outro") is None

    pendente = declaracao(token="tok2", sha256=None, status=Status.AGUARDANDO_ASSINATURA)
    registros.salvar_declaracao(pendente)
    assert registros.por_token("tok2") == pendente

    velha = declaracao(token="tok3", valida_ate=date(2020, 1, 1), sha256="c" * 64)
    registros.salvar_declaracao(velha)
    assert registros.para_retencao(date(2020, 1, 1)) == []  # vencidas ANTES do limite: o próprio dia fica
    assert [d.token for d in registros.para_retencao(date(2020, 1, 2))] == ["tok3"]
    assert {d.token for d in registros.declaracoes_por_email("ana@exemplo.org")} == {"tok1", "tok2", "tok3"}
    registros.salvar_declaracao(
        replace(velha, nome=None, email=None, retida_em=datetime(2026, 1, 1, tzinfo=timezone.utc))
    )
    assert registros.para_retencao(date(2021, 1, 1)) == []
    assert registros.por_token("tok3").nome is None
    assert registros.por_token("tok3").email is None

    outra = declaracao(
        token="tok4",
        email="bia@exemplo.org",
        sha256="d" * 64,
        emitida_em=datetime(2026, 12, 3, tzinfo=timezone.utc),
    )
    registros.salvar_declaracao(outra)
    assert [d.token for d in registros.declaracoes_por_email(" ANA@exemplo.org")] == ["tok1", "tok2"]
    assert registros.declaracoes_por_email("bia@exemplo.org") == [outra]
    assert registros.declaracoes_por_email("ninguem@exemplo.org") == []
    assert registros.pendentes() == [pendente]

    ajuste = Ajuste(
        email="ana@exemplo.org",
        desde=date(2019, 1, 1),
        autor="arn:aws:iam::123456789012:user/diretoria",
        feito_em=datetime(2026, 12, 4, tzinfo=timezone.utc),
        evidencia="evidencias/x/email.eml",
        motivo="e-mail antigo",
        anteriores=(
            {
                "email": "ana@exemplo.org",
                "desde": "2018-01-01",
                "autor": "d",
                "feito_em": "2026-01-01T00:00:00+00:00",
                "evidencia": "evidencias/x/antigo",
                "motivo": "",
            },
        ),
    )
    registros.salvar_ajuste(ajuste)
    assert registros.ajuste(" ANA@exemplo.org") == ajuste
    # o ajuste também tem e-mail (e entra no índice por_email), mas não é declaração
    assert [d.token for d in registros.declaracoes_por_email("ana@exemplo.org")] == ["tok1", "tok2"]
    assert registros.ajuste("outra@exemplo.org") is None
    outro_ajuste = replace(ajuste, email="bia@exemplo.org", anteriores=())
    registros.salvar_ajuste(outro_ajuste)
    registros.remover_ajuste("Ana@Exemplo.org ")
    assert registros.ajuste("ana@exemplo.org") is None
    assert registros.ajuste("bia@exemplo.org") == outro_ajuste
    registros.remover_ajuste("ana@exemplo.org")  # remover de novo não é erro

    assert registros.consumir_limite("email#h#2026-12-04", 1, 9999999999) is True
    assert registros.consumir_limite("email#h#2026-12-04", 1, 9999999999) is False
    assert registros.consumir_limite("email#h#2026-12-05", 1, 9999999999) is True

    # Devolver nunca leva o contador abaixo de 0.
    registros.devolver_limite("email#h#2026-12-04")  # 2 -> 1
    registros.devolver_limite("email#h#2026-12-04")  # 1 -> 0
    registros.devolver_limite("email#h#2026-12-04")  # continua 0
    assert registros.consumir_limite("email#h#2026-12-04", 1, 9999999999) is True  # 0 -> 1
    assert registros.consumir_limite("email#h#2026-12-04", 1, 9999999999) is False  # 1 -> 2: não estava em -1
    # Devolver numa chave que não existe não cria nada nem deixa crédito.
    registros.devolver_limite("email#nunca-usada#2026-12-04")
    assert registros.consumir_limite("email#nunca-usada#2026-12-04", 1, 9999999999) is True
    assert registros.consumir_limite("email#nunca-usada#2026-12-04", 1, 9999999999) is False

    assert registros.instituicao() is None
    registros.salvar_instituicao(
        {"endereco": {"cep": "95072342"}, "historico": [{"acao": "teste"}], "falhas_seguidas": 2}
    )
    lido = registros.instituicao()
    assert lido == {"endereco": {"cep": "95072342"}, "historico": [{"acao": "teste"}], "falhas_seguidas": 2}
    assert type(lido["falhas_seguidas"]) is int
    lido["endereco"]["cep"] = "alterado fora"
    assert registros.instituicao()["endereco"]["cep"] == "95072342"

    verificar_legado(registros, item_bruto)


def verificar_legado(registros, item_bruto):
    importado_em = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    ana = RegistroLegado(
        "ana@exemplo.org", "Ana Souza", "Efetivo", date(2016, 3, 1), date(2016, 3, 10), date(2017, 3, 10)
    )
    bia = RegistroLegado("bia@exemplo.org", "Bia Lima", None, date(2019, 5, 2), None, None)
    assert registros.legado("ana@exemplo.org") is None
    antes = registros.declaracoes_por_email("ana@exemplo.org")
    assert registros.salvar_legado(iter([ana, bia]), importado_em) == 2
    assert registros.legado(" ANA@exemplo.org") == ana
    assert registros.legado("bia@exemplo.org") == bia
    assert registros.legado("ninguem@exemplo.org") is None
    # os itens de legado não são declarações nem ajustes
    assert registros.declaracoes_por_email("ana@exemplo.org") == antes
    assert registros.ajuste("ana@exemplo.org") is None

    item = item_bruto(f"legado#{hash_email('ana@exemplo.org')}")
    assert item["importado_em"] == importado_em.isoformat()
    assert set(item) == {
        "pk",
        "nome",
        "categoria",
        "primeiro_pagamento",
        "primeiro_pagamento_confirmado",
        "ultimo_valid_until",
        "importado_em",
    }
    assert "email" not in item
    assert not {"cpf", "telefone", "phone", "endereco", "address", "github", "github_user"} & set(item)
    assert "ana@exemplo.org" not in str(item)
    bruto_bia = item_bruto(f"legado#{hash_email('bia@exemplo.org')}")
    assert set(bruto_bia) == {"pk", "nome", "primeiro_pagamento", "importado_em"}  # None é omitido

    # Reimportar sobrescreve; quem não vem na nova carga continua lá.
    nova = RegistroLegado("ana@exemplo.org", "Ana Maria Souza", "Estudante", date(2015, 1, 1), None, None)
    assert registros.salvar_legado([nova], datetime(2027, 1, 1, tzinfo=timezone.utc)) == 1
    assert registros.legado("ana@exemplo.org") == nova
    assert "ultimo_valid_until" not in item_bruto(f"legado#{hash_email('ana@exemplo.org')}")
    assert registros.legado("bia@exemplo.org") == bia

    # Remover apaga só o item da pessoa e diz se havia algo; ajustes e declarações dela ficam.
    ajuste_da_bia = registros.ajuste("bia@exemplo.org")
    declaracoes_da_bia = registros.declaracoes_por_email("bia@exemplo.org")
    assert registros.remover_legado(" BIA@Exemplo.org") is True
    assert registros.legado("bia@exemplo.org") is None
    assert registros.legado("ana@exemplo.org") == nova
    assert registros.ajuste("bia@exemplo.org") == ajuste_da_bia
    assert registros.declaracoes_por_email("bia@exemplo.org") == declaracoes_da_bia
    assert registros.remover_legado("bia@exemplo.org") is False  # de novo: nada a apagar
    assert registros.remover_legado("ninguem@exemplo.org") is False


def verificar_arquivos(arquivos):
    arquivos.salvar("pdf/t.pdf", b"%PDF-1.4 teste")
    assert arquivos.ler("pdf/t.pdf") == b"%PDF-1.4 teste"
    assert arquivos.ler("pdf/nao-existe.pdf") is None
    assert "pdf/t.pdf" in arquivos.url_temporaria("pdf/t.pdf", 300, "declaracao-apyb-2026-12-04.pdf")
    arquivos.apagar("pdf/t.pdf")
    assert arquivos.ler("pdf/t.pdf") is None
    arquivos.apagar("pdf/t.pdf")  # apagar de novo não é erro
