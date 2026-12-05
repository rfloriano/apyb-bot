"""Implementações na AWS: DynamoDB (registros), S3 (arquivos), Lambda (processamento assíncrono) e segredos."""

import base64
import json
import logging
import os
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config as ConfigBotocore
from botocore.exceptions import ClientError

from .armazenamento import em_ordem
from .legado import RegistroLegado
from .modelo import Ajuste, Declaracao, Status, hash_email, normalizar_email

log = logging.getLogger(__name__)

CHAVE_INSTITUICAO = "instituicao#apyb"


def _sem_decimal(valor: Any) -> Any:
    """O DynamoDB devolve números como Decimal; o registro da instituição usa int (ou float)."""
    if isinstance(valor, Decimal):
        return int(valor) if valor == valor.to_integral_value() else float(valor)
    if isinstance(valor, dict):
        return {chave: _sem_decimal(item) for chave, item in valor.items()}
    if isinstance(valor, list):
        return [_sem_decimal(item) for item in valor]
    return valor


class RegistrosDynamo:
    """Tabela única com chave `pk` e índice esparso `por_email`."""

    def __init__(self, tabela: str, recurso: Any = None) -> None:
        self._tabela = (recurso or boto3.resource("dynamodb")).Table(tabela)

    def salvar_declaracao(self, declaracao: Declaracao) -> None:
        self._tabela.put_item(Item={"pk": f"declaracao#{declaracao.token}", **declaracao.para_dict()})

    def por_token(self, token: str) -> Declaracao | None:
        item = self._tabela.get_item(Key={"pk": f"declaracao#{token}"}).get("Item")
        return Declaracao.de_dict(item) if item else None

    def _varrer(self, filtro: Any) -> list[Declaracao]:
        """Scan da tabela inteira, filtrado. Aceitável no volume esperado (centenas de declarações por ano)."""
        itens, inicio = [], None
        while True:
            argumentos = {"FilterExpression": Attr("pk").begins_with("declaracao#") & filtro}
            if inicio:
                argumentos["ExclusiveStartKey"] = inicio
            resposta = self._tabela.scan(**argumentos)
            itens += resposta["Items"]
            inicio = resposta.get("LastEvaluatedKey")
            if not inicio:
                return [Declaracao.de_dict(item) for item in itens]

    def para_retencao(self, vencidas_antes_de: date) -> list[Declaracao]:
        return self._varrer(
            Attr("valida_ate").lt(vencidas_antes_de.isoformat()) & Attr("retida_em").not_exists()
        )

    def declaracoes_por_email(self, email: str) -> list[Declaracao]:
        """Query no índice esparso `por_email`; os ajustes, que também têm e-mail, ficam de fora."""
        email = normalizar_email(email)
        chaves, inicio = [], None
        while True:
            argumentos = {"IndexName": "por_email", "KeyConditionExpression": Key("email").eq(email)}
            if inicio:
                argumentos["ExclusiveStartKey"] = inicio
            resposta = self._tabela.query(**argumentos)
            chaves += [item["pk"] for item in resposta["Items"] if item["pk"].startswith("declaracao#")]
            inicio = resposta.get("LastEvaluatedKey")
            if not inicio:
                break
        declaracoes = []
        for chave in chaves:
            # O índice é eventualmente consistente: relê o item pela chave para ver o estado atual.
            item = self._tabela.get_item(Key={"pk": chave}, ConsistentRead=True).get("Item")
            if item and item.get("email") == email:
                declaracoes.append(Declaracao.de_dict(item))
        return em_ordem(declaracoes)

    def pendentes(self) -> list[Declaracao]:
        return em_ordem(self._varrer(Attr("status").eq(str(Status.AGUARDANDO_ASSINATURA))))

    def ajuste(self, email: str) -> Ajuste | None:
        item = self._tabela.get_item(Key={"pk": f"ajuste#{hash_email(email)}"}).get("Item")
        return Ajuste.de_dict(item) if item else None

    def salvar_ajuste(self, ajuste: Ajuste) -> None:
        self._tabela.put_item(Item={"pk": f"ajuste#{hash_email(ajuste.email)}", **ajuste.para_dict()})

    def remover_ajuste(self, email: str) -> None:
        self._tabela.delete_item(Key={"pk": f"ajuste#{hash_email(email)}"})

    def consumir_limite(self, chave: str, maximo: int, expira_em: int) -> bool:
        resposta = self._tabela.update_item(
            Key={"pk": f"limite#{chave}"},
            UpdateExpression="ADD n :um SET expira_em = if_not_exists(expira_em, :expira)",
            ExpressionAttributeValues={":um": 1, ":expira": expira_em},
            ReturnValues="UPDATED_NEW",
        )
        return int(resposta["Attributes"]["n"]) <= maximo

    def devolver_limite(self, chave: str) -> None:
        # A condição barra o contador abaixo de 0 e a criação de um item numa chave que não existe.
        try:
            self._tabela.update_item(
                Key={"pk": f"limite#{chave}"},
                UpdateExpression="ADD n :menos_um",
                ConditionExpression="n > :zero",
                ExpressionAttributeValues={":menos_um": -1, ":zero": 0},
            )
        except ClientError as erro:
            if erro.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def instituicao(self) -> dict[str, Any] | None:
        item = self._tabela.get_item(Key={"pk": CHAVE_INSTITUICAO}).get("Item")
        if not item:
            return None
        item.pop("pk")
        return _sem_decimal(item)

    def salvar_instituicao(self, registro: dict[str, Any]) -> None:
        self._tabela.put_item(Item={**registro, "pk": CHAVE_INSTITUICAO})

    def legado(self, email: str) -> RegistroLegado | None:
        item = self._tabela.get_item(Key={"pk": f"legado#{hash_email(email)}"}).get("Item")
        return RegistroLegado.de_item(email, item) if item else None

    def salvar_legado(self, registros: Iterable[RegistroLegado], importado_em: datetime) -> int:
        total = 0
        with self._tabela.batch_writer(overwrite_by_pkeys=["pk"]) as lote:
            for registro in registros:
                lote.put_item(
                    Item={"pk": f"legado#{hash_email(registro.email)}", **registro.para_item(importado_em)}
                )
                total += 1
        return total

    def remover_legado(self, email: str) -> bool:
        resposta = self._tabela.delete_item(Key={"pk": f"legado#{hash_email(email)}"}, ReturnValues="ALL_OLD")
        return "Attributes" in resposta


