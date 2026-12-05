import hashlib
import logging
import re
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from apyb.declaracoes.documento import renderizar
from apyb.declaracoes.modelo import Status, hash_email
from apyb.declaracoes.servico import CaptchaInvalido, DeclaracaoNaoEncontrada, OperacaoInvalida

from .conftest import AGORA, CAPTCHA_OK, DIRETORIA, IP, CarteiroFora, StripeQueFalha, assinar_no_govbr
from .test_documento import dados

CAMPOS_PUBLICOS = {
    "nome",
    "categoria",
    "desde",
    "valida_ate",
    "emitida_em",
    "situacao",
    "revogada_em",
    "pdf_disponivel",
}
DEPOIS_DA_RETENCAO = datetime(2032, 12, 5, 12, 0, tzinfo=timezone.utc)  # validade 04/12/2027 + 5 anos + 1 dia


def verificar(servico, token):
    return servico.verificar_token(token, CAPTCHA_OK, IP)


def test_verificar_por_token(ambiente, emitida):
    publico = verificar(ambiente.servico(), emitida.token)
    assert set(publico) == CAMPOS_PUBLICOS | {"pdf_url"}
    assert (publico["situacao"], publico["nome"]) == ("emitida", "Ana Souza")
    assert (publico["desde"], publico["valida_ate"]) == ("2024-03-10", "2027-12-04")
    assert (
        emitida.pdf_chave in publico["pdf_url"] and "expira=300" in publico["pdf_url"]
    )  # a validade configurada
    assert "nome=declaracao-apyb-2026-12-04.pdf" in publico["pdf_url"]
    # Vencida continua autêntica e não revela o status atual da associação.
    ambiente.stripe.assinaturas.clear()  # a pessoa cancelou depois
    ambiente.agora = datetime(2027, 12, 6, 12, 0, tzinfo=timezone.utc)
    publico = verificar(ambiente.servico(), emitida.token)
    assert set(publico) == CAMPOS_PUBLICOS | {"pdf_url"}
    assert publico["situacao"] == "vencida" and publico["pdf_url"] is not None
    # Token inexistente, ou com formato inválido (este nem consulta o armazenamento).
    s = ambiente.servico()
    assert verificar(s, "y" * 32) is None
    ambiente.registros.por_token = lambda _: pytest.fail("não deveria ler o armazenamento")
    for token in (
        "nao-existe",
        "x" * 65,
        "",
        "a/b" + "x" * 20,
        "x" * 19 + "%",
        "x" * 10 + " " + "y" * 10,
        "x" * 19,
        "é" * 24,
    ):
        assert verificar(s, token) is None
    for captcha in ("", "errado", None):  # o captcha vem antes de qualquer consulta
        with pytest.raises(CaptchaInvalido):
            s.verificar_token(emitida.token, captcha, IP)


def test_token_forte_e_imprevisivel(ambiente):
    ambiente.associada()
    a, b = ambiente.emitir(), ambiente.emitir()
    for d in (a, b):
        assert re.fullmatch(r"[A-Za-z0-9_-]{32}", d.token)
    # Nada em comum entre dois tokens (nem prefixo de data ou de contador): quase todas as posições diferem.
    assert sum(x != y for x, y in zip(a.token, b.token)) > 24
    # Sem código nem contador gravados.
    assert not any(chave.startswith("contador#") for chave in ambiente.registros.itens)
    assert all("codigo" not in item for item in ambiente.registros.itens.values())


