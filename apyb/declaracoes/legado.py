"""Base legada mínima, extraída do dump do antigo sistema de associados para a tabela do serviço.

Só o necessário para emitir declarações: nome, categoria e datas, num item por pessoa cuja chave é o
hash do e-mail (o e-mail em si não é gravado). Nada de CPF, telefone, endereço ou usuário do GitHub.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Protocol

from .datas import para_data
from .modelo import normalizar_email

if TYPE_CHECKING:
    from .armazenamento import Registros

# Duas leituras de "primeiro pagamento" convivem no legado:
# - primeiro_pagamento: a consulta documentada no wiki (infraestrutura/backup-associados.md),
#   a transação mais antiga de QUALQUER status (payment_transaction.date);
# - primeiro_pagamento_confirmado: o app legado (Member.get_first_payment), o pagamento mais
#   antigo cuja ÚLTIMA transação está em Paid (3) ou Available (4), pela data do pagamento
#   (payment_payment.date).
# LEGACY_FIRST_PAYMENT escolhe qual vale na emissão.
# u.id só desempata contas duplicadas (ver _mesclar) e não é gravado; o ORDER BY deixa a leitura estável.
CONSULTA_LEGADO = """
SELECT
  u.id,
  u.email,
  u.first_name,
  u.last_name,
  c.name,
  (SELECT MIN(t.date)
     FROM payment_payment p
     JOIN payment_transaction t ON t.payment_id = p.id
    WHERE p.member_id = m.id),
  (SELECT MIN(p.date)
     FROM payment_payment p
     JOIN payment_transaction lt ON lt.id = p.last_transaction_id
    WHERE p.member_id = m.id AND lt.status IN ('3', '4')),
  (SELECT MAX(p.valid_until)
     FROM payment_payment p
     JOIN payment_transaction lt ON lt.id = p.last_transaction_id
    WHERE p.member_id = m.id AND lt.status IN ('3', '4'))
