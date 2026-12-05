"""Dados institucionais das declarações.

O endereço fica num registro próprio (instituicao#apyb), com histórico; presidência, CNPJ, site e
contato vêm da configuração. Toda semana (e na emissão, se a última consulta tiver mais de 7 dias)
o endereço é conferido no cadastro do CNPJ. Uma mudança fica pendente até a diretoria aprovar, a
menos que ENDERECO_AUTO_APLICAR esteja ligado; um endereço definido à mão nunca é trocado sozinho.
"""

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from .armazenamento import Registros
from .config import Config
from .entrega import Carteiro, mensagem_aviso
from .fontes_cnpj import FonteIndisponivel, FontesCnpj, formatar_endereco, normalizar
from .modelo import Endereco, Instituicao

log = logging.getLogger(__name__)

HISTORICO_MAXIMO = 50
VALIDADE_DA_CONSULTA = timedelta(days=7)
TIMEOUT_NA_EMISSAO = 3.0
FALHAS_PARA_ALERTA = 3
CAMPOS_DO_ENDERECO = ("logradouro", "numero", "bairro", "municipio", "uf", "cep")


class InstituicaoNaoConfigurada(Exception):
    """O endereço da instituição falta, está incompleto ou é inválido: a declaração não sai."""


class SituacaoCadastralIrregular(Exception):
    """O CNPJ não está ATIVO no cadastro: a emissão fica suspensa."""


class SemEnderecoPendente(Exception):
    pass


@dataclass(frozen=True)
class Sincronizacao:
    """O resultado de uma conferência do endereço no cadastro do CNPJ."""

    resultado: str  # igual | aplicado | pendente | divergente_do_manual | falha; na simulação: igual | diferente | falha
    em_uso: Endereco | None  # antes da sincronização
    encontrado: Endereco | None
    fonte: str | None
    detalhe: str = ""
    situacao: str | None = None  # situação cadastral informada pela fonte


def _como_dict(endereco: Endereco) -> dict[str, Any]:
    dados = asdict(endereco)
    dados.pop("complemento")
    return dados


def _endereco(dados: dict[str, Any] | None, complemento: str = "") -> Endereco | None:
    """Endereco a partir do registro, só com os campos conhecidos; registro incompleto é erro claro."""
    if not dados:
        return None
    faltando = [c for c in CAMPOS_DO_ENDERECO if not str(dados.get(c) or "").strip()]
    if faltando:
        raise InstituicaoNaoConfigurada(
            f"Endereço da instituição incompleto (falta {', '.join(faltando)}): "
            "rode apyb-bot instituicao:atualizar-endereco"
        )
    try:
        return Endereco(**{c: str(dados[c]) for c in CAMPOS_DO_ENDERECO}, complemento=complemento)
    except ValueError as erro:
        raise InstituicaoNaoConfigurada(f"Endereço da instituição inválido: {erro}") from erro


def _efetivo(registro: dict[str, Any]) -> dict[str, Any] | None:
    """O endereço como sai no PDF (com o complemento manual), para histórico e avisos."""
    if not registro.get("endereco"):
        return None
    return {**registro["endereco"], "complemento": registro.get("complemento_manual", "")}


def _talvez_endereco(dados: dict[str, Any] | None) -> Endereco | None:
    """Para relatórios: um registro inválido vira None em vez de erro."""
    try:
        return _endereco(dados)
    except InstituicaoNaoConfigurada:
        return None


def _chave(dados: dict[str, Any]) -> list[str]:
    return [normalizar(dados.get(c)) for c in CAMPOS_DO_ENDERECO]


def _como_texto(valor: dict[str, Any] | str | None) -> str:
    if isinstance(valor, dict):
        try:
            endereco = _endereco(valor, valor.get("complemento", ""))
            # Os endereços gravados (em uso, pendente, histórico) nunca são um dicionário vazio.
            assert endereco is not None
            return endereco.linha()
        except InstituicaoNaoConfigurada as erro:
            return f"(inválido: {erro})"
    return str(valor) if valor else "-"


