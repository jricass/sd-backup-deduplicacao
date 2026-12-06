#!/bin/bash
# =============================================================================
# Remove TODOS os recursos criados pelo implantar.sh (para não gastar crédito).
# Uso:  ./infra/remover.sh
# =============================================================================
set -uo pipefail
cd "$(dirname "$0")/.."
source infra/config.sh

read -r -p "Isto APAGA instâncias, banco, fila, bucket e senha do projeto. Digite 'sim' para continuar: " OK
[ "$OK" = "sim" ] || { echo "Cancelado."; exit 0; }

IDS=$(aws ec2 describe-instances --filters Name=tag:Projeto,Values=$PREFIXO \
      Name=instance-state-name,Values=pending,running,stopping,stopped \
      --query 'Reservations[].Instances[].InstanceId' --output text)
if [ -n "$IDS" ]; then
  log "Encerrando instâncias: $IDS"
  aws ec2 terminate-instances --instance-ids $IDS >/dev/null
fi

for DB in $DB_REPLICA_ID $DB_ID; do
  if aws rds describe-db-instances --db-instance-identifier $DB >/dev/null 2>&1; then
    log "Apagando o banco $DB"
    aws rds delete-db-instance --db-instance-identifier $DB --skip-final-snapshot \
      --delete-automated-backups >/dev/null
    [ "$DB" = "$DB_REPLICA_ID" ] && aws rds wait db-instance-deleted --db-instance-identifier $DB
  fi
done

FILA_URL=$(aws sqs get-queue-url --queue-name $FILA --query QueueUrl --output text 2>/dev/null) \
  && { log "Apagando a fila"; aws sqs delete-queue --queue-url $FILA_URL; }

if aws s3api head-bucket --bucket $BUCKET >/dev/null 2>&1; then
  log "Esvaziando e apagando o bucket $BUCKET"
  aws s3 rb s3://$BUCKET --force >/dev/null
fi

aws ssm delete-parameter --name $PARAM_SENHA >/dev/null 2>&1 && log "Senha removida do SSM"

log "Aguardando instâncias e banco terminarem de ser apagados (alguns minutos)..."
[ -n "$IDS" ] && aws ec2 wait instance-terminated --instance-ids $IDS
aws rds wait db-instance-deleted --db-instance-identifier $DB_ID 2>/dev/null
aws rds delete-db-subnet-group --db-subnet-group-name $PREFIXO-subredes 2>/dev/null

VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
for NOME in $PREFIXO-sg-banco $PREFIXO-sg-entrada $PREFIXO-sg-trabalho; do
  SG=$(aws ec2 describe-security-groups --filters Name=vpc-id,Values=$VPC Name=group-name,Values=$NOME \
       --query 'SecurityGroups[0].GroupId' --output text)
  [ "$SG" != "None" ] && aws ec2 delete-security-group --group-id $SG && log "Grupo $NOME apagado"
done

log "Pronto: recursos do projeto removidos."