def test_publicar_o_pdf_assinado(ambiente, pendente):
    s = ambiente.servico()
    assert verificar(s, pendente.token) is None  # aguardando assinatura não é verificável
    with pytest.raises(DeclaracaoNaoEncontrada, match=r"está emitida\. .*\(aguardando_assinatura\)"):
        s.reenviar("ana@exemplo.org")
    original = ambiente.arquivos.ler(pendente.original_chave)
    with pytest.raises(OperacaoInvalida, match="não tem assinatura"):
        s.publicar("ana@exemplo.org", original)
    outro = renderizar(dados(nome="Outra Pessoa", token="outro_" + "y" * 26))
    with pytest.raises(OperacaoInvalida, match="não é o documento"):
        s.publicar("ana@exemplo.org", assinar_no_govbr(outro))
    assert ambiente.carteiro.para("ana@exemplo.org") == []
    assinado = assinar_no_govbr(original)
    publicada = s.publicar(" Ana@Exemplo.org", assinado)
    assert publicada.token == pendente.token and publicada.status == Status.EMITIDA
    assert publicada.sha256 == hashlib.sha256(assinado).hexdigest()
    [mensagem] = ambiente.carteiro.para("ana@exemplo.org")
    assert mensagem.anexos[0][1] == assinado
    assert verificar(s, publicada.token)["situacao"] == "emitida"
    with pytest.raises(DeclaracaoNaoEncontrada, match="aguarda assinatura"):
        s.publicar("ana@exemplo.org", assinado)


def test_publicacao_forcada_pula_as_conferencias_e_avisa(ambiente, pendente, caplog):
    caplog.set_level(logging.INFO)
    s = ambiente.servico()
    # Outro documento, com a assinatura quebrada depois: as duas conferências recusariam.
    outro = assinar_no_govbr(renderizar(dados(nome="Outra Pessoa", token="outro_" + "y" * 26)))
    quebrado = outro.replace(b"ReportLab PDF Library", b"ReportLab PDF Librarx", 1)
    publicada = s.publicar(
        "ana@exemplo.org",
        quebrado,
        forcar=True,
        motivo="gov.br reescreveu o arquivo",
        autor="Fulana (via arn:teste)",
    )
    assert publicada.status == Status.EMITIDA
    assert publicada.sha256 == hashlib.sha256(quebrado).hexdigest()
    [para_a_pessoa] = ambiente.carteiro.para("ana@exemplo.org")
    assert para_a_pessoa.anexos[0][1] == quebrado
    [aviso] = ambiente.avisos()
    assert aviso.assunto == "[declarações] publicação forçada de uma declaração"
    assert (
        "A declaração de ana@exemplo.org, emitida em 04/12/2026 12:00, foi publicada com --forcar"
        in aviso.html
    )
    assert "Fulana (via arn:teste)" in aviso.html and "gov.br reescreveu o arquivo" in aviso.html
    assert pendente.token not in aviso.html
    assert (
        f"publicação forçada pessoa={hash_email('ana@exemplo.org')[:12]} emitida_em=2026-12-04T12:00"
        in caplog.text
    )
    assert any(
        r.levelno == logging.WARNING and "publicação forçada" in r.getMessage() for r in caplog.records
    )


def test_publicacao_forcada_ainda_exige_pdf_assinado_motivo_e_pendencia(ambiente, pendente, caplog):
    s = ambiente.servico()
    original = ambiente.arquivos.ler(pendente.original_chave)
    assinado = assinar_no_govbr(original)
    for pdf, motivo, erro in (
        (assinado, " ", "motivo"),
        (b"GIF89a" + assinado, "teste", "não é um PDF"),
        (original, "teste", "nenhuma assinatura"),
    ):
        with pytest.raises(OperacaoInvalida, match=erro):
            s.publicar("ana@exemplo.org", pdf, forcar=True, motivo=motivo, autor="diretoria")
    assert ambiente.registros.por_token(pendente.token).status == Status.AGUARDANDO_ASSINATURA
    assert ambiente.carteiro.enviadas == []
    # Com o SMTP fora do ar, o aviso perdido vai para o log, sem o e-mail; o envio à pessoa falha depois dele.
    s.carteiro = CarteiroFora()
    with pytest.raises(ConnectionError):
        s.publicar("ana@exemplo.org", assinado, forcar=True, motivo="teste", autor="diretoria")
    assert (
        "falha ao avisar a diretoria (ConnectionError): publicação forçada de uma declaração" in caplog.text
    )
    assert "ana@exemplo.org" not in caplog.text and pendente.token not in caplog.text
    # Revogada não é publicada, nem forçando.
    s.revogar("ana@exemplo.org", "engano")
    for forcar in (False, True):
        with pytest.raises(
            DeclaracaoNaoEncontrada,
            match=r"aguarda assinatura\. Declarações desse e-mail: "
            r"emitida em 04/12/2026 12:00 \(revogada\)",
        ):
            s.publicar("ana@exemplo.org", assinado, forcar=forcar, motivo="teste")


