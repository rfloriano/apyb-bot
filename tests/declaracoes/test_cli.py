import io
import json
import logging
import socket
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timezone

import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    NoRegionError,
    ProfileNotFound,
)
from click.testing import CliRunner

from apyb.cli import cli
from apyb.declaracoes import cli as comandos
from apyb.declaracoes.documento import NomeLongoDemais, NomeSemGlifo
from apyb.declaracoes.entrega import ErroEnvio
from apyb.declaracoes.handler import tratar
from apyb.declaracoes.legado import RegistroLegado
from apyb.declaracoes.modelo import Status, hash_email
from apyb.declaracoes.montagem import ConfiguracaoAusente
from apyb.declaracoes.stripe_fonte import ErroStripe

from .cnpj_falso import LINHA_ATUAL, CnpjFalso
from .conftest import assinar_no_govbr
from .legado_falso import LegadoFalso

AUTOR = "arn:aws:iam::123456789012:user/diretoria-teste"
FULANA = f"Fulana de Tal (via {AUTOR})"  # --autor e a identidade AWS
ANA = ("--email", "ana@exemplo.org")


class Comandos:
    """Roda os comandos como a diretoria. ok e falha conferem o código de saída e devolvem a saída."""

    def __init__(self):
        self.runner = CliRunner()

    def __call__(self, *argumentos, **extras):
        return self.runner.invoke(cli, list(argumentos), **extras)

    def ok(self, *argumentos, **extras) -> str:
        resultado = self(*argumentos, **extras)
        assert resultado.exit_code == 0, resultado.output
        return resultado.output

    def falha(self, *argumentos, codigo=1, **extras) -> str:
        resultado = self(*argumentos, **extras)
        assert resultado.exit_code == codigo, resultado.output
        return resultado.output


@pytest.fixture
def rodar(ambiente, monkeypatch):
    monkeypatch.setattr(comandos.montagem, "servico_padrao", lambda: ambiente.servico())
    monkeypatch.setattr(comandos.montagem, "emitir_na_funcao", lambda: False)  # nunca a AWS de verdade
    monkeypatch.setattr(comandos, "identidade_aws", lambda: AUTOR)
    ambiente.fontes = CnpjFalso().fontes()
    return Comandos()


