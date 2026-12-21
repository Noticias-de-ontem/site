"""Optional, temporary CPU inference on a GitHub-hosted Linux runner."""

import atexit
import hashlib
import json
import os
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

SERVER_MODEL = "qwen3-4b-instruct-2507-q4_k_m"
MODEL_URL = ("https://huggingface.co/Xylolabs/Qwen3-4B-Instruct-2507-GGUF/resolve/"
             "2e3111ee687c782aa2656e54378b4c48edafa28b/Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
MODEL_SHA256 = "0875a6bd5aa87c977f956637abde4d095f411a7d6847f92393029487f37a52ef"
ARCHIVE_URL = "https://github.com/ggml-org/llama.cpp/releases/download/b13411/llama-b13411-bin-ubuntu-x64.tar.gz"
ARCHIVE_SHA256 = "8e847516eed1f63fdb10921594470212d9c62cedcbeda764b3d0e4914c559dd9"
MODEL = SERVER_MODEL + "@" + MODEL_SHA256 + "/llama-b13411"
_process = None
_endpoint = None
_started = None
MAX_SECONDS = 7200
FINISH_RESERVE_SECONDS = 1200


class CPUUnavailable(Exception):
    pass


def seconds_remaining():
    """Return the remaining inference window after the server starts."""
    return None if _started is None else max(0, MAX_SECONDS - (time.monotonic() - _started))


def prompt_item_count(prompt):
    """Decision prompts end with a JSON array of records."""
    try:
        rows = json.loads(prompt.rsplit("\n", 1)[-1])
        return len(rows) if isinstance(rows, list) else 0
    except (TypeError, ValueError):
        return 0


def compact_suggestion_candidates(prompt):
    """Keep the verified source indices while reducing the CPU prompt."""
    lines = prompt.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith('[{"index":'):
            continue
        try:
            candidates = json.loads(line)
            if isinstance(candidates, list):
                lines[i] = json.dumps([item for item in candidates if isinstance(item, dict)
                                       and item.get("source_verified") is True][:12], ensure_ascii=False)
        except ValueError:
            pass
        break
    return "\n".join(lines)


def max_items(stage):
    # Long CPU generations can exceed the server's request timeout.
    if stage == "historical_dedup":
        return 1
    if stage == "shadow_comparison":
        return 10
    if stage == "global_selection":
        return 20
    if stage == "global_coverage":
        return 16
    if stage == "triage":
        return 24
    if stage == "suggestions_context":
        return 3
    if stage in {"audit", "audit_reconsider", "anniversary_audit", "anniversary_reconsider"}:
        return 2
    return 1


def output_tokens(stage):
    # Bound short decisions so a small local model cannot consume the entire
    # request window producing verbose explanations.
    if stage == "historical_dedup":
        return 2048
    if stage == "triage":
        return 192
    if stage == "shadow_comparison":
        return 1024
    if stage == "analysis":
        return 1024
    if stage == "global_selection":
        return 256
    if stage == "suggestions":
        return 768
    if stage == "suggestions_context":
        return 768
    if stage == "global_coverage":
        return 768
    if stage in {"audit", "audit_single", "audit_reconsider", "audit_reconsider_single",
                 "headline_audit", "translation_audit", "anniversary_audit", "anniversary_reconsider"}:
        return 768
    if stage in {"draft", "draft_repair", "proofread"}:
        return 1280 if stage != "proofread" else 1600
    return 3072


def enabled():
    return (os.getenv("EDITORIAL_CPU_FALLBACK") == "1" and os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("EDITORIAL_REPOSITORY_VISIBILITY") == "public"
            and sys.platform.startswith("linux") and bool(os.getenv("RUNNER_TEMP")))


def download(url, destination, expected):
    import requests
    if destination.exists() and checksum(destination) == expected:
        return
    partial = destination.with_suffix(destination.suffix + ".part")
    digest = hashlib.sha256()
    with requests.get(url, stream=True, timeout=(30, 180)) as response:
        response.raise_for_status()
        with partial.open("wb") as stream:
            for chunk in response.iter_content(1024 * 1024):
                if chunk:
                    digest.update(chunk)
                    stream.write(chunk)
    if digest.hexdigest() != expected:
        partial.unlink(missing_ok=True)
        raise CPUUnavailable("download checksum mismatch")
    partial.replace(destination)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stop():
    global _process, _endpoint
    if _process is not None:
        _process.terminate()
        try:
            _process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _process.kill()
        _process = None
    _endpoint = None


def endpoint():
    import requests
    global _process, _endpoint, _started
    if not enabled():
        raise CPUUnavailable("CPU fallback is disabled")
    if _process is not None and _process.poll() is None and _endpoint:
        return _endpoint
    stop()
    root = Path(os.environ["RUNNER_TEMP"]) / "editorial-cpu"
    root.mkdir(parents=True, exist_ok=True)
    model, archive = root / "model.gguf", root / "llama.tar.gz"
    try:
        print("[IA CPU] A preparar o modelo temporário no runner.", flush=True)
        download(ARCHIVE_URL, archive, ARCHIVE_SHA256)
        download(MODEL_URL, model, MODEL_SHA256)
        binary = next(root.rglob("llama-server"), None)
        if binary is None:
            with tarfile.open(archive, "r:gz") as bundle:
                bundle.extractall(root / "llama", filter="data")
            binary = next((root / "llama").rglob("llama-server"), None)
        if binary is None:
            raise CPUUnavailable("llama-server not found")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = str(binary.parent) + ":" + env.get("LD_LIBRARY_PATH", "")
        with (root / "server.log").open("ab") as log:
            _process = subprocess.Popen([str(binary), "--model", str(model), "--host", "127.0.0.1",
                                         "--port", str(port), "--threads", "4", "--ctx-size", "16384",
                                         "--parallel", "1", "--n-gpu-layers", "0", "--jinja"],
                                        stdout=log, stderr=subprocess.STDOUT, env=env)
        atexit.register(stop)
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline and _process.poll() is None:
            try:
                if requests.get(url + "/health", timeout=2).status_code == 200:
                    _endpoint = url
                    if _started is None:
                        _started = time.monotonic()
                    return url
            except requests.RequestException:
                pass
            time.sleep(2)
        stop()
        raise CPUUnavailable("server did not become ready")
    except (OSError, tarfile.TarError, subprocess.SubprocessError, requests.RequestException) as exc:
        stop()
        raise CPUUnavailable(type(exc).__name__) from exc


def response_schema(stage, count, coverage_count=None):
    """Constrain common editorial responses to the same types as their validators."""
    text = {"type": "string"}
    boolean = {"type": "boolean"}
    score = {"type": "integer", "minimum": 0, "maximum": 100}
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}
    def array(item, maximum):
        return {"type": "array", "items": item, "maxItems": maximum}
    def enum(*values):
        return {"type": "string", "enum": list(values)}
    def bounded_text(length):
        return {"type": "string", "maxLength": length}
    from editorial_copy_rules import EDITORIAL_HEADLINE_MAX_CHARS
    if stage == "triage" and 1 <= count <= max_items("triage"):
        # A compact score for each source avoids spending CPU inference time
        # generating repeated keys and explanations. Detailed review follows.
        return obj({"scores": {"type": "array", "minItems": count, "maxItems": count,
                               "items": {"type": "integer", "minimum": 1, "maximum": 5}}})
    if stage == "shadow_comparison" and 1 <= count <= 10:
        recommendation = obj({"slot": {"type": "integer", "minimum": 1, "maximum": 2},
                              "selected_option": {"type": "integer", "minimum": 0, "maximum": 4},
                              "reason": bounded_text(300), "fact": bounded_text(250)})
        return obj({"recommendations": {"type": "array", "minItems": 1, "maxItems": 2,
                                        "items": recommendation}})
    if stage == "historical_dedup" and count == 1:
        comparison = obj({
            "candidate_idx": {"type": "integer", "minimum": 0, "maximum": 9},
            "same_event": boolean,
            "same_central_information": boolean,
            "matches": array({"type": "integer", "minimum": 0, "maximum": 100000}, 24),
            "reason": bounded_text(220),
        })
        row = obj({
            "idx": {"type": "integer", "minimum": 0, "maximum": 0},
            "comparisons": {"type": "array", "minItems": 1, "maxItems": 10, "items": comparison},
        })
        return obj({"items": {"type": "array", "minItems": 1, "maxItems": 1, "items": row}})
    copy_fields = {"title": bounded_text(EDITORIAL_HEADLINE_MAX_CHARS), "overlay_description": bounded_text(110),
                   "summary": bounded_text(300), "caption": bounded_text(700)}
    if stage == "draft_article":
        return obj({"body": text})
    if stage == "suggestions":
        proposal = obj({key: bounded_text(length) for key, length in {
            "year": 4, "title": 140, "summary": 260, "historical_date": 10,
            "source_url": 400, "date_evidence": 240}.items()})
        return obj({"wikipedia_indices": array({"type": "integer", "minimum": 0, "maximum": 23}, 3),
                    "ai_suggestions": array(proposal, 1)})
    if stage == "global_selection" and 10 < count <= 20:
        index = {"type": "integer", "minimum": 0, "maximum": count - 1}
        return obj({"selected": {"type": "array", "items": index, "minItems": 10, "maxItems": 10}})
    if not 1 <= count <= 120:
        return None
    if stage == "global_coverage":
        if not coverage_count:
            return None
        index = {"type": "integer", "minimum": 0, "maximum": coverage_count - 1}
        matches = {"type": "array", "items": index, "maxItems": 0}
        if coverage_count >= 3:
            matches = {"anyOf": [matches, {"type": "array", "items": index, "minItems": 3, "maxItems": 3}]}
        fields = {"matches": matches}
    elif stage == "triage":
        fields = {"score": {"type": "integer", "minimum": 1, "maximum": 5}, "reason": bounded_text(160)}
    elif stage == "analysis":
        from historical_relevance import SCORE_KEYS
        relevance = obj({**{key: score for key in SCORE_KEYS}, "justification": bounded_text(240)})
        fields = {"eligible": {"type": "boolean", "enum": [True]}, "reason": bounded_text(220),
                  "category": {"type": "string", "enum": ["EDUCAÇÃO", "ECONOMIA", "POLÍTICA", "SAÚDE",
                                "JUSTIÇA", "SOCIEDADE", "CULTURA", "DESPORTO", "CIÊNCIA", "TECNOLOGIA", "MUNDIAL"]},
                  "audience_scope": {"type": "string", "enum": ["portugal", "international"]},
                  "audience_interest_score": score, "fact": bounded_text(260), "risk": bounded_text(120), "relevance": relevance}
        index = {"type": "integer", "minimum": 0, "maximum": count - 1}
        row = {"anyOf": [obj({"idx": index, "eligible": {"type": "boolean", "enum": [False]}, "reason": bounded_text(220)}),
                         obj({"idx": index, **fields})]}
        return obj({"items": {"type": "array", "minItems": count, "maxItems": count, "items": row}})
    elif stage in {"audit", "audit_single", "audit_reconsider", "audit_reconsider_single"}:
        fields = {"verdict": enum("accept", "reject", "uncertain"),
                  "source_match": boolean, "current_relevance": boolean,
                  "independent_interest": score, "reason": bounded_text(220)}
    elif stage == "proofread":
        index = {"type": "integer", "minimum": 0, "maximum": count - 1}
        row = {"anyOf": [obj({"idx": index, "verdict": enum("keep", "reject")}),
                         obj({"idx": index, "verdict": enum("correct"), **copy_fields})]}
        return obj({"items": {"type": "array", "minItems": count, "maxItems": count, "items": row}})
    elif stage in {"draft", "draft_repair"}:
        # Formatting is assigned by the application. Keep CPU generation focused
        # on the factual copy, which is independently checked downstream.
        fields = {**copy_fields, "image_theme": bounded_text(80), "rejected": boolean}
    elif stage == "headline_audit":
        fields = {"verdict": enum("accept", "reject"), "source_match": boolean,
                  "copy_supported": boolean, "reason": text}
    elif stage == "anniversary_audit":
        fields = {"source_match": boolean, "audience_scope": enum("portugal", "international"),
                  "interest": score, "reason": bounded_text(200)}
    elif stage == "anniversary_reconsider":
        fields = {"exceptional": boolean, "reason": bounded_text(200)}
    elif stage == "suggestions_context":
        fields = {"supported": boolean, "event_name": bounded_text(100),
                  "phase": enum("", "preparação", "campanha", "debate", "decisão", "resultado", "consequência", "outra"),
                  "reason": bounded_text(180)}
    elif stage == "conditional_audit":
        fields = {"same_event": boolean, "direct_link": boolean, "supported": boolean, "reason": text,
                  "event_anchor": text, "anchor_kind": enum("", "event", "measure", "process"),
                  "historical_quote": text, "current_quote": text}
    elif stage == "translation_audit":
        fields = {"equivalent": boolean, "reason": text}
    else:
        return None
    return obj({"items": {"type": "array", "minItems": count, "maxItems": count,
                          "items": obj({"idx": {"type": "integer", "minimum": 0, "maximum": count - 1},
                                        **fields})}})


