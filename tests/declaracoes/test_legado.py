import json
from datetime import date, datetime, timezone
from itertools import permutations

import pytest

from apyb.declaracoes.armazenamento import RegistrosMemoria
from apyb.declaracoes.legado import LegadoRegistros, exportar, ler
from apyb.declaracoes.modelo import hash_email

from .legado_falso import LegadoFalso

AGORA = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def origem(tmp_path):
    return LegadoFalso(tmp_path / "origem.db")


def _exportar(origem):
    """Exporta para registros em memória e consulta como o serviço faz: (total, registros, base)."""
    registros = RegistrosMemoria()
    return exportar(origem.con, registros, AGORA), registros, LegadoRegistros(registros)


def _pago(dia, valido_ate, status="3"):
    """Um pagamento com uma transação, os dois no `dia`; valido_ate None deixa valid_until vazio."""
    return (f"{dia} 12:00:00", valido_ate and f"{valido_ate} 12:00:00", [(f"{dia} 12:00:00", status)])


def test_exporta_as_duas_semanticas_de_primeiro_pagamento(origem):
    origem.membro(
        "ana@exemplo.org",
        "Ana",
        "Souza",
        pagamentos=[
            (
                "2016-03-10 15:00:00",
                "2017-03-10 15:00:00",
                [("2016-03-01 15:00:00", "1"), ("2016-03-10 15:00:00", "3")],
            ),
        ],
    )
    total, _, base = _exportar(origem)
    assert total == 1
    registro = base.buscar(" ANA@exemplo.org")
    assert (registro.nome, registro.categoria) == ("Ana Souza", "Efetivo")
    # Consulta do wiki: transação mais antiga, de qualquer status.
    assert registro.primeira_data("any") == registro.primeiro_pagamento == date(2016, 3, 1)
    # Member.get_first_payment: data do pagamento cuja última transação é Paid/Available.
    assert registro.primeira_data("confirmed") == registro.primeiro_pagamento_confirmado == date(2016, 3, 10)
    assert registro.ultimo_valid_until == date(2017, 3, 10)


DATAS = [
    # (pagamentos, (primeiro pagamento, primeiro confirmado, validade))
    *[
        pytest.param(
            [_pago("2019-05-02", "2020-05-02", status)],
            (date(2019, 5, 2), *((date(2019, 5, 2), date(2020, 5, 2)) if status in "34" else (None, None))),
            id=f"status-{status}",
        )
        for status in "1234567"
    ],
    pytest.param(
        [_pago("2015-01-10", "2016-01-10", "6"), _pago("2015-06-01", "2016-06-01", "4")],
        (date(2015, 1, 10), date(2015, 6, 1), date(2016, 6, 1)),
        id="devolvido-e-depois-pago",
    ),
    pytest.param(
        [
            (
                "2016-03-10 12:00:00",
                "2017-03-10 12:00:00",
                [("2016-03-10 12:00:00", "3"), ("2016-04-01 12:00:00", "6")],
            )
        ],
        (date(2016, 3, 10), None, None),
        id="so-a-ultima-transacao-decide-a-confirmacao",
    ),
    pytest.param(
        [("2016-04-01 12:00:00", "2017-04-01 12:00:00", [("2016-03-10 12:00:00", "3")])],
        (date(2016, 3, 10), date(2016, 4, 1), date(2017, 4, 1)),
        id="confirmado-usa-a-data-do-pagamento-e-qualquer-a-da-transacao",
    ),
    pytest.param(
        [_pago("2016-01-01", "2017-01-01"), _pago("2018-01-01", "2019-01-01", "7")],
        (date(2016, 1, 1), date(2016, 1, 1), date(2017, 1, 1)),
        id="validade-ignora-nao-confirmado",
    ),
    pytest.param(
        [("2018-01-01 01:30:00", "2019-01-01 01:30:00", [("2018-01-01 01:30:00", "3")])],
        (date(2017, 12, 31), date(2017, 12, 31), date(2018, 12, 31)),
        id="hora-em-utc-vira-data-de-sao-paulo",
    ),
]


