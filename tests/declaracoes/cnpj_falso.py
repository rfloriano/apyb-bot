"""BrasilAPI, CNPJ.ws e ViaCEP falsos para httpx.MockTransport, com os dados públicos do CNPJ da APyB."""

import copy

import httpx

from apyb.declaracoes.fontes_cnpj import FontesCnpj

BRASILAPI_OK = {
    "razao_social": "ASSOCIACAO PYTHON BRASIL",
    "descricao_situacao_cadastral": "ATIVA",
    "descricao_tipo_de_logradouro": "RUA",
    "logradouro": "JOSE TOVAZZI",
    "numero": "417",
    "complemento": "",
    "bairro": "BELA VISTA",
    "cep": "95072342",
    "municipio": "CAXIAS DO SUL",
    "uf": "RS",
}
CNPJWS_OK = {
    "razao_social": "ASSOCIACAO PYTHON BRASIL",
    "atualizado_em": "2026-11-14T03:00:00.000Z",
    "estabelecimento": {
        "situacao_cadastral": "Ativa",
        "tipo_logradouro": "RUA",
        "logradouro": "JOSE TOVAZZI",
        "numero": "417",
        "complemento": None,
        "bairro": "BELA VISTA",
        "cep": "95072342",
        "cidade": {"nome": "Caxias do Sul"},
        "estado": {"sigla": "RS"},
    },
}
VIACEP_OK = {
    "95072342": {
        "cep": "95072-342",
        "logradouro": "Rua José Tovazzi",
        "complemento": "",
        "bairro": "Bela Vista",
        "localidade": "Caxias do Sul",
        "uf": "RS",
    },
}
LINHA_ATUAL = "Rua José Tovazzi, 417, Bela Vista - Caxias do Sul - RS, CEP 95.072-342"
LINHA_FLORES = "Rua das Flores, 10, Centro - Caxias do Sul - RS, CEP 95.020-000"


class CnpjFalso:
    """brasilapi/cnpjws: um dicionário (resposta 200) ou um int (status de erro).
    viacep: {cep: resposta}; CEP ausente responde {"erro": "true"}; um int simula falha."""

    def __init__(self):
        self.brasilapi = copy.deepcopy(BRASILAPI_OK)
        self.cnpjws = copy.deepcopy(CNPJWS_OK)
        self.viacep = copy.deepcopy(VIACEP_OK)
        self.chamadas: list[str] = []

    def mudar_endereco(self, *, logradouro, numero, bairro, cep, tipo="RUA", viacep=None):
        self.brasilapi.update(
            descricao_tipo_de_logradouro=tipo, logradouro=logradouro, numero=numero, bairro=bairro, cep=cep
        )
        self.cnpjws["estabelecimento"].update(
            tipo_logradouro=tipo, logradouro=logradouro, numero=numero, bairro=bairro, cep=cep
        )
        if viacep is not None:
            self.viacep[cep] = viacep

    def mudar_para_flores(self):
        """O cadastro passa a ter o endereço de LINHA_FLORES."""
        self.mudar_endereco(
            logradouro="DAS FLORES",
            numero="10",
            bairro="CENTRO",
            cep="95020000",
            viacep={
                "logradouro": "Rua das Flores",
                "complemento": "",
                "bairro": "Centro",
                "localidade": "Caxias do Sul",
                "uf": "RS",
            },
        )

    def fora_do_ar(self):
        self.brasilapi = 503
        self.cnpjws = 503

    @staticmethod
    def _responder(corpo):
        if isinstance(corpo, int):
            return httpx.Response(corpo, json={"message": "falha simulada"})
        return httpx.Response(200, json=corpo)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.chamadas.append(host)
        if host == "brasilapi.com.br":
            return self._responder(self.brasilapi)
        if host == "publica.cnpj.ws":
            return self._responder(self.cnpjws)
        if host == "viacep.com.br":
            if isinstance(self.viacep, int):
                return httpx.Response(self.viacep)
            cep = request.url.path.split("/")[2]
            return httpx.Response(200, json=self.viacep.get(cep, {"erro": "true"}))
        return httpx.Response(404)

    def fontes(self) -> FontesCnpj:
        return FontesCnpj(transport=httpx.MockTransport(self))
