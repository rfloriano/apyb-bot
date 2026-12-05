"""O fluxo das declarações: pedido, emissão, publicação, verificação, revogação, ajuste e retenção."""

import hashlib
import ipaddress
import logging
import mimetypes
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from .armazenamento import Arquivos, Registros
from .assinatura import Assinador, CertificadoVencido, assinatura_intacta, mesmo_documento, tem_assinatura
from .associacao import DadosIncompletos, resolver
from .config import Config
from .datas import FUSO, br_hora, iso_minuto, subtrair_anos
from .documento import (
    DadosDocumento,
    NomeLongoDemais,
    NomeSemGlifo,
    caracteres_sem_glifo,
    renderizar,
    url_verificacao,
)
from .entrega import Carteiro, ErroEnvio, mensagem_aguardando, mensagem_aviso, mensagem_declaracao
from .fontes_cnpj import FontesCnpj
from .instituicao import CadastroInstituicao, InstituicaoNaoConfigurada, SituacaoCadastralIrregular
from .legado import LegadoRegistros
from .modelo import Ajuste, Associacao, Declaracao, Status, hash_email, normalizar_email
from .stripe_fonte import StripeFonte

log = logging.getLogger(__name__)

DIAS_DE_ALERTA_DO_CERTIFICADO = 30
TOKEN_VALIDO = re.compile(r"[A-Za-z0-9_-]{20,64}")
EMAIL_VALIDO = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
CHAVE_DE_LIMITE = re.compile(r"(ip|email)#[0-9a-f]{64}#\d{4}-\d{2}-\d{2}")  # as que pedir consome
EMITIDA_NO_DIA = re.compile(r"\d{4}-\d{2}-\d{2}")
EMITIDA_NO_MINUTO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


class CaptchaInvalido(Exception):
    pass


class LimiteExcedido(Exception):
    pass


class DeclaracaoNaoEncontrada(Exception):
    pass


class OperacaoInvalida(Exception):
    """A diretoria pediu algo que não pode ser feito; a mensagem, para a CLI, nunca leva o e-mail."""


def _expira_em(dia: date) -> int:
    """Os contadores do dia somem dois dias depois (TTL do DynamoDB)."""
    return int(datetime.combine(dia + timedelta(days=2), time(), tzinfo=FUSO).timestamp())


def _origem(ip: str) -> str:
    """Quem divide o limite: o /64 no IPv6, o endereço no IPv4, o texto cru se não for IP."""
    try:
        endereco = ipaddress.ip_address(ip.strip())
        if endereco.version == 6:
            return str(ipaddress.ip_network(f"{endereco}/64", strict=False))
        return str(endereco)
    except ValueError:
        return ip


def _pessoa(email: str) -> str:
    """Identificador para logs: prefixo do hash, nunca o e-mail."""
    return hash_email(email)[:12]


def _filtro_de_emissao(emitida_em: str) -> Callable[[datetime], bool]:
    """--emitida-em: AAAA-MM-DD compara a data em São Paulo; AAAA-MM-DDTHH:MM, também a hora e o minuto."""
    texto = emitida_em.strip()
    try:
        if EMITIDA_NO_DIA.fullmatch(texto):
            dia = date.fromisoformat(texto)
            return lambda momento: momento.astimezone(FUSO).date() == dia
        if EMITIDA_NO_MINUTO.fullmatch(texto):
            minuto = datetime.fromisoformat(texto)
            return lambda momento: (
                momento.astimezone(FUSO).replace(tzinfo=None, second=0, microsecond=0) == minuto
            )
    except ValueError:
        pass
    raise OperacaoInvalida("--emitida-em deve ser AAAA-MM-DD ou AAAA-MM-DDTHH:MM (hora de Brasília)")


def _listar(declaracoes: list[Declaracao]) -> str:
    return "; ".join(f"emitida em {br_hora(d.emitida_em)} ({d.status})" for d in declaracoes)


def _alertar_vencimento(valido_ate: datetime, agora: datetime) -> None:
    """ "alerta:" dispara o alarme do template.yaml (e-mail para EmailAlertas)."""
    dias = (valido_ate - agora).days
    if dias <= DIAS_DE_ALERTA_DO_CERTIFICADO:
        log.warning("alerta: certificado e-CNPJ vence em %d dias", dias)