@pytest.mark.parametrize("pagamentos, esperado", DATAS)
def test_datas_de_pagamento(origem, pagamentos, esperado):
    origem.membro("bia@exemplo.org", "Bia", "Lima", categoria=2, pagamentos=pagamentos)
    registro = _exportar(origem)[2].buscar("bia@exemplo.org")
    assert (
        registro.primeiro_pagamento,
        registro.primeiro_pagamento_confirmado,
        registro.ultimo_valid_until,
    ) == esperado
    assert registro.categoria == "Estudante"


def test_quem_nunca_pagou_fica_de_fora(origem):
    origem.membro("diego@exemplo.org", "Diego", "Reis")
    total, _, base = _exportar(origem)
    assert total == 0
    assert base.buscar("diego@exemplo.org") is None


def test_email_normalizado_e_contas_duplicadas_mescladas(origem):
    origem.membro("  Eva@Exemplo.ORG ", "Eva", "Rocha", pagamentos=[_pago("2017-01-01", "2018-01-01")])
    origem.membro("eva@exemplo.org", "Eva", "R.", pagamentos=[_pago("2014-02-01", "2015-02-01")])
    total, _, base = _exportar(origem)
    assert total == 1
    registro = base.buscar("eva@exemplo.org")
    assert (registro.nome, registro.categoria) == ("Eva Rocha", "Efetivo")
    assert registro.primeiro_pagamento == registro.primeiro_pagamento_confirmado == date(2014, 2, 1)
    assert registro.ultimo_valid_until == date(2018, 1, 1)


# Contas duplicadas: (sobrenome, categoria, id da conta, pagamentos), na ordem de inserção. Nome e categoria
# vêm sempre da "Rocha" (Estudante), a conta que cada critério põe na frente.
DESEMPATES = [
    # Sem pagamento confirmado não há validade, e None conta como a mais antiga.
    pytest.param(
        [
            ("Sem Validade", 1, 1, [_pago("2010-01-01", None, "1")]),
            ("Antiga", 1, 2, [_pago("2014-02-01", "2015-02-01")]),
            ("Rocha", 2, 3, [_pago("2017-01-01", "2018-01-01")]),
        ],
        id="a-validade-mais-recente",
    ),
    pytest.param(
        [
            ("Outra", 1, 1, [_pago("2018-06-01", "2020-01-01")]),
            ("Rocha", 2, 2, [_pago("2017-01-01", "2018-01-01"), _pago("2019-01-01", "2020-01-01")]),
        ],
        id="no-empate-o-confirmado-mais-antigo",
    ),
    # Sem pagamento confirmado, None conta como o mais recente (mesmo com um pagamento mais antigo).
    pytest.param(
        [
            ("Sem Confirmação", 1, 3, [_pago("2010-01-01", None, "1")]),
            ("Rocha", 2, 4, [_pago("2019-01-01", None)]),
        ],
        id="confirmado-none-e-o-mais-recente",
    ),
    # Mesmo confirmado e mesma validade, mas uma transação mais antiga (pendente) noutro pagamento.
    pytest.param(
        [
            ("Outra", 1, 1, [_pago("2018-01-01", "2019-01-01")]),
            ("Rocha", 2, 2, [_pago("2015-05-05", "2016-05-05", "1"), _pago("2018-01-01", "2019-01-01")]),
        ],
        id="depois-o-primeiro-pagamento-mais-antigo",
    ),
    # Tudo empata; a conta 7 entra antes no banco, mas a 3 tem o id menor.
    pytest.param(
        [
            ("Outra", 1, 7, [_pago("2018-01-01", "2019-01-01")]),
            ("Rocha", 2, 3, [_pago("2018-01-01", "2019-01-01")]),
        ],
        id="por-fim-o-menor-id",
    ),
]


@pytest.mark.parametrize("contas", DESEMPATES)
def test_duplicadas_nome_e_categoria_vem_da_conta_prioritaria(origem, contas):
    for sobrenome, categoria, uid, pagamentos in contas:
        origem.membro(
            "eva@exemplo.org", "Eva", sobrenome, categoria=categoria, uid=uid, pagamentos=pagamentos
        )
    registro = _exportar(origem)[2].buscar("eva@exemplo.org")
    assert (registro.nome, registro.categoria) == ("Eva Rocha", "Estudante")