class ArquivosS3:
    def __init__(self, bucket: str, cliente: Any = None) -> None:
        self._bucket = bucket
        # Endereço virtual-hosted: a URL regional (<bucket>.s3.<região>.amazonaws.com) vale logo após a criação do bucket.
        self._s3 = cliente or boto3.client(
            "s3", config=ConfigBotocore(signature_version="s3v4", s3={"addressing_style": "virtual"})
        )

    def salvar(self, chave: str, dados: bytes, tipo: str = "application/pdf") -> None:
        self._s3.put_object(Bucket=self._bucket, Key=chave, Body=dados, ContentType=tipo)

    def ler(self, chave: str) -> bytes | None:
        try:
            return self._s3.get_object(Bucket=self._bucket, Key=chave)["Body"].read()
        except self._s3.exceptions.NoSuchKey:
            return None

    def apagar(self, chave: str) -> None:
        # Com o versionamento ligado, apagar só põe um marcador de exclusão: a garantia de retenção depende
        # da regra NoncurrentVersionExpiration (30 dias) do template.yaml, que remove as versões antigas.
        self._s3.delete_object(Bucket=self._bucket, Key=chave)

    def url_temporaria(self, chave: str, segundos: int, nome_download: str) -> str:
        return self._s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": chave,
                "ResponseContentDisposition": f'attachment; filename="{nome_download}"',
            },
            ExpiresIn=segundos,
        )


class DespachanteLambda:
    """Invoca a própria função sem esperar (InvocationType=Event)."""

    def __init__(self, funcao: str, cliente: Any = None) -> None:
        self._funcao = funcao
        self._lambda = cliente or boto3.client("lambda")

    def __call__(self, evento: dict[str, Any]) -> None:
        self._lambda.invoke(
            FunctionName=self._funcao, InvocationType="Event", Payload=json.dumps(evento).encode()
        )


def ler_segredo(nome: str, ssm: Any = None) -> str | None:
    """O valor de NOME no ambiente; senão, o parâmetro SSM (SecureString) cujo nome está em NOME_SSM.

    Parâmetro inexistente é segredo ausente (None), com uma linha "falha ao" no log para o alarme.
    Espaços e quebras de linha nas pontas são descartados (o valor costuma vir de --value file://...).
    """
    valor = (os.environ.get(nome) or "").strip()
    if valor:
        return valor
    parametro = os.environ.get(f"{nome}_SSM")
    if not parametro:
        return None
    cliente = ssm or boto3.client("ssm")
    try:
        valor = cliente.get_parameter(Name=parametro, WithDecryption=True)["Parameter"]["Value"]
    except cliente.exceptions.ParameterNotFound:
        log.error("falha ao ler o parâmetro %s", parametro)
        return None
    return valor.strip() or None


def ler_ecnpj(segredo_id: str, secretsmanager: Any = None) -> tuple[bytes, bytes]:
    """Segredo JSON {"pkcs12_b64": "...", "senha": "..."} (no SSM Standard não cabe: limite de 4 KB)."""
    cliente = secretsmanager or boto3.client("secretsmanager")
    dados = json.loads(cliente.get_secret_value(SecretId=segredo_id)["SecretString"])
    return base64.b64decode(dados["pkcs12_b64"]), dados["senha"].encode()


def identidade_aws(sts: Any = None) -> str:
    """ARN de quem roda o comando, gravado como autor das alterações."""
    return (sts or boto3.client("sts")).get_caller_identity()["Arn"]
