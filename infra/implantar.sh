#!/bin/bash
# =============================================================================
# Cria (ou religa/atualiza) TODOS os recursos do sistema na AWS.
# Pode ser executado várias vezes: o que já existe é reaproveitado.
#
# Uso (no Git Bash, dentro da pasta do projeto):
#   ./infra/implantar.sh          cria/religa tudo
#   ./infra/implantar.sh banco    cria/religa só a rede e o banco (demora 10 a 20 min)
#   ./infra/implantar.sh codigo   envia o código novo ao S3 e reinicia as instâncias
#
# Antes: colar as credenciais do Learner Lab ("AWS Details" > "AWS CLI")
# em ~/.aws/credentials. Elas NUNCA vão para o repositório.
# =============================================================================
set -euo pipefail
shopt -s inherit_errexit   # um erro dentro de $(...) também interrompe o script
cd "$(dirname "$0")/.."
source infra/config.sh

INICIO=$(date +%s)
MODO="${1:-tudo}"

# ---------------------------------------------------------------- rede -------
rede() {
  VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true \
        --query 'Vpcs[0].VpcId' --output text)
  SUB_A=$(aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC \
          Name=availability-zone,Values=$ZONA_A Name=default-for-az,Values=true \
          --query 'Subnets[0].SubnetId' --output text)
  SUB_B=$(aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC \
          Name=availability-zone,Values=$ZONA_B Name=default-for-az,Values=true \
          --query 'Subnets[0].SubnetId' --output text)
  MEU_IP="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32"
  log "VPC $VPC | sub-rede A $SUB_A ($ZONA_A) | sub-rede B $SUB_B ($ZONA_B) | seu IP $MEU_IP"
}

# Devolve o id do grupo de segurança, criando se não existir.
grupo() {
  local nome=$1 descricao=$2 id
  id=$(aws ec2 describe-security-groups --filters Name=vpc-id,Values=$VPC Name=group-name,Values=$nome \
       --query 'SecurityGroups[0].GroupId' --output text)
  if [ "$id" = "None" ]; then
    id=$(aws ec2 create-security-group --group-name $nome --description "$descricao" \
         --vpc-id $VPC --query GroupId --output text)
  fi
  echo $id
}

# Libera uma porta (ignora o erro "regra já existe").
liberar() { aws ec2 authorize-security-group-ingress --group-id "$1" "${@:2}" >/dev/null 2>&1 || true; }

grupos_de_seguranca() {
  SG_ENTRADA=$(grupo $PREFIXO-sg-entrada "Servico de entrada: HTTP publico, SSH so da equipe")
  SG_TRABALHO=$(grupo $PREFIXO-sg-trabalho "Servico de trabalho: SSH so da equipe")
  SG_BANCO=$(grupo $PREFIXO-sg-banco "Banco: MySQL so a partir dos servicos")

  liberar $SG_ENTRADA --protocol tcp --port 80 --cidr 0.0.0.0/0
  liberar $SG_ENTRADA --protocol tcp --port 22 --cidr $MEU_IP
  liberar $SG_TRABALHO --protocol tcp --port 22 --cidr $MEU_IP
  liberar $SG_BANCO --protocol tcp --port 3306 --source-group $SG_ENTRADA
  liberar $SG_BANCO --protocol tcp --port 3306 --source-group $SG_TRABALHO
  log "Grupos de segurança: entrada $SG_ENTRADA | trabalho $SG_TRABALHO | banco $SG_BANCO"
}

# ---------------------------------------------------------------- banco ------
senha_do_banco() {
  if ! aws ssm get-parameter --name $PARAM_SENHA >/dev/null 2>&1; then
    log "Gerando a senha do banco e guardando no SSM Parameter Store ($PARAM_SENHA)"
    aws ssm put-parameter --name $PARAM_SENHA --type SecureString \
      --value "$(openssl rand -hex 16)" >/dev/null
  fi
  SENHA=$(aws ssm get-parameter --name $PARAM_SENHA --with-decryption \
          --query Parameter.Value --output text)
}

situacao_db() {
  aws rds describe-db-instances --db-instance-identifier $1 \
    --query 'DBInstances[0].DBInstanceStatus' --output text 2>/dev/null || echo "inexistente"
}

