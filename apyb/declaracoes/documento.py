"""PDF da declaração (A4, uma página), no layout do modelo usado pela diretoria em 2025."""

import io
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from xml.sax.saxutils import escape

import segno
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from .datas import br, por_extenso
from .modelo import Instituicao

LARGURA, ALTURA = A4
MARGEM = 25 * mm
AZUL = "#0056CD"
# Retângulo (x1, y1, x2, y2), em pontos, do carimbo da assinatura digital: logo acima da linha.
CAIXA_ASSINATURA = (int(LARGURA / 2 - 45 * mm), int(64 * mm), int(LARGURA / 2 + 45 * mm), int(84 * mm))

FONTE, FONTE_NEGRITO = "LiberationSans", "LiberationSans-Bold"


def _registrar_fontes() -> None:
    """Liberation Sans (SIL OFL 1.1, métricas do Arial/Helvetica) embutida: cobre latim estendido e vietnamita."""
    pasta = files("apyb.declaracoes").joinpath("assets/fonts")
    for nome, arquivo in ((FONTE, "LiberationSans-Regular.ttf"), (FONTE_NEGRITO, "LiberationSans-Bold.ttf")):
        pdfmetrics.registerFont(TTFont(nome, io.BytesIO(pasta.joinpath(arquivo).read_bytes())))
    pdfmetrics.registerFontFamily(
        FONTE, normal=FONTE, bold=FONTE_NEGRITO, italic=FONTE, boldItalic=FONTE_NEGRITO
    )


_registrar_fontes()


class NomeSemGlifo(ValueError):
    """O nome tem caracteres que a fonte do PDF não sabe desenhar."""

    def __init__(self, caracteres: Iterable[str]) -> None:
        self.caracteres = frozenset(caracteres)
        super().__init__(
            f"O nome tem caracteres que a fonte do PDF não tem: {' '.join(sorted(self.caracteres))}"
        )


class NomeLongoDemais(ValueError):
    """O nome é longo demais: o texto da declaração invadiria o bloco do QR code."""

    def __init__(self) -> None:
        super().__init__("O nome é longo demais para caber na declaração")


def caracteres_sem_glifo(texto: str) -> set[str]:
    """Caracteres (após NFC) que a fonte do documento não sabe desenhar."""
    mapa = pdfmetrics.getFont(FONTE).face.charToGlyph
    return {c for c in unicodedata.normalize("NFC", texto) if ord(c) not in mapa and c not in "\n\r\t"}


CORPO = ParagraphStyle("corpo", fontName=FONTE, fontSize=11, leading=16, alignment=TA_JUSTIFY)
VERIFICACAO = ParagraphStyle("verificacao", fontName=FONTE, fontSize=9, leading=12)
RODAPE = ParagraphStyle("rodape", fontName=FONTE, fontSize=8.5, leading=11)

INSTITUCIONAL = (
    "A Associação Python Brasil é uma organização sem fins lucrativos, formada em abril de 2007, "
    "com o objetivo de apoiar as comunidades relacionadas à linguagem Python e suas tecnologias "
    "derivadas no Brasil."
)


def url_verificacao(base: str, token: str) -> str:
    """O token vai no fragmento (#): o GitHub Pages nunca o recebe; o JS da página o lê e consulta a API."""
    return f"{base.rstrip('/')}/#{token}"


def endereco_verificacao(base: str) -> str:
    """Endereço para digitar: sem o esquema (https:// ou http://) e sem a barra final."""
    return re.sub(r"^https?://", "", base).rstrip("/")


@dataclass(frozen=True)
class DadosDocumento:
    """O que vai no PDF da declaração."""

    token: str
    nome: str
    categoria: str
    desde: date
    valida_ate: date
    emitida_em: date
    instituicao: Instituicao
    verificar_url: str  # página de verificação, sem o token

    @property
    def url_qr(self) -> str:
        return url_verificacao(self.verificar_url, self.token)


def _paragrafo(
    canvas: Canvas, texto: str, estilo: ParagraphStyle, x: float, topo: float, largura: float
) -> float:
    paragrafo = Paragraph(texto, estilo)
    _, altura = paragrafo.wrapOn(canvas, largura, ALTURA)
    paragrafo.drawOn(canvas, x, topo - altura)
    return topo - altura


