import unicodedata
from datetime import date, datetime, timezone

import pytest

from apyb.declaracoes.armazenamento import RegistrosMemoria
from apyb.declaracoes.associacao import DadosIncompletos, resolver
from apyb.declaracoes.config import Config
from apyb.declaracoes.legado import LegadoRegistros, RegistroLegado
from apyb.declaracoes.modelo import Ajuste

from .stripe_falsa import PRECO_EFETIVO, PRECO_ESTUDANTE, StripeFalsa, ts


class LegadoDict:
    def __init__(self, *registros):
        self._registros = {r.email: r for r in registros}

    def buscar(self, email):
        return self._registros.get(email.strip().lower())


def legado_da_ana(nome="Ana Souza", categoria="Efetivo"):
    return LegadoDict(
        RegistroLegado(
            "ana@exemplo.org", nome, categoria, date(2016, 3, 1), date(2016, 3, 10), date(2017, 3, 10)
        )
    )


def stripe_da_ana(nome="Ana Souza", **assinatura):
    s = StripeFalsa()
    s.cliente("cus_1", "ana@exemplo.org", nome)
    s.assinatura("cus_1", **{"fim": ts(2027, 12, 4), **assinatura})
    s.fatura("cus_1", ts(2024, 3, 10))
    return s


def _resolver(stripe, legado=None, registros=None, **mudancas):
    config = Config(
        presidente_nome="Juliana Teste",
        **{"categorias_por_preco": {PRECO_EFETIVO: "Efetivo", PRECO_ESTUDANTE: "Estudante"}, **mudancas},
    )
    return resolver(
        "Ana@Exemplo.org",
        stripe=stripe.fonte(),
        legado=legado or LegadoRegistros(RegistrosMemoria()),
        registros=registros or RegistrosMemoria(),
        config=config,
    )


def test_sem_assinatura_ativa_nao_ha_associacao():
    assert _resolver(stripe_da_ana(status="canceled"), legado_da_ana()) is None
    assert _resolver(StripeFalsa()) is None


def test_desde_e_a_data_mais_antiga_entre_stripe_legado_e_ajuste():
    a = _resolver(stripe_da_ana())
    assert (a.email, a.nome, a.categoria) == ("ana@exemplo.org", "Ana Souza", "Efetivo")
    assert (a.desde, a.valida_ate) == (date(2024, 3, 10), date(2027, 12, 4))
    # O legado mais antigo vale, na leitura configurada (padrão: confirmed).
    assert _resolver(stripe_da_ana(), legado_da_ana(), legacy_first_payment="any").desde == date(2016, 3, 1)
    assert _resolver(stripe_da_ana(), legado_da_ana(), legacy_first_payment="confirmed").desde == date(
        2016, 3, 10
    )
    assert _resolver(stripe_da_ana(), legado_da_ana()).desde == date(2016, 3, 10)
    # O ajuste manual só antecipa.
    registros = RegistrosMemoria()
    agora = datetime(2026, 12, 4, tzinfo=timezone.utc)
    registros.salvar_ajuste(Ajuste("ana@exemplo.org", date(2012, 5, 5), "diretoria", agora, "evidencias/x"))
    assert _resolver(stripe_da_ana(), legado_da_ana(), registros).desde == date(2012, 5, 5)
    registros.salvar_ajuste(Ajuste("ana@exemplo.org", date(2025, 1, 1), "diretoria", agora, "evidencias/x"))
    assert _resolver(stripe_da_ana(), legado_da_ana(), registros).desde == date(2016, 3, 10)


def test_nome_vazio_na_stripe_vem_do_legado_e_nome_decomposto_vira_nfc():
    for vazio in (None, "   "):
        assert (
            _resolver(stripe_da_ana(vazio), legado_da_ana(nome="Ana S. do Legado")).nome == "Ana S. do Legado"
        )
    decomposto = stripe_da_ana(unicodedata.normalize("NFD", "João Conceição"))
    assert _resolver(decomposto).nome == unicodedata.normalize("NFC", "João Conceição")


@pytest.mark.parametrize(
    "precos, categoria",
    [
        (
            (PRECO_EFETIVO, "price_doacao"),
            "Efetivo",
        ),  # um item extra fora do mapa, ao lado de um preço mapeado
        # Preço fora do mapa nunca usa a categoria do legado; duas categorias distintas também é ambíguo.
        (("price_desconhecido",), None),
        ((PRECO_EFETIVO, PRECO_ESTUDANTE), None),
    ],
)
def test_categoria_vem_so_do_mapa_de_precos(precos, categoria):
    stripe, legado = stripe_da_ana(precos=precos), legado_da_ana(categoria="Estudante")
    if categoria:
        assert _resolver(stripe, legado).categoria == categoria
        return
    with pytest.raises(DadosIncompletos) as erro:
        _resolver(stripe, legado)
    assert erro.value.faltando == ["categoria"]


def test_dados_incompletos():
    s = StripeFalsa()
    s.cliente("cus_1", "ana@exemplo.org", None)
    s.assinatura("cus_1", preco="price_desconhecido")
    with pytest.raises(DadosIncompletos) as erro:
        _resolver(s)
    assert erro.value.faltando == ["data de entrada", "nome", "categoria"]