FROM members_member m
JOIN auth_user u ON u.id = m.user_id
LEFT JOIN members_category c ON c.id = m.category_id
ORDER BY u.id
"""


@dataclass(frozen=True)
class RegistroLegado:
    """Uma pessoa na base legada mínima: nome, categoria e as datas que a emissão usa."""

    email: str
    nome: str
    categoria: str | None
    primeiro_pagamento: date | None
    primeiro_pagamento_confirmado: date | None
    ultimo_valid_until: date | None

    def para_item(self, importado_em: datetime) -> dict[str, Any]:
        """Os atributos gravados: sem o e-mail (a chave já é o hash dele) e sem os valores None."""
        item = {
            "nome": self.nome,
            "categoria": self.categoria,
            "primeiro_pagamento": self.primeiro_pagamento,
            "primeiro_pagamento_confirmado": self.primeiro_pagamento_confirmado,
            "ultimo_valid_until": self.ultimo_valid_until,
        }
        item = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in item.items() if v is not None}
        return {**item, "importado_em": importado_em.isoformat()}

    @classmethod
    def de_item(cls, email: str, item: dict[str, Any]) -> "RegistroLegado":
        """O registro a partir do item gravado (que não tem o e-mail)."""

        def dia(chave: str) -> date | None:
            return date.fromisoformat(item[chave]) if item.get(chave) else None

        return cls(
            email=normalizar_email(email),
            nome=item["nome"],
            categoria=item.get("categoria"),
            primeiro_pagamento=dia("primeiro_pagamento"),
            primeiro_pagamento_confirmado=dia("primeiro_pagamento_confirmado"),
            ultimo_valid_until=dia("ultimo_valid_until"),
        )

    def primeira_data(self, semantica: str) -> date | None:
        """semantica: 'any' (consulta do wiki) ou 'confirmed' (Member.get_first_payment)."""
        if semantica == "confirmed":
            return self.primeiro_pagamento_confirmado
        return self.primeiro_pagamento


def _menor(*datas: date | None) -> date | None:
    return min((d for d in datas if d is not None), default=None)


def _maior(*datas: date | None) -> date | None:
    return max((d for d in datas if d is not None), default=None)


def _prioridade(conta: tuple[int, RegistroLegado]) -> tuple[int, date, date, int]:
    """Chave para ordenar contas duplicadas: a primeira dá nome e categoria. Os critérios, em ordem:

    (a) a validade mais recente (None é a mais antiga);
    (b) o primeiro pagamento confirmado mais antigo (None é o mais recente);
    (c) o primeiro pagamento de qualquer status mais antigo (None é o mais recente);
    (d) o menor id da conta (auth_user.id).
    """
    conta_id, registro = conta
    return (
        -(registro.ultimo_valid_until or date.min).toordinal(),
        registro.primeiro_pagamento_confirmado or date.max,
        registro.primeiro_pagamento or date.max,
        conta_id,
    )


def _mesclar(contas: list[tuple[int, RegistroLegado]]) -> RegistroLegado:
    """Contas com o mesmo e-mail normalizado viram uma, com a união das datas.

    Nome e categoria vêm da primeira conta pela _prioridade (a seguinte cobre um nome ou categoria vazios).
    A escolha compara as contas originais, nunca uma já mesclada: o resultado não depende da ordem das linhas.
    """
    registros = [registro for _, registro in sorted(contas, key=_prioridade)]
    return RegistroLegado(
        email=registros[0].email,
        nome=next((r.nome for r in registros if r.nome), ""),
        categoria=next((r.categoria for r in registros if r.categoria), None),
        primeiro_pagamento=_menor(*(r.primeiro_pagamento for r in registros)),
        primeiro_pagamento_confirmado=_menor(*(r.primeiro_pagamento_confirmado for r in registros)),
        ultimo_valid_until=_maior(*(r.ultimo_valid_until for r in registros)),
    )


class ConexaoDbApi(Protocol):
    """Conexão DB-API 2.0 com o banco legado (a do psycopg, no legado:exportar): só o que ler usa."""

    def cursor(self) -> Any: ...


def ler(origem: ConexaoDbApi) -> list[RegistroLegado]:
    """Lê o banco legado restaurado (conexão DB-API): um registro por e-mail normalizado, duplicatas mescladas.

    Quem nunca teve transação fica de fora. A ordem é a da primeira aparição de cada e-mail, pelo id da conta.
    """
    contas: dict[str, list[tuple[int, RegistroLegado]]] = {}
    cursor = origem.cursor()
    cursor.execute(CONSULTA_LEGADO)
    for conta, email, primeiro_nome, sobrenome, categoria, qualquer, confirmado, valido in cursor.fetchall():
        if isinstance(email, bytes) or isinstance(primeiro_nome, bytes) or isinstance(sobrenome, bytes):
            raise ValueError(
                "O banco legado precisa estar em UTF-8: recrie com createdb -E UTF8 -T template0 ..."
            )
        if not email or not email.strip():
            continue
        email = normalizar_email(email)
        nome = " ".join(p.strip() for p in (primeiro_nome or "", sobrenome or "") if p.strip())
        registro = RegistroLegado(
            email=email,
            nome=nome,
            categoria=categoria,
            primeiro_pagamento=para_data(qualquer),
            primeiro_pagamento_confirmado=para_data(confirmado),
            ultimo_valid_until=para_data(valido),
        )
        if registro.primeiro_pagamento is None and registro.primeiro_pagamento_confirmado is None:
            continue
        contas.setdefault(email, []).append((conta, registro))
    return [_mesclar(duplicadas) for duplicadas in contas.values()]


def exportar(origem: ConexaoDbApi, registros: Registros, agora: datetime) -> int:
    """Lê o banco legado e grava a base mínima em `registros` (sobrescreve). Devolve quantas pessoas."""
    return registros.salvar_legado(ler(origem), agora)


class LegadoRegistros:
    """A fonte de legado do serviço: consulta a base mínima gravada nos registros."""

    def __init__(self, registros: Registros) -> None:
        self._registros = registros

    def buscar(self, email: str) -> RegistroLegado | None:
        return self._registros.legado(email)
