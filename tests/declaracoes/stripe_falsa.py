"""API falsa da Stripe para httpx.MockTransport. Só o que a fonte usa."""

import re
from datetime import datetime, timezone

import httpx

from apyb.declaracoes.stripe_fonte import StripeFonte

PRECO_EFETIVO = "price_efetivo_teste"
PRECO_ESTUDANTE = "price_estudante_teste"


def ts(ano, mes, dia) -> int:
    return int(datetime(ano, mes, dia, 15, 0, tzinfo=timezone.utc).timestamp())


class StripeFalsa:
    def __init__(self, tamanho_pagina=100):
        self.tamanho_pagina = tamanho_pagina
        self.clientes, self.assinaturas, self.faturas = [], [], []
        self.requisicoes: list[httpx.Request] = []

    def cliente(self, id, email, nome=None):
        self.clientes.append({"id": id, "object": "customer", "email": email, "name": nome})

    def assinatura(
        self,
        cliente,
        *,
        status="active",
        preco=PRECO_EFETIVO,
        precos=None,
        fim=None,
        fim_no_item=True,
        fatura_atual_paga=True,
    ):
        fim = ts(2027, 12, 4) if fim is None else fim
        itens = [
            {"id": f"si_{len(self.assinaturas)}_{n}", "price": {"id": p}}
            for n, p in enumerate(precos or (preco,))
        ]
        assinatura = {
            "id": f"sub_{len(self.assinaturas)}",
            "customer": cliente,
            "status": status,
            "items": {"data": itens},
            "latest_invoice": {"id": "in_x", "status": "paid" if fatura_atual_paga else "open"},
        }
        inicio = fim - 365 * 86400
        if fim_no_item:
            for item in itens:
                item["current_period_end"] = fim
                item["current_period_start"] = inicio
        else:
            assinatura["current_period_end"] = fim
            assinatura["current_period_start"] = inicio
        self.assinaturas.append(assinatura)

    def fatura(self, cliente, pago_em, *, status="paid", com_paid_at=True):
        self.faturas.append(
            {
                "id": f"in_{len(self.faturas)}",
                "customer": cliente,
                "status": status,
                "created": pago_em - 3600,
                "status_transitions": {"paid_at": pago_em if com_paid_at else None},
            }
        )

    def _pagina(self, itens, params, busca=False):
        tamanho = min(int(params.get("limit", 10)), self.tamanho_pagina)
        if busca:
            inicio = int(params.get("page") or 0)
        elif "starting_after" in params:
            inicio = [i["id"] for i in itens].index(params["starting_after"]) + 1
        else:
            inicio = 0
        fatia = itens[inicio : inicio + tamanho]
        mais = inicio + tamanho < len(itens)
        corpo = {"object": "search_result" if busca else "list", "data": fatia, "has_more": mais}
        if busca:
            corpo["next_page"] = str(inicio + tamanho) if mais else None
        return corpo

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requisicoes.append(request)
        params = dict(request.url.params)
        caminho = request.url.path
        if caminho == "/v1/customers/search":
            alvo = re.fullmatch(r'email:"(.*)"', params["query"]).group(1).lower()
            itens = [c for c in self.clientes if (c["email"] or "").lower() == alvo]
            return httpx.Response(200, json=self._pagina(itens, params, busca=True))
        if caminho == "/v1/subscriptions":
            itens = [
                s
                for s in self.assinaturas
                if s["customer"] == params["customer"] and s["status"] == params["status"]
            ]
            return httpx.Response(200, json=self._pagina(itens, params))
        if caminho == "/v1/invoices":
            itens = [
                f
                for f in self.faturas
                if f["customer"] == params["customer"] and f["status"] == params["status"]
            ]
            return httpx.Response(200, json=self._pagina(itens, params))
        return httpx.Response(404, json={"error": {"message": f"rota desconhecida: {caminho}"}})

    def fonte(self) -> StripeFonte:
        return StripeFonte("sk_test_falsa", transport=httpx.MockTransport(self))
