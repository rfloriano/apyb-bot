import io
import unicodedata
from dataclasses import replace
from datetime import date

import pypdf
import pypdfium2
import pytest
import zxingcpp

from apyb.declaracoes.documento import (
    DadosDocumento,
    NomeLongoDemais,
    caracteres_sem_glifo,
    renderizar,
    url_verificacao,
)

from .exemplos import INSTITUICAO

BASE = "https://apyb.python.org.br/declaracoes/verificar/"
TOKEN = "Tk3_" + "x" * 28


def dados(**mudancas) -> DadosDocumento:
    base = DadosDocumento(
        token=TOKEN,
        nome="Fulana de Tal",
        categoria="Efetivo",
        desde=date(2021, 4, 3),
        valida_ate=date(2027, 12, 4),
        emitida_em=date(2026, 12, 4),
        instituicao=INSTITUICAO,
        verificar_url=BASE,
    )
    return replace(base, **mudancas)


def texto(pdf: bytes) -> str:
    return " ".join(pypdf.PdfReader(io.BytesIO(pdf)).pages[0].extract_text().split())


def qr(pdf: bytes) -> list[str]:
    imagem = pypdfium2.PdfDocument(pdf)[0].render(scale=3).to_pil()
    return [r.text for r in zxingcpp.read_barcodes(imagem)]


def test_texto_da_declaracao():
    t = texto(renderizar(dados()))
    assert "DECLARAÇÃO" in t
    assert "Fulana de Tal é associado(a) ativo(a) da Associação Python Brasil, na categoria Efetivo" in t
    assert "na categoria Efetivo, desde 03/04/2021" in t
    assert "quitada até 04/12/2027, data até a qual esta declaração é válida." in t
    assert "organização sem fins lucrativos, formada em abril de 2007" in t
    assert "Caxias do Sul, 4 de dezembro de 2026." in t
    assert (
        "Verifique a autenticidade pelo QR code ao lado ou em apyb.python.org.br/declaracoes/verificar com a chave: "
        + TOKEN
        in t
    )
    assert "https://apyb.python.org.br/declaracoes" not in t
    assert "Juliana Teste" in t and "Presidente" in t
    assert "09.344.485/0001-05" in t
    assert "Rua José Tovazzi, 417, Bela Vista - Caxias do Sul - RS, CEP 95.072-342" in t
    assert "diretoria@python.org.br" in t


def test_qr_code_leva_o_token_no_fragmento_da_url_de_verificacao():
    assert url_verificacao(BASE, "abc") == url_verificacao(BASE.rstrip("/"), "abc") == f"{BASE}#abc"
    assert qr(renderizar(dados())) == [url_verificacao(BASE, TOKEN)]
    # Endereço local: o texto sai sem o esquema, e o QR com a URL completa.
    local = "http://127.0.0.1:8000/declaracoes/verificar"
    pdf = renderizar(dados(verificar_url=local))
    assert "ou em 127.0.0.1:8000/declaracoes/verificar com a chave: " + TOKEN in texto(pdf)
    assert qr(pdf) == [f"{local}/#{TOKEN}"]


def test_metadados_fontes_embutidas_e_saida_deterministica():
    pdf = renderizar(dados())
    assert pdf == renderizar(dados())
    leitor = pypdf.PdfReader(io.BytesIO(pdf))
    assert leitor.metadata.title == leitor.metadata.subject == "Declaração de associação"
    assert leitor.metadata.author == "Associação Python Brasil"
    fontes = {
        str(f.get_object().get("/BaseFont"))
        for pagina in leitor.pages
        for f in pagina["/Resources"]["/Font"].values()
    }
    assert any("LiberationSans-Bold" in f for f in fontes) and any("LiberationSans" in f for f in fontes)


def test_nome_e_categoria_com_marcacao_aparecem_literais():
    t = texto(renderizar(dados(nome="Ana <b>&amp;</b> Lima", categoria="Efetivo <b>X</b>")))
    assert "Ana <b>&amp;</b> Lima" in t and "Efetivo <b>X</b>" in t


@pytest.mark.parametrize("nome", ["Łukasz Kowalski", "Nguyễn Văn An", "Đorđe Šimić", "João Conceição"])
def test_nomes_com_acentos_fora_do_latin1_ou_decompostos(nome):
    for forma in (unicodedata.normalize("NFC", nome), unicodedata.normalize("NFD", nome)):
        assert caracteres_sem_glifo(forma) == set()
        pdf = renderizar(dados(nome=forma))
        assert unicodedata.normalize("NFC", nome) in texto(pdf)
        assert "■" not in texto(pdf)


def test_caracteres_sem_glifo_e_texto_longo_demais():
    assert caracteres_sem_glifo("田中 太郎") == {"田", "中", "太", "郎"}
    assert caracteres_sem_glifo("Ana Souza") == set()
    with pytest.raises(NomeLongoDemais):  # o texto não invade o QR
        renderizar(dados(nome="Maria da Silva " * 60))