banco() {
  senha_do_banco
  aws rds create-db-subnet-group --db-subnet-group-name $PREFIXO-subredes \
    --db-subnet-group-description "Sub-redes do banco" --subnet-ids $SUB_A $SUB_B >/dev/null 2>&1 || true

  case "$(situacao_db $DB_ID)" in
    inexistente)
      local opcoes_zona="--availability-zone $ZONA_A --no-multi-az"
      [ "$REPLICACAO" = "multiaz" ] && opcoes_zona="--multi-az"
      log "Criando o banco primário $DB_ID (MySQL, $TIPO_RDS, replicação: $REPLICACAO)"
      aws rds create-db-instance --db-instance-identifier $DB_ID --engine mysql \
        --db-instance-class $TIPO_RDS --allocated-storage 20 --storage-type gp2 \
        --master-username $DB_USUARIO --master-user-password "$SENHA" --db-name $DB_NOME \
        --vpc-security-group-ids $SG_BANCO --db-subnet-group-name $PREFIXO-subredes \
        $opcoes_zona --backup-retention-period 1 --no-publicly-accessible \
        --tags Key=Projeto,Value=$PREFIXO >/dev/null ;;
    stopped)
      log "Religando o banco primário"; aws rds start-db-instance --db-instance-identifier $DB_ID >/dev/null ;;
    *) log "Banco primário: $(situacao_db $DB_ID)" ;;
  esac
  log "Aguardando o banco primário ficar disponível (pode levar de 10 a 15 min)..."
  aws rds wait db-instance-available --db-instance-identifier $DB_ID
  DB_HOST=$(aws rds describe-db-instances --db-instance-identifier $DB_ID \
            --query 'DBInstances[0].Endpoint.Address' --output text)
  log "Banco primário pronto: $DB_HOST"

  DB_HOST_REPLICA=$DB_HOST
  if [ "$REPLICACAO" = "replica" ]; then
    case "$(situacao_db $DB_REPLICA_ID)" in
      inexistente)
        log "Criando a réplica de leitura $DB_REPLICA_ID na zona $ZONA_B"
        aws rds create-db-instance-read-replica --db-instance-identifier $DB_REPLICA_ID \
          --source-db-instance-identifier $DB_ID --db-instance-class $TIPO_RDS \
          --availability-zone $ZONA_B --vpc-security-group-ids $SG_BANCO \
          --no-publicly-accessible >/dev/null ;;
      stopped)
        aws rds start-db-instance --db-instance-identifier $DB_REPLICA_ID >/dev/null ;;
    esac
    log "Aguardando a réplica ficar disponível (mais 5 a 15 min)..."
    aws rds wait db-instance-available --db-instance-identifier $DB_REPLICA_ID
    DB_HOST_REPLICA=$(aws rds describe-db-instances --db-instance-identifier $DB_REPLICA_ID \
                      --query 'DBInstances[0].Endpoint.Address' --output text)
    log "Réplica pronta: $DB_HOST_REPLICA"
  fi
}

# ---------------------------------------------------------------- fila e S3 --
fila_e_bucket() {
  FILA_URL=$(aws sqs create-queue --queue-name $FILA \
    --attributes VisibilityTimeout=$VISIBILIDADE,ReceiveMessageWaitTimeSeconds=20,MessageRetentionPeriod=86400 \
    --query QueueUrl --output text)
  aws sqs set-queue-attributes --queue-url $FILA_URL --attributes VisibilityTimeout=$VISIBILIDADE
  log "Fila SQS: $FILA_URL (invisibilidade $VISIBILIDADE s)"

  aws s3api head-bucket --bucket $BUCKET >/dev/null 2>&1 || aws s3api create-bucket --bucket $BUCKET >/dev/null
  aws s3api put-public-access-block --bucket $BUCKET --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  log "Bucket S3: $BUCKET (acesso público bloqueado)"
}

enviar_codigo() {
  log "Enviando o código dos serviços para s3://$BUCKET/codigo/"
  aws s3 sync entrada s3://$BUCKET/codigo/entrada --delete --exclude "__pycache__/*" --only-show-errors
  aws s3 sync trabalhador s3://$BUCKET/codigo/trabalhador --delete --exclude "__pycache__/*" --only-show-errors
}

# ---------------------------------------------------------------- instâncias -
id_instancia() {
  aws ec2 describe-instances --filters Name=tag:Name,Values=$1 \
    Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[0].Instances[0].InstanceId' --output text
}