def test_ajustar_data_guarda_a_evidencia_e_o_historico(ambiente):
    ambiente.associada()
    s = ambiente.servico()
    primeiro = s.ajustar_data(
        " Ana@Exemplo.org",
        date(2012, 5, 5),
        b"um",
        "email antigo.eml",
        "arn:aws:iam::123456789012:user/diretoria",
        "primeiro",
    )
    assert primeiro.evidencia.startswith(f"evidencias/{hash_email('ana@exemplo.org')}/")
    assert primeiro.evidencia.endswith("-email_antigo.eml")
    assert ambiente.arquivos.objetos[primeiro.evidencia] == (b"um", "message/rfc822")
    assert s.resolver("ana@exemplo.org").desde == date(2012, 5, 5)  # antecipa
    segundo = s.ajustar_data(
        "ana@exemplo.org", date(2011, 1, 1), b"dois", "email antigo.eml", "diretoria", "segundo"
    )
    terceiro = s.ajustar_data(
        "ana@exemplo.org", date(2010, 1, 1), b"tres", "email antigo.eml", "diretoria", "terceiro"
    )
    assert primeiro.anteriores == ()
    assert [a["motivo"] for a in segundo.anteriores] == ["primeiro"]
    assert [a["motivo"] for a in terceiro.anteriores] == ["primeiro", "segundo"]
    assert all("anteriores" not in a for a in terceiro.anteriores)
    assert ambiente.registros.ajuste("ana@exemplo.org") == terceiro
    # Mesmo segundo, mesmo nome de arquivo: nenhuma evidência sobrescreve outra.
    assert [ambiente.arquivos.ler(a.evidencia) for a in (primeiro, segundo, terceiro)] == [
        b"um",
        b"dois",
        b"tres",
    ]


def test_remover_ajuste_apaga_o_registro_e_todas_as_evidencias(ambiente, caplog):
    caplog.set_level(logging.INFO)
    ambiente.associada()
    s = ambiente.servico()
    primeiro = s.ajustar_data("ana@exemplo.org", date(2012, 5, 5), b"um", "um.eml", "diretoria", "primeiro")
    segundo = s.ajustar_data("ana@exemplo.org", date(2011, 1, 1), b"dois", "dois.eml", "diretoria", "segundo")
    da_bia = s.ajustar_data("bia@exemplo.org", date(2010, 1, 1), b"bia", "bia.eml", "diretoria", "bia")
    ambiente.carteiro.enviadas.clear()
    with pytest.raises(OperacaoInvalida, match="motivo"):
        s.remover_ajuste("ana@exemplo.org", "  ", "diretoria")
    assert ambiente.arquivos.ler(segundo.evidencia) == b"dois"
    removido = s.remover_ajuste(
        " Ana@Exemplo.org", "pedido da pessoa em 01/12/2026", "Fulana (via arn:teste)"
    )
    assert removido == segundo
    assert ambiente.registros.ajuste("ana@exemplo.org") is None
    assert (
        ambiente.arquivos.ler(primeiro.evidencia) is None and ambiente.arquivos.ler(segundo.evidencia) is None
    )
    assert ambiente.registros.ajuste("bia@exemplo.org") == da_bia
    assert ambiente.arquivos.ler(da_bia.evidencia) == b"bia"
    assert s.resolver("ana@exemplo.org").desde == date(2024, 3, 10)  # volta à data da Stripe
    [aviso] = ambiente.carteiro.enviadas
    assert aviso.para == DIRETORIA and "ajuste de data removido" in aviso.assunto
    assert "Fulana (via arn:teste)" in aviso.html and "pedido da pessoa em 01/12/2026" in aviso.html
    assert "2 evidência" in aviso.html
    assert "ana@exemplo.org" not in aviso.html and "ana@exemplo.org" not in caplog.text
    assert "ajuste removido" in caplog.text
    with pytest.raises(OperacaoInvalida, match="Não há ajuste"):
        s.remover_ajuste("ana@exemplo.org", "pedido", "diretoria")
    # Com o SMTP fora do ar, remove e registra o aviso perdido.
    s.carteiro = CarteiroFora()
    s.remover_ajuste("bia@exemplo.org", "pedido", "diretoria")
    assert ambiente.registros.ajuste("bia@exemplo.org") is None
    assert "falha ao avisar a diretoria (ConnectionError)" in caplog.text


