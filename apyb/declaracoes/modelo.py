"""Tipos do domínio das declarações de associação."""

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from .datas import FUSO


def normalizar_email(email: str) -> str:
    """Sem espaços nas pontas e em minúsculas: a forma usada em chaves e comparações."""
    return email.strip().lower()


def hash_email(email: str) -> str:
    """SHA-256 do e-mail normalizado: identifica a pessoa em chaves e logs sem expor o e-mail."""
    return hashlib.sha256(normalizar_email(email).encode()).hexdigest()


class Status(StrEnum):
    AGUARDANDO_ASSINATURA = "aguardando_assinatura"
    EMITIDA = "emitida"
    REVOGADA = "revogada"


@dataclass(frozen=True)
class Associacao:
    """O que a emissão precisa saber de uma pessoa com associação ativa."""

    email: str
    nome: str
    categoria: str
    desde: date
    valida_ate: date


@dataclass(frozen=True)
class Endereco:
    """Endereço da instituição, como sai na declaração."""

    logradouro: str
    numero: str
    bairro: str
    municipio: str
    uf: str
    cep: str  # só os 8 dígitos
    complemento: str = ""

    def __post_init__(self) -> None:
        if not (len(self.cep) == 8 and self.cep.isascii() and self.cep.isdigit()):
            raise ValueError("CEP deve ter exatamente 8 dígitos")

    def linha(self) -> str:
        """O endereço numa linha só, com o CEP no formato 00.000-000."""
        cep = f"{self.cep[:2]}.{self.cep[2:5]}-{self.cep[5:]}"
        partes = [f"{self.logradouro}, {self.numero}"]
        if self.complemento:
            partes.append(self.complemento)
        partes.append(self.bairro)
        return f"{', '.join(partes)} - {self.municipio} - {self.uf}, CEP {cep}"


@dataclass(frozen=True)
class Instituicao:
    """Os dados da instituição que vão na declaração: razão social, CNPJ, endereço e presidência."""

    razao_social: str
    cnpj: str
    endereco: Endereco
    presidente: str
    cargo: str
    site: str
    contato: str
    consultado_em: str | None = None

    def instantaneo(self) -> dict[str, str]:
        """O que fica gravado em cada declaração, para explicá-la depois de uma mudança."""
        dados = {"endereco": self.endereco.linha(), "presidente": self.presidente, "cargo": self.cargo}
        if self.consultado_em:
            dados["consultado_em"] = self.consultado_em
        return dados


def _momento(valor: str | None) -> datetime | None:
    return datetime.fromisoformat(valor) if valor else None


def _iso(valor: datetime | None) -> str | None:
    return valor.isoformat() if valor else None


@dataclass(frozen=True)
class Declaracao:
    """Uma declaração como fica gravada; o token, secreto, é a chave e vai no QR code."""

    token: str
    email: str | None
    nome: str | None
    categoria: str
    desde: date
    valida_ate: date
    emitida_em: datetime
    status: Status
    instituicao: dict[str, Any] = field(default_factory=dict)
    sha256: str | None = None
    revogada_em: datetime | None = None
    motivo_revogacao: str | None = None
    retida_em: datetime | None = None
    revogada_por: str | None = None  # identidade AWS de quem revogou (mais o --autor, se houver)

    @property
    def pdf_chave(self) -> str:
        """PDF assinado, o que a pessoa recebe."""
        return f"pdf/{self.token}.pdf"

    @property
    def original_chave(self) -> str:
        """PDF ainda sem assinatura (caminho manual)."""
        return f"pdf/{self.token}.original.pdf"

    @property
    def nome_pdf(self) -> str:
        """Nome do anexo e do download: declaracao-apyb-<data de emissão em São Paulo>.pdf"""
        return f"declaracao-apyb-{self.emitida_em.astimezone(FUSO).date().isoformat()}.pdf"

    def situacao(self, hoje: date) -> str:
        """revogada, aguardando_assinatura, vencida (validade antes de `hoje`) ou emitida."""
        if self.status == Status.REVOGADA:
            return "revogada"
        if self.status == Status.AGUARDANDO_ASSINATURA:
            return "aguardando_assinatura"
        return "vencida" if hoje > self.valida_ate else "emitida"

    def publico(self, hoje: date) -> dict[str, Any]:
        """O que a página de verificação mostra. Nunca o status atual da associação."""
        return {
            "nome": self.nome,
            "categoria": self.categoria,
            "desde": self.desde.isoformat(),
            "valida_ate": self.valida_ate.isoformat(),
            "emitida_em": self.emitida_em.astimezone(FUSO).date().isoformat(),
            "situacao": self.situacao(hoje),
            "revogada_em": self.revogada_em.astimezone(FUSO).date().isoformat() if self.revogada_em else None,
            "pdf_disponivel": self.status == Status.EMITIDA and self.retida_em is None,
        }

    def para_dict(self) -> dict[str, Any]:
        """Só texto e sem nulos: o DynamoDB não indexa atributo nulo."""
        bruto = {
            "token": self.token,
            "email": self.email,
            "nome": self.nome,
            "categoria": self.categoria,
            "desde": self.desde.isoformat(),
            "valida_ate": self.valida_ate.isoformat(),
            "emitida_em": self.emitida_em.isoformat(),
            "status": str(self.status),
            "instituicao": dict(self.instituicao),
            "sha256": self.sha256,
            "revogada_em": _iso(self.revogada_em),
            "motivo_revogacao": self.motivo_revogacao,
            "retida_em": _iso(self.retida_em),
            "revogada_por": self.revogada_por,
        }
        return {chave: valor for chave, valor in bruto.items() if valor is not None}

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> "Declaracao":
        """Ignora atributos que não existem mais (o `codigo` dos itens gravados antes)."""
        return cls(
            token=dados["token"],
            email=dados.get("email"),
            nome=dados.get("nome"),
            categoria=dados["categoria"],
            desde=date.fromisoformat(dados["desde"]),
            valida_ate=date.fromisoformat(dados["valida_ate"]),
            emitida_em=datetime.fromisoformat(dados["emitida_em"]),
            status=Status(dados["status"]),
            instituicao=dict(dados.get("instituicao") or {}),
            sha256=dados.get("sha256"),
            revogada_em=_momento(dados.get("revogada_em")),
            motivo_revogacao=dados.get("motivo_revogacao"),
            retida_em=_momento(dados.get("retida_em")),
            revogada_por=dados.get("revogada_por"),
        )


@dataclass(frozen=True)
class Ajuste:
    """Correção manual da data de entrada, feita pela diretoria com evidência."""

    email: str
    desde: date
    autor: str
    feito_em: datetime
    evidencia: str  # chave do arquivo no bucket
    motivo: str = ""
    anteriores: tuple[
        dict[str, Any], ...
    ] = ()  # ajustes substituídos por este, do mais antigo ao mais recente

    def para_dict(self) -> dict[str, Any]:
        return {
            "anteriores": [dict(a) for a in self.anteriores],
            "email": self.email,
            "desde": self.desde.isoformat(),
            "autor": self.autor,
            "feito_em": self.feito_em.isoformat(),
            "evidencia": self.evidencia,
            "motivo": self.motivo,
        }

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> "Ajuste":
        return cls(
            email=dados["email"],
            desde=date.fromisoformat(dados["desde"]),
            autor=dados["autor"],
            feito_em=datetime.fromisoformat(dados["feito_em"]),
            evidencia=dados["evidencia"],
            motivo=dados.get("motivo", ""),
            anteriores=tuple(dict(a) for a in dados.get("anteriores", ())),
        )
