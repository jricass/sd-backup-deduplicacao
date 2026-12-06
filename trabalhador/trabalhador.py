"""
Serviço de trabalho.

Fica num laço: pega um lote da fila SQS (alguns arquivos de um backup) e, em
paralelo (um arquivo por processo), corta cada arquivo em blocos de 4 MB,
calcula o hash SHA-256 de cada bloco e guarda no S3 SÓ os blocos que ainda
não existem. O índice de blocos fica no banco (primário) e é consultado antes
de gravar cada bloco. Só então apaga a mensagem da fila.

Se a instância cair no meio do lote, a mensagem não foi apagada: depois do
tempo de invisibilidade ela volta para a fila e o outro trabalhador refaz o
lote. A chave primária do índice (o hash) impede bloco duplicado.
"""
import hashlib
import json
import logging
import os
import sys
import time
from multiprocessing import Pool

import pymysql

import config

BLOCO = 4 * 1024 * 1024  # 4 MB

logging.basicConfig(
    level=logging.INFO, stream=sys.stdout,
    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S",
)
log = logging.getLogger("trabalhador")

INSTANCIA = config.nome_instancia()
PROCESSOS = int(os.environ.get("PROCESSOS", os.cpu_count() or 2))

_s3 = None  # um cliente S3 por processo do Pool


def _iniciar_processo():
    global _s3
    _s3 = config.cliente_aws("s3")


def processar_arquivo(tarefa, tentativas=4):
    """Executado por um processo do Pool: um arquivo inteiro, com novas tentativas.
    Dois processos gravando o mesmo bloco ao mesmo tempo podem gerar um conflito
    de travas no MySQL (deadlock, erro 1213, ou espera de trava, 1205). Nesse caso
    o arquivo é refeito: tudo é idempotente (INSERT IGNORE e o hash como nome no S3)."""
    for tentativa in range(tentativas):
        try:
            return _processar_arquivo(tarefa)
        except pymysql.err.OperationalError as erro:
            if erro.args[0] not in (1213, 1205) or tentativa == tentativas - 1:
                raise
            log.warning(f"{INSTANCIA} conflito de trava no banco ({erro.args[0]}); "
                        f"refazendo {tarefa[1]} em {0.5 * 2 ** tentativa}s")
            time.sleep(0.5 * 2 ** tentativa)


def _processar_arquivo(tarefa):
    """Um arquivo inteiro: devolve quantos blocos ele tem e quantos eram novos."""
    backup_id, chave, tamanho = tarefa
    corpo = _s3.get_object(Bucket=config.BUCKET, Key=chave)["Body"]
    caminho = chave.split("/", 2)[-1]  # tira o "pastas/" do começo
    con = config.conectar_banco()
    novos = ordem = 0
    try:
        with con.cursor() as c:
            while True:
                pedaco = corpo.read(BLOCO)
                if not pedaco:
                    break
                h = hashlib.sha256(pedaco).hexdigest()
                # Consulta o ÍNDICE no primário antes de gravar o bloco.
                c.execute("SELECT 1 FROM blocos WHERE hash=%s", (h,))
                if c.fetchone() is None:
                    # Primeiro grava o bloco no S3, depois registra no índice:
                    # assim o índice nunca aponta para um bloco que não existe.
                    _s3.put_object(Bucket=config.BUCKET, Key=f"blocos/{h}", Body=pedaco)
                    c.execute("INSERT IGNORE INTO blocos (hash, tamanho, primeiro_backup) "
                              "VALUES (%s, %s, %s)", (h, len(pedaco), backup_id))
                    novos += c.rowcount
                c.execute("INSERT IGNORE INTO manifesto (backup_id, caminho, ordem, hash) "
                          "VALUES (%s, %s, %s, %s)", (backup_id, caminho, ordem, h))
                con.commit()  # cada bloco registrado na hora: outro processo já o enxerga
                ordem += 1
            c.execute("INSERT IGNORE INTO arquivos (backup_id, caminho, tamanho, total_blocos, instancia) "
                      "VALUES (%s, %s, %s, %s, %s)", (backup_id, caminho, tamanho, ordem, INSTANCIA))
        con.commit()
    finally:
        con.close()
    return {"arquivo": caminho, "blocos": ordem, "novos": novos}