class CadastroInstituicao:
    """O endereço da instituição, com histórico: leitura na emissão, alterações e sincronização."""

    def __init__(
        self,
        registros: Registros,
        carteiro: Carteiro,
        config: Config,
        agora: Callable[[], datetime],
        fontes: FontesCnpj | None = None,
    ) -> None:
        self._registros = registros
        self._carteiro = carteiro
        self._config = config
        self._agora = agora
        self._fontes = fontes

    def registro(self) -> dict[str, Any]:
        """O registro gravado ou, se ainda não houver, um vazio (sem endereço)."""
        return self._registros.instituicao() or {"complemento_manual": "", "historico": []}

    # Leitura -------------------------------------------------------------------

    def _consulta_vencida(self) -> bool:
        consultado_em = self.registro().get("consultado_em")
        return (
            not consultado_em or self._agora() - datetime.fromisoformat(consultado_em) > VALIDADE_DA_CONSULTA
        )

    def atual(self) -> Instituicao:
        """A instituição para a declaração; antes, reconfere o endereço se a consulta passou de 7 dias."""
        if self._fontes is not None and self._consulta_vencida():
            try:
                self.sincronizar(timeout=TIMEOUT_NA_EMISSAO)
            except Exception:
                log.warning(
                    "conferência do endereço na emissão falhou; seguindo com o último conhecido",
                    exc_info=True,
                )
        registro = self._registros.instituicao()
        if not registro or not registro.get("endereco"):
            raise InstituicaoNaoConfigurada(
                "Endereço da instituição não configurado: rode apyb-bot instituicao:atualizar-endereco"
            )
        situacao = registro.get("situacao_cadastral")
        if situacao and situacao != "ATIVA":
            raise SituacaoCadastralIrregular(f"A situação cadastral do CNPJ é {situacao}; emissão suspensa")
        endereco = _endereco(registro["endereco"], registro.get("complemento_manual", ""))
        assert endereco is not None  # o registro tem endereço: conferido acima
        c = self._config
        return Instituicao(
            razao_social=c.razao_social,
            cnpj=c.cnpj,
            endereco=endereco,
            presidente=c.presidente_nome,
            cargo=c.presidente_cargo,
            site=c.site,
            contato=c.contato,
            consultado_em=registro.get("consultado_em"),
        )

    # Alterações feitas por pessoas ------------------------------------------------

    def atualizar_endereco(self, endereco: Endereco, autor: str, motivo: str) -> dict[str, Any]:
        """Sem complemento no argumento, o complemento manual em uso é mantido (e aparece no aviso)."""
        registro = self.registro()
        antes = _efetivo(registro)
        registro.update(
            endereco=_como_dict(endereco),
            fonte="manual",
            manual=True,
            atualizado_em=self._agora().isoformat(),
        )
        registro.pop("pendente", None)
        registro.pop("divergencia_notificada", None)
        if endereco.complemento:
            registro["complemento_manual"] = endereco.complemento
        self._anotar(registro, "atualizar-endereco", autor, antes, _efetivo(registro), motivo)
        return registro

    def definir_complemento(self, complemento: str, autor: str) -> dict[str, Any]:
        """Troca o complemento manual (vazio o remove), com histórico e aviso à diretoria."""
        registro = self.registro()
        antes = registro.get("complemento_manual", "")
        registro["complemento_manual"] = complemento.strip()
        registro["atualizado_em"] = self._agora().isoformat()
        self._anotar(registro, "complemento", autor, antes, complemento.strip(), "")
        return registro

    def aprovar_endereco(self, autor: str) -> dict[str, Any]:
        """Aplica o endereço pendente do cadastro do CNPJ; SemEnderecoPendente se não houver."""
        registro = self.registro()
        pendente = registro.pop("pendente", None)
        if not pendente:
            raise SemEnderecoPendente("Não há endereço pendente de aprovação.")
        antes = _efetivo(registro)
        registro.update(
            endereco=pendente["endereco"],
            fonte=pendente["fonte"],
            manual=False,
            atualizado_em=self._agora().isoformat(),
        )
        self._anotar(
            registro,
            "aprovar-endereco",
            autor,
            antes,
            _efetivo(registro),
            f"cadastro do CNPJ ({pendente['fonte']})",
        )
        return registro

    def conferir_cep(self, endereco: Endereco) -> list[str]:
        """Problemas ao conferir um endereço digitado no ViaCEP. Lista vazia: confere."""
        if self._fontes is None:
            return ["sem acesso ao ViaCEP para conferir o CEP"]
        try:
            viacep = self._fontes.viacep(endereco.cep)
        except FonteIndisponivel as erro:
            return [f"não foi possível consultar o ViaCEP ({erro})"]
        if viacep is None:
            return [f"o CEP {endereco.cep} não existe no ViaCEP"]
        problemas = []
        if normalizar(viacep.get("logradouro")) != normalizar(endereco.logradouro):
            problemas.append(
                f'o ViaCEP diz que o CEP {endereco.cep} é de "{viacep.get("logradouro")}", '
                f'não de "{endereco.logradouro}"'
            )
        if (normalizar(viacep.get("localidade")), normalizar(viacep.get("uf"))) != (
            normalizar(endereco.municipio),
            normalizar(endereco.uf),
        ):
            problemas.append(
                f"o ViaCEP diz que o CEP {endereco.cep} fica em {viacep.get('localidade')}/{viacep.get('uf')}"
            )
        return problemas

    # Sincronização com o cadastro do CNPJ ---------------------------------------------

    def sincronizar(
        self,
        aplicar: bool = False,
        timeout: float | None = None,
        autor: str | None = None,
        simular: bool = False,
    ) -> Sincronizacao:
        """Confere o endereço no cadastro do CNPJ (evento semanal, emissão e instituicao:sincronizar).

        `simular` só compara: não grava nada (nem a consulta, nem pendência, nem falha), não manda e-mail
        e não aplica, nem com ENDERECO_AUTO_APLICAR. O resultado é igual, diferente ou falha.
        """
        if self._fontes is None:
            raise RuntimeError("Fontes do cadastro do CNPJ não configuradas")
        if aplicar and simular:
            raise ValueError("aplicar e simular são excludentes")
        registro = self.registro()
        em_uso = registro.get("endereco")
        try:
            dados = self._fontes.consultar(self._config.cnpj, timeout)
        except FonteIndisponivel as erro:
            if simular:
                return Sincronizacao("falha", _talvez_endereco(em_uso), None, None, str(erro))
            return self._falhou(registro, str(erro))
        try:
            viacep = self._fontes.viacep(dados.cep, timeout)
        except FonteIndisponivel as erro:
            log.warning("ViaCEP indisponível (%s)", erro)
            viacep = None
        encontrado = _como_dict(formatar_endereco(dados, viacep))

        def resultado(nome: str) -> Sincronizacao:
            return Sincronizacao(
                nome, _talvez_endereco(em_uso), _endereco(encontrado), dados.fonte, situacao=dados.situacao
            )

        igual = bool(em_uso and _chave(em_uso) == _chave(encontrado))
        if simular:
            return resultado("igual" if igual else "diferente")

        situacao_anterior = registro.get("situacao_cadastral")
        registro.update(
            consultado_em=self._agora().isoformat(),
            situacao_cadastral=dados.situacao,
            falhas_seguidas=0,
            alerta_de_falha_enviado=False,
        )
        if dados.situacao != "ATIVA" and dados.situacao != situacao_anterior:
            self._avisar(
                "URGENTE: o CNPJ da APyB não está ATIVO",
                f"A fonte {dados.fonte} informa a situação cadastral {dados.situacao}.\n"
                "A emissão de declarações está suspensa até a situação voltar a ATIVA.",
            )

        if igual:
            registro.pop("pendente", None)
            self._registros.salvar_instituicao(registro)
            return resultado("igual")

        if not em_uso or aplicar or (self._config.endereco_auto_aplicar and not registro.get("manual")):
            antes = _efetivo(registro)
            registro.update(
                endereco=encontrado, fonte=dados.fonte, manual=False, atualizado_em=self._agora().isoformat()
            )
            registro.pop("pendente", None)
            registro.pop("divergencia_notificada", None)
            motivo = "instituicao:sincronizar --aplicar" if aplicar else "aplicado automaticamente"
            self._anotar(
                registro,
                "sincronizar",
                autor or f"cadastro do CNPJ ({dados.fonte})",
                antes,
                _efetivo(registro),
                motivo,
            )
            return resultado("aplicado")

        texto = (
            f"Em uso: {_como_texto(em_uso)}\n"
            f"No cadastro do CNPJ ({dados.fonte}): {_como_texto(encontrado)}\n"
            f"Complemento manual: {registro.get('complemento_manual') or '-'}"
        )
        if registro.get("manual"):
            if registro.get("divergencia_notificada") != _chave(encontrado):
                registro["divergencia_notificada"] = _chave(encontrado)
                self._avisar(
                    "o cadastro do CNPJ diverge do endereço definido à mão",
                    texto + "\n\nO endereço definido à mão continua em uso. "
                    "Se o cadastro estiver certo: apyb-bot instituicao:sincronizar --aplicar",
                )
            self._registros.salvar_instituicao(registro)
            return resultado("divergente_do_manual")

        if (registro.get("pendente") or {}).get("endereco") != encontrado:
            self._avisar(
                "endereço novo no cadastro do CNPJ, aguardando aprovação",
                texto + "\n\nAs declarações continuam com o endereço em uso até a aprovação. "
                "Revise também o complemento.\nPara aprovar: apyb-bot instituicao:aprovar-endereco",
            )
        registro["pendente"] = {
            "endereco": encontrado,
            "fonte": dados.fonte,
            "consultado_em": registro["consultado_em"],
        }
        self._registros.salvar_instituicao(registro)
        return resultado("pendente")

    def _falhou(self, registro: dict[str, Any], erro: str) -> Sincronizacao:
        falhas = int(registro.get("falhas_seguidas", 0)) + 1
        registro["falhas_seguidas"] = falhas
        log.warning("cadastro do CNPJ indisponível falhas_seguidas=%d", falhas)
        if falhas >= FALHAS_PARA_ALERTA and not registro.get("alerta_de_falha_enviado"):
            registro["alerta_de_falha_enviado"] = True
            self._avisar(
                "as fontes do cadastro do CNPJ estão fora do ar",
                f"{falhas} consultas seguidas falharam. Último erro: {erro}\n"
                "As declarações continuam com o último endereço conhecido. Se precisar, corrija à mão com "
                "apyb-bot instituicao:atualizar-endereco.",
            )
        self._registros.salvar_instituicao(registro)
        return Sincronizacao("falha", _talvez_endereco(registro.get("endereco")), None, None, erro)

    # Registro e avisos ---------------------------------------------------------------

    def _avisar(self, assunto: str, texto: str) -> None:
        """A alteração já foi gravada; uma falha no e-mail não a desfaz.

        A linha começa com "falha ao" para o alarme do template.yaml pegar um aviso perdido (o URGENTE, por exemplo).
        """
        try:
            self._carteiro.enviar(mensagem_aviso(self._config.diretoria_email, assunto, texto))
        except Exception as erro:
            log.error("falha ao avisar a diretoria (%s): %s", type(erro).__name__, assunto)

    def _anotar(
        self,
        registro: dict[str, Any],
        acao: str,
        autor: str,
        antes: dict[str, Any] | str | None,
        depois: dict[str, Any] | str | None,
        motivo: str,
    ) -> None:
        entrada = {
            "quando": self._agora().isoformat(),
            "acao": acao,
            "autor": autor,
            "antes": antes or "",
            "depois": depois,
            "motivo": motivo,
        }
        registro["historico"] = (registro.get("historico", []) + [entrada])[-HISTORICO_MAXIMO:]
        self._registros.salvar_instituicao(registro)
        self._avisar(
            f"instituição: {acao}",
            f"Ação: {acao}\nAutor: {autor}\nAntes: {_como_texto(antes)}\nDepois: {_como_texto(depois)}\n"
            f"Motivo: {motivo or '-'}\n\nConfira com: apyb-bot instituicao:mostrar",
        )

    def descrever(self) -> str:
        """O relatório do instituicao:mostrar: endereço em uso, pendência e histórico recente."""
        registro = self.registro()
        if registro.get("endereco"):
            linhas = [f"Endereço em uso: {_como_texto(_efetivo(registro))}"]
        else:
            linhas = ["Endereço em uso: (não configurado)"]
        pendente = registro.get("pendente")
        linhas += [
            f"Complemento manual: {registro.get('complemento_manual') or '-'}",
            f"Definido à mão: {'sim' if registro.get('manual') else 'não'}",
            f"Fonte: {registro.get('fonte', '-')}",
            f"Situação cadastral: {registro.get('situacao_cadastral', '-')}",
            f"Consultado em: {registro.get('consultado_em', '-')}",
            f"Atualizado em: {registro.get('atualizado_em', '-')}",
            f"Falhas seguidas na consulta: {registro.get('falhas_seguidas', 0)}",
        ]
        if pendente:
            linhas.append(
                f"Pendente de aprovação: {_como_texto(pendente['endereco'])} "
                f"(fonte {pendente['fonte']}, consultado em {pendente['consultado_em']})"
            )
        linhas.append("Histórico recente:")
        for h in registro.get("historico", [])[-10:]:
            motivo = f" ({h['motivo']})" if h.get("motivo") else ""
            linhas.append(
                f"  {h['quando']} {h['acao']} por {h['autor']}: {_como_texto(h['antes'])} -> "
                f"{_como_texto(h['depois'])}{motivo}"
            )
        return "\n".join(linhas)