def test_ajuda_lista_os_comandos_sem_o_aviso_de_dsa_do_pyhanko(rodar):
    saida = rodar.ok("--help")
    for comando in (
        "legado:exportar legado:remover declaracoes:emitir declaracoes:publicar declaracoes:ajustar-data "
        "declaracoes:remover-ajuste declaracoes:revogar declaracoes:reenviar declaracoes:buscar "
        "declaracoes:pendentes instituicao:mostrar instituicao:atualizar-endereco instituicao:complemento "
        "instituicao:sincronizar instituicao:aprovar-endereco github:new-discussion-notification"
    ).split():
        assert comando in saida
    r = subprocess.run([sys.executable, "-m", "apyb.cli", "--help"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "legado:remover" in r.stdout
    assert "DSA is deprecated" not in r.stderr and "CryptographyDeprecationWarning" not in r.stderr


# Base legada -------------------------------------------------------------------------------------------------


@pytest.fixture
def destino_legado(ambiente, monkeypatch):
    monkeypatch.setattr(comandos.montagem, "registros_padrao", lambda: ambiente.registros)
    monkeypatch.setattr(comandos.montagem, "nome_da_tabela", lambda: "tabela-teste")
    return ambiente.registros


def _legados(registros):
    return [k for k in registros.itens if k.startswith("legado#")]


def test_legado_exportar(rodar, destino_legado, monkeypatch, tmp_path):
    origem = LegadoFalso(tmp_path / "origem.db")
    origem.membro(
        "ana@exemplo.org",
        "Ana",
        "Souza",
        pagamentos=[
            ("2016-03-10 15:00:00", "2017-03-10 15:00:00", [("2016-03-10 15:00:00", "3")]),
        ],
    )
    dsns = []
    monkeypatch.setattr(
        comandos, "_conectar_legado", lambda dsn: dsns.append(dsn) or sqlite3.connect(tmp_path / "origem.db")
    )
    recusado = rodar.falha("legado:exportar", "--dsn", "x", input="n\n")
    assert "Gravar 1 pessoas na tabela tabela-teste" in recusado and "importadas" not in recusado
    assert _legados(destino_legado) == []
    saida = rodar.ok("legado:exportar", "--dsn", "postgresql://localhost/associadosdb", input="y\n")
    assert "1 pessoas importadas na tabela tabela-teste" in saida
    assert destino_legado.legado("ana@exemplo.org").nome == "Ana Souza"
    assert "ana@exemplo.org" not in str(destino_legado.itens)
    # --sim pula a pergunta, e o DSN pode vir do ambiente.
    destino_legado.remover_legado("ana@exemplo.org")
    saida = rodar.ok("legado:exportar", "--sim", env={"LEGADO_DSN": "postgresql://localhost/outro"})
    assert "Gravar" not in saida and "1 pessoas importadas" in saida
    assert destino_legado.legado("ana@exemplo.org") is not None
    assert dsns == ["x", "postgresql://localhost/associadosdb", "postgresql://localhost/outro"]
    ajuda = rodar.ok("legado:exportar", "--help")
    assert "PGPASSWORD" in ajuda and "--saida" not in ajuda


def test_legado_exportar_sem_utf8_ou_com_dsn_invalido_explica_sem_traceback(
    rodar, destino_legado, monkeypatch, tmp_path
):
    pytest.importorskip("psycopg")
    # O libpq repete o trecho do DSN que não entendeu, que aqui seria parte da senha.
    for dsn in (
        "postgresql://diretoria:S3nha Secreta@127.0.0.1/associadosdb",
        "host=127.0.0.1 dbname=associadosdb password=S3nha Secreta",
    ):
        saida = rodar.falha("legado:exportar", "--dsn", dsn, "--sim")
        assert "O --dsn não está num formato válido" in saida
        assert "S3nha" not in saida and "Secreta" not in saida

    def nao_utf8(origem):
        raise ValueError("O banco legado precisa estar em UTF-8: recrie com createdb -E UTF8 ...")

    monkeypatch.setattr(comandos, "_conectar_legado", lambda dsn: LegadoFalso(tmp_path / "o.db").con)
    monkeypatch.setattr(comandos, "ler_legado", nao_utf8)
    saida = rodar.falha("legado:exportar", "--dsn", "x", "--sim")
    assert "UTF-8" in saida and "Traceback" not in saida
    assert _legados(destino_legado) == []


@pytest.mark.parametrize(
    "dsn, senha_no_erro",
    [
        ("postgresql://diretoria:S3nha-Secreta@127.0.0.1:{porta}/associadosdb", False),
        ("host=127.0.0.1 port={porta} dbname=associadosdb user=diretoria password=S3nha-Secreta", False),
        # Se a mensagem do erro citar a senha (também codificada na URL), o traceback a troca por ***.
        ("postgresql://diretoria:S3nha%2FSecreta@127.0.0.1:{porta}/associadosdb", True),
    ],
)
def test_legado_exportar_com_o_banco_fora_do_ar(rodar, destino_legado, monkeypatch, dsn, senha_no_erro):
    psycopg = pytest.importorskip("psycopg")
    if senha_no_erro:

        def conectar(dsn):
            raise psycopg.OperationalError("falhou com a senha S3nha/Secreta (S3nha%2FSecreta)")

        monkeypatch.setattr(comandos, "_conectar_legado", conectar)
    with socket.socket() as soquete:  # uma porta local livre, em que ninguém escuta depois de fechada
        soquete.bind(("127.0.0.1", 0))
        porta = soquete.getsockname()[1]
    saida = rodar.falha("legado:exportar", "--dsn", dsn.format(porta=porta), "--sim")
    assert "Traceback (most recent call last)" in saida and "psycopg.OperationalError" in saida
    assert (
        f"Error: Não foi possível conectar ao banco legado (127.0.0.1:{porta}/associadosdb): OperationalError. "
        "Confira se o PostgreSQL está rodando e se o --dsn está certo."
    ) in saida
    assert saida.index("Traceback") < saida.index("Não foi possível conectar")  # a mensagem clara vem depois
    assert "S3nha" not in saida
    assert _legados(destino_legado) == []


def test_legado_remover(rodar, ambiente, destino_legado, caplog):
    destino_legado.salvar_legado(
        [
            RegistroLegado(
                "ana@exemplo.org",
                "Ana Souza",
                "Efetivo",
                date(2016, 3, 1),
                date(2016, 3, 10),
                date(2017, 3, 10),
            ),
            RegistroLegado("bia@exemplo.org", "Bia Lima", None, date(2019, 5, 2), None, None),
        ],
        datetime(2026, 12, 4, tzinfo=timezone.utc),
    )
    antes = dict(destino_legado.itens)
    caplog.set_level(logging.INFO)
    ninguem = rodar.falha("legado:remover", "--email", "ninguem@exemplo.org", "--motivo", "teste")
    assert "Não há registro na base legada para esse e-mail" in ninguem
    assert "Apagar" not in ninguem and "Ana" not in ninguem and "Bia" not in ninguem
    argumentos = (
        "legado:remover",
        "--email",
        " Ana@Exemplo.org",
        "--motivo",
        "pedido da pessoa",
        "--autor",
        "Fulana de Tal",
    )
    assert "removido" not in rodar.falha(*argumentos, input="n\n")
    assert destino_legado.itens == antes and "removido" not in caplog.text
    saida = rodar.ok(*argumentos, input="y\n")
    assert (
        "Registro na base legada (tabela tabela-teste): Ana Souza | categoria: Efetivo | primeiro pagamento: "
        "2016-03-01 | confirmado: 2016-03-10 | válido até: 2017-03-10"
    ) in saida
    assert "Apagar este registro?" in saida and "Registro removido da base legada. A diretoria" in saida
    assert (
        destino_legado.legado("ana@exemplo.org") is None
        and destino_legado.legado("bia@exemplo.org") is not None
    )
    assert "bia@exemplo.org" not in saida and "Bia Lima" not in saida
    # O log e o aviso à diretoria identificam a pessoa só pelo prefixo do hash; o aviso leva autor e motivo.
    assert f"pessoa={hash_email('ana@exemplo.org')[:12]}" in caplog.text
    assert hash_email("ana@exemplo.org") not in caplog.text and "exemplo.org" not in caplog.text
    [aviso] = ambiente.avisos()
    assert aviso.assunto == "[declarações] registro da base legada removido"
    assert hash_email("ana@exemplo.org")[:12] in aviso.html and "exemplo.org" not in aviso.html
    assert f"Autor: {FULANA}" in aviso.html and "Motivo: pedido da pessoa" in aviso.html
    # --sim pula a pergunta.
    saida = rodar.ok("legado:remover", "--email", "bia@exemplo.org", "--motivo", "teste", "--sim")
    assert (
        "Registro na base legada (tabela tabela-teste): Bia Lima | categoria: - | "
        "primeiro pagamento: 2019-05-02 | confirmado: - | válido até: -"
    ) in saida
    assert "Apagar" not in saida and "Registro removido da base legada." in saida
    assert _legados(destino_legado) == []
    rodar.falha("legado:remover", *ANA, codigo=2)  # --motivo é obrigatório
    destino_legado.salvar_legado(
        [RegistroLegado("cris@exemplo.org", "Cris", None, None, None, None)],
        datetime(2026, 12, 4, tzinfo=timezone.utc),
    )
    assert "Informe o motivo" in rodar.falha(
        "legado:remover", "--email", "cris@exemplo.org", "--motivo", " ", "--sim"
    )
    assert destino_legado.legado("cris@exemplo.org") is not None
    ajuda = " ".join(rodar.ok("legado:remover", "--help").split())
    assert "sobrescreve" in ajuda and "nunca apaga" in ajuda


# Declarações -------------------------------------------------------------------------------------------------


def test_emitir(rodar, ambiente, monkeypatch):
    ambiente.associada()
    assert rodar.ok("declaracoes:emitir", *ANA) == "emitida em 2026-12-04T12:00 | emitida\n"
    assert "Nenhuma assinatura ativa" in rodar.falha("declaracoes:emitir", "--email", "ninguem@exemplo.org")
    # Nome sem glifo vira erro claro; um erro de programação não é engolido.
    ambiente.associada(email="jp@exemplo.org", nome="田中 太郎", cliente="cus_jp")
    sem_glifo = rodar.falha("declaracoes:emitir", "--email", "jp@exemplo.org")
    assert "田" in sem_glifo and "Stripe" in sem_glifo
    servico = ambiente.servico()
    monkeypatch.setattr(comandos.montagem, "servico_padrao", lambda: servico)

    def outro_erro(associacao, ao_gravar=None):
        raise ValueError("erro de programação")

    monkeypatch.setattr(servico, "emitir", outro_erro)
    assert isinstance(rodar("declaracoes:emitir", *ANA).exception, ValueError)


def test_publicar_e_revogar(rodar, ambiente, tmp_path):
    ambiente.signing_mode = "manual"
    ambiente.associada()
    for dia in (4, 5):
        ambiente.agora = datetime(2026, 12, dia, 15, 0, tzinfo=timezone.utc)
        assert "aguardando_assinatura" in rodar.ok("declaracoes:emitir", *ANA)
    _, segunda = ambiente.declaracoes()
    assinado = tmp_path / "assinado.pdf"
    assinado.write_bytes(assinar_no_govbr(ambiente.arquivos.ler(segunda.original_chave)))
    publicar = ("declaracoes:publicar", "--email", "Ana@Exemplo.org", str(assinado))
    assert "--emitida-em" in rodar.falha(*publicar)
    assert "Declaração de Ana Souza, emitida em 2026-12-05T12:00, publicada e enviada. SHA-256: " in rodar.ok(
        *publicar, "--emitida-em", "2026-12-05"
    )
    assert ambiente.registros.por_token(segunda.token).status == Status.EMITIDA
    assert "aguarda assinatura" in rodar.falha(*publicar, "--emitida-em", "2026-12-05")
    rodar.falha("declaracoes:publicar", "--email", "ninguem@exemplo.org", str(assinado))
    rodar.falha("declaracoes:publicar", str(assinado), codigo=2)  # --email é obrigatório
    revogada = rodar.ok(
        "declaracoes:revogar", *ANA, "--motivo", "teste", "--emitida-em", "2026-12-05", "--sim"
    )
    assert "Declaração emitida em 2026-12-05T12:00 revogada." in revogada
    assert ambiente.registros.por_token(segunda.token).status == Status.REVOGADA
    assert ambiente.registros.por_token(segunda.token).revogada_por == AUTOR


def test_publicar_forcado(rodar, ambiente, tmp_path):
    ambiente.signing_mode = "manual"
    ambiente.associada()
    rodar.ok("declaracoes:emitir", *ANA)
    [pendente] = ambiente.declaracoes()
    arquivo = tmp_path / "reescrito.pdf"
    arquivo.write_bytes(
        assinar_no_govbr(ambiente.arquivos.ler(pendente.original_chave)) + b"\n%lixo do gov.br\n"
    )
    publicar = ("declaracoes:publicar", *ANA, str(arquivo))
    rodar.falha(*publicar)
    assert "--motivo" in rodar.falha(*publicar, "--forcar")
    saida = rodar.ok(*publicar, "--forcar", "--motivo", "conferido à mão")
    assert "forçada" in saida and "publicada e enviada" in saida
    aviso = ambiente.avisos()[-1]
    assert AUTOR in aviso.html and "conferido à mão" in aviso.html


def test_revogar_pergunta_antes_e_revoga_a_que_mostrou(rodar, ambiente, monkeypatch):
    ambiente.associada()
    emitida = ambiente.emitir()
    recusada = rodar.falha("declaracoes:revogar", *ANA, "--motivo", "teste", input="n\n")
    assert (
        "Declaração de Ana Souza | status: emitida | emitida em 2026-12-04T12:00 | válida até 2027-12-04"
        in recusada
    )
    assert "Revogar esta declaração?" in recusada and emitida.token not in recusada
    assert ambiente.registros.por_token(emitida.token).status == Status.EMITIDA

    def confirma_enquanto_outra_aparece(texto, abort):
        ambiente.emitir(agora=datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc))
        return True

    monkeypatch.setattr(comandos.click, "confirm", confirma_enquanto_outra_aparece)
    rodar.ok("declaracoes:revogar", *ANA, "--motivo", "teste", "--autor", "Fulana de Tal")
    revogada, outra = ambiente.declaracoes()
    assert (revogada.token, revogada.status, revogada.revogada_por) == (
        emitida.token,
        Status.REVOGADA,
        FULANA,
    )
    assert outra.status == Status.EMITIDA
    inexistente = rodar.falha(
        "declaracoes:revogar", "--email", "ninguem@exemplo.org", "--motivo", "t", "--sim"
    )
    assert "Nenhuma declaração para esse e-mail" in inexistente


def test_reenviar(rodar, ambiente):
    ambiente.associada()
    emitida = ambiente.emitir()
    antes = len(ambiente.carteiro.enviadas)
    saida = rodar.ok("declaracoes:reenviar", *ANA)
    assert "Declaração emitida em 2026-12-04T12:00 reenviada." in saida and emitida.token not in saida
    assert len(ambiente.carteiro.enviadas) == antes + 1
    rodar.falha("declaracoes:reenviar", "--email", "ninguem@exemplo.org")
    rodar.ok("declaracoes:revogar", *ANA, "--motivo", "t", "--sim")
    assert "Nenhuma declaração desse e-mail está emitida" in rodar.falha("declaracoes:reenviar", *ANA)


@pytest.mark.parametrize(
    "comando",
    [
        ("declaracoes:reenviar",),
        ("declaracoes:revogar", "--motivo", "engano", "--sim"),
    ],
)
def test_varias_declaracoes_pedem_emitida_em(rodar, ambiente, comando):
    ambiente.associada()
    for hora in (15, 19):  # 12:00 e 16:00 em Brasília
        ambiente.emitir(agora=datetime(2026, 12, 4, hora, 0, tzinfo=timezone.utc))
    enviadas = len(ambiente.carteiro.enviadas)
    ambigua = rodar.falha(*comando, *ANA)
    assert "emitida em 04/12/2026 12:00 (emitida); emitida em 04/12/2026 16:00 (emitida)" in ambigua
    assert "--emitida-em" in ambigua
    assert [d.status for d in ambiente.declaracoes()] == [Status.EMITIDA] * 2
    assert len(ambiente.carteiro.enviadas) == enviadas
    escolhida = rodar.ok(
        *comando, *ANA, "--emitida-em", "2026-12-04T16:00"
    )  # a regra da escolha é do serviço
    assert "emitida em 2026-12-04T16:00" in escolhida
    for d in ambiente.declaracoes():
        assert d.token not in ambigua + escolhida


def test_buscar_ajustar_data_e_remover_ajuste(rodar, ambiente, tmp_path):
    ambiente.associada()
    primeira = ambiente.emitir()
    rodar.ok("declaracoes:revogar", *ANA, "--motivo", "teste", "--sim")
    ambiente.emitir(agora=datetime(2026, 12, 5, 13, 30, tzinfo=timezone.utc))
    saida = rodar.ok("declaracoes:buscar", "--email", " ANA@exemplo.org")
    assert saida.splitlines() == [
        "emitida em 2026-12-04T12:00 | revogada | válida até 2027-12-04",
        "emitida em 2026-12-05T10:30 | emitida | válida até 2027-12-04",
        "Ajuste de data: nenhum",
    ]
    assert primeira.token not in saida
    assert "Nenhuma declaração" in rodar.ok("declaracoes:buscar", "--email", "ninguem@exemplo.org")
    evidencia = tmp_path / "email-antigo.eml"
    evidencia.write_bytes(b"From: alguem@exemplo.org")
    assert "desde 2012-05-05" in rodar.ok(
        "declaracoes:ajustar-data",
        *ANA,
        "--desde",
        "2012-05-05",
        "--evidencia",
        str(evidencia),
        "--motivo",
        "e-mail de 2012",
        "--autor",
        "Fulana de Tal",
    )
    assert ambiente.registros.ajuste("ana@exemplo.org").autor == FULANA
    assert (
        f"Ajuste de data: desde 2012-05-05, por {FULANA} em 2026-12-05 (1 evidência(s) guardada(s))"
        in rodar.ok("declaracoes:buscar", *ANA)
    )
    remover = ("declaracoes:remover-ajuste", *ANA, "--motivo", "pedido da pessoa")
    recusado = rodar.falha(*remover, input="n\n")
    assert "desde 2012-05-05" in recusado and "1 evidência" in recusado
    assert ambiente.registros.ajuste("ana@exemplo.org") is not None
    assert "Ajuste removido" in rodar.ok(*remover, input="y\n")
    assert ambiente.registros.ajuste("ana@exemplo.org") is None
    assert AUTOR in ambiente.avisos()[-1].html
    assert "Não há ajuste" in rodar.falha(*remover, "--sim")
    rodar.falha("declaracoes:remover-ajuste", *ANA, codigo=2)  # --motivo é obrigatório


def test_pendentes(rodar, ambiente):
    assert "Nenhuma declaração aguardando assinatura" in rodar.ok("declaracoes:pendentes")
    ambiente.signing_mode = "manual"
    ambiente.associada()
    ambiente.associada(email="bia@exemplo.org", nome="Bia Lima", cliente="cus_bia")
    rodar.ok("declaracoes:emitir", *ANA)
    rodar.ok("declaracoes:emitir", "--email", "bia@exemplo.org")
    rodar.ok("declaracoes:revogar", *ANA, "--motivo", "engano", "--sim")
    assert rodar.ok("declaracoes:pendentes").splitlines() == [
        "bia@exemplo.org | Bia Lima | emitida em 2026-12-04T12:00"
    ]


class LambdaQueRodaOHandler:
    """Faz o papel da função implantada: o evento vai para handler.tratar com o serviço do teste."""

    def __init__(self, servico):
        self.servico, self.invocacoes = servico, []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.invocacoes.append(InvocationType)
        resposta = tratar(json.loads(Payload), self.servico)
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(resposta).encode())}


