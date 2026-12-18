"""Probe configured free editorial models without modifying the review queue."""
# ruff: noqa: E402, BLE001
import json
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

import requests
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_runtime import CONFIG, EditorialRuntime, GEMMA_MODELS, MeteredResponse, ProviderFailure, cloudflare_enabled
from gemini_vision import _call_model, _extract_json, _prepare_inline_data, _prompt, normalize_analysis
from nvidia_client import _repair_model_json


def probe_with_retry(call):
    """Retry one temporary service failure without retrying quotas or credentials."""
    for attempt in range(2):
        try:
            return call()
        except Exception as exc:
            if isinstance(exc, ProviderFailure):
                temporary = exc.kind == "temporary"
            elif isinstance(exc, urllib.error.HTTPError):
                temporary = exc.code == 408 or 500 <= exc.code < 600
            else:
                temporary = isinstance(exc, (urllib.error.URLError, requests.ConnectionError, requests.Timeout, TimeoutError))
            if not temporary or attempt:
                raise
            time.sleep(10)


def valid_triage(text):
    """Check the same required fields and score range as editorial triage."""
    try:
        value = json.loads(_repair_model_json(text))
        items = value.get("items") if isinstance(value, dict) else value
        return (isinstance(items, list) and len(items) == 1 and items[0].get("idx") == 0
                and type(items[0].get("score")) is int and 1 <= items[0]["score"] <= 5
                and isinstance(items[0].get("reason"), str) and bool(items[0]["reason"].strip()))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def main():
    prompt = ("Avalia a relevância para o público português. A pontuação é um inteiro de 1 a 5, "
              "em que 1 é pouco relevante e 5 é muito relevante. Justifica em português. "
              "Devolve apenas JSON com items, cada um com idx, score e reason.\n"
              '[{"idx":0,"headline":"Assembleia aprova orçamento para a saúde"}]')
    failures = 0
    entries = list(dict.fromkeys(entry for models in CONFIG["models"].values() for entry in models))
    entries = [entry for entry in entries if entry.startswith("cloudflare:") or
               (entry.startswith("gemini:") and entry.split(":", 1)[1] in GEMMA_MODELS)]
    for entry in entries:
        provider, model = entry.split(":", 1)
        if (provider == "cloudflare" and not cloudflare_enabled()) or (
                provider == "gemini" and not os.getenv("GEMINI_API_KEY")):
            print(f"{entry}: credentials_or_free_opt_in_missing", flush=True)
            failures += 1
            continue
        try:
            result = probe_with_retry(lambda: EditorialRuntime._send(provider, model, prompt, None, stage="triage"))
            text = result.text if isinstance(result, MeteredResponse) else result
            ok = valid_triage(text)
            print(f"{entry}: structured_text={'ok' if ok else 'invalid'}", flush=True)
            failures += not ok
        except Exception as exc:
            print(f"{entry}: {type(exc).__name__} {getattr(exc, 'kind', '')} {getattr(exc, 'status', '')}", flush=True)
            failures += 1
        if provider == "gemini":
            time.sleep(12)

    if os.getenv("GEMINI_API_KEY") or cloudflare_enabled():
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.png"
            image = Image.new("RGB", (256, 256), "blue")
            ImageDraw.Draw(image).ellipse((64, 64, 192, 192), fill="red")
            image.save(path)
            inline, _ = _prepare_inline_data(path, max_edge=512)
            required = {"subject", "embedded_text", "banner_focus", "cover_focus", "relevant"}
            if cloudflare_enabled():
                try:
                    result = probe_with_retry(lambda: EditorialRuntime._send(
                        "cloudflare", "@cf/google/gemma-4-26b-a4b-it", _prompt("Círculo vermelho"), None,
                        stage="vision", image_data=inline["inline_data"]["data"]))
                    raw = _extract_json(result.text if isinstance(result, MeteredResponse) else result)
                    ok = isinstance(raw, dict) and required <= raw.keys() and normalize_analysis(raw) is not None
                    print(f"cloudflare:gemma-4: vision_structure={'ok' if ok else 'invalid'}", flush=True)
                    failures += not ok
                except Exception as exc:
                    print(f"cloudflare:gemma-4: vision {type(exc).__name__} {getattr(exc, 'status', '')}", flush=True)
                    failures += 1
            for model in sorted(GEMMA_MODELS) if os.getenv("GEMINI_API_KEY") else ():
                try:
                    result = probe_with_retry(lambda: _call_model(
                        model, os.environ["GEMINI_API_KEY"], inline, _prompt("Círculo vermelho")))
                    raw = _extract_json(result)
                    ok = isinstance(raw, dict) and required <= raw.keys() and normalize_analysis(raw) is not None
                    print(f"gemini:{model}: vision_structure={'ok' if ok else 'invalid'}", flush=True)
                    failures += not ok
                except Exception as exc:
                    print(f"gemini:{model}: vision {type(exc).__name__} {getattr(exc, 'code', '')}", flush=True)
                    failures += 1
                time.sleep(12)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