def ask(prompt, stage=None):
    import requests
    if seconds_remaining() == 0:
        raise CPUUnavailable("CPU time limit reached")
    url = endpoint()
    try:
        count = prompt_item_count(prompt)
        coverage_count = None
        if stage == "global_coverage":
            for line in prompt.splitlines():
                if line.startswith('[{"post_id"'):
                    coverage_count = len(json.loads(line))
                    break
            if not coverage_count:
                raise CPUUnavailable("missing coverage evidence")
        schema = response_schema(stage, count, coverage_count)
        if stage == "triage" and schema:
            instructions, records = prompt.rsplit("\n", 1)
            prompt = (instructions + "\nFor this CPU pass, return only a JSON object with a scores "
                      "array of integers from 1 to 5, in the exact input order. Include one score "
                      "for every record. Keep uncertain headlines available with a moderate score.\n" + records)
        if stage == "analysis":
            prompt = ("Keep the reason, fact, risk and historical justification concise. "
                      "For an ineligible item return only idx, eligible=false and reason.\n" + prompt)
        if stage == "suggestions":
            prompt = ("Select up to three verified indices. Return at most one original proposal, "
                      "only when its exact source and date evidence are known. Keep text concise.\n"
                      + compact_suggestion_candidates(prompt))
        if stage in {"draft", "draft_repair"}:
            prompt = ("For this response return only title, overlay_description, summary, caption, "
                      "image_theme and rejected for each idx. Keep the factual copy concise. "
                      "The application assigns formatting and networks.\n" + prompt)
        payload = {"model": SERVER_MODEL, "messages": [{"role": "user", "content": prompt}],
                   "temperature": 0.1, "max_tokens": output_tokens(stage), "chat_template_kwargs": {"enable_thinking": False},
                   "response_format": ({"type": "json_schema", "json_schema": {"schema": schema}}
                                       if schema else {"type": "json_object"})}
        response = requests.post(url + "/v1/chat/completions", timeout=300, json=payload)
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if stage == "triage" and schema:
            scores = json.loads(content).get("scores")
            if (not isinstance(scores, list) or len(scores) != count
                    or any(type(score) is not int or not 1 <= score <= 5 for score in scores)):
                raise CPUUnavailable("invalid triage scores")
            return json.dumps({"items": [
                {"idx": idx, "score": score, "reason": f"Triagem preliminar do modelo: {score}/5."}
                for idx, score in enumerate(scores)
            ]}, ensure_ascii=False)
        if stage in {"draft", "draft_repair"}:
            data = json.loads(content)
            for row in data["items"]:
                row.update(highlight_text="", conditional_trigger="", layout_preference="template_1",
                           breaking_candidate=False, networks=[])
            return json.dumps(data, ensure_ascii=False)
        return content
    except requests.Timeout as exc:
        # A timed-out generation may still occupy the single server slot.
        stop()
        raise CPUUnavailable("timeout") from exc
    except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
        raise CPUUnavailable(type(exc).__name__) from exc
