import io
import re
from datetime import datetime, timedelta, timezone

import pypdf
import pytest
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader

from apyb.declaracoes.assinatura import (
    AssinadorEcnpj,
    CertificadoVencido,
    assinatura_intacta,
    mesmo_documento,
    tem_assinatura,
)
from apyb.declaracoes.documento import renderizar

from .certificado import SENHA, pkcs12_de_teste
from .test_documento import TOKEN, dados

QUANDO = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
LOCAL = "Caxias do Sul, RS"


@pytest.fixture(scope="module")
def assinador():
    return AssinadorEcnpj(pkcs12_de_teste(), SENHA)


@pytest.fixture(scope="module")
def original():
    return renderizar(dados())


@pytest.fixture(scope="module")
def assinado(assinador, original):
    return assinador.assinar(original, LOCAL, QUANDO)


def reescrito(pdf: bytes, altera=lambda escritor: None) -> bytes:
    """Simula um assinador que reescreve o arquivo inteiro em vez de anexar; `altera` mexe nele antes."""
    escritor = pypdf.PdfWriter(clone_from=pypdf.PdfReader(io.BytesIO(pdf)))
    altera(escritor)
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def incremental(pdf: bytes, altera) -> bytes:
    escritor = IncrementalPdfFileWriter(io.BytesIO(pdf))
    altera(escritor)
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def texto_do_carimbo(pdf: bytes) -> str:
    """Texto desenhado no stream de aparência da assinatura (strings PDF, com escapes octais, decodificadas)."""
    leitor = pypdf.PdfReader(io.BytesIO(pdf))
    aparencia = leitor.pages[0]["/Annots"][-1].get_object()["/AP"]["/N"].get_object()
    conteudo = aparencia.get_data().decode("latin-1")
    return "".join(
        re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), trecho)
        for trecho in re.findall(r"\((.*?)\) Tj", conteudo)
    )


def test_assina_o_documento_inteiro_em_pades(assinado, original):
    assert assinado.startswith(original)
    assert assinatura_intacta(assinado) and tem_assinatura(assinado)
    assinatura = PdfFileReader(io.BytesIO(assinado)).embedded_signatures[0]
    assert assinatura.sig_object["/SubFilter"] == "/ETSI.CAdES.detached"
    # A assinatura legítima assina a revisão logo após o original: o atalho de mesmo_documento.
    assert assinatura.signed_revision == PdfFileReader(io.BytesIO(original)).xrefs.total_revisions
    assert mesmo_documento(original, assinado, TOKEN)
    assert "Data: 04/12/2026 12:00:00 (horário de Brasília)" in texto_do_carimbo(assinado)  # 15:00 UTC


def test_pdf_sem_assinatura_ou_adulterado(assinado, original):
    # O conteúdo das páginas é comprimido; o Producer, nos metadados, não. Mesmo tamanho, outro byte.
    assert b"ReportLab PDF Library" in assinado
    adulterado = assinado.replace(b"ReportLab PDF Library", b"ReportLab PDF Librarx", 1)

    def idioma(escritor):
        escritor.root["/Lang"] = generic.TextStringObject("pt-BR")
        escritor.update_root()

    atualizado_depois = incremental(assinado, idioma)  # íntegra, mas não cobre mais o arquivo inteiro
    for pdf in (original, b"isto nao e um pdf", adulterado, atualizado_depois):
        assert not assinatura_intacta(pdf)
    # tem_assinatura não confere mais nada.
    assert tem_assinatura(adulterado)
    for pdf in (original, b"%PDF-1.7 truncado", b"isto nao e um pdf"):
        assert not tem_assinatura(pdf)


def test_mesmo_documento_reescrito_pelo_assinador(assinador, original):
    reescrito_e_assinado = assinador.assinar(reescrito(original), LOCAL, QUANDO)
    assert not reescrito_e_assinado.startswith(original)
    assert mesmo_documento(original, reescrito_e_assinado, TOKEN)  # cai para a comparação de texto
    assert not mesmo_documento(original, b"lixo", TOKEN)


@pytest.mark.parametrize(
    "outro",
    [
        lambda: renderizar(dados(token="outro_" + "y" * 26)),
        lambda: renderizar(dados(nome="Outra Pessoa")),  # com o mesmo token
        lambda: reescrito(renderizar(dados()), lambda escritor: escritor.add_blank_page(595, 842)),
    ],
    ids=["outro-token", "outro-nome", "pagina-a-mais"],
)
def test_outro_documento_e_recusado(assinador, original, outro):
    assert not mesmo_documento(original, assinador.assinar(outro(), LOCAL, QUANDO), TOKEN)


def test_conteudo_substituido_antes_de_assinar_e_recusado(assinador, original):
    """Ataque: atualização incremental que troca o conteúdo da página, e só então a assinatura."""
    falso = renderizar(dados(nome="Pessoa Impostora"))
    conteudo = pypdf.PdfReader(io.BytesIO(falso)).pages[0]["/Contents"].get_object().get_data()

    def troca(escritor):
        pagina = escritor.root["/Pages"]["/Kids"][0].get_object()
        pagina["/Contents"] = escritor.add_object(generic.StreamObject(stream_data=conteudo))
        escritor.update_container(pagina)

    adulterado = assinador.assinar(incremental(original, troca), LOCAL, QUANDO)
    assert adulterado.startswith(original)
    assert assinatura_intacta(adulterado)
    assert "Pessoa Impostora" in " ".join(
        pypdf.PdfReader(io.BytesIO(adulterado)).pages[0].extract_text().split()
    )
    assert not mesmo_documento(original, adulterado, TOKEN)


def test_certificado(original):
    with pytest.raises(ValueError):
        AssinadorEcnpj(pkcs12_de_teste(), b"senha-errada")
    no_limite = AssinadorEcnpj(pkcs12_de_teste(QUANDO), SENHA)
    assert no_limite.valido_ate == QUANDO  # o fim do certificado
    assert no_limite.assinar(original, LOCAL, QUANDO).startswith(
        original
    )  # vale até o instante final, inclusive
    vencido = AssinadorEcnpj(pkcs12_de_teste(QUANDO - timedelta(seconds=1)), SENHA)
    with pytest.raises(CertificadoVencido, match="venceu em 04/12/2026"):
        vencido.assinar(original, LOCAL, QUANDO)
