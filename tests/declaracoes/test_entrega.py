import smtplib
from datetime import datetime, timezone

import pytest

from apyb.declaracoes import entrega
from apyb.declaracoes.entrega import (
    CarteiroMemoria,
    CarteiroSmtp,
    ErroEnvio,
    Mensagem,
    mensagem_aguardando,
    mensagem_aviso,
    mensagem_declaracao,
)
from apyb.declaracoes.modelo import Status

from .exemplos import declaracao

MENSAGEM = Mensagem("a@x.org", "s", "<p>h</p>", (("x.pdf", b"%PDF", "pdf"),))


def test_mensagem_para_a_pessoa():
    d = declaracao(nome="Ana <b>Souza</b>", emitida_em=datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc))
    m = mensagem_declaracao(d, b"%PDF", "https://apyb.python.org.br/declaracoes/verificar/#tok")
    assert m.para == "ana@exemplo.org"
    assert m.assunto == "Declaração de associação à APyB"
    assert m.anexos == (("declaracao-apyb-2026-12-31.pdf", b"%PDF", "pdf"),)  # 31/12 em Brasília
    assert "código" not in m.html and "APYB-" not in m.html
    assert "https://apyb.python.org.br/declaracoes/verificar/#tok" in m.html
    assert "04/12/2027" in m.html
    assert "Ana &lt;b&gt;Souza&lt;/b&gt;" in m.html
    assert "informando nessa página a chave de verificação impressa no documento" in m.html
    assert "escolhendo o próprio PDF" not in m.html
    assert "enviando" not in m.html


def test_mensagem_aguardando_assinatura_leva_o_pdf_sem_assinatura():
    d = declaracao(status=Status.AGUARDANDO_ASSINATURA, sha256=None)
    m = mensagem_aguardando("diretoria@python.org.br", d, b"%PDF")
    assert m.para == "diretoria@python.org.br"
    assert m.assunto == "Declaração de Ana Souza aguardando assinatura"
    assert m.anexos == (("declaracao-apyb-2026-12-04-sem-assinatura.pdf", b"%PDF", "pdf"),)
    assert (
        "A declaração de ana@exemplo.org (Ana Souza), emitida em 04/12/2026 12:00, aguarda assinatura"
        in m.html
    )
    assert "<code>apyb-bot declaracoes:publicar --email ana@exemplo.org arquivo-assinado.pdf</code>" in m.html
    assert "--emitida-em 2026-12-04T12:00" in m.html
    assert d.token not in m.html and "APYB-" not in m.html
    # O assunto fica numa linha.
    d = declaracao(nome="Ana\r\nBcc: alguem@exemplo.org  Souza", status=Status.AGUARDANDO_ASSINATURA)
    m = mensagem_aguardando("diretoria@python.org.br", d, b"%PDF")
    assert m.assunto == "Declaração de Ana Bcc: alguem@exemplo.org Souza aguardando assinatura"


def test_mensagem_de_aviso_e_carteiro_em_memoria():
    m = mensagem_aviso("diretoria@python.org.br", "teste", "linha 1\nlinha <2>")
    assert m.assunto == "[declarações] teste"
    assert "linha 1<br>" in m.html and "linha &lt;2&gt;" in m.html
    carteiro = CarteiroMemoria()
    carteiro.enviar(m)
    assert carteiro.para("diretoria@python.org.br") == [m]


def test_carteiro_smtp_le_a_senha_so_no_envio(monkeypatch):
    lidas, chamadas = [], []
    monkeypatch.setattr(entrega, "send_email_as_no_reply", lambda *a, **k: chamadas.append((a, k)))
    CarteiroSmtp("senha").enviar(MENSAGEM)
    assert chamadas == [(("a@x.org", "s", "<p>h</p>", "senha"), {"attachments": [("x.pdf", b"%PDF", "pdf")]})]
    carteiro = CarteiroSmtp(lambda: lidas.append(1) or "senha-preguicosa")
    assert lidas == []
    carteiro.enviar(MENSAGEM)
    assert chamadas[-1][0][3] == "senha-preguicosa"
    for sem_senha in (None, lambda: None):
        with pytest.raises(ErroEnvio, match="não configurada"):
            CarteiroSmtp(sem_senha).enviar(MENSAGEM)


def test_erro_de_smtp_nao_vaza_o_email(monkeypatch):
    def falha(*a, **k):
        raise smtplib.SMTPRecipientsRefused({"ana@exemplo.org": (550, b"recusado")})

    monkeypatch.setattr(entrega, "send_email_as_no_reply", falha)
    with pytest.raises(ErroEnvio) as erro:
        CarteiroSmtp("senha").enviar(Mensagem("ana@exemplo.org", "s", "<p>h</p>"))
    assert "ana@" not in str(erro.value) and "ana@" not in repr(erro.value)
    assert erro.value.__suppress_context__ is True
