from apyb.declaracoes.armazenamento import ArquivosMemoria, RegistrosMemoria

from .contrato import verificar_arquivos, verificar_registros


def test_registros_em_memoria():
    registros = RegistrosMemoria()
    verificar_registros(registros, lambda pk: {"pk": pk, **registros.itens[pk]})


def test_arquivos_em_memoria():
    verificar_arquivos(ArquivosMemoria())
