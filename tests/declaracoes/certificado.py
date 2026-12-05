"""Certificado autoassinado para testes. Nunca use um certificado real aqui."""

import datetime as dt
from functools import lru_cache

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

SENHA = b"senha-de-teste"


@lru_cache(maxsize=8)
def pkcs12_de_teste(vence_em: dt.datetime | None = None) -> bytes:
    """Válido por um ano até `vence_em`.

    O padrão vence daqui a 400 dias: longe do alerta de 30 dias (os testes assinam numa data fixa, que não
    passa de hoje) e válido agora, quando assinatura_intacta confere a assinatura.
    """
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "APYB TESTE AUTOASSINADO")])
    agora = dt.datetime.now(dt.timezone.utc)
    fim = vence_em or agora + dt.timedelta(days=400)
    certificado = (
        x509.CertificateBuilder()
        .subject_name(nome)
        .issuer_name(nome)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(min(agora, fim) - dt.timedelta(days=365))
        .not_valid_after(fim)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(chave, hashes.SHA256())
    )
    return pkcs12.serialize_key_and_certificates(
        b"teste", chave, certificado, None, serialization.BestAvailableEncryption(SENHA)
    )