def _logo() -> ImageReader:
    return ImageReader(io.BytesIO(files("apyb.declaracoes").joinpath("assets/apyb-logo.png").read_bytes()))


def _qr(conteudo: str) -> ImageReader:
    saida = io.BytesIO()
    segno.make(conteudo, error="q").save(saida, kind="png", scale=8, border=2)
    return ImageReader(io.BytesIO(saida.getvalue()))


def _rotulo(nome: str) -> str:
    return f"<font color='{AZUL}'><b>{nome}:</b></font>"


def renderizar(d: DadosDocumento) -> bytes:
    """O PDF da declaração, sem assinatura; ValueError se o texto for tão longo que invadiria o QR code."""
    nome = unicodedata.normalize("NFC", d.nome)
    saida = io.BytesIO()
    c = Canvas(saida, pagesize=A4, invariant=True)
    c.setTitle("Declaração de associação")
    c.setAuthor(d.instituicao.razao_social)
    c.setSubject("Declaração de associação")
    largura = LARGURA - 2 * MARGEM
    centro = LARGURA / 2

    logo = _logo()
    largura_logo = 55 * mm
    largura_px, altura_px = logo.getSize()
    altura_logo = largura_logo * altura_px / largura_px
    c.drawImage(
        logo,
        centro - largura_logo / 2,
        ALTURA - 20 * mm - altura_logo,
        largura_logo,
        altura_logo,
        mask="auto",
    )

    c.setFont(FONTE_NEGRITO, 16)
    c.drawCentredString(centro, ALTURA - 62 * mm, "DECLARAÇÃO")

    declaracao = (
        f"Declaramos, para os devidos fins, que <b>{escape(nome)}</b> é associado(a) ativo(a) da "
        f"Associação Python Brasil, na categoria <b>{escape(d.categoria)}</b>, desde "
        f"<b>{br(d.desde)}</b>, com anuidade quitada até <b>{br(d.valida_ate)}</b>, data até a qual "
        "esta declaração é válida."
    )
    y = _paragrafo(c, declaracao, CORPO, MARGEM, ALTURA - 75 * mm, largura)
    y = _paragrafo(c, INSTITUCIONAL, CORPO, MARGEM, y - 5 * mm, largura)

    base_qr = 98 * mm
    lado = 28 * mm
    if y - 12 * mm < base_qr + lado + 5 * mm:
        raise NomeLongoDemais()

    c.setFont(FONTE, 11)
    c.drawCentredString(
        centro, y - 12 * mm, f"{d.instituicao.endereco.municipio}, {por_extenso(d.emitida_em)}."
    )

    # Verificação: QR à esquerda, instruções à direita.
    c.drawImage(_qr(d.url_qr), MARGEM, base_qr, lado, lado)
    verificacao = (
        "Verifique a autenticidade pelo QR code ao lado ou em "
        f"<font color='{AZUL}'>{escape(endereco_verificacao(d.verificar_url))}</font> com a chave:<br/>"
        f"<font name='Courier'>{escape(d.token)}</font>"
    )
    _paragrafo(
        c, verificacao, VERIFICACAO, MARGEM + lado + 5 * mm, base_qr + lado - 3 * mm, largura - lado - 5 * mm
    )

    # Assinatura: o carimbo digital ocupa CAIXA_ASSINATURA, logo acima da linha.
    linha = CAIXA_ASSINATURA[1] - 3 * mm
    c.setLineWidth(0.6)
    c.line(centro - 50 * mm, linha, centro + 50 * mm, linha)
    inst = d.instituicao
    for i, texto in enumerate((inst.presidente, inst.cargo, inst.razao_social)):
        c.drawCentredString(centro, linha - (5 + 5 * i) * mm, texto)

    # Rodapé institucional.
    c.line(MARGEM, 37 * mm, LARGURA - MARGEM, 37 * mm)
    rodape = "<br/>".join(
        [
            f"<b>{escape(inst.razao_social)}</b>",
            f"{_rotulo('CNPJ')} {escape(inst.cnpj)}",
            f"{_rotulo('Endereço')} {escape(inst.endereco.linha())}",
            f"{_rotulo('Site')} {escape(inst.site)}",
            f"{_rotulo('Contato')} {escape(inst.contato)}",
        ]
    )
    _paragrafo(c, rodape, RODAPE, MARGEM, 35 * mm, largura)

    c.showPage()
    c.save()
    return saida.getvalue()
