"""E-mails das declarações."""

import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from typing import Protocol

from apyb.email import send_email_as_no_reply
from apyb.templates import render_template

from .datas import br, br_hora, iso_minuto
from .modelo import Declaracao


class ErroEnvio(Exception):
    """Falha no envio. A mensagem nunca leva o destinatário, que o smtplib põe nas suas exceções."""


@dataclass(frozen=True)
class Mensagem:
    """Um e-mail; cada anexo é (nome do arquivo, conteúdo, subtipo MIME)."""

    para: str
    assunto: str
    html: str
    anexos: tuple[tuple[str, bytes, str], ...] = ()


class Carteiro(Protocol):
    """Quem envia as mensagens: o CarteiroSmtp ou, nos testes, o CarteiroMemoria."""

    def enviar(self, mensagem: Mensagem) -> None: ...


class CarteiroSmtp:
    """Envia como noreply@python.org.br pelo SMTP do Google Workspace (apyb/email.py).

    `senha` é o texto ou uma função que o devolve (lida só no primeiro envio).
    """

    def __init__(self, senha: str | Callable[[], str | None] | None) -> None:
        self._senha = senha if callable(senha) else (lambda: senha)

    def enviar(self, mensagem: Mensagem) -> None:
        senha = self._senha()
        if not senha:
            raise ErroEnvio("Senha do noreply@ não configurada (EMAIL_NO_REPLY_PASSWORD)")
        try:
            send_email_as_no_reply(
                mensagem.para, mensagem.assunto, mensagem.html, senha, attachments=list(mensagem.anexos)
            )
        except (smtplib.SMTPException, OSError) as erro:
            raise ErroEnvio(f"falha ao enviar e-mail: {type(erro).__name__}") from None


class CarteiroMemoria:
    """Guarda as mensagens em vez de enviá-las (testes)."""

    def __init__(self) -> None:
        self.enviadas: list[Mensagem] = []

    def enviar(self, mensagem: Mensagem) -> None:
        self.enviadas.append(mensagem)

    def para(self, email: str) -> list[Mensagem]:
        return [m for m in self.enviadas if m.para == email]


def mensagem_declaracao(declaracao: Declaracao, pdf: bytes, url: str) -> Mensagem:
    """O e-mail para a pessoa, com o PDF da declaração e o link de verificação."""
    html = render_template(
        "declaracao_pessoa.html",
        nome=escape(declaracao.nome or ""),
        valida_ate=br(declaracao.valida_ate),
        url=escape(url),
    )
    # Só a retenção apaga o e-mail, e uma declaração retida não é mais achada por e-mail nem enviada.
    assert declaracao.email is not None
    return Mensagem(
        para=declaracao.email,
        assunto="Declaração de associação à APyB",
        html=html,
        anexos=((declaracao.nome_pdf, pdf, "pdf"),),
    )


def mensagem_aguardando(diretoria: str, declaracao: Declaracao, pdf: bytes) -> Mensagem:
    """O PDF para a diretoria assinar, com o comando que o publica (o e-mail da pessoa aponta a declaração)."""
    html = render_template(
        "declaracao_aguardando.html",
        email=escape(declaracao.email or ""),
        nome=escape(declaracao.nome or ""),
        emitida_em=br_hora(declaracao.emitida_em),
        emitida_em_iso=iso_minuto(declaracao.emitida_em),
    )
    nome = " ".join((declaracao.nome or "").split())  # numa linha só: vai no cabeçalho Subject
    return Mensagem(
        para=diretoria,
        assunto=f"Declaração de {nome} aguardando assinatura",
        html=html,
        anexos=((declaracao.nome_pdf.removesuffix(".pdf") + "-sem-assinatura.pdf", pdf, "pdf"),),
    )


def mensagem_aviso(diretoria: str, assunto: str, texto: str) -> Mensagem:
    """Aviso à diretoria: problemas na emissão, mudanças nos dados da instituição."""
    html = render_template("declaracao_aviso.html", texto=escape(texto).replace("\n", "<br>\n"))
    return Mensagem(para=diretoria, assunto=f"[declarações] {assunto}", html=html)