def test_emitir_no_modo_ecnpj_roda_na_lambda(rodar, ambiente, monkeypatch):
    ambiente.associada()
    funcao = LambdaQueRodaOHandler(ambiente.servico())
    monkeypatch.setattr(comandos.montagem, "emitir_na_funcao", lambda: True)
    monkeypatch.setattr(comandos.montagem, "_cliente_lambda_sincrono", lambda: funcao)
    monkeypatch.setattr(
        comandos.montagem,
        "servico_padrao",
        lambda: pytest.fail("montou o serviço (e o e-CNPJ) na máquina de quem roda"),
    )
    saida = rodar.ok("declaracoes:emitir", *ANA)
    assert saida == "emitida em 2026-12-04T12:00 | emitida (emitida pela função na AWS)\n"
    assert len(ambiente.carteiro.para("ana@exemplo.org")) == 1
    assert "Nenhuma assinatura ativa" in rodar.falha("declaracoes:emitir", "--email", "ninguem@exemplo.org")
    assert funcao.invocacoes == ["RequestResponse", "RequestResponse"]


@pytest.mark.parametrize(
    "erro, esperado",
    [
        (ErroStripe("Stripe indisponível"), "Stripe indisponível"),
        (ErroEnvio("SMTP recusou"), "SMTP recusou"),
        (ConfiguracaoAusente("defina DECLARACOES_FUNCAO"), "DECLARACOES_FUNCAO"),
        (NomeSemGlifo({"☃"}), "caracteres"),
        (NomeLongoDemais(), "longo demais"),
        (NoCredentialsError(), "credenciais"),
        (NoRegionError(), "Região"),
        (ProfileNotFound(profile="x"), "perfil"),
        (
            ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "ana@exemplo.org"}}, "GetItem"
            ),
            "AccessDeniedException",
        ),
        (
            EndpointConnectionError(endpoint_url="https://x.invalid/ana@exemplo.org"),
            "EndpointConnectionError",
        ),
    ],
)
def test_erros_viram_mensagens_curtas(rodar, monkeypatch, erro, esperado):
    def falha():
        raise erro

    monkeypatch.setattr(comandos.montagem, "servico_padrao", falha)
    saida = rodar.falha("instituicao:mostrar")
    assert esperado in saida
    assert "Traceback" not in saida and "ana@exemplo.org" not in saida