def test_retencao(ambiente, emitida):
    ajuste = ambiente.servico().ajustar_data(
        "ana@exemplo.org", date(2012, 5, 5), b"um", "um.eml", "diretoria"
    )
    ambiente.signing_mode = "manual"  # e uma pendente, só com o PDF original
    pendente = ambiente.emitir()
    assert ambiente.arquivos.ler(pendente.original_chave) is not None
    ambiente.agora = datetime(2032, 12, 4, 12, 0, tzinfo=timezone.utc)  # validade + 5 anos: ainda não
    assert verificar(ambiente.servico(), emitida.token)["pdf_url"] is not None
    assert ambiente.servico().aplicar_retencao() == 0
    ambiente.agora = DEPOIS_DA_RETENCAO
    s = ambiente.servico()
    assert s.aplicar_retencao() == 2
    assert (
        ambiente.arquivos.ler(emitida.pdf_chave) is None
        and ambiente.arquivos.ler(pendente.original_chave) is None
    )
    assert ambiente.registros.por_token(pendente.token).email is None
    publico = verificar(s, emitida.token)
    assert publico["nome"] is None and publico["situacao"] == "vencida" and publico["pdf_disponivel"] is False
    assert "pdf_url" not in publico
    assert ambiente.registros.por_token(emitida.token).email is None
    with pytest.raises(DeclaracaoNaoEncontrada, match="retenção"):
        s.reenviar("ana@exemplo.org")
    # Os ajustes de data e as evidências ficam.
    assert ambiente.registros.ajuste("ana@exemplo.org") == ajuste
    assert ambiente.arquivos.ler(ajuste.evidencia) == b"um"
    assert s.aplicar_retencao() == 0


def test_retencao_apaga_o_motivo_da_revogacao(ambiente, emitida):
    ambiente.servico().revogar("ana@exemplo.org", "estorno pedido por Ana Souza", autor="diretoria")
    ambiente.agora = DEPOIS_DA_RETENCAO
    assert ambiente.servico().aplicar_retencao() == 1
    retida = ambiente.registros.por_token(emitida.token)
    assert (retida.nome, retida.email, retida.motivo_revogacao) == (None, None, None)
    assert retida.revogada_em is not None
    assert verificar(ambiente.servico(), emitida.token)["situacao"] == "revogada"


def test_logs_nunca_tem_email_nem_token(ambiente, caplog):
    caplog.set_level(logging.DEBUG)
    ambiente.associada()
    ambiente.stripe.cliente("cus_sem", "sem@exemplo.org", None)
    ambiente.stripe.assinatura("cus_sem", preco="price_desconhecido")
    s = ambiente.servico()
    for email in ("Ana@Exemplo.org", "ninguem@exemplo.org", "sem@exemplo.org"):
        s.pedir(email, CAPTCHA_OK, IP)
    s.ajustar_data("ana@exemplo.org", date(2012, 5, 5), b"x", "e.eml", "diretoria")
    s.revogar("ana@exemplo.org", "teste")
    # Caminho manual: emissão pendente, publicação e reenvio.
    ambiente.signing_mode = "manual"
    ambiente.associada(email="bia@exemplo.org", nome="Bia Lima", cliente="cus_bia")
    s = ambiente.servico()
    pendente = ambiente.emitir("bia@exemplo.org")
    s.publicar("bia@exemplo.org", assinar_no_govbr(ambiente.arquivos.ler(pendente.original_chave)))
    s.reenviar("bia@exemplo.org")
    with pytest.raises(DeclaracaoNaoEncontrada):
        s.reenviar("bia@exemplo.org", emitida_em="2020-01-01")
    with pytest.raises(OperacaoInvalida):
        s.reenviar("bia@exemplo.org", emitida_em="bia@exemplo.org")
    ambiente.registros.itens.pop("instituicao#apyb")  # endereço da instituição ausente
    s.processar("bia@exemplo.org")
    s.stripe = StripeQueFalha()  # falha inesperada, com o e-mail na mensagem do erro
    s.processar("bia@exemplo.org")
    registrado = caplog.text.lower()
    assert "falha ao processar" in registrado
    for email in ("ana@exemplo.org", "ninguem@exemplo.org", "sem@exemplo.org", "bia@exemplo.org"):
        assert email not in registrado and email.replace("@", "%40") not in registrado
    declaracoes = [d for d in ambiente.registros.itens.values() if isinstance(d, dict) and d.get("token")]
    assert len(declaracoes) == 2
    for d in declaracoes:
        assert d["token"] not in caplog.text