def _ja_gravada(declaracao: Declaracao, email: str | None) -> str:
    """O que a diretoria faz com uma declaração que foi gravada, mas não chegou ao destino.

    Sem `email` (a mensagem volta para a CLI, que não mostra e-mails), fala em "desse e-mail" e põe
    "--email ..." no comando: quem roda sabe qual e-mail pediu.
    """
    qual = f"A declaração de {email}" if email else "A declaração desse e-mail"
    descricao = f"{qual}, emitida em {br_hora(declaracao.emitida_em)},"
    escolha = f"--email {email or '...'} --emitida-em {iso_minuto(declaracao.emitida_em)}"
    if declaracao.status == Status.EMITIDA:
        return (
            f"{descricao} já foi gravada e assinada: não emita outra. "
            f"Reenvie com apyb-bot declaracoes:reenviar {escolha}"
        )
    return (
        f"{descricao} já foi gravada e aguarda assinatura (apyb-bot declaracoes:pendentes): "
        f"não emita outra. Se o PDF para assinar não chegou, revogue com apyb-bot declaracoes:revogar "
        f'{escolha} --motivo "PDF para assinar não chegou" e emita de novo.'
    )


def _registro(declaracao: Declaracao) -> str:
    """Como uma declaração aparece no log: o prefixo do hash do e-mail e a data de emissão, nunca o token."""
    pessoa = _pessoa(declaracao.email) if declaracao.email else "-"
    return f"pessoa={pessoa} emitida_em={iso_minuto(declaracao.emitida_em)}"


