from datetime import date, datetime, timezone

import pytest

from apyb.declaracoes import datas

MEIA_NOITE_E_MEIA_UTC = datetime(2027, 1, 1, 0, 30, 59, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "funcao, entrada, esperado",
    [
        (datas.por_extenso, date(2025, 10, 31), "31 de outubro de 2025"),
        (datas.por_extenso, date(2026, 3, 1), "1º de março de 2026"),
        (datas.br, date(2021, 4, 3), "03/04/2021"),
        # Data e hora em São Paulo.
        (datas.br_hora, MEIA_NOITE_E_MEIA_UTC, "31/12/2026 21:30"),
        (datas.iso_minuto, MEIA_NOITE_E_MEIA_UTC, "2026-12-31T21:30"),  # o formato de --emitida-em
        (
            datas.de_timestamp,
            int(datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc).timestamp()),
            date(2025, 12, 31),
        ),
        # para_data aceita o que os bancos devolvem.
        (datas.para_data, None, None),
        (datas.para_data, "2018-01-01 01:30:00", date(2017, 12, 31)),  # sem fuso = UTC
        (datas.para_data, "2018-01-01 01:30:00+00:00", date(2017, 12, 31)),
        (datas.para_data, datetime(2018, 1, 1, 12, tzinfo=timezone.utc), date(2018, 1, 1)),
        (datas.para_data, "2018-01-01", date(2018, 1, 1)),
        (datas.para_data, date(2018, 1, 1), date(2018, 1, 1)),
        (datas.para_data, "20180101", date(2018, 1, 1)),
        (lambda dia: datas.subtrair_anos(dia, 5), date(2026, 12, 4), date(2021, 12, 4)),
        (lambda dia: datas.subtrair_anos(dia, 5), date(2028, 2, 29), date(2023, 2, 28)),
    ],
)
def test_conversoes(funcao, entrada, esperado):
    assert funcao(entrada) == esperado