# Instituição -------------------------------------------------------------------------------------------------


def test_comandos_da_instituicao(rodar, ambiente):
    assert LINHA_ATUAL in rodar.ok(
        "instituicao:atualizar-endereco",
        "--logradouro",
        "Rua José Tovazzi",
        "--numero",
        "417",
        "--bairro",
        "Bela Vista",
        "--cep",
        "95072-342",
        "--municipio",
        "Caxias do Sul",
        "--uf",
        "rs",
        "--motivo",
        "cadastro do CNPJ",
    )
    rodar.ok("instituicao:complemento", "Loja 5, sala 025", "--autor", "Fulana de Tal")
    assert "Loja 5, sala 025" in rodar.ok("instituicao:mostrar")
    rodar.falha("instituicao:complemento")  # o complemento ou --remover
    rodar.ok("instituicao:complemento", "--remover")
    assert "Complemento manual: -" in rodar.ok("instituicao:mostrar")
    assert [h["autor"] for h in ambiente.registros.instituicao()["historico"]][-3:] == [AUTOR, FULANA, AUTOR]


def _endereco(**mudancas):
    campos = {
        "--logradouro": "Rua José Tovazzi",
        "--numero": "417",
        "--bairro": "Bela Vista",
        "--cep": "95072342",
        "--municipio": "Caxias do Sul",
        "--uf": "RS",
        "--motivo": "teste",
        **mudancas,
    }
    return ["instituicao:atualizar-endereco", *(parte for par in campos.items() for parte in par)]


