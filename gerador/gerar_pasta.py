"""
Gera no PC uma pasta pequena de arquivos FICTÍCIOS com conteúdo repetido,
para enviar com:  python cliente/cliente.py --url ... enviar-pasta <nome> <pasta>

A carga mínima de 2 GB é gerada direto na nuvem (cliente.py gerar-carga), para
não precisar enviar 2 GB pela internet. As duas usam o mesmo algoritmo
(entrada/carga.py): blocos de 4 MB, parte deles repetidos.

Uso:
    python gerador/gerar_pasta.py                     # 100 MB em gerador/saida
    python gerador/gerar_pasta.py --mb 200 --repetido 0.5
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "entrada"))
import carga  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mb", type=int, default=100)
    p.add_argument("--repetido", type=float, default=0.3)
    p.add_argument("--semente", type=int, default=11)
    p.add_argument("--saida", default=str(Path(__file__).parent / "saida"))
    a = p.parse_args()

    plano = carga.planejar(a.mb, a.repetido, blocos_por_arquivo=5, semente=a.semente)
    saida = Path(a.saida)
    saida.mkdir(parents=True, exist_ok=True)
    for i, ids in enumerate(plano, start=1):
        (saida / f"arquivo_{i:03d}.bin").write_bytes(carga.conteudo_do_arquivo(ids, a.semente))
    print(f"{carga.resumo(plano)} -> {saida}")


if __name__ == "__main__":
    main()
