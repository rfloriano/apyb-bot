"""Configuração das declarações, lida do ambiente (variáveis ou .env)."""

from dataclasses import dataclass, field

from decouple import config as ambiente


def ler_mapa(texto: str) -> dict[str, str]:
    """'price_a=Efetivo,price_b=Estudante' -> {'price_a': 'Efetivo', 'price_b': 'Estudante'}"""
    mapa = {}
    for par in (p.strip() for p in texto.split(",")):
        if not par:
            continue
        chave, _, valor = par.partition("=")
        if not chave.strip() or not valor.strip():
            raise ValueError(f"Par inválido: {par!r} (use price_id=Categoria)")
        chave = chave.strip()
        if chave in mapa:
            raise ValueError(f"Preço repetido: {chave!r}")
        mapa[chave] = valor.strip()
    return mapa


@dataclass(frozen=True)
class Config:
    """Configuração das declarações; valores inválidos são recusados já na criação."""

    presidente_nome: str
    presidente_cargo: str = "Presidente"
    razao_social: str = "Associação Python Brasil"
    cnpj: str = "09.344.485/0001-05"
    site: str = "https://apyb.python.org.br/"
    contato: str = "diretoria@python.org.br"
    diretoria_email: str = "diretoria@python.org.br"
    verificar_url: str = "https://apyb.python.org.br/declaracoes/verificar/"
    signing_mode: str = "manual"  # manual | ecnpj
    legacy_first_payment: str = "confirmed"  # any | confirmed
    categorias_por_preco: dict[str, str] = field(default_factory=dict)
    retencao_anos: int = 5
    limite_por_email_dia: int = 1  # 0 = sem limite
    limite_por_ip_dia: int = 20  # 0 = sem limite
    url_pdf_segundos: int = 300
    endereco_auto_aplicar: bool = False

    def __post_init__(self) -> None:
        if not self.presidente_nome.strip():
            raise ValueError("PRESIDENTE_NOME é obrigatório")
        if self.signing_mode not in ("manual", "ecnpj"):
            raise ValueError("SIGNING_MODE deve ser manual ou ecnpj")
        if self.legacy_first_payment not in ("any", "confirmed"):
            raise ValueError("LEGACY_FIRST_PAYMENT deve ser any ou confirmed")
        for nome in ("retencao_anos", "url_pdf_segundos"):
            if getattr(self, nome) < 1:
                raise ValueError(f"{nome.upper()} deve ser maior ou igual a 1")
        for nome in ("limite_por_email_dia", "limite_por_ip_dia"):
            if getattr(self, nome) < 0:
                raise ValueError(f"{nome.upper()} deve ser maior ou igual a 0 (0 = sem limite)")

    @classmethod
    def do_ambiente(cls) -> "Config":
        """Lê das variáveis de ambiente (ou do .env); só PRESIDENTE_NOME é obrigatória."""
        return cls(
            presidente_nome=ambiente("PRESIDENTE_NOME").strip(),
            presidente_cargo=ambiente("PRESIDENTE_CARGO", default="Presidente"),
            diretoria_email=ambiente("DIRETORIA_EMAIL", default="diretoria@python.org.br"),
            verificar_url=ambiente(
                "VERIFICAR_URL", default="https://apyb.python.org.br/declaracoes/verificar/"
            ),
            signing_mode=ambiente("SIGNING_MODE", default="manual"),
            legacy_first_payment=ambiente("LEGACY_FIRST_PAYMENT", default="confirmed"),
            categorias_por_preco=ler_mapa(ambiente("CATEGORIAS_POR_PRECO", default="")),
            retencao_anos=ambiente("RETENCAO_ANOS", default=5, cast=int),
            limite_por_email_dia=ambiente("LIMITE_POR_EMAIL_DIA", default=1, cast=int),
            limite_por_ip_dia=ambiente("LIMITE_POR_IP_DIA", default=20, cast=int),
            url_pdf_segundos=ambiente("URL_PDF_SEGUNDOS", default=300, cast=int),
            endereco_auto_aplicar=ambiente("ENDERECO_AUTO_APLICAR", default=False, cast=bool),
        )