class ConexaoComLinhas:
    """Conexão DB-API mínima: devolve as linhas dadas, na ordem dada, para qualquer consulta."""

    def __init__(self, linhas):
        self.linhas = linhas

    def cursor(self):
        return self

    def execute(self, consulta):
        self.consulta = consulta

    def fetchall(self):
        return list(self.linhas)


def test_a_ordem_das_linhas_lidas_nao_muda_o_resultado():
    # A regra vale entre as contas originais, não entre uma já mesclada e a seguinte: a 2 tem o confirmado
    # mais antigo de todos, mas não a validade mais recente, e não pode desempatar a 4 contra a 5 e a 9.
    # (id, e-mail, nome, sobrenome, categoria, primeiro pagamento, confirmado, validade)
    linhas = [
        (4, "eva@exemplo.org", "Eva", "Primeira", "Efetivo", "2015-01-01", "2015-01-01", "2020-01-01"),
        (2, "Eva@Exemplo.org", "Eva", "Segunda", "Estudante", "2010-01-01", "2010-01-01", "2019-01-01"),
        (9, "eva@exemplo.org ", "Eva", "Terceira", "Efetivo", "2012-01-01", "2012-01-01", "2020-01-01"),
        (5, "eva@exemplo.org", "Eva", "Quarta", "Estudante", "2012-01-01", "2012-01-01", "2020-01-01"),
        # Sem primeiro pagamento (de qualquer status): conta como o mais recente.
        (1, "eva@exemplo.org", "Eva", "Sem Data", "Efetivo", None, "2012-01-01", "2020-01-01"),
    ]
    resultados = {tuple(ler(ConexaoComLinhas(ordem))) for ordem in permutations(linhas)}
    assert len(resultados) == 1
    [registro] = resultados.pop()
    assert (registro.nome, registro.categoria) == ("Eva Quarta", "Estudante")
    assert registro.primeiro_pagamento == registro.primeiro_pagamento_confirmado == date(2010, 1, 1)
    assert registro.ultimo_valid_until == date(2020, 1, 1)
    conexao = ConexaoComLinhas([])
    ler(conexao)
    assert " ".join(conexao.consulta.split()).endswith("ORDER BY u.id")  # a consulta ordena pelo id da conta


def test_saida_nao_tem_dados_sensiveis_e_reexportar_sobrescreve(origem):
    origem.membro(
        "gabi@exemplo.org", "Gabi", "Nunes", cpf="12345678901", pagamentos=[_pago("2020-01-01", "2021-01-01")]
    )
    _, registros, base = _exportar(origem)
    assert list(registros.itens) == [f"legado#{hash_email('gabi@exemplo.org')}"]
    item = next(iter(registros.itens.values()))
    assert set(item) == {
        "nome",
        "categoria",
        "primeiro_pagamento",
        "primeiro_pagamento_confirmado",
        "ultimo_valid_until",
        "importado_em",
    }
    assert item["importado_em"] == AGORA.isoformat()
    bruto = json.dumps(registros.itens, default=str)
    for sensivel in ("12345678901", "99999-0000", "Rua Secreta", "gh-secreto", "gabi@exemplo.org"):
        assert sensivel not in bruto
    origem.con.execute("UPDATE auth_user SET first_name = 'Gabriela'")
    assert exportar(origem.con, registros, AGORA) == 1
    assert base.buscar("gabi@exemplo.org").nome == "Gabriela Nunes"
    assert len(registros.itens) == 1


def test_falha_na_exportacao_nao_grava_nada():
    registros = RegistrosMemoria()
    linha = (1, b"ana@exemplo.org", "Ana", "Souza", "Efetivo", "2020-01-01", None, None)
    with pytest.raises(ValueError, match="UTF-8"):
        exportar(ConexaoComLinhas([linha]), registros, AGORA)
    assert registros.itens == {}