instancia() {
  local nome=$1 papel=$2 sub=$3 sg=$4 id
  id=$(id_instancia $nome)
  if [ "$id" = "None" ]; then
    sed -e "s|__PAPEL__|$papel|g" -e "s|__FILA_URL__|$FILA_URL|g" -e "s|__BUCKET__|$BUCKET|g" \
        -e "s|__DB_HOST__|$DB_HOST|g" -e "s|__DB_HOST_REPLICA__|$DB_HOST_REPLICA|g" \
        -e "s|__DB_NOME__|$DB_NOME|g" -e "s|__DB_USUARIO__|$DB_USUARIO|g" \
        -e "s|__PARAM_SENHA__|$PARAM_SENHA|g" infra/user-data.sh > infra/.user-data-$papel.tmp
    id=$(aws ec2 run-instances --image-id $AMI --instance-type $TIPO_EC2 --key-name $KEY_NAME \
         --subnet-id $sub --security-group-ids $sg \
         --iam-instance-profile Name=LabInstanceProfile \
         --metadata-options HttpTokens=required,HttpEndpoint=enabled \
         --user-data file://infra/.user-data-$papel.tmp \
         --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$nome},{Key=Projeto,Value=$PREFIXO}]" \
         --query 'Instances[0].InstanceId' --output text)
    rm -f infra/.user-data-$papel.tmp
    log "Instância $nome criada: $id" >&2
  elif [ "$(aws ec2 describe-instances --instance-ids $id --query 'Reservations[0].Instances[0].State.Name' --output text)" = "stopped" ]; then
    aws ec2 start-instances --instance-ids $id >/dev/null
    log "Instância $nome religada: $id" >&2
  else
    log "Instância $nome já existe: $id" >&2
  fi
  echo $id
}

instancias() {
  [ -n "${AMI:-}" ] || AMI=$(aws ec2 describe-images --owners 099720109477 \
        --filters "Name=name,Values=ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*" Name=state,Values=available \
        --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
  [ "$AMI" != "None" ] || { echo "Imagem do Ubuntu não encontrada"; exit 1; }
  log "Imagem (Ubuntu 22.04): $AMI"
  ID_ENTRADA=$(instancia $NOME_ENTRADA entrada $SUB_A $SG_ENTRADA)
  ID_TRAB_A=$(instancia $NOME_TRAB_A trabalhador $SUB_A $SG_TRABALHO)
  ID_TRAB_B=$(instancia $NOME_TRAB_B trabalhador $SUB_B $SG_TRABALHO)
  log "Aguardando as instâncias ficarem em execução..."
  aws ec2 wait instance-running --instance-ids $ID_ENTRADA $ID_TRAB_A $ID_TRAB_B
}

resumo() {
  local ip
  ip=$(aws ec2 describe-instances --instance-ids $ID_ENTRADA \
       --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
  echo
  echo "================================================================"
  echo " Implantação concluída em $(( ($(date +%s) - INICIO) / 60 )) min ($(date '+%d/%m/%Y %H:%M:%S'))"
  echo "================================================================"
  aws ec2 describe-instances --filters Name=tag:Projeto,Values=$PREFIXO Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,InstanceId,Placement.AvailabilityZone,PublicIpAddress]' \
    --output table
  echo " Serviço de entrada:  http://$ip"
  echo " Banco primário:      $DB_HOST"
  echo " Banco réplica:       $DB_HOST_REPLICA"
  echo " Fila:                $FILA_URL"
  echo " Bucket:              $BUCKET"
  echo
  echo " Na primeira vez, as instâncias levam uns 3 a 5 min instalando tudo."
  echo " Teste com:  curl http://$ip/saude"
  echo "================================================================"
}

# ---------------------------------------------------------------- principal --
case "$MODO" in
  banco)
    rede; grupos_de_seguranca; banco ;;
  codigo)
    fila_e_bucket; enviar_codigo
    IDS=$(aws ec2 describe-instances --filters Name=tag:Projeto,Values=$PREFIXO Name=instance-state-name,Values=running \
          --query 'Reservations[].Instances[].InstanceId' --output text)
    aws ec2 reboot-instances --instance-ids $IDS
    log "Instâncias reiniciadas; em 1 a 2 min estarão com o código novo." ;;
  tudo)
    rede; grupos_de_seguranca; banco; fila_e_bucket; enviar_codigo; instancias; resumo ;;
  *)
    echo "Uso: $0 [tudo|banco|codigo]"; exit 1 ;;
esac
