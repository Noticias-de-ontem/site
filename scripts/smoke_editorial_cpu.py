"""Read-only smoke test of the pinned CPU model on a standard GitHub runner."""
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


BASE = "http://127.0.0.1:8089"
CASES = [
    ("triage", "Seleciona a notícia com maior interesse público em Portugal. "
     "A fonte 1 relata uma votação anual de rotina sem medidas novas. "
     "A fonte 2 relata uma decisão que altera o acesso de 400 mil famílias a um apoio. "
     "Responde com JSON {\"id\": número, \"reason\": texto}.",
     lambda d: d.get("id") == 2 and bool(d.get("reason"))),
    ("audit", "Verifica a manchete perante a fonte. A fonte diz que uma proposta foi rejeitada. "
     "A manchete afirma que foi aprovada. Responde em JSON com \"valid\" booleano e \"reason\" texto.",
     lambda d: d.get("valid") is False and bool(d.get("reason"))),
    ("draft", "Escreve uma manchete completa em português europeu, até 60 caracteres, "
     "e uma legenda factual de uma frase. Fonte confirmada: o tribunal anulou a taxa municipal. "
     "Não acrescentes factos. Responde em JSON com \"title\" e \"caption\".",
     lambda d: isinstance(d.get("title"), str) and 10 <= len(d["title"]) <= 60
     and "tribunal" in d["title"].lower() and "taxa" in d["title"].lower()
     and isinstance(d.get("caption"), str) and "taxa" in d["caption"].lower()),
    ("translation", "Traduz para inglês de forma factual e devolve JSON com \"text\". "
     "Texto: O tribunal anulou a taxa municipal.",
     lambda d: isinstance(d.get("text"), str) and "court" in d["text"].lower()
     and any(word in d["text"].lower() for word in ("tax", "fee", "levy"))),
]


def get_json(path, payload=None, timeout=300):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def main():
    binary = os.environ["EDITORIAL_CPU_BINARY"]
    model = os.environ["EDITORIAL_CPU_MODEL"]
    command = [binary, "--model", model, "--host", "127.0.0.1", "--port", "8089",
               "--ctx-size", "8192", "--threads", "4", "--parallel", "1", "--n-gpu-layers", "0",
               "--reasoning", "off", "--reasoning-budget", "0", "--chat-template-kwargs",
               '{"enable_thinking":false}', "--no-webui"]
    environment = dict(os.environ)
    environment["LD_LIBRARY_PATH"] = str(Path(binary).parent) + ":" + environment.get("LD_LIBRARY_PATH", "")
    with tempfile.TemporaryFile(mode="w+b") as log:
        server = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment)
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline and server.poll() is None:
                try:
                    get_json("/health", timeout=2)
                    break
                except (OSError, ValueError, urllib.error.URLError):
                    time.sleep(2)
            else:
                log.seek(0)
                print(log.read()[-6000:].decode("utf-8", errors="replace"))
                raise RuntimeError("CPU server did not become ready")
            results = []
            for name, prompt, check in CASES:
                start = time.monotonic()
                reply = get_json("/v1/chat/completions", {
                    "messages": [{"role": "system", "content": "Devolve apenas JSON válido."},
                                 {"role": "user", "content": prompt}],
                    "temperature": 0, "max_tokens": 512, "response_format": {"type": "json_object"},
                })
                content = reply["choices"][0]["message"]["content"]
                try:
                    parsed = json.loads(re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip())
                    passed = isinstance(parsed, dict) and check(parsed)
                except (ValueError, TypeError, KeyError):
                    passed = False
                results.append({"case": name, "passed": bool(passed),
                                "seconds": round(time.monotonic() - start, 1),
                                "completion_tokens": reply.get("usage", {}).get("completion_tokens")})
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0 if all(row["passed"] for row in results) else 1
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    raise SystemExit(main())