def ja_concluido(backup_id, lote):
    """O lote já foi gravado? (protege contra mensagem entregue duas vezes)"""
    con = config.conectar_banco()
    try:
        with con.cursor() as c:
            c.execute("SELECT 1 FROM lotes_concluidos WHERE backup_id=%s AND lote=%s",
                      (backup_id, lote))
            return c.fetchone() is not None
    finally:
        con.close()


def concluir_lote(backup_id, lote):
    """Marca o lote; se todos terminaram, o backup fica 'concluido'."""
    con = config.conectar_banco()
    try:
        with con.cursor() as c:
            c.execute("INSERT IGNORE INTO lotes_concluidos (backup_id, lote, instancia) "
                      "VALUES (%s, %s, %s)", (backup_id, lote, INSTANCIA))
            c.execute(
                """UPDATE backups SET situacao='concluido', concluido_em=CURRENT_TIMESTAMP(3)
                   WHERE id=%s AND situacao<>'concluido'
                     AND (SELECT COUNT(*) FROM lotes_concluidos WHERE backup_id=%s) >= total_lotes""",
                (backup_id, backup_id))
            terminou = c.rowcount == 1
        con.commit()
        return terminou
    finally:
        con.close()


def tratar_mensagem(sqs, pool, mensagem):
    corpo = json.loads(mensagem["Body"])
    backup_id, lote, arquivos = corpo["backup_id"], corpo["lote"], corpo["arquivos"]

    if ja_concluido(backup_id, lote):
        log.info(f"{INSTANCIA} ignora backup {backup_id} lote {lote}: já concluído (mensagem repetida)")
    else:
        log.info(f"{INSTANCIA} processa backup {backup_id} lote {lote} ({len(arquivos)} arquivos)")
        inicio = time.time()
        tarefas = [(backup_id, a["chave"], a["tamanho"]) for a in arquivos]
        resultados = pool.map(processar_arquivo, tarefas)  # PARALELO: um arquivo por processo
        terminou = concluir_lote(backup_id, lote)
        blocos = sum(r["blocos"] for r in resultados)
        novos = sum(r["novos"] for r in resultados)
        log.info(f"{INSTANCIA} concluiu backup {backup_id} lote {lote}: "
                 f"{blocos} blocos, {novos} novos, {blocos - novos} já existiam, "
                 f"em {time.time() - inicio:.1f}s")
        if terminou:
            log.info(f"{INSTANCIA} *** backup {backup_id} CONCLUÍDO ***")

    # Regra de ouro: só apaga a mensagem depois de gravar o resultado.
    sqs.delete_message(QueueUrl=config.FILA_URL, ReceiptHandle=mensagem["ReceiptHandle"])


def main():
    sqs = config.cliente_aws("sqs")
    log.info(f"{INSTANCIA} iniciado com {PROCESSOS} processos, ouvindo a fila")
    with Pool(PROCESSOS, initializer=_iniciar_processo) as pool:
        while True:
            try:
                r = sqs.receive_message(QueueUrl=config.FILA_URL,
                                        MaxNumberOfMessages=1, WaitTimeSeconds=20)
                for m in r.get("Messages", []):
                    try:
                        tratar_mensagem(sqs, pool, m)
                    except Exception:
                        # Erro no processamento (a instância continua viva): não apaga a
                        # mensagem e a devolve à fila na hora (invisibilidade 0), em vez de
                        # esperar os 120 s. Se a instância MORRER, ninguém faz isto e a
                        # mensagem volta sozinha depois dos 120 s.
                        log.exception(f"{INSTANCIA} erro no lote; devolvendo a mensagem à fila")
                        try:
                            sqs.change_message_visibility(QueueUrl=config.FILA_URL,
                                                          ReceiptHandle=m["ReceiptHandle"],
                                                          VisibilityTimeout=0)
                        except Exception:
                            log.exception(f"{INSTANCIA} não consegui devolver; volta em 120 s")
                        time.sleep(2)
            except Exception:
                log.exception(f"{INSTANCIA} erro ao ler a fila; tentando de novo")
                time.sleep(2)


if __name__ == "__main__":
    main()
