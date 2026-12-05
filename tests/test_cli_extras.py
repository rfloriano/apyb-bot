import subprocess
import sys
import textwrap

import pytest

BLOQUEIO = textwrap.dedent(
    """
    import importlib.abc, sys

    class Bloqueia(importlib.abc.MetaPathFinder):
        def find_spec(self, nome, caminho=None, alvo=None):
            if nome.split(".")[0] == {modulo!r}:
                raise ModuleNotFoundError(f"No module named {{nome!r}}", name=nome)

    sys.meta_path.insert(0, Bloqueia())
    {corpo}
    """
)
LISTA_OS_COMANDOS = 'from apyb.cli import cli\nprint(",".join(sorted(cli.commands)))'


def roda(modulo: str, corpo: str) -> subprocess.CompletedProcess:
    codigo = BLOQUEIO.format(modulo=modulo, corpo=corpo)
    return subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True)


@pytest.mark.parametrize("bloqueado, com_o_extra", [("reportlab", False), ("modulo_que_nao_existe", True)])
def test_os_comandos_de_declaracoes_dependem_do_extra(bloqueado, com_o_extra):
    r = roda(bloqueado, LISTA_OS_COMANDOS)
    assert r.returncode == 0, r.stderr
    comandos = r.stdout.strip().split(",")
    assert "github:new-discussion-notification" in comandos
    assert ("declaracoes:emitir" in comandos) is com_o_extra
    assert any(c.startswith(("declaracoes:", "instituicao:", "legado:")) for c in comandos) is com_o_extra


@pytest.mark.parametrize("bloqueado, corpo, esperado", [
    ("click", "import apyb.cli", "ModuleNotFoundError"),
    # Um import quebrado dentro de declarações, que não é de um módulo opcional, não pode ser engolido.
    ("apyb_inexistente", 'import sys\nsys.modules["apyb.declaracoes.cli"] = None\nimport apyb.cli',
     "apyb.declaracoes.cli"),
])
def test_modulo_ausente_que_nao_e_opcional_continua_falhando(bloqueado, corpo, esperado):
    r = roda(bloqueado, corpo)
    assert r.returncode != 0
    assert esperado in r.stderr
