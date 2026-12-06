#!/bin/bash
# "User data": comandos que a instância EC2 executa sozinha na PRIMEIRA vez que liga.
# O implantar.sh troca os marcadores __ASSIM__ pelos valores reais antes de criar a instância.
# Log desta instalação na instância: /var/log/sd-backup-instalacao.log
set -euxo pipefail
exec > /var/log/sd-backup-instalacao.log 2>&1

PAPEL="__PAPEL__"   # entrada ou trabalhador

# 1) Programas do sistema operacional (Ubuntu 22.04): só Python
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3-venv python3-pip

# 2) Configuração do serviço (endereços, nomes). Sem senhas: a senha vem do SSM.
cat > /etc/sd-backup.env <<EOF
REGIAO=us-east-1
FILA_URL=__FILA_URL__
BUCKET=__BUCKET__
DB_HOST=__DB_HOST__
DB_HOST_REPLICA=__DB_HOST_REPLICA__
DB_NOME=__DB_NOME__
DB_USUARIO=__DB_USUARIO__
PARAM_SENHA=__PARAM_SENHA__
PYTHONUNBUFFERED=1
EOF

# 3) Script que baixa o código do S3 e instala as bibliotecas.
#    Roda toda vez que o serviço inicia: reiniciar a instância = pegar o código novo.
mkdir -p /opt/sd-backup
python3 -m venv /opt/sd-backup/venv
/opt/sd-backup/venv/bin/pip install -q boto3
cat > /opt/sd-backup/atualizar.sh <<EOF
#!/bin/bash
set -e
/opt/sd-backup/venv/bin/python - <<PY
import boto3, os
s3 = boto3.client("s3", region_name="us-east-1")
prefixo = "codigo/$PAPEL/"
for pagina in s3.get_paginator("list_objects_v2").paginate(Bucket="__BUCKET__", Prefix=prefixo):
    for obj in pagina.get("Contents", []):
        destino = "/opt/sd-backup/$PAPEL/" + obj["Key"][len(prefixo):]
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        s3.download_file("__BUCKET__", obj["Key"], destino)
PY
/opt/sd-backup/venv/bin/pip install -q -r /opt/sd-backup/$PAPEL/requirements.txt
EOF
chmod +x /opt/sd-backup/atualizar.sh

# 4) Serviço do systemd: liga junto com a instância e reinicia sozinho se cair.
if [ "$PAPEL" = "entrada" ]; then
  INICIAR="/opt/sd-backup/venv/bin/gunicorn -w 3 -b 0.0.0.0:80 --timeout 900 app:app"
else
  INICIAR="/opt/sd-backup/venv/bin/python trabalhador.py"
fi
cat > /etc/systemd/system/sd-backup.service <<EOF
[Unit]
Description=Sistema de backup com deduplicação - $PAPEL
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/sd-backup.env
WorkingDirectory=/opt/sd-backup/$PAPEL
ExecStartPre=/opt/sd-backup/atualizar.sh
ExecStart=$INICIAR
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /opt/sd-backup/$PAPEL
systemctl daemon-reload
systemctl enable --now sd-backup.service
