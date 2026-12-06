"""
Configuração do serviço de entrada.

Tudo vem de variáveis de ambiente, que o script de implantação grava em
/etc/sd-notas.env na instância. Nenhuma senha fica no código: a senha do
banco é lida do AWS SSM Parameter Store, usando o papel da instância (LabRole).
"""
import os
import socket
import time
import urllib.request

import boto3
import pymysql
from botocore.config import Config

REGIAO = os.environ.get("REGIAO", "us-east-1")
FILA_URL = os.environ.get("FILA_URL", "")
BUCKET = os.environ.get("BUCKET", "")
DB_HOST = os.environ.get("DB_HOST", "localhost")  # primário: escritas e leituras que precisam do dado mais recente
DB_HOST_REPLICA = os.environ.get("DB_HOST_REPLICA") or DB_HOST  # réplica de leitura: relatório (pode vir atrasado)
ARQUIVOS_POR_LOTE = int(os.environ.get("ARQUIVOS_POR_LOTE", "2"))
DB_NOME = os.environ.get("DB_NOME", "backup")
DB_USUARIO = os.environ.get("DB_USUARIO", "admin")
PARAM_SENHA = os.environ.get("PARAM_SENHA", "/sd-backup/db-senha")
ENDPOINT_AWS = os.environ.get("ENDPOINT_AWS") or None  # só para teste local

# Prazo de espera e novas tentativas de TODAS as chamadas à AWS (S3, SQS, SSM):
# - conectar: no máximo 3 s
# - resposta: no máximo 25 s (a leitura da fila espera até 20 s por mensagem)
# - até 4 tentativas, com espera crescente entre elas (modo "standard" do boto3)
CONFIG_AWS = Config(
    region_name=REGIAO,
    connect_timeout=3,
    read_timeout=25,
    retries={"max_attempts": 4, "mode": "standard"},
)


def cliente_aws(servico):
    return boto3.client(servico, config=CONFIG_AWS, endpoint_url=ENDPOINT_AWS)


def senha_banco():
    """Senha do banco: do SSM Parameter Store (na AWS) ou de DB_SENHA (teste local)."""
    if os.environ.get("DB_SENHA"):
        return os.environ["DB_SENHA"]
    ssm = cliente_aws("ssm")
    return ssm.get_parameter(Name=PARAM_SENHA, WithDecryption=True)["Parameter"]["Value"]


_SENHA = None


def conectar_banco(host=None, tentativas=4):
    """Abre conexão com o MySQL com prazo de espera e novas tentativas (0,5; 1; 2 s)."""
    global _SENHA
    if _SENHA is None:
        _SENHA = senha_banco()
    for tentativa in range(tentativas):
        try:
            return pymysql.connect(
                host=host or DB_HOST, user=DB_USUARIO, password=_SENHA,
                database=DB_NOME, connect_timeout=3, read_timeout=10,
                write_timeout=10, autocommit=False,
                cursorclass=pymysql.cursors.DictCursor,
            )
        except pymysql.err.OperationalError:
            if tentativa == tentativas - 1:
                raise
            time.sleep(0.5 * 2 ** tentativa)


def nome_instancia():
    """Identifica a instância nos logs: 'i-0abc123 (us-east-1a)'.
    Usa o serviço de metadados da EC2 (IMDSv2); fora da AWS, usa o nome da máquina."""
    try:
        req = urllib.request.Request(
            "http://169.254.169.254/latest/api/token", method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=1).read().decode()

        def meta(caminho):
            r = urllib.request.Request(
                f"http://169.254.169.254/latest/meta-data/{caminho}",
                headers={"X-aws-ec2-metadata-token": token})
            return urllib.request.urlopen(r, timeout=1).read().decode()

        return f"{meta('instance-id')} ({meta('placement/availability-zone')})"
    except Exception:
        return socket.gethostname()
