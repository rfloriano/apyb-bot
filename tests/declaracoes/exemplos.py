"""Objetos de exemplo com dados fictícios."""

from dataclasses import replace
from datetime import date, datetime, timezone

from apyb.declaracoes.modelo import Declaracao, Endereco, Instituicao, Status

ENDERECO = Endereco(
    logradouro="Rua José Tovazzi",
    numero="417",
    bairro="Bela Vista",
    municipio="Caxias do Sul",
    uf="RS",
    cep="95072342",
)

INSTITUICAO = Instituicao(
    razao_social="Associação Python Brasil",
    cnpj="09.344.485/0001-05",
    endereco=ENDERECO,
    presidente="Juliana Teste",
    cargo="Presidente",
    site="https://apyb.python.org.br/",
    contato="diretoria@python.org.br",
)


def declaracao(**mudancas) -> Declaracao:
    base = Declaracao(
        token="tok_" + "a" * 28,
        email="ana@exemplo.org",
        nome="Ana Souza",
        categoria="Efetivo",
        desde=date(2016, 3, 1),
        valida_ate=date(2027, 12, 4),
        emitida_em=datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc),
        status=Status.EMITIDA,
        instituicao=INSTITUICAO.instantaneo(),
        sha256="f" * 64,
    )
    return replace(base, **mudancas)
