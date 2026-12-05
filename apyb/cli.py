import click

from apyb import github

# Os comandos de declarações vivem no extra opcional `declaracoes`; a instalação simples
# (usada pelo apyb/comunidade) só registra os comandos do GitHub.
OPCIONAIS = {"reportlab", "segno", "pyhanko", "pypdf", "boto3", "botocore", "tzdata"}
try:
    from apyb.declaracoes.cli import commands as declaracoes_commands
except ModuleNotFoundError as erro:
    if (erro.name or "").split(".")[0] not in OPCIONAIS:
        raise
    declaracoes_commands = []


@click.group()
def cli():
    pass


def attach_commands(cli: click.Group, commands: list[click.Command]):
    for command in commands:
        cli.add_command(command)


attach_commands(cli, github.commands)
attach_commands(cli, declaracoes_commands)


if __name__ == "__main__":
    cli()
