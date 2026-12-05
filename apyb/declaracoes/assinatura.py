"""Assinatura PAdES (ETSI.CAdES.detached) com o e-CNPJ (caminho automático) e conferência do PDF assinado à mão (caminho manual)."""

import io
import logging
from datetime import datetime
from typing import Protocol

import pypdf
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign import fields, signers
from pyhanko.sign.validation import SignatureCoverageLevel, validate_pdf_signature
from pyhanko.stamp import TextStampStyle
from pyhanko_certvalidator import ValidationContext

from .datas import FUSO
from .documento import CAIXA_ASSINATURA

log = logging.getLogger(__name__)

CAMPO_ASSINATURA = "AssinaturaAPyB"


class CertificadoVencido(Exception):
    """O e-CNPJ venceu: o pyHanko assinaria mesmo assim, e nenhum validador aceitaria o PDF."""


class Assinador(Protocol):
    """Quem assina no modo ecnpj: o AssinadorEcnpj ou um que o carrega no primeiro uso (montagem)."""

    @property
    def valido_ate(self) -> datetime: ...

    def assinar(self, pdf: bytes, local: str, quando: datetime) -> bytes: ...


class AssinadorEcnpj:
    """Assina com o certificado A1 (PKCS#12) da associação. Um A3 (token ou cartão) não funciona em servidor."""

    def __init__(self, pkcs12: bytes, senha: bytes) -> None:
        self._signer = signers.SimpleSigner.load_pkcs12_data(pkcs12, other_certs=[], passphrase=senha)
        self.valido_ate: datetime = self._signer.signing_cert.not_valid_after

    def assinar(self, pdf: bytes, local: str, quando: datetime) -> bytes:
        """O PDF assinado (PAdES, carimbo em CAIXA_ASSINATURA); CertificadoVencido se o e-CNPJ venceu."""
        if quando > self.valido_ate:
            raise CertificadoVencido(
                f"O certificado e-CNPJ venceu em {self.valido_ate.astimezone(FUSO):%d/%m/%Y}: renove-o e "
                "atualize o segredo (README, rotação de segredos)"
            )
        metadados = signers.PdfSignatureMetadata(
            field_name=CAMPO_ASSINATURA,
            reason="Declaração de associação",
            location=local,
            subfilter=fields.SigSeedSubFilter.PADES,
        )
        # O pyHanko aplica %-formatação ao texto: a hora vai pronta, no horário de Brasília (o Lambda roda em UTC).
        hora = f"{quando.astimezone(FUSO):%d/%m/%Y %H:%M:%S}"
        assinador = signers.PdfSigner(
            metadados,
            signer=self._signer,
            stamp_style=TextStampStyle(
                stamp_text=f"Assinado digitalmente por\n%(signer)s\nData: {hora} (horário de Brasília)",
                border_width=1,
            ),
            new_field_spec=fields.SigFieldSpec(sig_field_name=CAMPO_ASSINATURA, box=CAIXA_ASSINATURA),
        )
        return assinador.sign_pdf(IncrementalPdfFileWriter(io.BytesIO(pdf))).getvalue()


def assinatura_intacta(pdf: bytes) -> bool:
    """Há assinatura, todas íntegras, e a última cobre o arquivo inteiro.

    Pega erro e edição acidental depois de assinar. NÃO autentica quem assinou: qualquer certificado
    passa (a âncora de confiança é o próprio certificado do signatário). A validação ICP-Brasil é
    com validar.iti.gov.br.
    """
    try:
        assinaturas = PdfFileReader(io.BytesIO(pdf)).embedded_signatures
        if not assinaturas:
            return False
        for assinatura in assinaturas:
            # `trusted` não significa nada com este ValidationContext (confia no próprio certificado);
            # a cobertura é conferida à parte, abaixo, então o diff de revisões é dispensável.
            estado = validate_pdf_signature(
                assinatura, ValidationContext(trust_roots=[assinatura.signer_cert]), skip_diff=True
            )
            if not (estado.intact and estado.valid):
                return False
        return estado.coverage == SignatureCoverageLevel.ENTIRE_FILE
    except Exception as erro:
        log.warning("não foi possível conferir a assinatura: %s", type(erro).__name__)
        return False


def tem_assinatura(pdf: bytes) -> bool:
    """É um PDF com pelo menos uma assinatura embutida. Não confere a assinatura nem o conteúdo."""
    if not pdf.startswith(b"%PDF"):
        return False
    try:
        return bool(PdfFileReader(io.BytesIO(pdf)).embedded_signatures)
    except Exception as erro:
        log.warning("não foi possível ler as assinaturas do PDF: %s", type(erro).__name__)
        return False


def _linhas(pdf: bytes) -> tuple[int, list[str]]:
    leitor = pypdf.PdfReader(io.BytesIO(pdf))
    linhas = [
        " ".join(linha.split())
        for pagina in leitor.pages
        for linha in (pagina.extract_text() or "").splitlines()
        if linha.strip()
    ]
    return len(leitor.pages), linhas


def _assina_logo_apos_o_original(original: bytes, assinado: bytes) -> bool:
    """O assinado começa com o original e a primeira assinatura assina exatamente a revisão seguinte a ele."""
    if not assinado.startswith(original):
        return False
    revisoes = PdfFileReader(io.BytesIO(original)).xrefs.total_revisions
    assinaturas = PdfFileReader(io.BytesIO(assinado)).embedded_signatures
    return bool(assinaturas) and assinaturas[0].signed_revision == revisoes


def mesmo_documento(original: bytes, assinado: bytes, token: str) -> bool:
    """O PDF assinado é o original desta declaração?

    Atalho: o assinado começa com os bytes do original E a primeira assinatura cobre exatamente a
    revisão logo depois dele (nenhuma atualização incremental entre o original e a assinatura).
    Caso contrário, cai para o texto: mesmo número de páginas, toda linha do original presente no
    assinado, e o token presente. Isso rejeita conteúdo substituído; aceita o gov.br se ele
    acrescentar o campo de assinatura em revisão própria (sem amostra real para confirmar).

    Pega engano e edição acidental; não é defesa contra quem sabe fabricar um PDF.
    """
    try:
        if _assina_logo_apos_o_original(original, assinado):
            return True
    except Exception as erro:
        log.warning("não foi possível comparar as revisões: %s", type(erro).__name__)
    try:
        paginas_original, linhas_original = _linhas(original)
        paginas_assinado, linhas_assinado = _linhas(assinado)
    except Exception as erro:
        log.warning("não foi possível ler o PDF assinado: %s", type(erro).__name__)
        return False
    texto_assinado = " ".join(linhas_assinado)
    return (
        paginas_original == paginas_assinado
        and token in texto_assinado
        and all(linha in texto_assinado for linha in linhas_original)
    )
