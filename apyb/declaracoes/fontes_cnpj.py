"""Cadastro do CNPJ em fontes públicas (derivadas dos dados abertos da Receita) e grafia pelo ViaCEP.

Nenhuma delas é API oficial da Receita; os dados abertos saem mais ou menos uma vez por mês, então
uma mudança real pode levar semanas para aparecer.
"""

import logging
import unicodedata
from dataclasses import dataclass
from typing import Any

import httpx

from .modelo import Endereco

log = logging.getLogger(__name__)

BRASILAPI = "https://brasilapi.com.br/api/cnpj/v1/{cnpj}"
CNPJWS = "https://publica.cnpj.ws/cnpj/{cnpj}"
VIACEP = "https://viacep.com.br/ws/{cep}/json/"
PALAVRAS_MINUSCULAS = {"DE", "DA", "DO", "DAS", "DOS", "E"}


class FonteIndisponivel(Exception):
    """A fonte não respondeu, ou respondeu sem os dados necessários."""


@dataclass(frozen=True)
class DadosCnpj:
    """Como a fonte devolve, normalizado: maiúsculas sem acento, CEP só com dígitos."""

    fonte: str
    razao_social: str
    situacao: str
    tipo_logradouro: str
    logradouro: str
    numero: str
    bairro: str
    municipio: str
    uf: str
    cep: str


def normalizar(texto: str | None) -> str:
    """Sem acento, maiúsculas e espaços simples: para comparar sem ligar para a grafia."""
    sem_acento = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(sem_acento.upper().split())


def titulo(texto: str) -> str:
    """Em título, com de/da/do/das/dos/e em minúsculas: para a grafia da Receita, toda em maiúsculas."""
    palavras = normalizar(texto).split()
    return " ".join(
        p.lower() if i and p in PALAVRAS_MINUSCULAS else p.capitalize() for i, p in enumerate(palavras)
    )


def _digitos(texto: object) -> str:
    return "".join(c for c in str(texto or "") if c.isdigit())


def _exigir(campos: dict[str, Any]) -> None:
    faltando = [nome for nome, valor in campos.items() if not str(valor or "").strip()]
    if faltando:
        raise FonteIndisponivel(f"resposta sem {', '.join(faltando)}")


def _montar(fonte: str, campos: dict[str, Any], tipo_logradouro: str | None) -> DadosCnpj:
    _exigir(campos)
    cep = _digitos(campos["cep"])
    if len(cep) != 8:
        raise FonteIndisponivel(f"CEP inválido: {campos['cep']!r}")
    return DadosCnpj(
        fonte=fonte,
        razao_social=normalizar(campos["razao_social"]),
        situacao=normalizar(campos["situacao"]),
        tipo_logradouro=normalizar(tipo_logradouro),
        logradouro=normalizar(campos["logradouro"]),
        numero=str(campos["numero"]).strip(),
        bairro=normalizar(campos["bairro"]),
        municipio=normalizar(campos["municipio"]),
        uf=normalizar(campos["uf"]),
        cep=cep,
    )


def _de_brasilapi(d: dict[str, Any]) -> DadosCnpj:
    campos = {
        "razao_social": d.get("razao_social"),
        "situacao": d.get("descricao_situacao_cadastral"),
        "logradouro": d.get("logradouro"),
        "numero": d.get("numero"),
        "bairro": d.get("bairro"),
        "municipio": d.get("municipio"),
        "uf": d.get("uf"),
        "cep": d.get("cep"),
    }
    return _montar("brasilapi", campos, d.get("descricao_tipo_de_logradouro"))


def _de_cnpjws(d: dict[str, Any]) -> DadosCnpj:
    e = d.get("estabelecimento") or {}
    campos = {
        "razao_social": d.get("razao_social"),
        "situacao": e.get("situacao_cadastral"),
        "logradouro": e.get("logradouro"),
        "numero": e.get("numero"),
        "bairro": e.get("bairro"),
        "municipio": (e.get("cidade") or {}).get("nome"),
        "uf": (e.get("estado") or {}).get("sigla"),
        "cep": e.get("cep"),
    }
    return _montar("cnpjws", campos, e.get("tipo_logradouro"))


class FontesCnpj:
    """As fontes públicas do cadastro do CNPJ (BrasilAPI e CNPJ.ws) e o ViaCEP."""

    def __init__(self, transport: httpx.BaseTransport | None = None, timeout: float = 10.0) -> None:
        self._transport = transport
        self._timeout = timeout

    def _json(self, url: str, timeout: float | None) -> dict[str, Any]:
        try:
            with httpx.Client(
                timeout=timeout or self._timeout,
                transport=self._transport,
                headers={"User-Agent": "apyb-bot"},
            ) as cliente:
                resposta = cliente.get(url)
        except httpx.HTTPError as erro:
            raise FonteIndisponivel(f"{type(erro).__name__}: {erro}") from erro
        if resposta.status_code != 200:
            raise FonteIndisponivel(f"HTTP {resposta.status_code}")
        try:
            corpo = resposta.json()
        except ValueError as erro:
            raise FonteIndisponivel("resposta não é JSON") from erro
        if not isinstance(corpo, dict):
            raise FonteIndisponivel("resposta não é um objeto JSON")
        return corpo

    def consultar(self, cnpj: str, timeout: float | None = None) -> DadosCnpj:
        """BrasilAPI; se falhar, CNPJ.ws. Levanta FonteIndisponivel se as duas falharem."""
        cnpj = _digitos(cnpj)
        erros = []
        for nome, url, converter in (("brasilapi", BRASILAPI, _de_brasilapi), ("cnpjws", CNPJWS, _de_cnpjws)):
            try:
                return converter(self._json(url.format(cnpj=cnpj), timeout))
            except FonteIndisponivel as erro:
                log.warning("fonte do cadastro do CNPJ falhou fonte=%s erro=%s", nome, erro)
                erros.append(f"{nome}: {erro}")
        raise FonteIndisponivel("; ".join(erros))

    def viacep(self, cep: str, timeout: float | None = None) -> dict[str, Any] | None:
        """O endereço do CEP, ou None se o CEP não existir. Levanta FonteIndisponivel se o ViaCEP falhar."""
        dados = self._json(VIACEP.format(cep=_digitos(cep)), timeout)
        return None if dados.get("erro") else dados


def formatar_endereco(dados: DadosCnpj, viacep: dict[str, Any] | None) -> Endereco:
    """Grafia do ViaCEP quando o CEP é do mesmo logradouro; senão, a da Receita em título (com aviso)."""
    logradouro_receita = " ".join(p for p in (dados.tipo_logradouro, dados.logradouro) if p)
    if viacep and normalizar(viacep.get("logradouro")) == logradouro_receita:
        bairro = (
            viacep["bairro"] if normalizar(viacep.get("bairro")) == dados.bairro else titulo(dados.bairro)
        )
        municipio = (
            viacep["localidade"]
            if normalizar(viacep.get("localidade")) == dados.municipio
            else titulo(dados.municipio)
        )
        return Endereco(
            logradouro=viacep["logradouro"],
            numero=dados.numero,
            bairro=bairro,
            municipio=municipio,
            uf=dados.uf,
            cep=dados.cep,
        )
    log.warning("grafia do ViaCEP indisponível ou de outro logradouro; usando a da Receita em título")
    return Endereco(
        logradouro=titulo(logradouro_receita),
        numero=dados.numero,
        bairro=titulo(dados.bairro),
        municipio=titulo(dados.municipio),
        uf=dados.uf,
        cep=dados.cep,
    )
