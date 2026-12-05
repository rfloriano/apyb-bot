"""Onde declarações e arquivos ficam: interfaces e a implementação em memória (testes)."""

import copy
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any, Protocol

from .legado import RegistroLegado
from .modelo import Ajuste, Declaracao, Status, hash_email, normalizar_email


class Registros(Protocol):
    """Onde ficam declarações, ajustes, limites, a instituição e a base legada (DynamoDB ou memória)."""

    def salvar_declaracao(self, declaracao: Declaracao) -> None: ...
    def por_token(self, token: str) -> Declaracao | None: ...
    def para_retencao(self, vencidas_antes_de: date) -> list[Declaracao]:
        """As declarações com validade antes de `vencidas_antes_de` que ainda não passaram pela retenção."""
        ...

    def declaracoes_por_email(self, email: str) -> list[Declaracao]:
        """As declarações do e-mail (normalizado), da mais antiga à mais nova. Retidas já não têm e-mail.

        É assim que a diretoria encontra uma declaração: não há outro identificador além do token, que é secreto.
        """
        ...

    def pendentes(self) -> list[Declaracao]:
        """As declarações aguardando assinatura, da mais antiga à mais nova."""
        ...

    def ajuste(self, email: str) -> Ajuste | None: ...
    def salvar_ajuste(self, ajuste: Ajuste) -> None: ...
    def remover_ajuste(self, email: str) -> None:
        """Apaga o ajuste do e-mail; sem ajuste, não faz nada."""
        ...

    def consumir_limite(self, chave: str, maximo: int, expira_em: int) -> bool:
        """Conta um uso e diz se ainda cabe em `maximo`.

        A chave precisa conter a janela de tempo (por exemplo o dia): a expiração por `expira_em`
        é só uma limpeza best-effort (o TTL do DynamoDB pode atrasar até 48 h e a memória a ignora).
        """
        ...

    def devolver_limite(self, chave: str) -> None:
        """Desfaz um uso de consumir_limite; nunca abaixo de 0, e numa chave que não existe não faz nada."""
        ...

    def instituicao(self) -> dict[str, Any] | None:
        """O registro da instituição (item `instituicao#apyb`), ou None se ainda não houver."""
        ...

    def salvar_instituicao(self, registro: dict[str, Any]) -> None: ...
    def legado(self, email: str) -> RegistroLegado | None:
        """A pessoa na base legada mínima (item `legado#<hash do e-mail>`, sem o e-mail), ou None."""
        ...

    def salvar_legado(self, registros: Iterable[RegistroLegado], importado_em: datetime) -> int:
        """Grava (sobrescrevendo) um item por pessoa; devolve quantas. Quem sumiu do dump não é apagado."""
        ...

    def remover_legado(self, email: str) -> bool:
        """Apaga o item `legado#<hash do e-mail>` e diz se havia algo para apagar.

        Uma nova exportação grava a pessoa de novo se ela ainda estiver no dump.
        """
        ...


class Arquivos(Protocol):
    """Onde ficam os PDFs e as evidências dos ajustes (S3 ou memória)."""

    def salvar(self, chave: str, dados: bytes, tipo: str = "application/pdf") -> None: ...
    def ler(self, chave: str) -> bytes | None: ...
    def apagar(self, chave: str) -> None: ...
    def url_temporaria(self, chave: str, segundos: int, nome_download: str) -> str:
        """Link de download que vale por `segundos` e baixa o arquivo como `nome_download`."""
        ...


def em_ordem(declaracoes: Iterable[Declaracao]) -> list[Declaracao]:
    """Da mais antiga à mais nova; o token só desempata (duas no mesmo microssegundo)."""
    return sorted(declaracoes, key=lambda d: (d.emitida_em, d.token))


class RegistrosMemoria:
    """Guarda dicionários, como o DynamoDB, para os testes pegarem erros de serialização."""

    def __init__(self) -> None:
        self.itens: dict[str, dict[str, Any]] = {}

    def salvar_declaracao(self, declaracao: Declaracao) -> None:
        self.itens[f"declaracao#{declaracao.token}"] = copy.deepcopy(declaracao.para_dict())

    def _declaracoes(self) -> list[Declaracao]:
        return [
            Declaracao.de_dict(copy.deepcopy(v)) for k, v in self.itens.items() if k.startswith("declaracao#")
        ]

    def por_token(self, token: str) -> Declaracao | None:
        item = self.itens.get(f"declaracao#{token}")
        return Declaracao.de_dict(copy.deepcopy(item)) if item else None

    def para_retencao(self, vencidas_antes_de: date) -> list[Declaracao]:
        return [d for d in self._declaracoes() if d.valida_ate < vencidas_antes_de and d.retida_em is None]

    def declaracoes_por_email(self, email: str) -> list[Declaracao]:
        email = normalizar_email(email)
        return em_ordem(d for d in self._declaracoes() if d.email == email)

    def pendentes(self) -> list[Declaracao]:
        return em_ordem(d for d in self._declaracoes() if d.status == Status.AGUARDANDO_ASSINATURA)

    def ajuste(self, email: str) -> Ajuste | None:
        item = self.itens.get(f"ajuste#{hash_email(email)}")
        return Ajuste.de_dict(item) if item else None

    def salvar_ajuste(self, ajuste: Ajuste) -> None:
        self.itens[f"ajuste#{hash_email(ajuste.email)}"] = ajuste.para_dict()

    def remover_ajuste(self, email: str) -> None:
        self.itens.pop(f"ajuste#{hash_email(email)}", None)

    def consumir_limite(self, chave: str, maximo: int, expira_em: int) -> bool:
        item = self.itens.setdefault(f"limite#{chave}", {"n": 0, "expira_em": expira_em})
        item["n"] += 1
        return item["n"] <= maximo

    def devolver_limite(self, chave: str) -> None:
        item = self.itens.get(f"limite#{chave}")
        if item is not None:
            item["n"] = max(0, item["n"] - 1)

    def instituicao(self) -> dict[str, Any] | None:
        item = self.itens.get("instituicao#apyb")
        return copy.deepcopy(item) if item else None

    def salvar_instituicao(self, registro: dict[str, Any]) -> None:
        self.itens["instituicao#apyb"] = copy.deepcopy(registro)

    def legado(self, email: str) -> RegistroLegado | None:
        item = self.itens.get(f"legado#{hash_email(email)}")
        return RegistroLegado.de_item(email, item) if item else None

    def salvar_legado(self, registros: Iterable[RegistroLegado], importado_em: datetime) -> int:
        total = 0
        for registro in registros:
            self.itens[f"legado#{hash_email(registro.email)}"] = registro.para_item(importado_em)
            total += 1
        return total

    def remover_legado(self, email: str) -> bool:
        return self.itens.pop(f"legado#{hash_email(email)}", None) is not None


class ArquivosMemoria:
    """Os arquivos em memória (testes), com o tipo de conteúdo de cada um."""

    def __init__(self) -> None:
        self.objetos: dict[str, tuple[bytes, str]] = {}

    def salvar(self, chave: str, dados: bytes, tipo: str = "application/pdf") -> None:
        self.objetos[chave] = (bytes(dados), tipo)

    def ler(self, chave: str) -> bytes | None:
        objeto = self.objetos.get(chave)
        return objeto[0] if objeto else None

    def apagar(self, chave: str) -> None:
        self.objetos.pop(chave, None)

    def url_temporaria(self, chave: str, segundos: int, nome_download: str) -> str:
        return f"https://arquivos.invalid/{chave}?expira={segundos}&nome={nome_download}"
