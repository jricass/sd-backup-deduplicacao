"""
Serviço de entrada (API REST com Flask).

Rotas:
  POST /pastas/gerar     cria a carga de teste (pasta de arquivos fictícios) direto no S3
  POST /pastas/enviar    recebe arquivos enviados pelo usuário e guarda como uma pasta no S3
  POST /backups          pede o backup de uma pasta: cria o pedido e manda os lotes para a fila
  GET  /backups/<id>     situação do backup (lida do PRIMÁRIO: sempre atual)
  GET  /painel           espaço economizado (lido da RÉPLICA: pode atrasar alguns segundos)
  GET  /saude            verificação de saúde
"""
import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymysql
from flask import Flask, jsonify, request
from werkzeug.utils import secure_filename

import carga
import config

logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("entrada")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # até 500 MB por envio direto

INSTANCIA = config.nome_instancia()
s3 = config.cliente_aws("s3")
sqs = config.cliente_aws("sqs")
NOME_VALIDO = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
MB = 1024 * 1024


def criar_tabelas():
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    con = config.conectar_banco()
    try:
        with con.cursor() as c:
            for comando in sql.split(";"):
                linhas = [l for l in comando.splitlines() if not l.strip().startswith("--")]
                if "".join(linhas).strip():
                    c.execute("\n".join(linhas))
        con.commit()
    finally:
        con.close()


def listar_pasta(nome):
    """Arquivos de uma pasta no S3: [(chave, tamanho)], em ordem."""
    itens = []
    for pagina in s3.get_paginator("list_objects_v2").paginate(
            Bucket=config.BUCKET, Prefix=f"pastas/{nome}/"):
        for obj in pagina.get("Contents", []):
            itens.append((obj["Key"], obj["Size"]))
    return sorted(itens)


# ------------------------------------------------------------ pastas -------
@app.post("/pastas/gerar")
def gerar_pasta():
    """Gera a carga de teste dentro da nuvem: evita enviar 2 GB pela internet de casa."""
    d = request.get_json(force=True, silent=True) or {}
    nome = d.get("nome", "carga")
    if not NOME_VALIDO.match(nome):
        return jsonify(erro="nome inválido (use letras, números, - e _)"), 400
    total_mb = int(d.get("mb", 2048))
    repetido = float(d.get("repetido", 0.3))
    semente = int(d.get("semente", 7))
    plano = carga.planejar(total_mb, repetido, semente=semente)
    inicio = time.time()

    def subir(i_ids):
        i, ids = i_ids
        s3.put_object(Bucket=config.BUCKET, Key=f"pastas/{nome}/arquivo_{i:03d}.bin",
                      Body=carga.conteudo_do_arquivo(ids, semente))

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(subir, enumerate(plano, start=1)))
    r = carga.resumo(plano) | {"pasta": nome, "segundos": round(time.time() - inicio, 1)}
    log.info(f"carga gerada: {r}")
    return jsonify(r), 201


@app.post("/pastas/enviar")
def enviar_pasta():
    """Recebe arquivos do usuário (pastas pequenas) e guarda como pastas/<nome>/ no S3."""
    nome = request.form.get("nome", "")
    if not NOME_VALIDO.match(nome):
        return jsonify(erro="campo 'nome' inválido (use letras, números, - e _)"), 400
    arquivos = [f for f in request.files.getlist("arquivos") if f.filename]
    if not arquivos:
        return jsonify(erro="envie ao menos um arquivo no campo 'arquivos'"), 400
    for f in arquivos:
        s3.put_object(Bucket=config.BUCKET,
                      Key=f"pastas/{nome}/{secure_filename(f.filename)}", Body=f.read())
    return jsonify(pasta=nome, arquivos=len(arquivos)), 201


# ------------------------------------------------------------ backups ------
def buscar_backup(con, chave):
    with con.cursor() as c:
        c.execute("SELECT * FROM backups WHERE chave_idempotencia=%s", (chave,))
        return c.fetchone()


def resumo(b):
    return {"backup": b["id"], "pasta": b["pasta"], "situacao": b["situacao"],
            "total_arquivos": b["total_arquivos"], "total_mb": round(b["total_bytes"] / MB, 1),
            "total_lotes": b["total_lotes"]}


def enviar_para_fila(backup_id, itens):
    """Divide os arquivos em lotes e coloca cada lote como uma mensagem na fila."""
    n = config.ARQUIVOS_POR_LOTE
    lotes = [itens[i:i + n] for i in range(0, len(itens), n)]
    entradas = [{"Id": str(k), "MessageBody": json.dumps(
        {"backup_id": backup_id, "lote": k,
         "arquivos": [{"chave": ch, "tamanho": t} for ch, t in lote]})}
        for k, lote in enumerate(lotes, start=1)]
    for i in range(0, len(entradas), 10):  # o SQS aceita até 10 mensagens por chamada
        r = sqs.send_message_batch(QueueUrl=config.FILA_URL, Entries=entradas[i:i + 10])
        if r.get("Failed"):
            raise RuntimeError(f"falha ao enviar para a fila: {r['Failed']}")


