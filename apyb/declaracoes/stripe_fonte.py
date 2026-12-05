"""Consulta à API da Stripe (chave restrita, só leitura) para saber se um e-mail tem associação ativa."""

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from .datas import de_timestamp
from .modelo import normalizar_email

API_STRIPE = "https://api.stripe.com"

# O httpx registra a URL de cada requisição, e a busca da Stripe leva o e-mail na URL.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class ErroStripe(Exception):
    """Falha ao falar com a Stripe. A mensagem nunca leva a URL, que contém o e-mail."""


@dataclass(frozen=True)
class AssinaturaAtiva:
    """A assinatura ativa: os preços (que dão a categoria) e até quando ela está paga."""

    precos: tuple[str, ...]
    fim_periodo: date


@dataclass(frozen=True)
class FatosStripe:
    """O que a Stripe sabe do e-mail, juntando todos os clientes com ele."""

    nome: str | None
    primeira_fatura_paga: date | None
    assinatura_ativa: AssinaturaAtiva | None


def _quitado_ate(assinatura: dict[str, Any]) -> int:
    """Timestamp até o qual a assinatura está paga.

    Na renovação, a Stripe avança current_period_end antes de a fatura nova ser paga (rascunho por cerca de
    uma hora, ou dias com send_invoice). Enquanto a última fatura não estiver paga, vale o início do período.
    Desde a versão 2025-03-31 da API, as datas do período ficam nos itens da assinatura.
    """
    itens = assinatura["items"]["data"]
    fatura = assinatura.get("latest_invoice")
    if isinstance(fatura, dict) and fatura.get("status") != "paid":
        inicios = [i["current_period_start"] for i in itens if i.get("current_period_start")]
        return max(inicios) if inicios else assinatura["current_period_start"]
    fins = [i["current_period_end"] for i in itens if i.get("current_period_end")]
    return max(fins) if fins else assinatura["current_period_end"]


def _consulta_por_email(email: str) -> str:
    escapado = email.replace("\\", "\\\\").replace('"', '\\"')
    return f'email:"{escapado}"'


class StripeFonte:
    """`chave` é o texto da chave restrita ou uma função que a devolve (lida só na primeira requisição)."""

    def __init__(
        self, chave: str | Callable[[], str | None] | None, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._chave = chave if callable(chave) else (lambda: chave)
        self._http = httpx.Client(base_url=API_STRIPE, timeout=10.0, transport=transport)

    def _todos(self, caminho: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        params = {**params, "limit": 100}
        while True:
            chave = self._chave()
            if not chave:
                raise ErroStripe("chave da Stripe não configurada")
            try:
                resposta = self._http.get(caminho, params=params, auth=(chave, ""))
                resposta.raise_for_status()
            except httpx.HTTPStatusError as erro:
                raise ErroStripe(f"a Stripe respondeu {erro.response.status_code} em {caminho}") from None
            except httpx.HTTPError as erro:
                raise ErroStripe(
                    f"falha de conexão com a Stripe em {caminho}: {type(erro).__name__}"
                ) from None
            corpo = resposta.json()
            yield from corpo["data"]
            if not corpo.get("has_more") or not corpo["data"]:
                return
            if corpo.get("object") == "search_result":
                params["page"] = corpo["next_page"]
            else:
                params["starting_after"] = corpo["data"][-1]["id"]

    def buscar(self, email: str) -> FatosStripe | None:
        """Junta todos os clientes com o e-mail. A busca da Stripe ignora maiúsculas; o filtro abaixo confirma."""
        email = normalizar_email(email)
        clientes = [
            c
            for c in self._todos("/v1/customers/search", {"query": _consulta_por_email(email)})
            if normalizar_email(c.get("email") or "") == email
        ]
        if not clientes:
            return None

        ativa: AssinaturaAtiva | None = None
        nome_da_ativa = None
        algum_nome = None
        primeira: date | None = None
        for cliente in clientes:
            algum_nome = algum_nome or cliente.get("name")
            for assinatura in self._todos(
                "/v1/subscriptions",
                {"customer": cliente["id"], "status": "active", "expand[]": "data.latest_invoice"},
            ):
                candidata = AssinaturaAtiva(
                    precos=tuple(item["price"]["id"] for item in assinatura["items"]["data"]),
                    fim_periodo=de_timestamp(_quitado_ate(assinatura)),
                )
                if ativa is None or candidata.fim_periodo > ativa.fim_periodo:
                    ativa, nome_da_ativa = candidata, cliente.get("name")
            for fatura in self._todos("/v1/invoices", {"customer": cliente["id"], "status": "paid"}):
                pago_em = (fatura.get("status_transitions") or {}).get("paid_at") or fatura["created"]
                dia = de_timestamp(pago_em)
                if primeira is None or dia < primeira:
                    primeira = dia
        return FatosStripe(
            nome=nome_da_ativa or algum_nome or None, primeira_fatura_paga=primeira, assinatura_ativa=ativa
        )
