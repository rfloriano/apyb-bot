"""Comandos da diretoria (apyb-bot ...). Usam as credenciais AWS de quem roda; ver README."""

from __future__ import annotations

import functools
import logging
import os
import sys
import traceback
import warnings
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar
from urllib.parse import quote

import click
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError, NoRegionError, ProfileNotFound
from cryptography.utils import CryptographyDeprecationWarning

# O pyHanko (montagem -> assinatura) importa as classes de DSA do cryptography, que avisa da descontinuação a
# cada comando. Só esse aviso é silenciado, antes dos imports abaixo (daí a exceção ao E402).
# ruff: noqa: E402
warnings.filterwarnings("ignore", message="DSA is deprecated", category=CryptographyDeprecationWarning)

from . import montagem
from .aws import identidade_aws
from .datas import FUSO, iso_minuto
from .documento import NomeLongoDemais, NomeSemGlifo
from .entrega import ErroEnvio
from .instituicao import SemEnderecoPendente
from .legado import ler as ler_legado
from .modelo import Endereco
from .montagem import ConfiguracaoAusente
from .servico import DeclaracaoNaoEncontrada, OperacaoInvalida
from .stripe_fonte import ErroStripe

if TYPE_CHECKING:
    import psycopg

log = logging.getLogger(__name__)

P = ParamSpec("P")
R = TypeVar("R")