class Servico:
    """As operações das declarações, com as peças (registros, arquivos, Stripe, e-mail...) injetadas."""

    def __init__(
        self,
        *,
        config: Config,
        registros: Registros,
        arquivos: Arquivos,
        stripe: StripeFonte,
        legado: LegadoRegistros,
        carteiro: Carteiro,
        captcha: Callable[[str, str | None], bool],
        assinador: Assinador | None = None,
        despachar: Callable[[dict[str, Any]], None] | None = None,
        agora: Callable[[], datetime] | None = None,
        fontes: FontesCnpj | None = None,
    ) -> None:
        if config.signing_mode == "ecnpj" and assinador is None:
            raise ValueError("SIGNING_MODE=ecnpj exige o certificado e-CNPJ")
        self.config = config
        self.registros = registros
        self.arquivos = arquivos
        self.stripe = stripe
        self.legado = legado
        self.carteiro = carteiro
        self.captcha = captcha
        self.assinador = assinador if config.signing_mode == "ecnpj" else None
        self.agora = agora or (lambda: datetime.now(timezone.utc))
        self.despachar = despachar or (lambda evento: self.processar(evento["email"], evento.get("limites")))
        self.instituicao = CadastroInstituicao(registros, carteiro, config, self.agora, fontes)

    def hoje(self) -> date:
        """A data de hoje em São Paulo."""
        return self.agora().astimezone(FUSO).date()

    # Pedido pelo site ------------------------------------------------------

    def pedir(self, email: str, captcha: str, ip: str | None) -> None:
        """Mesma resposta, no mesmo tempo, para quem é e quem não é associado: o resto segue em segundo plano.

        Aqui valem só o captcha e o limite por rede, que responde 429 (por dia, em São Paulo; 0 desliga o
        contador e nada é gravado). O limite por e-mail fica em processar: conferido aqui, um pedido repetido
        terminaria mais rápido que um novo, e o tempo de resposta revelaria quem já foi pedido no dia.
        A chave consumida vai no evento (só o hash da rede e o dia), para processar devolvê-la se falhar do
        nosso lado. Se nem o despacho der certo, ela é devolvida aqui mesmo, e a falha sobe (a API responde 500).
        """
        if not self.captcha(captcha, ip):
            raise CaptchaInvalido()
        email = normalizar_email(email)
        consumidas: list[str] = []
        if ip and self.config.limite_por_ip_dia:
            dia = self.hoje()
            chave_ip = f"ip#{hashlib.sha256(_origem(ip).encode()).hexdigest()}#{dia}"
            if not self.registros.consumir_limite(chave_ip, self.config.limite_por_ip_dia, _expira_em(dia)):
                raise LimiteExcedido()
            consumidas.append(chave_ip)
        if len(email) > 254 or not EMAIL_VALIDO.fullmatch(email):
            return
        log.info("pedido recebido pessoa=%s", _pessoa(email))
        try:
            self.despachar({"acao": "processar", "email": email, "limites": consumidas})
        except Exception:
            self._devolver_limites(consumidas)
            raise

    # Emissão -----------------------------------------------------------------

    def resolver(self, email: str) -> Associacao | None:
        return resolver(
            email, stripe=self.stripe, legado=self.legado, registros=self.registros, config=self.config
        )

    def _avisar_diretoria(self, assunto: str, texto: str) -> None:
        self.carteiro.enviar(mensagem_aviso(self.config.diretoria_email, assunto, texto))

    def _avisar_sem_falhar(self, assunto: str, texto: str) -> None:
        """Para avisos de algo que já foi feito: o e-mail perdido vira "falha ao" no log (e o alarme dispara)."""
        try:
            self._avisar_diretoria(assunto, texto)
        except Exception as erro:
            log.error("falha ao avisar a diretoria (%s): %s", type(erro).__name__, assunto)

    def processar(self, email: str, limites: list[str] | tuple[str, ...] | None = ()) -> Declaracao | None:
        """Nunca levanta: roda em segundo plano sem repetição, e repetir emitiria uma segunda declaração.

        Se a falha vier depois de a declaração ser gravada, a data de emissão vai para o log e para o aviso.

        Primeiro, o limite por e-mail (ver pedir): um pedido repetido no dia para aqui, em silêncio.
        `limites` são as chaves que o pedido já consumiu (a da rede). Terminando sem declaração gravada:
        - falha do nosso lado: as duas cotas voltam, e a pessoa pode pedir de novo no mesmo dia;
        - sem associação ativa: só a do e-mail volta (quem acabou de assinar pode pedir de novo quando a busca
          da Stripe o enxergar); a da rede continua contando e é ela que segura abusos.
        Com uma declaração gravada (mesmo que um passo seguinte falhe), nada volta: outro pedido emitiria uma
        segunda. A diretoria reenvia.
        """
        gravadas: list[Declaracao] = []  # desta chamada: o serviço vive entre invocações da Lambda
        associada = True  # até a Stripe dizer que não: uma falha antes disso é do nosso lado
        do_email: list[str] = []  # a chave do limite por e-mail, se este processamento a consumiu
        repetido = False
        try:
            email = normalizar_email(email)
            if not self._consumir_limite_do_email(email, do_email):
                repetido = True
                return None
            associada, declaracao = self._processar(email, gravadas.append)
            return declaracao
        except Exception as erro:
            gravada = gravadas[-1] if gravadas else None
            try:
                log.error(
                    "falha ao processar pedido pessoa=%s erro=%s emitida_em=%s",
                    _pessoa(email),
                    type(erro).__name__,
                    iso_minuto(gravada.emitida_em) if gravada else "-",
                )
            except Exception:
                pass
            # O assunto vai para o log se o aviso falhar: nunca o e-mail nele.
            if gravada is None:
                assunto = "falha ao processar um pedido de declaração"
                proximo = (
                    f"Confira com apyb-bot declaracoes:buscar --email {email} e, se nada foi gravado, emita "
                    f"com apyb-bot declaracoes:emitir --email {email} (se a declaração foi gravada, reenvie "
                    f"com apyb-bot declaracoes:reenviar --email {email})."
                )
            else:
                assunto = "falha ao processar um pedido de declaração (a declaração já foi gravada)"
                proximo = _ja_gravada(gravada, email)
            try:
                self._avisar_diretoria(
                    assunto,
                    f"Falha ao processar um pedido de declaração para {email}: {type(erro).__name__}. {proximo}",
                )
            except Exception as erro_aviso:
                log.error("falha ao avisar a diretoria (%s): %s", type(erro_aviso).__name__, assunto)
            return None
        finally:
            if not (gravadas or repetido):
                self._devolver_limites(limites if associada else None, do_email)

    def _consumir_limite_do_email(self, email: str, consumidas: list[str]) -> bool:
        """False se o e-mail já usou a cota do dia; senão acrescenta a `consumidas` a chave consumida."""
        if not self.config.limite_por_email_dia:
            return True
        dia = self.hoje()
        chave = f"email#{hash_email(email)}#{dia}"
        if not self.registros.consumir_limite(chave, self.config.limite_por_email_dia, _expira_em(dia)):
            log.info("pedido repetido no dia pessoa=%s", _pessoa(email))
            return False
        consumidas.append(chave)
        return True

    def _devolver_limites(self, do_evento: object, deste: Sequence[str] = ()) -> None:
        """Nunca levanta (roda no finally de processar).

        `do_evento`: as chaves que pedir consumiu (vêm do evento: só as do formato de pedir são aceitas);
        `deste`: as que o próprio processar consumiu.
        """
        chaves: list[object] = list(deste)
        if isinstance(do_evento, (list, tuple)):
            chaves = [*do_evento, *chaves]
        elif do_evento is not None:
            log.warning("chave de limite inválida no evento: %s; ignorada", type(do_evento).__name__)
        devolvidos = []
        for chave in chaves:
            if not (isinstance(chave, str) and CHAVE_DE_LIMITE.fullmatch(chave)):
                log.warning("chave de limite inválida no evento; ignorada")
                continue
            try:
                self.registros.devolver_limite(chave)
            except Exception as erro:
                log.error("falha ao devolver o limite do dia (%s)", type(erro).__name__)
                continue
            devolvidos.append(chave.partition("#")[0])
        if devolvidos:
            log.info("limites do dia devolvidos: %s", ",".join(devolvidos))

    def _processar(
        self, email: str, ao_gravar: Callable[[Declaracao], None]
    ) -> tuple[bool, Declaracao | None]:
        """(tem associação ativa, declaração emitida ou None)."""
        try:
            associacao = self.resolver(email)
        except DadosIncompletos as erro:
            log.warning("associação ativa com dados incompletos pessoa=%s faltando=%s", _pessoa(email), erro)
            self._avisar_diretoria(
                "pedido de declaração com dados incompletos",
                f"O e-mail {email} tem associação ativa, mas falta: {erro}.\n"
                "Corrija na Stripe (nome, preço/categoria) ou registre a data com "
                "apyb-bot declaracoes:ajustar-data, e emita com apyb-bot declaracoes:emitir --email ...",
            )
            return True, None
        if associacao is None:
            log.info("sem associação ativa pessoa=%s", _pessoa(email))
            return False, None
        try:
            return True, self.emitir(associacao, ao_gravar)
        except (InstituicaoNaoConfigurada, SituacaoCadastralIrregular) as erro:
            log.error("declaração não emitida: %s pessoa=%s", type(erro).__name__, _pessoa(email))
            self._avisar_diretoria(
                "declaração não emitida: problema nos dados da instituição",
                f"{erro}.\nDepois de resolver, emita para {email} com apyb-bot declaracoes:emitir --email {email}",
            )
            return True, None
        except NomeSemGlifo as erro:
            log.warning("nome com caracteres sem glifo; pedido não emitido pessoa=%s", _pessoa(email))
            self._avisar_diretoria(
                "declaração não emitida: nome com caracteres que o PDF não tem",
                f"O e-mail {email} tem associação ativa, mas o nome tem caracteres que a fonte do PDF não "
                f"sabe desenhar: {' '.join(sorted(erro.caracteres))}.\n"
                f"Corrija o nome na Stripe e emita com apyb-bot declaracoes:emitir --email {email}",
            )
            return True, None
        except NomeLongoDemais:
            log.warning("nome longo demais para o PDF; pedido não emitido pessoa=%s", _pessoa(email))
            self._avisar_diretoria(
                "declaração não emitida: nome longo demais para o PDF",
                f"O e-mail {email} tem associação ativa, mas o nome é longo demais para caber na declaração.\n"
                f"Corrija o nome na Stripe e emita com apyb-bot declaracoes:emitir --email {email}",
            )
            return True, None

    def emitir_pela_diretoria(self, email: str) -> Declaracao:
        """resolver + emitir, pedidos pela diretoria (declaracoes:emitir, local ou pelo evento "emitir" na Lambda).

        Os problemas que a diretoria resolve viram OperacaoInvalida, com mensagem sem o e-mail; uma falha
        depois de gravar diz a data de emissão da declaração gravada. ErroStripe e ErroEnvio sem gravação passam.
        """
        try:
            associacao = self.resolver(email)
        except DadosIncompletos as erro:
            raise OperacaoInvalida(f"Associação ativa, mas falta: {erro}") from erro
        if associacao is None:
            raise OperacaoInvalida("Nenhuma assinatura ativa na Stripe para esse e-mail.")
        gravadas: list[Declaracao] = []
        try:
            return self.emitir(associacao, ao_gravar=gravadas.append)
        except (InstituicaoNaoConfigurada, SituacaoCadastralIrregular, CertificadoVencido) as erro:
            raise OperacaoInvalida(str(erro)) from erro
        except (NomeSemGlifo, NomeLongoDemais) as erro:
            raise OperacaoInvalida(f"{erro}. Corrija o nome na Stripe e tente de novo.") from erro
        except Exception as erro:
            if not gravadas:
                raise
            detalhe = str(erro) if isinstance(erro, ErroEnvio) else f"Falha ({type(erro).__name__})"
            raise OperacaoInvalida(f"{detalhe}. {_ja_gravada(gravadas[-1], None)}") from erro

    def emitir(
        self, associacao: Associacao, ao_gravar: Callable[[Declaracao], None] | None = None
    ) -> Declaracao:
        """Gera, assina (no modo ecnpj), grava e envia. `ao_gravar` recebe a declaração logo depois de gravada."""
        sem_glifo = caracteres_sem_glifo(associacao.nome)
        if sem_glifo:
            raise NomeSemGlifo(sem_glifo)
        instituicao = self.instituicao.atual()
        agora = self.agora()
        hoje = agora.astimezone(FUSO).date()
        token = secrets.token_urlsafe(24)
        pdf = renderizar(
            DadosDocumento(
                token=token,
                nome=associacao.nome,
                categoria=associacao.categoria,
                desde=associacao.desde,
                valida_ate=associacao.valida_ate,
                emitida_em=hoje,
                instituicao=instituicao,
                verificar_url=self.config.verificar_url,
            )
        )
        declaracao = Declaracao(
            token=token,
            email=associacao.email,
            nome=associacao.nome,
            categoria=associacao.categoria,
            desde=associacao.desde,
            valida_ate=associacao.valida_ate,
            emitida_em=agora,
            status=Status.AGUARDANDO_ASSINATURA,
            instituicao=instituicao.instantaneo(),
        )
        if self.assinador is not None:
            local = f"{instituicao.endereco.municipio}, {instituicao.endereco.uf}"
            pdf = self.assinador.assinar(pdf, local, agora)  # CertificadoVencido se o e-CNPJ venceu
            _alertar_vencimento(self.assinador.valido_ate, agora)
            declaracao = self._gravar_assinada(declaracao, pdf)
        else:
            self._gravar(declaracao, declaracao.original_chave, pdf)
        log.info("declaração gravada %s", _registro(declaracao))
        if ao_gravar is not None:
            ao_gravar(declaracao)
        if declaracao.status == Status.EMITIDA:
            self._enviar(declaracao, pdf)
        else:
            self.carteiro.enviar(mensagem_aguardando(self.config.diretoria_email, declaracao, pdf))
            log.info("declaração aguardando assinatura %s", _registro(declaracao))
        return declaracao

    def _gravar_assinada(self, declaracao: Declaracao, pdf: bytes) -> Declaracao:
        declaracao = replace(declaracao, status=Status.EMITIDA, sha256=hashlib.sha256(pdf).hexdigest())
        self._gravar(declaracao, declaracao.pdf_chave, pdf)
        return declaracao

    def _gravar(self, declaracao: Declaracao, chave: str, pdf: bytes) -> None:
        """Arquivo antes do registro; se o registro falhar, o arquivo sai: a retenção só enxerga registros."""
        self.arquivos.salvar(chave, pdf)
        try:
            self.registros.salvar_declaracao(declaracao)
        except Exception:
            try:
                self.arquivos.apagar(chave)
            except Exception as erro:
                log.error("falha ao apagar o PDF de uma declaração não gravada (%s)", type(erro).__name__)
            raise

    def _enviar(self, declaracao: Declaracao, pdf: bytes) -> None:
        url = url_verificacao(self.config.verificar_url, declaracao.token)
        self.carteiro.enviar(mensagem_declaracao(declaracao, pdf, url))
        log.info("declaração emitida %s", _registro(declaracao))

    # Diretoria -----------------------------------------------------------------

    def _escolher(
        self,
        email: str,
        permitidos: set[Status] | Callable[[Declaracao], bool],
        emitida_em: str | None,
        *,
        procurada: str,
    ) -> Declaracao:
        """A declaração do e-mail sobre a qual a operação age: não há outro identificador.

        `permitidos` diz quais servem à operação (um conjunto de status ou uma função); `emitida_em`
        (AAAA-MM-DD ou AAAA-MM-DDTHH:MM, hora de Brasília) desempata. `procurada` completa as mensagens
        ("Nenhuma declaração desse e-mail <procurada>"), que nunca levam o e-mail nem o token.
        """
        serve = permitidos if callable(permitidos) else (lambda d: d.status in permitidos)
        na_data = _filtro_de_emissao(emitida_em) if emitida_em is not None else (lambda momento: True)
        todas = self.registros.declaracoes_por_email(email)
        candidatas = [d for d in todas if serve(d) and na_data(d.emitida_em)]
        if len(candidatas) == 1:
            return candidatas[0]
        if not todas:
            raise DeclaracaoNaoEncontrada(
                "Nenhuma declaração para esse e-mail (as que passaram pela retenção já não têm e-mail)."
            )
        filtro = f" emitida em {emitida_em.strip()}" if emitida_em is not None else ""
        if not candidatas:
            raise DeclaracaoNaoEncontrada(
                f"Nenhuma declaração desse e-mail{filtro} {procurada}. Declarações desse e-mail: {_listar(todas)}."
            )
        raise OperacaoInvalida(
            f"Mais de uma declaração desse e-mail{filtro} {procurada}: {_listar(candidatas)}. "
            "Escolha uma com --emitida-em AAAA-MM-DD ou, se forem do mesmo dia, AAAA-MM-DDTHH:MM "
            f"(hora de Brasília), por exemplo --emitida-em {iso_minuto(candidatas[0].emitida_em)}."
        )

    def publicar(
        self,
        email: str,
        pdf: bytes,
        emitida_em: str | None = None,
        forcar: bool = False,
        motivo: str = "",
        autor: str = "",
    ) -> Declaracao:
        """Caminho manual: recebe o PDF assinado no gov.br, confere e envia à pessoa.

        `forcar` é a saída de emergência para um arquivo legítimo que as conferências recusam (elas nunca
        foram testadas com um PDF real do gov.br): pula mesmo_documento e assinatura_intacta, mas o arquivo
        ainda precisa ser um PDF com assinatura embutida. Exige motivo, vai para o log e avisa a diretoria.
        """
        declaracao = self._escolher(
            email, {Status.AGUARDANDO_ASSINATURA}, emitida_em, procurada="aguarda assinatura"
        )
        if forcar:
            if not motivo.strip():
                raise OperacaoInvalida("A publicação forçada exige um motivo")
            if not pdf.startswith(b"%PDF"):
                raise OperacaoInvalida("O arquivo enviado não é um PDF")
            if not tem_assinatura(pdf):
                raise OperacaoInvalida("O PDF enviado não tem nenhuma assinatura digital")
        else:
            original = self.arquivos.ler(declaracao.original_chave)
            if original is None:
                raise OperacaoInvalida("O PDF original dessa declaração não está no bucket")
            if not mesmo_documento(original, pdf, declaracao.token):
                raise OperacaoInvalida("O PDF enviado não é o documento desta declaração")
            if not assinatura_intacta(pdf):
                raise OperacaoInvalida("O PDF enviado não tem assinatura digital íntegra")
        declaracao = self._gravar_assinada(declaracao, pdf)
        if forcar:
            log.warning("publicação forçada %s", _registro(declaracao))
            self._avisar_sem_falhar(
                "publicação forçada de uma declaração",
                f"A declaração de {declaracao.email}, emitida em {br_hora(declaracao.emitida_em)}, foi publicada "
                "com --forcar: a conferência de que é o mesmo documento e a de integridade da assinatura foram "
                "puladas.\n"
                f"Autor: {autor or '-'}\nMotivo: {motivo}\nSHA-256: {declaracao.sha256}",
            )
        self._enviar(declaracao, pdf)
        return declaracao

    def reenviar(self, email: str, emitida_em: str | None = None) -> Declaracao:
        """Manda de novo à pessoa o PDF já emitido (por exemplo, se o envio falhou)."""
        declaracao = self._escolher(
            email,
            lambda d: d.status == Status.EMITIDA and d.retida_em is None,
            emitida_em,
            procurada="está emitida",
        )
        pdf = self.arquivos.ler(declaracao.pdf_chave)
        if pdf is None:
            raise OperacaoInvalida("O PDF dessa declaração não está no bucket")
        self.carteiro.enviar(
            mensagem_declaracao(declaracao, pdf, url_verificacao(self.config.verificar_url, declaracao.token))
        )
        log.info("declaração reenviada %s", _registro(declaracao))
        return declaracao

    def escolher_para_revogar(self, email: str, emitida_em: str | None = None) -> Declaracao:
        """A declaração que revogar(email, ..., emitida_em) revogaria (para a confirmação da CLI)."""
        return self._escolher(
            email, {Status.AGUARDANDO_ASSINATURA, Status.EMITIDA}, emitida_em, procurada="pode ser revogada"
        )

    def revogar(self, email: str, motivo: str, emitida_em: str | None = None, autor: str = "") -> Declaracao:
        """Revoga a declaração que escolher_para_revogar escolhe; a verificação passa a mostrar "revogada"."""
        declaracao = self.escolher_para_revogar(email, emitida_em)
        declaracao = replace(
            declaracao,
            status=Status.REVOGADA,
            revogada_em=self.agora(),
            motivo_revogacao=motivo,
            revogada_por=autor or None,
        )
        self.registros.salvar_declaracao(declaracao)
        log.info("declaração revogada %s", _registro(declaracao))
        return declaracao

    def ajustar_data(
        self, email: str, desde: date, evidencia: bytes, nome_arquivo: str, autor: str, motivo: str = ""
    ) -> Ajuste:
        """Data de entrada dada pela diretoria, com evidência; o ajuste anterior vai para `anteriores`."""
        email = normalizar_email(email)
        agora = self.agora()
        seguro = re.sub(r"[^A-Za-z0-9._-]", "_", nome_arquivo)[-80:] or "evidencia"
        chave = f"evidencias/{hash_email(email)}/{agora:%Y%m%dT%H%M%S}-{secrets.token_hex(4)}-{seguro}"
        atual = self.registros.ajuste(email)
        self.arquivos.salvar(
            chave, evidencia, mimetypes.guess_type(nome_arquivo)[0] or "application/octet-stream"
        )
        anteriores: tuple[dict[str, Any], ...] = ()
        if atual is not None:
            anteriores = (
                *atual.anteriores,
                {k: v for k, v in atual.para_dict().items() if k != "anteriores"},
            )
        ajuste = Ajuste(
            email=email,
            desde=desde,
            autor=autor,
            feito_em=agora,
            evidencia=chave,
            motivo=motivo,
            anteriores=anteriores,
        )
        self.registros.salvar_ajuste(ajuste)
        log.info("data de entrada ajustada pessoa=%s", _pessoa(email))
        return ajuste

    def remover_legado(self, email: str, motivo: str, autor: str) -> bool:
        """Apaga o registro da pessoa na base legada mínima e avisa a diretoria (autor e motivo); False se não havia.

        Uma nova exportação grava a pessoa de novo se ela ainda estiver no dump.
        """
        if not motivo.strip():
            raise OperacaoInvalida("Informe o motivo da remoção")
        email = normalizar_email(email)
        if not self.registros.remover_legado(email):
            return False
        log.info("registro do legado removido pessoa=%s", _pessoa(email))
        self._avisar_sem_falhar(
            "registro da base legada removido",
            f"O registro da base legada da pessoa {_pessoa(email)} foi removido.\nAutor: {autor}\n"
            f"Motivo: {motivo}\n\nSe a pessoa ainda estiver no dump, o próximo legado:exportar a grava de novo. "
            "O DynamoDB guarda a recuperação pontual por 35 dias.",
        )
        return True

    def remover_ajuste(self, email: str, motivo: str, autor: str) -> Ajuste:
        """Apaga o ajuste de data e as evidências dele (a atual e as dos ajustes que ele substituiu).

        Os ajustes ficam fora da retenção: valem para toda declaração futura da pessoa. Saem só assim, a
        pedido. As evidências vão antes do registro: se algo falhar no meio, o comando pode ser repetido.
        """
        if not motivo.strip():
            raise OperacaoInvalida("Informe o motivo da remoção do ajuste")
        email = normalizar_email(email)
        ajuste = self.registros.ajuste(email)
        if ajuste is None:
            raise OperacaoInvalida("Não há ajuste de data para esse e-mail")
        evidencias = [ajuste.evidencia, *(a["evidencia"] for a in ajuste.anteriores if a.get("evidencia"))]
        for chave in evidencias:
            self.arquivos.apagar(chave)
        self.registros.remover_ajuste(email)
        log.info("ajuste removido pessoa=%s evidencias=%d", _pessoa(email), len(evidencias))
        self._avisar_sem_falhar(
            "ajuste de data removido",
            f"O ajuste de data de entrada (desde {ajuste.desde.isoformat()}) da pessoa {_pessoa(email)} foi "
            f"removido, com {len(evidencias)} evidência(s).\nAutor: {autor}\nMotivo: {motivo}\n\n"
            "O S3 ainda guarda as versões antigas das evidências por 30 dias, e o DynamoDB, a recuperação "
            "pontual por 35 dias.",
        )
        return ajuste

    def conferir_certificado(self) -> None:
        """Evento diário: o alarme avisa do vencimento do e-CNPJ mesmo que ninguém peça declaração.

        Só no modo ecnpj. Nunca levanta: a retenção, que roda no mesmo evento, não pode depender disto.
        """
        if self.assinador is None:
            return
        try:
            valido_ate = self.assinador.valido_ate  # no AssinadorPreguicoso, carrega o e-CNPJ
        except Exception as erro:
            log.error("falha ao carregar o certificado e-CNPJ (%s)", type(erro).__name__)
            return
        agora = self.agora()
        if agora > valido_ate:  # o mesmo critério de AssinadorEcnpj.assinar
            log.error("falha ao assinar: certificado e-CNPJ vencido")
        else:
            _alertar_vencimento(valido_ate, agora)

    def aplicar_retencao(self) -> int:
        """Apaga PDF, original, nome, e-mail e motivo de revogação N anos após a validade; mantém hash e datas.

        Os ajustes de data e as evidências ficam (ver remover_ajuste).
        """
        limite = subtrair_anos(self.hoje(), self.config.retencao_anos)
        retidas = 0
        for declaracao in self.registros.para_retencao(limite):
            self.arquivos.apagar(declaracao.pdf_chave)
            self.arquivos.apagar(declaracao.original_chave)
            self.registros.salvar_declaracao(
                replace(declaracao, nome=None, email=None, motivo_revogacao=None, retida_em=self.agora())
            )
            retidas += 1
        log.info("retenção aplicada declaracoes=%d", retidas)
        return retidas

    # Verificação (pública) -------------------------------------------------------

    def _publico(self, declaracao: Declaracao | None) -> dict[str, Any] | None:
        if declaracao is None or declaracao.status == Status.AGUARDANDO_ASSINATURA:
            return None
        return declaracao.publico(self.hoje())

    def verificar_token(self, token: str, captcha: str, ip: str | None) -> dict[str, Any] | None:
        """Verificação pública: o captcha vem antes de qualquer consulta. O link do PDF vai junto da resposta."""
        if not self.captcha(captcha, ip):
            raise CaptchaInvalido()
        if not TOKEN_VALIDO.fullmatch(token or ""):
            return None
        declaracao = self.registros.por_token(token)
        publico = self._publico(declaracao)
        if publico is not None and declaracao is not None and publico["pdf_disponivel"]:
            publico["pdf_url"] = self._url_pdf(declaracao)
        return publico

    def _url_pdf(self, declaracao: Declaracao) -> str | None:
        if declaracao.status != Status.EMITIDA or declaracao.retida_em is not None:
            return None
        return self.arquivos.url_temporaria(
            declaracao.pdf_chave, self.config.url_pdf_segundos, declaracao.nome_pdf
        )