@pytest.mark.parametrize(
    "campo, valor, mensagem",
    [
        ("--cep", "٩٥٠٧٢٣٤٢", "CEP"),
        ("--cep", "9507234", "CEP"),
        ("--uf", "R1", "UF"),
        ("--uf", "RSS", "UF"),
        ("--uf", "ÇÃ", "UF"),
        ("--logradouro", "   ", "logradouro"),
        ("--numero", " ", "numero"),
        ("--bairro", "", "bairro"),
        ("--municipio", "  ", "municipio"),
    ],
)
def test_validacoes_do_endereco(rodar, ambiente, campo, valor, mensagem):
    antes = ambiente.registros.instituicao()
    assert mensagem in rodar.falha(*_endereco(**{campo: valor}))
    assert ambiente.registros.instituicao() == antes


def test_atualizar_endereco_confere_o_cep(rodar):
    recusado = rodar.falha(*_endereco(**{"--logradouro": "Rua Errada"}))
    assert "Rua José Tovazzi" in recusado and "--forcar" in recusado
    assert "Rua Errada, 417" in rodar.ok(*_endereco(**{"--logradouro": "Rua Errada"}), "--forcar")


def test_sincronizar_e_aprovar(rodar, ambiente):
    cnpj = CnpjFalso()
    cnpj.fora_do_ar()
    ambiente.fontes = cnpj.fontes()
    assert "não responderam" in rodar.falha("instituicao:sincronizar")
    cnpj = CnpjFalso()
    cnpj.mudar_para_flores()
    ambiente.fontes = cnpj.fontes()
    antes = ambiente.registros.instituicao()
    # Sem --aplicar é só uma simulação: mostra a diferença, não grava, não avisa e não deixa pendência.
    saida = rodar.ok("instituicao:sincronizar")
    assert "Simulação (nada foi gravado): diferente" in saida
    assert "Rua das Flores, 10" in saida and "Rua José Tovazzi, 417" in saida
    assert "Situação cadastral: ATIVA" in saida and "--aplicar" in saida
    assert ambiente.registros.instituicao() == antes
    assert ambiente.carteiro.enviadas == []
    rodar.falha("instituicao:aprovar-endereco")  # nada pendente
    assert "aplicado" in rodar.ok("instituicao:sincronizar", "--aplicar")
    assert "Rua das Flores, 10" in rodar.ok("instituicao:mostrar")
    assert ambiente.registros.instituicao()["historico"][-1]["autor"] == AUTOR
