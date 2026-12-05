import email

from apyb.email import build_message


def test_mensagem_sem_anexo_continua_igual():
    mensagem = build_message("a@x.org", "b@x.org", "Assunto", "<p>oi</p>")
    assert [p.get_content_type() for p in mensagem.walk()] == ["multipart/mixed", "text/html"]


def test_mensagem_com_anexo_pdf():
    mensagem = build_message("a@x.org", "b@x.org", "Assunto", "<p>oi</p>",
                             attachments=[("declaracao-apyb-2026-12-04.pdf", b"%PDF-1.4 x", "pdf")])
    lida = email.message_from_string(mensagem.as_string())
    anexos = [p for p in lida.walk() if p.get_filename()]
    assert anexos[0].get_filename() == "declaracao-apyb-2026-12-04.pdf"
    assert anexos[0].get_content_type() == "application/pdf"
    assert anexos[0].get_payload(decode=True) == b"%PDF-1.4 x"
