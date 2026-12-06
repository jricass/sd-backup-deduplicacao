# Configuração comum aos scripts de implantação e remoção.
# Nada aqui é segredo: a senha do banco é gerada e guardada no SSM Parameter Store.

export AWS_DEFAULT_REGION=us-east-1
export AWS_PAGER=""            # a AWS CLI não abre o "less" a cada comando
export MSYS_NO_PATHCONV=1      # Git Bash no Windows: não converter "/aws/..." em caminho do Windows

# No Windows a AWS CLI termina as linhas com \r, o que estraga os ids capturados
# pelo script. Esta função chama a AWS CLI de verdade e remove o \r.
aws() { command aws "$@" | tr -d '\r'; }

PREFIXO="sd-backup"
KEY_NAME="vockey"              # par de chaves que o Learner Lab já cria
ZONA_A="us-east-1a"
ZONA_B="us-east-1b"
TIPO_EC2="t3.micro"
TIPO_RDS="db.t3.micro"

# Como o banco é replicado:
#   replica = primário na zona a + réplica de leitura na zona b (o relatório lê da réplica)
#   multiaz = primário com cópia em espera em outra zona (failover automático)
REPLICACAO="${REPLICACAO:-replica}"

FILA="$PREFIXO-pedidos"
VISIBILIDADE=120              # segundos que a mensagem fica escondida enquanto um trabalhador a processa
DB_ID="$PREFIXO-db"
DB_REPLICA_ID="$PREFIXO-db-replica"
DB_NOME="backup"
DB_USUARIO="admin"
PARAM_SENHA="/$PREFIXO/db-senha"

# Tag Name de cada instância
NOME_ENTRADA="$PREFIXO-entrada"
NOME_TRAB_A="$PREFIXO-trabalhador-a"
NOME_TRAB_B="$PREFIXO-trabalhador-b"

log() { echo "[$(date +%H:%M:%S)] $*"; }

CONTA=$(aws sts get-caller-identity --query Account --output text)
BUCKET="$PREFIXO-$CONTA"
