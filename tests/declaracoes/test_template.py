"""Invariantes do template.yaml que os testes de código não alcançam."""

import re
import tomllib
from pathlib import Path

import pytest
from cfnlint.decode import cfn_yaml

TEMPLATE = Path(__file__).parents[2] / "template.yaml"
SAMCONFIG = Path(__file__).parents[2] / "samconfig.example.toml"


@pytest.fixture(scope="module")
def template():
    return cfn_yaml.load(str(TEMPLATE))


def test_folga_da_funcao_alarme_e_saida_da_api(template):
    assert template["Globals"]["Function"]["Timeout"] == 120  # folga para o processamento
    assert template["Resources"]["FiltroFalhas"]["Properties"]["FilterPattern"] == '?"falha ao" ?"alerta:"'
    # A saída da API aponta para o conf.py do wiki.
    descricao = template["Outputs"]["ApiUrl"]["Description"]
    assert "DECLARACOES_API_URL" in descricao and "source/conf.py" in descricao


def _politicas(template):
    return template["Resources"]["Funcao"]["Properties"]["Policies"]


def test_s3_so_objetos_e_listagem_do_bucket(template):
    politicas = _politicas(template)
    assert not any("S3CrudPolicy" in p for p in politicas if isinstance(p, dict))
    [s3] = [p for p in politicas if isinstance(p, dict) and "Statement" in p]
    acoes = {
        acao: d["Resource"]
        for d in s3["Statement"]
        for acao in (d["Action"] if isinstance(d["Action"], list) else [d["Action"]])
    }
    assert set(acoes) == {"s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"}
    assert all(d["Effect"] == "Allow" for d in s3["Statement"])
    for acao in ("s3:GetObject", "s3:PutObject", "s3:DeleteObject"):
        assert acoes[acao] == {"Fn::Sub": "${Bucket.Arn}/*"}
    assert acoes["s3:ListBucket"] == {"Fn::GetAtt": ["Bucket", "Arn"]}


def test_segredo_do_ecnpj_so_no_modo_ecnpj(template):
    assert template["Conditions"]["EhEcnpj"] == {"Fn::Equals": [{"Ref": "SigningMode"}, "ecnpj"]}
    condicionais = [p["Fn::If"] for p in _politicas(template) if isinstance(p, dict) and "Fn::If" in p]
    assert len(condicionais) == 1
    condicao, se_ecnpj, senao = condicionais[0]
    assert condicao == "EhEcnpj" and senao == {"Ref": "AWS::NoValue"}
    assert list(se_ecnpj) == ["AWSSecretsManagerGetSecretValuePolicy"]
    assert not any(
        "AWSSecretsManagerGetSecretValuePolicy" in p for p in _politicas(template) if isinstance(p, dict)
    )


def test_bucket_recusa_acesso_sem_https(template):
    [politica] = [r for r in template["Resources"].values() if r["Type"] == "AWS::S3::BucketPolicy"]
    assert politica["Properties"]["Bucket"] == {"Ref": "Bucket"}
    [negacao] = politica["Properties"]["PolicyDocument"]["Statement"]
    assert negacao["Effect"] == "Deny" and negacao["Principal"] == "*" and negacao["Action"] == "s3:*"
    assert negacao["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}
    assert negacao["Resource"] == [{"Fn::GetAtt": ["Bucket", "Arn"]}, {"Fn::Sub": "${Bucket.Arn}/*"}]


def test_samconfig_de_exemplo_tem_todos_os_parametros(template):
    config = tomllib.loads(SAMCONFIG.read_text())["default"]["deploy"]["parameters"]
    assert config["stack_name"] == "apyb-declaracoes"
    assert config["capabilities"] == "CAPABILITY_IAM" and config["resolve_s3"] is True
    # Parametro="valor": as aspas protegem valores com espaço (o SAM CLI corta no espaço sem elas).
    valores = dict(re.fullmatch(r'(\w+)="([^"]*)"', item).groups() for item in config["parameter_overrides"])
    assert set(valores) == set(template["Parameters"])
    assert valores["PresidenteNome"] == "Nome da Presidência"
    assert "PREENCHA" in valores["CategoriasPorPreco"]
    for nome, parametro in template["Parameters"].items():
        if "AllowedValues" in parametro:
            assert valores[nome] in parametro["AllowedValues"], nome


def test_tabela_tem_o_indice_esparso_por_email(template):
    """Esparso: só item com e-mail entra no índice; a retenção apaga o e-mail e tira a declaração dele."""
    tabela = template["Resources"]["Tabela"]["Properties"]
    assert tabela["KeySchema"] == [{"AttributeName": "pk", "KeyType": "HASH"}]
    assert tabela["GlobalSecondaryIndexes"] == [
        {
            "IndexName": "por_email",
            "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
            "Projection": {"ProjectionType": "KEYS_ONLY"},  # o código relê o item pela chave
        }
    ]
    # Sem o índice por_codigo nem o atributo codigo: as declarações não têm código.
    assert tabela["AttributeDefinitions"] == [
        {"AttributeName": "pk", "AttributeType": "S"},
        {"AttributeName": "email", "AttributeType": "S"},
    ]


@pytest.mark.parametrize(
    "parametro, variavel, padrao",
    [
        ("LimitePorEmailDia", "LIMITE_POR_EMAIL_DIA", 1),
        ("LimitePorIpDia", "LIMITE_POR_IP_DIA", 20),
    ],
)
def test_limites_diarios_sao_parametros_do_deploy(template, parametro, variavel, padrao):
    definicao = template["Parameters"][parametro]
    assert (definicao["Type"], definicao["Default"], definicao["MinValue"]) == (
        "Number",
        padrao,
        0,
    )  # 0 = sem limite
    variaveis = template["Resources"]["Funcao"]["Properties"]["Environment"]["Variables"]
    assert variaveis[variavel] == {"Ref": parametro}