def _erros_amigaveis(comando: Callable[P, R]) -> Callable[P, R]:
    """Traduz falhas de infraestrutura em mensagens curtas, sem traceback e sem texto que possa ter e-mail."""

    @functools.wraps(comando)
    def envolvido(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return comando(*args, **kwargs)
        except (ErroStripe, ErroEnvio, ConfiguracaoAusente) as erro:
            raise click.ClickException(str(erro)) from erro
        except (NomeSemGlifo, NomeLongoDemais) as erro:
            raise click.ClickException(f"{erro}. Corrija o nome na Stripe e tente de novo.") from erro
        except NoCredentialsError as erro:
            raise click.ClickException(
                "Sem credenciais AWS. Entre com seu perfil (AWS_PROFILE ou aws sso login) e tente de novo."
            ) from erro
        except NoRegionError as erro:
            raise click.ClickException(
                "Região AWS não definida. Defina AWS_DEFAULT_REGION (ex.: sa-east-1)."
            ) from erro
        except ProfileNotFound as erro:
            raise click.ClickException("O perfil AWS informado em AWS_PROFILE não existe.") from erro
        except ClientError as erro:
            codigo = erro.response.get("Error", {}).get("Code", "desconhecido")
            raise click.ClickException(f"A AWS recusou a chamada (código: {codigo}).") from erro
        except BotoCoreError as erro:
            raise click.ClickException(f"Falha ao falar com a AWS ({type(erro).__name__}).") from erro

    return envolvido


EMITIDA_EM = click.option(
    "--emitida-em",
    default=None,
    metavar="AAAA-MM-DD[THH:MM]",
    help="Escolhe entre as declarações do e-mail pela data de emissão ou, se forem do mesmo dia, pela data e "
    "hora (hora de Brasília)",
)


def _autor(autor: str | None) -> str:
    """Quem fica no histórico: a identidade AWS, mais o nome dado em --autor (se houver)."""
    identidade = identidade_aws()
    return f"{autor} (via {identidade})" if autor else identidade


def _conectar_legado(dsn: str) -> psycopg.Connection[tuple[Any, ...]]:
    try:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
    except ImportError as erro:
        raise click.ClickException("Instale o extra do legado: poetry install --extras legado") from erro
    try:
        conninfo_to_dict(dsn)
    except psycopg.Error:
        # O libpq repete na mensagem o trecho que não entendeu, que pode ser parte da senha: não é mostrada.
        raise click.ClickException(
            'O --dsn não está num formato válido. Use postgresql://host:porta/banco ou "host=... port=... '
            'dbname=..." (a senha vem de PGPASSWORD ou ~/.pgpass).'
        ) from None
    return psycopg.connect(dsn)


def _erros_do_psycopg() -> tuple[type[Exception], ...]:
    """psycopg.Error, se o extra do legado estiver instalado (nos testes, a origem pode ser outro banco)."""
    try:
        import psycopg
    except ImportError:
        return ()
    return (psycopg.Error,)


def _partes_do_dsn(dsn: str) -> dict[str, Any]:
    """Os parâmetros do DSN (URI ou chave=valor), lidos pelo próprio psycopg; vazio se ele não entender."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    try:
        return conninfo_to_dict(dsn)
    except psycopg.Error:
        return {}


def _destino_do_dsn(dsn: str) -> str:
    """host:porta/banco, para as mensagens: nunca o usuário nem a senha."""
    partes = _partes_do_dsn(dsn)
    host = partes.get("host") or os.environ.get("PGHOST") or "localhost"
    porta = partes.get("port") or os.environ.get("PGPORT") or "5432"
    banco = partes.get("dbname") or os.environ.get("PGDATABASE") or "?"
    return f"{host}:{porta}/{banco}"


def _traceback_sem_senha(dsn: str) -> None:
    """Como traceback.print_exc() (a exceção em curso, no stderr), mas com a senha do DSN trocada por ***."""
    texto = traceback.format_exc()
    senha = _partes_do_dsn(dsn).get("password")
    if senha:
        for forma in {senha, quote(senha, safe="")}:
            texto = texto.replace(forma, "***")
    print(texto, end="", file=sys.stderr)


@click.command("legado:exportar")
@click.option(
    "--dsn",
    required=True,
    envvar="LEGADO_DSN",
    help="Banco com o dump restaurado, ex.: postgresql://localhost/associadosdb "
    "(a senha vem de PGPASSWORD ou ~/.pgpass, não da linha de comando)",
)
@click.option("--sim", is_flag=True, help="Não pergunta antes de gravar")
@_erros_amigaveis
def legado_exportar(dsn: str, sim: bool) -> None:
    """Grava a base legada mínima na tabela do serviço (sem e-mail, CPF, telefone ou endereço).

    Rodar de novo sobrescreve e nunca apaga: quem sumiu de um dump mais novo continua na tabela. Para tirar
    uma pessoa, use legado:remover.
    """
    try:
        conexao = _conectar_legado(dsn)
        try:
            pessoas = ler_legado(conexao)
        finally:
            conexao.close()
    except ValueError as erro:
        raise click.ClickException(str(erro)) from erro
    except _erros_do_psycopg() as erro:
        _traceback_sem_senha(dsn)
        raise click.ClickException(
            f"Não foi possível conectar ao banco legado ({_destino_do_dsn(dsn)}): {type(erro).__name__}. "
            "Confira se o PostgreSQL está rodando e se o --dsn está certo."
        ) from erro
    registros = montagem.registros_padrao()
    tabela = montagem.nome_da_tabela()
    if not sim:
        click.confirm(
            f"Gravar {len(pessoas)} pessoas na tabela {tabela}? Itens existentes são sobrescritos.",
            abort=True,
        )
    total = registros.salvar_legado(pessoas, datetime.now(timezone.utc))
    click.echo(f"{total} pessoas importadas na tabela {tabela}.")


def _dia_ou_traco(dia: date | None) -> str:
    return dia.isoformat() if dia else "-"


@click.command("legado:remover")
@click.option("--email", required=True)
@click.option("--motivo", required=True, help='Ex.: "pedido da pessoa por e-mail em 01/12/2026"')
@click.option("--sim", is_flag=True, help="Não pergunta antes de apagar")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def legado_remover(email: str, motivo: str, sim: bool, autor: str | None) -> None:
    """Apaga o registro de uma pessoa na base legada mínima (item legado#<hash do e-mail>) e avisa a diretoria.

    O legado:exportar sobrescreve os registros e nunca apaga: se a pessoa ainda estiver no dump, uma nova
    exportação a grava de novo, e a remoção precisa ser repetida depois dela.
    """
    servico = montagem.servico_padrao()
    tabela = montagem.nome_da_tabela()
    atual = servico.registros.legado(email)
    if atual is None:
        raise click.ClickException("Não há registro na base legada para esse e-mail; nada foi apagado.")
    click.echo(
        f"Registro na base legada (tabela {tabela}): {atual.nome or '-'} | "
        f"categoria: {atual.categoria or '-'} | "
        f"primeiro pagamento: {_dia_ou_traco(atual.primeiro_pagamento)} | "
        f"confirmado: {_dia_ou_traco(atual.primeiro_pagamento_confirmado)} | "
        f"válido até: {_dia_ou_traco(atual.ultimo_valid_until)}"
    )
    if not sim:
        click.confirm(
            "Apagar este registro? Se a pessoa ainda estiver no dump, o próximo legado:exportar a "
            "grava de novo.",
            abort=True,
        )
    try:
        removido = servico.remover_legado(email, motivo, _autor(autor))
    except OperacaoInvalida as erro:
        raise click.ClickException(str(erro)) from erro
    if not removido:
        click.echo("O registro já não existia; nada foi apagado.")
        return
    click.echo("Registro removido da base legada. A diretoria recebeu um aviso.")


@click.command("declaracoes:emitir")
@click.option("--email", required=True)
@_erros_amigaveis
def declaracoes_emitir(email: str) -> None:
    """Emite uma declaração pela diretoria, sem passar pelo site.

    No modo ecnpj, quem emite é a função na AWS (lambda:InvokeFunction): o e-CNPJ não vem para esta máquina.
    """
    if montagem.emitir_na_funcao():
        resultado = montagem.invocar_emissao(email)
        if "erro" in resultado:
            raise click.ClickException(resultado["erro"])
        try:
            emitida_em = iso_minuto(datetime.fromisoformat(resultado["emitida_em"]))
        except (KeyError, TypeError, ValueError):
            emitida_em = "?"
        click.echo(f"emitida em {emitida_em} | {resultado.get('status', '?')} (emitida pela função na AWS)")
        return
    try:
        declaracao = montagem.servico_padrao().emitir_pela_diretoria(email)
    except OperacaoInvalida as erro:
        raise click.ClickException(str(erro)) from erro
    click.echo(f"emitida em {iso_minuto(declaracao.emitida_em)} | {declaracao.status}")


@click.command("declaracoes:publicar")
@click.option("--email", required=True)
@click.argument("arquivo", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@EMITIDA_EM
@click.option(
    "--forcar",
    is_flag=True,
    help="Pula as conferências de documento e de integridade (confira o PDF à mão); exige --motivo",
)
@click.option("--motivo", default="", help="Obrigatório com --forcar; vai no aviso à diretoria")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda (com --forcar)")
@_erros_amigaveis
def declaracoes_publicar(
    email: str, arquivo: Path, emitida_em: str | None, forcar: bool, motivo: str, autor: str | None
) -> None:
    """Publica o PDF assinado no gov.br (caminho manual) e o envia à pessoa."""
    if forcar and not motivo.strip():
        raise click.ClickException("--forcar exige --motivo.")
    try:
        declaracao = montagem.servico_padrao().publicar(
            email,
            arquivo.read_bytes(),
            emitida_em,
            forcar=forcar,
            motivo=motivo,
            autor=_autor(autor) if forcar else "",
        )
    except (DeclaracaoNaoEncontrada, OperacaoInvalida) as erro:
        raise click.ClickException(str(erro)) from erro
    if forcar:
        click.echo("Publicação forçada: as conferências foram puladas e a diretoria recebeu um aviso.")
    click.echo(
        f"Declaração de {declaracao.nome}, emitida em {iso_minuto(declaracao.emitida_em)}, publicada e "
        f"enviada. SHA-256: {declaracao.sha256}"
    )


@click.command("declaracoes:ajustar-data")
@click.option("--email", required=True)
@click.option("--desde", required=True, type=click.DateTime(formats=["%Y-%m-%d"]), help="AAAA-MM-DD")
@click.option("--evidencia", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--motivo", default="")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def declaracoes_ajustar_data(
    email: str, desde: datetime, evidencia: Path, motivo: str, autor: str | None
) -> None:
    """Registra a data de entrada com evidência. Vale a mais antiga entre Stripe, legado e ajuste."""
    ajuste = montagem.servico_padrao().ajustar_data(
        email, desde.date(), evidencia.read_bytes(), evidencia.name, _autor(autor), motivo
    )
    click.echo(f"Ajuste gravado: desde {ajuste.desde.isoformat()} (evidência em {ajuste.evidencia}).")


@click.command("declaracoes:remover-ajuste")
@click.option("--email", required=True)
@click.option("--motivo", required=True, help='Ex.: "pedido da pessoa por e-mail em 01/12/2026"')
@click.option("--sim", is_flag=True, help="Não pergunta antes de apagar")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def declaracoes_remover_ajuste(email: str, motivo: str, sim: bool, autor: str | None) -> None:
    """Apaga o ajuste de data e as evidências dele (a retenção não apaga ajustes; isto é feito a pedido)."""
    servico = montagem.servico_padrao()
    atual = servico.registros.ajuste(email)
    if atual is None:
        raise click.ClickException("Não há ajuste de data para esse e-mail.")
    if not sim:
        click.echo(
            f"Ajuste: desde {atual.desde.isoformat()}, por {atual.autor}, "
            f"{1 + len(atual.anteriores)} evidência(s)"
        )
        click.confirm(
            "Apagar o ajuste e as evidências? As próximas declarações perdem essa data.", abort=True
        )
    try:
        servico.remover_ajuste(email, motivo, _autor(autor))
    except OperacaoInvalida as erro:
        raise click.ClickException(str(erro)) from erro
    click.echo("Ajuste removido, com as evidências. A diretoria recebeu um aviso.")


@click.command("declaracoes:revogar")
@click.option("--email", required=True)
@click.option("--motivo", required=True)
@EMITIDA_EM
@click.option("--sim", is_flag=True, help="Não pergunta antes de revogar")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def declaracoes_revogar(
    email: str, motivo: str, emitida_em: str | None, sim: bool, autor: str | None
) -> None:
    """Revoga uma declaração (erro, estorno). A verificação passa a mostrar "revogada"."""
    servico = montagem.servico_padrao()
    try:
        atual = servico.escolher_para_revogar(email, emitida_em)
        if not sim:
            click.echo(
                f"Declaração de {atual.nome or '-'} | status: {atual.status} | emitida em "
                f"{iso_minuto(atual.emitida_em)} | válida até {atual.valida_ate.isoformat()}"
            )
            click.confirm("Revogar esta declaração?", abort=True)
        # O minuto da que foi mostrada: se outra aparecer nesse meio-tempo, revogar recusa em vez de trocar.
        declaracao = servico.revogar(email, motivo, iso_minuto(atual.emitida_em), autor=_autor(autor))
    except (DeclaracaoNaoEncontrada, OperacaoInvalida) as erro:
        raise click.ClickException(str(erro)) from erro
    click.echo(f"Declaração emitida em {iso_minuto(declaracao.emitida_em)} revogada.")


@click.command("declaracoes:reenviar")
@click.option("--email", required=True)
@EMITIDA_EM
@_erros_amigaveis
def declaracoes_reenviar(email: str, emitida_em: str | None) -> None:
    """Manda de novo à pessoa o PDF de uma declaração já emitida (por exemplo, se o envio falhou)."""
    try:
        declaracao = montagem.servico_padrao().reenviar(email, emitida_em)
    except (DeclaracaoNaoEncontrada, OperacaoInvalida) as erro:
        raise click.ClickException(str(erro)) from erro
    click.echo(f"Declaração emitida em {iso_minuto(declaracao.emitida_em)} reenviada.")


def _dia(momento: datetime) -> str:
    return momento.astimezone(FUSO).date().isoformat()


@click.command("declaracoes:buscar")
@click.option("--email", required=True)
@_erros_amigaveis
def declaracoes_buscar(email: str) -> None:
    """Lista as declarações e o ajuste de data de um e-mail (para rastrear um envio que falhou).

    A data e a hora de emissão (hora de Brasília) são o que --emitida-em recebe nos outros comandos.
    """
    registros = montagem.servico_padrao().registros
    declaracoes = registros.declaracoes_por_email(email)
    for d in declaracoes:
        click.echo(
            f"emitida em {iso_minuto(d.emitida_em)} | {d.status} | válida até {d.valida_ate.isoformat()}"
        )
    if not declaracoes:
        click.echo("Nenhuma declaração para esse e-mail (as que passaram pela retenção já não têm e-mail).")
    ajuste = registros.ajuste(email)
    if ajuste is None:
        click.echo("Ajuste de data: nenhum")
    else:
        evidencias = 1 + len(ajuste.anteriores)
        click.echo(
            f"Ajuste de data: desde {ajuste.desde.isoformat()}, por {ajuste.autor} em {_dia(ajuste.feito_em)} "
            f"({evidencias} evidência(s) guardada(s))"
        )


@click.command("declaracoes:pendentes")
@_erros_amigaveis
def declaracoes_pendentes() -> None:
    """Lista as declarações aguardando assinatura (caminho manual), com o e-mail que o publicar recebe."""
    pendentes = montagem.servico_padrao().registros.pendentes()
    for d in pendentes:
        click.echo(f"{d.email or '-'} | {d.nome or '-'} | emitida em {iso_minuto(d.emitida_em)}")
    if not pendentes:
        click.echo("Nenhuma declaração aguardando assinatura.")


@click.command("instituicao:mostrar")
@_erros_amigaveis
def instituicao_mostrar() -> None:
    """Mostra o endereço em uso, o complemento, a fonte e o histórico recente."""
    click.echo(montagem.servico_padrao().instituicao.descrever())


@click.command("instituicao:atualizar-endereco")
@click.option("--logradouro", required=True, help='Ex.: "Rua José Tovazzi"')
@click.option("--numero", required=True)
@click.option("--bairro", required=True)
@click.option("--cep", required=True)
@click.option("--municipio", required=True)
@click.option("--uf", required=True)
@click.option("--complemento", default="")
@click.option("--motivo", required=True)
@click.option("--forcar", is_flag=True, help="Grava mesmo que o CEP não confira no ViaCEP")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def instituicao_atualizar_endereco(
    logradouro: str,
    numero: str,
    bairro: str,
    cep: str,
    municipio: str,
    uf: str,
    complemento: str,
    motivo: str,
    forcar: bool,
    autor: str | None,
) -> None:
    """Define o endereço à mão (quando as fontes estiverem erradas, atrasadas ou fora do ar).

    A sincronização semanal não troca um endereço definido à mão: se o cadastro do CNPJ divergir,
    a diretoria recebe um aviso.
    """
    cep = "".join(c for c in cep if c in "0123456789")
    if len(cep) != 8:
        raise click.ClickException("O CEP deve ter 8 dígitos (0 a 9).")
    uf = uf.strip().upper()
    if not (len(uf) == 2 and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" for c in uf)):
        raise click.ClickException("A UF deve ter exatamente duas letras (A a Z).")
    for nome, valor in (
        ("logradouro", logradouro),
        ("numero", numero),
        ("bairro", bairro),
        ("municipio", municipio),
    ):
        if not valor.strip():
            raise click.ClickException(f"O campo --{nome} não pode ficar em branco.")
    endereco = Endereco(
        logradouro=logradouro.strip(),
        numero=numero.strip(),
        bairro=bairro.strip(),
        municipio=municipio.strip(),
        uf=uf,
        cep=cep,
        complemento=complemento.strip(),
    )
    cadastro = montagem.servico_padrao().instituicao
    problemas = cadastro.conferir_cep(endereco)
    if problemas and not forcar:
        raise click.ClickException("\n".join(problemas) + "\nConfira o endereço ou use --forcar.")
    for problema in problemas:
        click.echo(f"Aviso: {problema}")
    cadastro.atualizar_endereco(endereco, _autor(autor), motivo)
    click.echo(f"Endereço atualizado: {endereco.linha()}")


@click.command("instituicao:complemento")
@click.argument("complemento", required=False, default="")
@click.option("--remover", is_flag=True)
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def instituicao_complemento(complemento: str, remover: bool, autor: str | None) -> None:
    """Define (ou remove, com --remover) o complemento, que a sincronização nunca apaga."""
    if remover == bool(complemento.strip()):
        raise click.ClickException("Informe o complemento ou --remover (um dos dois).")
    montagem.servico_padrao().instituicao.definir_complemento("" if remover else complemento, _autor(autor))
    click.echo("Complemento removido." if remover else f"Complemento: {complemento.strip()}")


@click.command("instituicao:sincronizar")
@click.option("--aplicar", is_flag=True, help="Aplica o endereço encontrado sem esperar aprovação")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda (com --aplicar)")
@_erros_amigaveis
def instituicao_sincronizar(aplicar: bool, autor: str | None) -> None:
    """Consulta o cadastro do CNPJ agora e mostra o que mudaria, sem gravar nem avisar; --aplicar aplica."""
    cadastro = montagem.servico_padrao().instituicao
    if aplicar:
        resultado = cadastro.sincronizar(aplicar=True, autor=_autor(autor))
    else:
        resultado = cadastro.sincronizar(simular=True)
    if resultado.resultado == "falha":
        raise click.ClickException(f"As fontes do cadastro do CNPJ não responderam: {resultado.detalhe}")
    if aplicar:
        click.echo(f"Resultado: {resultado.resultado}")
        click.echo(f"Antes: {resultado.em_uso.linha() if resultado.em_uso else '-'}")
    else:
        click.echo(f"Simulação (nada foi gravado): {resultado.resultado}")
        click.echo(f"Em uso: {resultado.em_uso.linha() if resultado.em_uso else '-'}")
    assert resultado.encontrado is not None  # só a falha (que já saiu acima) vem sem o endereço encontrado
    click.echo(f"No cadastro do CNPJ ({resultado.fonte}): {resultado.encontrado.linha()}")
    click.echo(f"Situação cadastral: {resultado.situacao or '-'}")
    if not aplicar and resultado.resultado == "diferente":
        click.echo("Para usar o endereço do cadastro: apyb-bot instituicao:sincronizar --aplicar")


@click.command("instituicao:aprovar-endereco")
@click.option("--autor", default=None, help="Padrão: a identidade AWS (ARN) de quem roda")
@_erros_amigaveis
def instituicao_aprovar_endereco(autor: str | None) -> None:
    """Aplica o endereço pendente encontrado no cadastro do CNPJ."""
    try:
        registro = montagem.servico_padrao().instituicao.aprovar_endereco(_autor(autor))
    except SemEnderecoPendente as erro:
        raise click.ClickException(str(erro)) from erro
    endereco = Endereco(**registro["endereco"], complemento=registro.get("complemento_manual", ""))
    click.echo(f"Endereço aprovado: {endereco.linha()}")


commands = [
    legado_exportar,
    legado_remover,
    declaracoes_emitir,
    declaracoes_publicar,
    declaracoes_ajustar_data,
    declaracoes_remover_ajuste,
    declaracoes_revogar,
    declaracoes_reenviar,
    declaracoes_buscar,
    declaracoes_pendentes,
    instituicao_mostrar,
    instituicao_atualizar_endereco,
    instituicao_complemento,
    instituicao_sincronizar,
    instituicao_aprovar_endereco,
]
