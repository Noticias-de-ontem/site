"""Check the optional CPU model on a hosted runner without touching the queue."""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_cpu import ask, stop


def main():
    prompt = """Verifica cada título apenas com a respetiva fonte. Os exemplos são fictícios.
Devolve JSON com items, cada um com idx e source_match (booleano).
[{"idx":0,"source":"A assembleia aprovou 120 milhões de euros para escolas.",
"title":"Assembleia aprova 120 milhões de euros para escolas"},
{"idx":1,"source":"A assembleia adiou a votação do orçamento.",
"title":"Assembleia aprova o orçamento"}]"""
    started = time.monotonic()
    try:
        result = json.loads(ask(prompt))
        rows = {r["idx"]: r["source_match"] for r in result["items"]}
        print(f"CPU smoke: {rows}, {time.monotonic() - started:.1f}s")
        if rows != {0: True, 1: False}:
            raise SystemExit("Source verification failed")
    finally:
        stop()


if __name__ == "__main__":
    main()
