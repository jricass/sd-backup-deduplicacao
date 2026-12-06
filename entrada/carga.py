"""
Gera a carga de teste: uma "pasta" de arquivos FICTÍCIOS com parte do conteúdo repetido.

Como funciona:
- Cada arquivo é uma sequência de blocos de 4 MB.
- Cada bloco é NOVO (bytes aleatórios) ou, com a probabilidade `repetido`,
  a cópia de um bloco que já apareceu antes (no mesmo arquivo ou em outro).
- Os blocos repetidos ficam alinhados em 4 MB, então a deduplicação os encontra.
- A mesma `semente` gera sempre os mesmos arquivos.

Este mesmo código é usado pelo serviço de entrada (para criar a carga de 2 GB
direto no S3, sem enviar 2 GB do PC) e pelo gerador/gerar_pasta.py (pastas locais).
"""
import random

BLOCO = 4 * 1024 * 1024  # 4 MB


def planejar(total_mb=2048, repetido=0.3, blocos_por_arquivo=12, semente=7):
    """Devolve a lista de arquivos; cada arquivo é a lista de 'ids' dos seus blocos.
    Um id repetido em qualquer lugar significa conteúdo idêntico."""
    rnd = random.Random(semente)
    total_blocos = max(1, total_mb * 1024 * 1024 // BLOCO)
    arquivos, atual, ja_usados, proximo_id = [], [], [], 0
    for _ in range(total_blocos):
        if ja_usados and rnd.random() < repetido:
            atual.append(rnd.choice(ja_usados))      # bloco repetido
        else:
            atual.append(proximo_id)                  # bloco novo
            ja_usados.append(proximo_id)
            proximo_id += 1
        if len(atual) == blocos_por_arquivo:
            arquivos.append(atual)
            atual = []
    if atual:
        arquivos.append(atual)
    return arquivos


def conteudo_do_bloco(id_bloco, semente=7):
    """Os bytes de um bloco: sempre os mesmos para o mesmo id e semente."""
    return random.Random(semente * 1_000_003 + id_bloco).randbytes(BLOCO)


def conteudo_do_arquivo(ids, semente=7):
    return b"".join(conteudo_do_bloco(i, semente) for i in ids)


def resumo(arquivos):
    todos = [b for arq in arquivos for b in arq]
    unicos = len(set(todos))
    return {
        "arquivos": len(arquivos),
        "blocos": len(todos),
        "blocos_unicos": unicos,
        "mb_total": len(todos) * BLOCO // (1024 * 1024),
        "repetido_pct": round(100 * (1 - unicos / len(todos)), 1),
    }
