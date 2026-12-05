"""Datas no fuso de São Paulo, em dd/mm/aaaa e por extenso."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
MESES = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


def por_extenso(dia: date) -> str:
    """4 de dezembro de 2026"""
    numero = "1º" if dia.day == 1 else str(dia.day)
    return f"{numero} de {MESES[dia.month - 1]} de {dia.year}"


def br(dia: date) -> str:
    """04/12/2026"""
    return dia.strftime("%d/%m/%Y")


def br_hora(momento: datetime) -> str:
    """04/12/2026 12:00, em São Paulo"""
    return momento.astimezone(FUSO).strftime("%d/%m/%Y %H:%M")


def iso_minuto(momento: datetime) -> str:
    """2026-12-04T12:00, em São Paulo: o formato que --emitida-em aceita"""
    return momento.astimezone(FUSO).strftime("%Y-%m-%dT%H:%M")


def de_timestamp(segundos: int) -> date:
    """Timestamp Unix (como a Stripe devolve) para a data em São Paulo."""
    return datetime.fromtimestamp(segundos, tz=FUSO).date()


def para_data(valor: object) -> date | None:
    """Converte o que um banco devolve (datetime, date ou texto ISO) para a data em São Paulo.

    Data e hora sem fuso é tratada como UTC, que é como o Django grava com USE_TZ.
    """
    if valor is None:
        return None
    if isinstance(valor, str):
        try:
            return date.fromisoformat(valor)
        except ValueError:
            valor = datetime.fromisoformat(valor)
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            valor = valor.replace(tzinfo=timezone.utc)
        return valor.astimezone(FUSO).date()
    if isinstance(valor, date):
        return valor
    raise TypeError(f"Não sei converter {type(valor).__name__} para data")


def subtrair_anos(dia: date, anos: int) -> date:
    """A mesma data `anos` antes; 29 de fevereiro vira 28 se o ano não for bissexto."""
    try:
        return dia.replace(year=dia.year - anos)
    except ValueError:  # 29 de fevereiro
        return dia.replace(year=dia.year - anos, day=28)
