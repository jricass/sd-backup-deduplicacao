# Cópia de segurança com deduplicação na nuvem (Tema E)

Projeto da disciplina **Sistemas Distribuídos e Paralelos** (CESUPA, 2026.2, Prof. Fábio Araújo).

O sistema recebe pastas de arquivos e guarda no Amazon S3 **só os blocos que ainda não existem**.
Cada arquivo é dividido em blocos de 4 MB; cada bloco é identificado pelo seu hash SHA-256.
O processamento é feito em paralelo, um arquivo por processo, por trabalhadores em duas
zonas de disponibilidade da AWS.

## Arquitetura

```
usuário ──REST──> serviço de entrada ──SQS──> trabalhador (zona a)
                        │                └──> trabalhador (zona b)
                        │                           │
                        ├──── S3 (pastas e blocos) <┤
                        └──── RDS MySQL (backups e índice de blocos) <──┘
```

- **Serviço de entrada** (`entrada/`): recebe o pedido de backup com chave de idempotência,
  lista os arquivos da pasta, divide em lotes e coloca cada lote na fila. Também gera a carga
  de teste direto no S3.
- **Fila** (Amazon SQS): guarda os lotes até um trabalhador retirá-los.
- **Trabalhador** (`trabalhador/`): para cada arquivo (um por processo), lê em blocos de 4 MB,
  calcula o SHA-256, consulta o **índice de blocos** no banco primário e grava no S3 só os
  blocos novos. Só apaga a mensagem da fila depois de gravar tudo.

## Estrutura do repositório

| Pasta | Conteúdo |
|---|---|
| `entrada/` | Serviço de entrada (Flask), tabelas do banco (`schema.sql`) e gerador da carga (`carga.py`) |
| `trabalhador/` | Serviço de trabalho (blocos, hash e deduplicação em paralelo) |
| `cliente/` | Cliente de teste (prazo de espera, novas tentativas, chave de idempotência) |
| `gerador/` | Gera uma pasta pequena de teste no PC |
| `infra/` | Scripts de implantação e remoção (AWS CLI) |
| `docs/` | Documento de arquitetura (`arquitetura.pdf`), com tempos, teste de falha e custo |

## Como implantar

Pré-requisitos no PC: Git Bash, AWS CLI e Python 3.

1. No AWS Academy Learner Lab, inicie a sessão e copie as credenciais de **AWS Details → AWS CLI**
   para `~/.aws/credentials` (nunca para o repositório).
2. No terminal, na pasta do projeto:

```bash
./infra/implantar.sh          # cria ou religa tudo (20 a 30 min na primeira vez, por causa do banco)
./infra/implantar.sh codigo   # envia código novo e reinicia as instâncias
./infra/remover.sh            # apaga tudo no fim
```

No final, o script mostra o endereço do serviço de entrada (`http://<ip>`).

## Como enviar um backup de teste

```bash
pip install -r cliente/requirements.txt
python cliente/cliente.py --url http://<ip> gerar-carga --nome carga2gb --mb 2048   # 2 GB, ~30% repetido, gerado no S3
python cliente/cliente.py --url http://<ip> backup carga2gb --repetir               # mesma chave 2x: um backup só
python cliente/cliente.py --url http://<ip> backup carga2gb                         # de novo: nenhum bloco novo
python cliente/cliente.py --url http://<ip> painel                                  # espaço economizado (réplica)
```

Para enviar uma pasta do PC: `python gerador/gerar_pasta.py` e depois
`python cliente/cliente.py --url http://<ip> enviar-pasta minha_pasta gerador/saida`.