@app.post("/backups")
def criar_backup():
    chave = request.headers.get("Idempotency-Key")
    if not chave:
        return jsonify(erro="cabeçalho Idempotency-Key é obrigatório"), 400
    pasta = (request.get_json(force=True, silent=True) or {}).get("pasta", "")
    if not NOME_VALIDO.match(pasta):
        return jsonify(erro="informe a 'pasta' (nome)"), 400

    con = config.conectar_banco()
    try:
        existente = buscar_backup(con, chave)
        if existente and existente["situacao"] != "recebendo":
            log.info(f"pedido repetido (chave {chave}): devolvendo o backup {existente['id']}")
            return jsonify(resumo(existente) | {"repetido": True}), 200

        itens = listar_pasta(pasta)
        if not itens:
            return jsonify(erro=f"a pasta '{pasta}' não existe ou está vazia"), 404
        total_lotes = -(-len(itens) // config.ARQUIVOS_POR_LOTE)

        if not existente:
            try:
                with con.cursor() as c:
                    c.execute("INSERT INTO backups (chave_idempotencia, pasta, total_arquivos, "
                              "total_bytes, total_lotes) VALUES (%s, %s, %s, %s, %s)",
                              (chave, pasta, len(itens), sum(t for _, t in itens), total_lotes))
                con.commit()
            except pymysql.err.IntegrityError:
                # Duas chamadas iguais ao mesmo tempo: a UNIQUE barrou a segunda.
                con.rollback()
                return jsonify(resumo(buscar_backup(con, chave)) | {"repetido": True}), 200
            existente = buscar_backup(con, chave)

        enviar_para_fila(existente["id"], itens)
        with con.cursor() as c:
            c.execute("UPDATE backups SET situacao='na_fila' WHERE id=%s AND situacao='recebendo'",
                      (existente["id"],))
        con.commit()
        log.info(f"backup {existente['id']} da pasta {pasta}: {len(itens)} arquivos em {total_lotes} lotes")
        return jsonify(resumo(buscar_backup(con, chave)) | {"repetido": False}), 201
    finally:
        con.close()


@app.get("/backups/<int:backup_id>")
def situacao(backup_id):
    # Lê do PRIMÁRIO: logo depois do pedido o usuário precisa ver o backup atual.
    con = config.conectar_banco(config.DB_HOST)
    try:
        with con.cursor() as c:
            c.execute("SELECT * FROM backups WHERE id=%s", (backup_id,))
            b = c.fetchone()
            if not b:
                return jsonify(erro="backup não encontrado"), 404
            c.execute("SELECT COUNT(*) n, COALESCE(SUM(total_blocos),0) blocos "
                      "FROM arquivos WHERE backup_id=%s", (backup_id,))
            arq = c.fetchone()
            c.execute("SELECT COUNT(*) n, COALESCE(SUM(tamanho),0) bytes "
                      "FROM blocos WHERE primeiro_backup=%s", (backup_id,))
            novos = c.fetchone()
            c.execute("SELECT lote, instancia, concluido_em FROM lotes_concluidos "
                      "WHERE backup_id=%s ORDER BY concluido_em", (backup_id,))
            lotes = c.fetchall()
    finally:
        con.close()

    blocos = int(arq["blocos"])
    novos_n = int(novos["n"])
    duracao = None
    if b["concluido_em"]:
        duracao = round((b["concluido_em"] - b["criado_em"]).total_seconds(), 1)
    return jsonify(resumo(b) | {
        "arquivos_processados": int(arq["n"]),
        "blocos_lidos": blocos,
        "blocos_novos_guardados": novos_n,
        "blocos_ja_existentes": blocos - novos_n,
        "mb_guardados": round(int(novos["bytes"]) / MB, 1),
        "lotes_concluidos": len(lotes),
        "criado_em": str(b["criado_em"]),
        "concluido_em": str(b["concluido_em"]) if b["concluido_em"] else None,
        "duracao_segundos": duracao,
        "lotes": [{"lote": l["lote"], "instancia": l["instancia"],
                   "concluido_em": str(l["concluido_em"])} for l in lotes],
        "lido_de": "primario",
    })


@app.get("/painel")
def painel():
    # Lê da RÉPLICA: o espaço economizado pode estar alguns segundos atrasado.
    con = config.conectar_banco(config.DB_HOST_REPLICA)
    try:
        with con.cursor() as c:
            c.execute("SELECT COUNT(*) n, COALESCE(SUM(tamanho),0) total FROM arquivos")
            logico = c.fetchone()
            c.execute("SELECT COUNT(*) n, COALESCE(SUM(tamanho),0) total FROM blocos")
            fisico = c.fetchone()
            c.execute("SELECT COUNT(*) n FROM backups WHERE situacao='concluido'")
            backups = c.fetchone()
    finally:
        con.close()
    log_mb = int(logico["total"]) / MB
    fis_mb = int(fisico["total"]) / MB
    return jsonify(
        lido_de="replica" if config.DB_HOST_REPLICA != config.DB_HOST else "primario",
        backups_concluidos=int(backups["n"]),
        arquivos_copiados=int(logico["n"]),
        mb_dos_arquivos=round(log_mb, 1),
        mb_realmente_guardados=round(fis_mb, 1),
        mb_economizados=round(log_mb - fis_mb, 1),
        economia_pct=round(100 * (1 - fis_mb / log_mb), 1) if log_mb else 0.0,
    )


@app.get("/saude")
def saude():
    return jsonify(ok=True, instancia=INSTANCIA)


@app.get("/")
def inicio():
    return jsonify(servico="entrada - backup com deduplicação", instancia=INSTANCIA,
                   rotas=["POST /pastas/gerar", "POST /pastas/enviar", "POST /backups",
                          "GET /backups/<id>", "GET /painel", "GET /saude"])


criar_tabelas()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
