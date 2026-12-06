"""
Cliente de teste: é o "usuário" do sistema. Roda no seu PC.

Exemplos (troque o endereço pelo que o implantar.sh mostrar no final):
  python cliente.py --url http://1.2.3.4 gerar-carga --nome carga2gb --mb 2048
  python cliente.py --url http://1.2.3.4 backup carga2gb
  python cliente.py --url http://1.2.3.4 backup carga2gb --repetir     # mostra a idempotência
  python cliente.py --url http://1.2.3.4 enviar-pasta minha_pasta ./arquivos
  python cliente.py --url http://1.2.3.4 acompanhar 1
  python cliente.py --url http://1.2.3.4 painel

Toda chamada tem prazo de espera (timeout) e até 4 tentativas com espera
crescente (0,5 s, 1 s, 2 s). No pedido de backup, a mesma chave de
idempotência é usada em todas as tentativas: se a resposta se perder e o
cliente tentar de novo, o servidor devolve o MESMO backup em vez de criar outro.
"""
import argparse
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

TENTATIVAS = 4


def chamar(metodo, url, **kwargs):
    """Faz a chamada com novas tentativas e espera crescente entre elas."""
    for tentativa in range(TENTATIVAS):
        try:
            r = requests.request(metodo, url, **kwargs)
            if r.status_code >= 500:
                raise requests.HTTPError(f"erro {r.status_code} no servidor")
            return r
        except requests.RequestException as erro:
            espera = 0.5 * 2 ** tentativa
            if tentativa == TENTATIVAS - 1:
                print(f"  falhou {TENTATIVAS} vezes ({erro}). Serviço indisponível.")
                sys.exit(1)
            print(f"  tentativa {tentativa + 1} falhou ({erro}); nova tentativa em {espera}s")
            time.sleep(espera)
            for f in kwargs.get("files") or []:  # rebobina os arquivos para reenviar
                f[1][1].seek(0)


def agora():
    return datetime.now().strftime("%H:%M:%S")


def gerar_carga(args):
    print(f"[{agora()}] pedindo à entrada para gerar a pasta '{args.nome}' "
          f"({args.mb} MB, {int(args.repetido * 100)}% de blocos repetidos) direto no S3...")
    # prazo: 3 s para conectar, 15 min para a resposta (gerar 2 GB demora)
    r = chamar("POST", f"{args.url}/pastas/gerar", timeout=(3, 900),
               json={"nome": args.nome, "mb": args.mb, "repetido": args.repetido, "semente": args.semente})
    print(f"[{agora()}] HTTP {r.status_code}: {r.text.strip()}")


def enviar_pasta(args):
    pasta = Path(args.pasta)
    arquivos = sorted(p for p in pasta.iterdir() if p.is_file())
    if not arquivos:
        sys.exit(f"nenhum arquivo em {pasta}")
    abertos = [open(p, "rb") for p in arquivos]
    try:
        print(f"[{agora()}] enviando {len(arquivos)} arquivos como a pasta '{args.nome}'")
        r = chamar("POST", f"{args.url}/pastas/enviar", data={"nome": args.nome},
                   files=[("arquivos", (p.name, f)) for p, f in zip(arquivos, abertos)],
                   timeout=(3, 300))
    finally:
        for f in abertos:
            f.close()
    print(f"[{agora()}] HTTP {r.status_code}: {r.text.strip()}")


def backup(args):
    chave = args.chave or str(uuid.uuid4())  # gerada UMA vez por pedido
    vezes = 2 if args.repetir else 1
    for vez in range(1, vezes + 1):
        print(f"[{agora()}] pedido {vez}: backup da pasta '{args.pasta}', Idempotency-Key={chave}")
        r = chamar("POST", f"{args.url}/backups", json={"pasta": args.pasta},
                   headers={"Idempotency-Key": chave}, timeout=(3, 30))
        print(f"[{agora()}] resposta HTTP {r.status_code}: {r.text.strip()}")
    if r.status_code in (200, 201) and args.acompanhar:
        acompanhar_backup(args.url, r.json()["backup"])


def acompanhar_backup(url, backup_id):
    print(f"\nAcompanhando o backup {backup_id} (Ctrl+C para sair)...")
    vistos = set()
    while True:
        b = chamar("GET", f"{url}/backups/{backup_id}", timeout=3).json()
        for l in b.get("lotes", []):
            if l["lote"] not in vistos:
                vistos.add(l["lote"])
                print(f"  [{agora()}] lote {l['lote']:>2} concluído por {l['instancia']}")
        print(f"  [{agora()}] {b['situacao']}: {b['arquivos_processados']}/{b['total_arquivos']} arquivos",
              end="\r")
        if b["situacao"] == "concluido":
            print(f"\n[{agora()}] Backup {backup_id} CONCLUÍDO em {b['duracao_segundos']} s. "
                  f"{b['arquivos_processados']} arquivos, {b['total_mb']} MB.")
            print(f"           Blocos de 4 MB lidos: {b['blocos_lidos']} | "
                  f"novos guardados no S3: {b['blocos_novos_guardados']} | "
                  f"já existiam (não gravados de novo): {b['blocos_ja_existentes']}")
            return
        time.sleep(2)


def acompanhar(args):
    acompanhar_backup(args.url, args.backup)


def painel(args):
    p = chamar("GET", f"{args.url}/painel", timeout=5).json()
    print(f"(lido da {p['lido_de']})")
    print(f"Backups concluídos:          {p['backups_concluidos']}")
    print(f"Arquivos copiados:           {p['arquivos_copiados']}")
    print(f"Tamanho dos arquivos:        {p['mb_dos_arquivos']:>10.1f} MB")
    print(f"Realmente guardado no S3:    {p['mb_realmente_guardados']:>10.1f} MB")
    print(f"Espaço economizado:          {p['mb_economizados']:>10.1f} MB ({p['economia_pct']}%)")


def main():
    p = argparse.ArgumentParser(description="Cliente de teste do sistema de backup")
    p.add_argument("--url", required=True, help="endereço do serviço de entrada, ex.: http://1.2.3.4")
    sub = p.add_subparsers(required=True)

    g = sub.add_parser("gerar-carga", help="gera a pasta de teste direto no S3")
    g.add_argument("--nome", default="carga2gb")
    g.add_argument("--mb", type=int, default=2048)
    g.add_argument("--repetido", type=float, default=0.3)
    g.add_argument("--semente", type=int, default=7, help="outra semente = outros arquivos")
    g.set_defaults(func=gerar_carga)

    e = sub.add_parser("enviar-pasta", help="envia uma pasta pequena do PC")
    e.add_argument("nome")
    e.add_argument("pasta")
    e.set_defaults(func=enviar_pasta)

    b = sub.add_parser("backup", help="pede o backup de uma pasta")
    b.add_argument("pasta")
    b.add_argument("--chave", help="chave de idempotência (padrão: uma nova)")
    b.add_argument("--repetir", action="store_true", help="envia 2x com a mesma chave")
    b.add_argument("--sem-acompanhar", dest="acompanhar", action="store_false")
    b.set_defaults(func=backup)

    a = sub.add_parser("acompanhar", help="acompanha um backup até terminar")
    a.add_argument("backup", type=int)
    a.set_defaults(func=acompanhar)

    pn = sub.add_parser("painel", help="espaço economizado (lido da réplica)")
    pn.set_defaults(func=painel)

    args = p.parse_args()
    args.url = args.url.rstrip("/")
    args.func(args)


if __name__ == "__main__":
    main()