def test_reenviar_e_revogar(ambiente, emitida):
    s = ambiente.servico()
    ambiente.carteiro.enviadas.clear()
    assert s.reenviar(" Ana@Exemplo.org").token == emitida.token
    [mensagem] = ambiente.carteiro.para("ana@exemplo.org")
    assert mensagem.anexos[0][1] == ambiente.arquivos.ler(emitida.pdf_chave)
    assert emitida.token in mensagem.html
    with pytest.raises(DeclaracaoNaoEncontrada):
        s.reenviar("ninguem@exemplo.org")
    ambiente.registros.salvar_declaracao(
        replace(emitida, retida_em=AGORA)
    )  # retida, mesmo que guardasse o e-mail
    with pytest.raises(DeclaracaoNaoEncontrada, match="está emitida"):
        s.reenviar("ana@exemplo.org")
    ambiente.registros.salvar_declaracao(emitida)
    ambiente.arquivos.apagar(emitida.pdf_chave)
    with pytest.raises(OperacaoInvalida, match="PDF .* não está no bucket"):
        s.reenviar("ana@exemplo.org")
    # Revogada: a verificação mostra, sem o motivo nem o PDF, e não há mais o que reenviar ou revogar.
    revogada = s.revogar(" Ana@Exemplo.org ", "estorno", autor="Fulana (via arn:teste)")
    assert revogada.token == emitida.token
    assert revogada.status == Status.REVOGADA and revogada.motivo_revogacao == "estorno"
    assert ambiente.registros.por_token(emitida.token).revogada_por == "Fulana (via arn:teste)"
    publico = verificar(s, emitida.token)
    assert (publico["situacao"], publico["revogada_em"]) == ("revogada", "2026-12-04")
    assert "estorno" not in str(publico)
    assert "pdf_url" not in publico and publico["pdf_disponivel"] is False
    with pytest.raises(DeclaracaoNaoEncontrada, match="está emitida"):
        s.reenviar("ana@exemplo.org")
    with pytest.raises(DeclaracaoNaoEncontrada, match="pode ser revogada"):
        s.revogar("ana@exemplo.org", "de novo")
    with pytest.raises(DeclaracaoNaoEncontrada, match="Nenhuma declaração para esse e-mail"):
        s.revogar("ninguem@exemplo.org", "não existe")


# Escolha da declaração pelo e-mail (publicar, revogar, reenviar) --------------------------------------------

DIA_4_AS_12H = AGORA  # 04/12/2026 12:00 em Brasília
DIA_4_AS_16H30 = datetime(2026, 12, 4, 19, 30, 45, tzinfo=timezone.utc)  # 04/12/2026 16:30
DIA_5_AS_9H = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)  # 05/12/2026 09:00


