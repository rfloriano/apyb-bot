import httpx
import pytest

from apyb.declaracoes.captcha import SITEVERIFY, verificar_turnstile


def servidor(recebidos: list, status=200, corpo=None):
    def responder(request: httpx.Request) -> httpx.Response:
        recebidos.append(request)
        return httpx.Response(status, json={"success": True} if corpo is None else corpo)

    return httpx.MockTransport(responder)


def test_captcha_valido_envia_segredo_resposta_e_ip():
    recebidos = []
    assert verificar_turnstile("resposta", "segredo", "203.0.113.7", transport=servidor(recebidos))
    assert verificar_turnstile("resposta", "segredo", None, transport=servidor(recebidos))
    assert str(recebidos[0].url) == SITEVERIFY
    corpo = recebidos[0].content.decode()
    assert "secret=segredo" in corpo and "response=resposta" in corpo and "remoteip=203.0.113.7" in corpo
    assert "remoteip" not in recebidos[1].content.decode()  # sem IP, não envia remoteip
    # Resposta vazia nem consulta.
    assert not verificar_turnstile("", "segredo", None, transport=servidor(recebidos))
    assert len(recebidos) == 2


def _sem_rede(request):
    raise httpx.ConnectError("sem rede", request=request)


@pytest.mark.parametrize(
    "transporte",
    [
        servidor([], corpo={"success": False}),
        httpx.MockTransport(_sem_rede),  # falha de rede conta como inválido
        servidor([], status=500),  # status de erro com success true
        # Corpo que não é exatamente sucesso.
        *[servidor([], corpo=corpo) for corpo in ({"success": "true"}, {"success": 1}, [True], "success")],
        httpx.MockTransport(lambda request: httpx.Response(200, json=None)),
    ],
)
def test_captcha_invalido(transporte):
    assert not verificar_turnstile("resposta", "segredo", None, transport=transporte)
