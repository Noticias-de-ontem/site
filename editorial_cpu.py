"""Ephemeral text inference on a standard public GitHub-hosted runner."""
import atexit
import os
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

MODEL = "qwen3.5-4b-q4_k_m@8d43d974efc48399cb58957ad49c8b26bf5a109c/llama-b13373"
_server = None
_url = None
_log = None


def enabled():
    # Never download or run the model on the user's computer or a paid runner.
    return all(os.getenv(key) == value for key, value in {
        "EDITORIAL_CPU_FALLBACK": "1", "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux",
        "EDITORIAL_CPU_PUBLIC_REPO": "1",
    }.items())


def stop():
    global _server, _url, _log
    if _server is not None and _server.poll() is None:
        try:
            os.killpg(_server.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            _server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(_server.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _server.wait()
    if _log is not None:
        _log.close()
    _server = _url = _log = None


atexit.register(stop)


def server_url():
    import requests
    global _server, _url, _log
    if not enabled():
        raise RuntimeError("CPU inference is disabled")
    if _server is not None and _server.poll() is None and _url:
        return _url
    stop()
    prepare = Path(__file__).with_name("scripts") / "prepare_editorial_cpu.sh"
    try:
        preparation = subprocess.Popen(["bash", str(prepare)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, start_new_session=True)
        try:
            stdout, _ = preparation.communicate(timeout=1500)
        except BaseException:
            try:
                os.killpg(preparation.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            preparation.wait()
            raise
        if preparation.returncode:
            raise RuntimeError("CPU asset verification failed")
        binary = Path(stdout.strip())
        directory = Path(os.getenv("EDITORIAL_CPU_DIR") or (Path(os.environ["RUNNER_TEMP"]) / "editorial-cpu"))
        model = directory / "model.gguf"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        _url = f"http://127.0.0.1:{port}"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "LD_LIBRARY_PATH": str(binary.parent), "OMP_NUM_THREADS": "4"}
        command = [str(binary), "--model", str(model), "--host", "127.0.0.1", "--port", str(port),
                   "--ctx-size", "16384", "--threads", "4", "--parallel", "1", "--n-gpu-layers", "0",
                   "--reasoning", "off", "--reasoning-budget", "0", "--chat-template-kwargs",
                   '{"enable_thinking":false}', "--no-webui"]
        _log = tempfile.TemporaryFile(mode="w+b")
        _server = subprocess.Popen(command, stdout=_log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and _server.poll() is None:
            try:
                if requests.get(_url + "/health", timeout=2).ok:
                    return _url
            except requests.RequestException:
                pass
            time.sleep(2)
        _log.seek(0)
        print("[CPU] Falha ao iniciar o servidor.", _log.read()[-3000:].decode("utf-8", errors="replace"))
    except (OSError, KeyError, subprocess.SubprocessError) as exc:
        stop()
        raise RuntimeError("CPU model preparation failed") from exc
    stop()
    raise RuntimeError("CPU server did not start")


def complete(prompt, max_tokens):
    import requests
    url = server_url()
    response = requests.post(url + "/v1/chat/completions", json={
        "messages": [{"role": "system", "content": "Return only valid JSON, with no markdown or extended reasoning."},
                     {"role": "user", "content": prompt}],
        "temperature": 0, "max_tokens": min(max_tokens, 4096),
        "response_format": {"type": "json_object"}, "chat_template_kwargs": {"enable_thinking": False},
    }, timeout=(10, 600))
    if response.status_code == 400:
        raise ValueError("CPU request exceeds the supported context or format")
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]
