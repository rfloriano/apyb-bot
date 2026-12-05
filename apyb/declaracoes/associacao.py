"""Regras da associação: quem está ativo, desde quando, até quando e em qual categoria."""

import unicodedata

from .armazenamento import Registros
from .config import Config
from .legado import LegadoRegistros
from .modelo import Associacao, normalizar_email
from .stripe_fonte import StripeFonte


class DadosIncompletos(Exception):
    """Associação ativa, mas sem algum dado obrigatório para a declaração."""

    def __init__(self, faltando: list[str]) -> None:
        super().__init__(", ".join(faltando))
        self.faltando = faltando


def resolver(
    email: str, *, stripe: StripeFonte, legado: LegadoRegistros, registros: Registros, config: Config
) -> Associacao | None:
    """Associação ativa do e-mail, ou None. `desde` = a mais antiga entre Stripe, legado e ajuste manual."""
    email = normalizar_email(email)
    fatos = stripe.buscar(email)
    if fatos is None or fatos.assinatura_ativa is None:
        return None

    antigo = legado.buscar(email)
    ajuste = registros.ajuste(email)
    candidatas = [fatos.primeira_fatura_paga]
    if antigo is not None:
        candidatas.append(antigo.primeira_data(config.legacy_first_payment))
    if ajuste is not None:
        candidatas.append(ajuste.desde)
    datas = [d for d in candidatas if d is not None]

    nome = unicodedata.normalize(
        "NFC", (fatos.nome or "").strip() or ((antigo.nome or "").strip() if antigo else "")
    )
    # A categoria vem só do mapa de preços: preços da Stripe são imutáveis e um preço novo fora do mapa
    # não pode cair silenciosamente na categoria do legado. Duas categorias distintas também é ambíguo.
    categorias = {
        config.categorias_por_preco[p]
        for p in fatos.assinatura_ativa.precos
        if p in config.categorias_por_preco
    }
    categoria = next(iter(categorias)) if len(categorias) == 1 else ""

    faltando = [
        rotulo
        for rotulo, valor in (("data de entrada", datas), ("nome", nome), ("categoria", categoria))
        if not valor
    ]
    if faltando:
        raise DadosIncompletos(faltando)
    return Associacao(
        email=email,
        nome=nome,
        categoria=categoria,
        desde=min(datas),
        valida_ate=fatos.assinatura_ativa.fim_periodo,
    )