def test_escolha_por_emitida_em(ambiente):
    ambiente.associada()
    ambiente.associada(email="bia@exemplo.org", nome="Bia Lima", cliente="cus_bia")
    ambiente.emitir("bia@exemplo.org", DIA_4_AS_12H)  # outra pessoa, mesmo minuto: nunca é candidata
    tres = [ambiente.emitir(agora=momento) for momento in (DIA_4_AS_12H, DIA_4_AS_16H30, DIA_5_AS_9H)]
    ambiente.carteiro.enviadas.clear()
    s = ambiente.servico()
    with pytest.raises(OperacaoInvalida) as erro:
        s.reenviar("ana@exemplo.org")
    mensagem = str(erro.value)
    assert (
        "emitida em 04/12/2026 12:00 (emitida); emitida em 04/12/2026 16:30 (emitida); "
        "emitida em 05/12/2026 09:00 (emitida)"
    ) in mensagem
    assert "--emitida-em 2026-12-04T12:00" in mensagem
    assert "ana@exemplo.org" not in mensagem and all(d.token not in mensagem for d in tres)
    assert ambiente.carteiro.enviadas == []
    for invalida in (
        "04/12/2026",
        "2026-12-04 12:00",
        "2026-12-04T12:00:00",
        "2026-13-01",
        "2026-12-04T25:00",
        "ontem",
        " ",
    ):
        with pytest.raises(OperacaoInvalida, match="AAAA-MM-DD ou AAAA-MM-DDTHH:MM"):
            s.reenviar("ana@exemplo.org", emitida_em=invalida)
    # O dia escolhe quando só uma é daquele dia; senão, o minuto (16:30:45 cai em 16:30).
    assert s.reenviar("ana@exemplo.org", emitida_em="2026-12-05").token == tres[2].token
    with pytest.raises(OperacaoInvalida, match=r"emitida em 2026-12-04 está emitida: .*12:00.*16:30"):
        s.reenviar("ana@exemplo.org", emitida_em="2026-12-04")
    assert s.revogar("ana@exemplo.org", "engano", emitida_em="2026-12-04T16:30").token == tres[1].token
    assert [d.status for d in ambiente.declaracoes()] == [Status.EMITIDA, Status.REVOGADA, Status.EMITIDA]
    with pytest.raises(DeclaracaoNaoEncontrada, match="emitida em 2026-12-04T16:31 pode ser revogada"):
        s.revogar("ana@exemplo.org", "engano", emitida_em="2026-12-04T16:31")
    # A revogada saiu das candidatas: no dia 4, sobra uma.
    assert s.reenviar("ana@exemplo.org", emitida_em="2026-12-04").token == tres[0].token
    # A escolha aceita um conjunto de status ou uma função.
    ultima = s._escolher("ana@exemplo.org", lambda d: d.emitida_em == DIA_5_AS_9H, None, procurada="serve")
    assert ultima.token == tres[2].token
    with pytest.raises(DeclaracaoNaoEncontrada, match="Nenhuma declaração desse e-mail aguarda assinatura"):
        s._escolher("ana@exemplo.org", {Status.AGUARDANDO_ASSINATURA}, None, procurada="aguarda assinatura")


def test_emitida_em_usa_a_data_de_sao_paulo(ambiente):
    ambiente.associada()
    noite_de_31 = ambiente.emitir(agora=datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc))  # 31/12/2026 22:00
    s = ambiente.servico()
    for errada in ("2027-01-01", "2027-01-01T01:00"):
        with pytest.raises(DeclaracaoNaoEncontrada):
            s.reenviar("ana@exemplo.org", emitida_em=errada)
    for certa in ("2026-12-31", "2026-12-31T22:00"):
        assert s.reenviar("ana@exemplo.org", emitida_em=certa).token == noite_de_31.token


def test_cada_operacao_so_considera_as_que_pode_receber(ambiente):
    ambiente.signing_mode = "manual"
    ambiente.associada()
    primeira = ambiente.emitir(agora=DIA_4_AS_12H)
    s = ambiente.servico()
    s.publicar("ana@exemplo.org", assinar_no_govbr(ambiente.arquivos.ler(primeira.original_chave)))
    segunda = ambiente.emitir(agora=DIA_5_AS_9H)  # aguardando assinatura
    s = ambiente.servico()
    # publicar só vê a pendente; reenviar, só a emitida; revogar vê as duas
    assert s.reenviar("ana@exemplo.org").token == primeira.token
    with pytest.raises(
        OperacaoInvalida, match="pode ser revogada: .*\\(emitida\\); .*\\(aguardando_assinatura\\)"
    ):
        s.revogar("ana@exemplo.org", "engano")
    assinado = assinar_no_govbr(ambiente.arquivos.ler(segunda.original_chave))
    assert s.publicar("ana@exemplo.org", assinado).token == segunda.token
