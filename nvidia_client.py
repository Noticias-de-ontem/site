import os
import re
import json
import requests
import threading


_NVIDIA_REQUEST_LOCK = threading.Lock()
_NVIDIA_LAST_REQUEST_STARTED = 0.0
_NVIDIA_INTERVAL = None
_GEMINI_INTERVAL = None
_GEMINI_MODEL_RETRY_AT = {}
_GEMINI_HEALTHY_MODEL = None
_NVIDIA_RETRY_AT = 0.0
_NVIDIA_RATE_LIMITED_UNTIL = 0.0


def _interval(provider, initial, minimum, current, *, success=False, retry_after=0):
    try:
        floor = max(0, float(os.getenv(provider + "_MIN_COOLDOWN_SECONDS", minimum)))
    except ValueError:
        floor = minimum
    floor = min(initial, floor)
    value = initial if current is None else current
    if success:
        return max(floor, value * 0.8)
    return max(initial, retry_after, min(300, value * 2))



def _try_parse_json(text):
    """Tenta fazer parse de JSON diretamente ou via raw_decode (ignorando texto extra no fim)."""
    text = text.strip()
    if not text:
        return None
    try:
        json.loads(text)
        return text
    except Exception:
        pass
    for start_char in ("{", "["):
        idx = text.find(start_char)
        if idx != -1:
            try:
                obj, _end = json.JSONDecoder().raw_decode(text[idx:])
                return json.dumps(obj, ensure_ascii=False)
            except Exception:
                pass
    return None


def _escape_newlines_in_strings(text):
    """Escapa quebras de linha literais dentro de strings JSON."""
    out = []
    in_str = False
    esc = False
    for ch in text:
        if esc:
            out.append(ch)
            esc = False
        elif ch == "\\":
            out.append(ch)
            esc = True
        elif ch == '"':
            out.append(ch)
            in_str = not in_str
        elif in_str and ch == "\n":
            out.append("\\n")
        elif in_str and ch == "\r":
            continue
        elif in_str and ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def _repair_model_json(content):
    """Repara JSON quase válido devolvido por modelos de linguagem."""
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()

    # 1. Tentar parse direto ANTES de substituir aspas tipográficas (que podem estar dentro de strings válidas).
    parsed = _try_parse_json(text)
    if parsed is not None:
        return parsed

    # 2. Reparar vírgulas pendentes e quebras de linha literais dentro de strings.
    cleaned = re.sub(r",\s*([}\]])", r"\1", text)
    cleaned = _escape_newlines_in_strings(cleaned)
    parsed = _try_parse_json(cleaned)
    if parsed is not None:
        return parsed

    # 3. Se falhar, tentar substituir aspas tipográficas e avaliar com literal_eval.
    alt = cleaned.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    parsed = _try_parse_json(alt)
    if parsed is not None:
        return parsed

    try:
        import ast
        value = ast.literal_eval(cleaned)
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return cleaned


class NvidiaQuotaExceeded(Exception):
    pass


class NvidiaModelError(Exception):
    pass


from editorial_runtime import CONFIG as EDITORIAL_MODELS, GEMMA_MODELS, gemini_generation_config

DEFAULT_NVIDIA_MODEL = EDITORIAL_MODELS["default_nvidia_model"]
LEGACY_NVIDIA_MODELS = {
    "nvidia/nemotron-3-super-120b-a12b",
    "openai/gpt-oss-20b",
}
NVIDIA_API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_KEY_FILE = "nvidia_api_key.local.txt"
_GEMINI_REQUEST_LOCK = threading.Lock()
_GEMINI_LAST_REQUEST_STARTED = 0.0


def _gemini_chat_json(prompt, timeout=120):
    """Use a free Gemini model when NVIDIA's configured model pool is exhausted."""
    global _GEMINI_LAST_REQUEST_STARTED, _GEMINI_INTERVAL, _GEMINI_HEALTHY_MODEL
    from gemini_vision import api_key

    key = api_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY não está configurada.")

    import time
    import urllib.error
    import urllib.request

    models = [
        value.strip()
        for value in os.environ.get(
            "EDITORIAL_GEMINI_MODELS",
            ",".join(dict.fromkeys(entry.split(":", 1)[1]
                for role in ("triage", "analysis", "vision")
                for entry in EDITORIAL_MODELS["models"][role] if entry.startswith("gemini:"))),
        ).split(",")
        if value.strip()
    ]
    if os.getenv("EDITORIAL_PRODUCTION") == "1":
        models = [model for model in models if model in GEMMA_MODELS]
    if _GEMINI_HEALTHY_MODEL in models:
        models.remove(_GEMINI_HEALTHY_MODEL)
        models.insert(0, _GEMINI_HEALTHY_MODEL)
    last_error = None
    for model in models:
        if time.monotonic() < _GEMINI_MODEL_RETRY_AT.get(model, 0):
            continue
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": dict(gemini_generation_config(
                model, max(1000, int(os.environ.get("NVIDIA_MAX_OUTPUT_TOKENS", "6500")))), temperature=0.35),
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            with _GEMINI_REQUEST_LOCK:
                try:
                    cooldown = max(0.0, float(os.environ.get("EDITORIAL_GEMINI_COOLDOWN_SECONDS", "12")))
                except ValueError:
                    cooldown = 12.0
                wait = (_GEMINI_INTERVAL if _GEMINI_INTERVAL is not None else cooldown) - (time.monotonic() - _GEMINI_LAST_REQUEST_STARTED)
                if wait > 0:
                    time.sleep(wait)
                _GEMINI_LAST_REQUEST_STARTED = time.monotonic()
            request_timeout = max(30, min(float(timeout), float(os.environ.get("GEMINI_MAX_REQUEST_TIMEOUT_SECONDS", "60"))))
            with urllib.request.urlopen(request, timeout=request_timeout) as response:
                data = json.load(response)
            parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
            content = "".join(str(part.get("text") or "") for part in parts if not part.get("thought")).strip()
            repaired = _repair_model_json(content)
            json.loads(repaired)
            _GEMINI_INTERVAL = _interval("EDITORIAL_GEMINI", cooldown, 10, _GEMINI_INTERVAL, success=True)
            _GEMINI_HEALTHY_MODEL = model
            _GEMINI_MODEL_RETRY_AT.pop(model, None)
            print(f"[Gemini] Resposta editorial gerada com {model}.")
            return repaired
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 429:
                try:
                    backoff = max(
                        12.0,
                        float(exc.headers.get("Retry-After") or os.environ.get("EDITORIAL_GEMINI_429_BACKOFF_SECONDS", "30")),
                    )
                except (TypeError, ValueError):
                    backoff = 30.0
                print(f"[Gemini] {model} atingiu um limite (HTTP 429); pausa de {backoff:.0f}s para este modelo.")
                _GEMINI_MODEL_RETRY_AT[model] = time.monotonic() + backoff
                continue
            if exc.code in (404, 500, 503):
                print(f"[Gemini] {model} indisponível (HTTP {exc.code}); a tentar o modelo seguinte.")
                _GEMINI_MODEL_RETRY_AT[model] = time.monotonic() + 120
                continue
            raise RuntimeError(f"Gemini API HTTP {exc.code}.") from None
        except Exception as exc:
            last_error = exc
            _GEMINI_MODEL_RETRY_AT[model] = time.monotonic() + 120
            print(f"[Gemini] Falha em {model} ({type(exc).__name__}). A tentar o modelo seguinte.")

    raise RuntimeError(f"Todos os modelos Gemini configurados falharam ({type(last_error).__name__}).")


def _append_unique_keys(target, raw_value):
    for line in (raw_value or "").splitlines():
        key = line.strip()
        if key and not key.startswith("#") and key not in target:
            target.append(key)


def load_nvidia_api_keys(key_file=NVIDIA_KEY_FILE):
    keys = []
    if os.path.exists(key_file):
        with open(key_file, "r", encoding="utf-8") as f:
            _append_unique_keys(keys, f.read())

    if not os.environ.get("NVIDIA_API_KEY") and os.path.exists(".env"):
        try:
            from dotenv import load_dotenv
            load_dotenv(".env")
        except Exception:
            pass

    _append_unique_keys(keys, os.environ.get("NVIDIA_API_KEY", ""))
    return keys


class NvidiaKeyPool:
    def __init__(self, api_keys, starting_model=None, starting_key_index=0):
        if starting_model is None:
            starting_model = os.environ.get("NVIDIA_MODEL") or DEFAULT_NVIDIA_MODEL
        raw_keys = list(api_keys)
        if starting_key_index > 0 and starting_key_index < len(raw_keys):
            self.api_keys = raw_keys[starting_key_index:] + raw_keys[:starting_key_index]
        else:
            self.api_keys = raw_keys
        self.exhausted = [False] * len(self.api_keys)
        self.current_index = 0
        default_models = list(EDITORIAL_MODELS["legacy_nvidia_models"])
        if starting_model in LEGACY_NVIDIA_MODELS:
            starting_model = DEFAULT_NVIDIA_MODEL
        if starting_model and starting_model in default_models:
            idx = default_models.index(starting_model)
            self.models = default_models[idx:] + default_models[:idx]
        elif starting_model in EDITORIAL_MODELS.get("experimental_nvidia_models", []):
            # Explicit experimental selection only. Never rotate into it automatically.
            self.models = [starting_model] + default_models
        else:
            self.models = default_models
        self.current_model_index = 0

    def get_current_model(self):
        return self.models[self.current_model_index]

    def has_keys(self):
        return bool(self.api_keys or os.environ.get("GEMINI_API_KEY"))

    def get_current_key_info(self):
        if not self.api_keys:
            return "Nenhuma chave NVIDIA configurada."
        active_count = sum(1 for value in self.exhausted if not value)
        return f"Chave NVIDIA #{self.current_index + 1} de {len(self.api_keys)} (Ativas: {active_count}/{len(self.api_keys)})"

    def save_key_status_to_file(self):
        try:
            from archive_storage import get_auto_terminal_label, update_shared_api_status

            label = get_auto_terminal_label()
            self.exhausted = update_shared_api_status(
                label,
                self.current_index,
                len(self.api_keys),
                self.exhausted,
            )
        except Exception as exc:
            print(f"[Erro] Falha ao gravar estado da chave NVIDIA: {exc}")

    def mark_current_exhausted(self):
        if self.exhausted:
            self.exhausted[self.current_index] = True

    def rotate(self):
        total = len(self.api_keys)
        if total <= 1:
            return False

        start_index = self.current_index
        while True:
            self.current_index = (self.current_index + 1) % total
            if not self.exhausted[self.current_index]:
                break
            if self.current_index == start_index:
                return False

        self.save_key_status_to_file()
        print(f"Rotacao de API NVIDIA: {self.get_current_key_info()}")
        return True

    def chat_json(self, prompt, model=None, timeout=120):
        global _NVIDIA_LAST_REQUEST_STARTED, _NVIDIA_INTERVAL, _NVIDIA_RETRY_AT, _NVIDIA_RATE_LIMITED_UNTIL
        if os.getenv("EDITORIAL_PRODUCTION") == "1":
            return _gemini_chat_json(prompt, timeout=timeout)
        if os.environ.get("EDITORIAL_AI_PROVIDER", "nvidia").strip().lower() in {"gemini", "google"}:
            return _gemini_chat_json(prompt, timeout=timeout)
        if not self.api_keys:
            return _gemini_chat_json(prompt, timeout=timeout)

        import time
        max_retries = 2
        use_alternative = bool(os.environ.get("GEMINI_API_KEY")) and model is None
        now = time.monotonic()
        nvidia_ready = max(_NVIDIA_RETRY_AT, _NVIDIA_LAST_REQUEST_STARTED + (_NVIDIA_INTERVAL or 0))
        gemini_ready = _GEMINI_LAST_REQUEST_STARTED + (_GEMINI_INTERVAL or 0)
        # A normal one-minute pacing window is short enough to wait out. Do
        # not churn to Gemini on every batch just because NVIDIA is briefly
        # cooling down; after a confirmed rate-limit, let the scheduled retry
        # run before considering another provider.
        if (use_alternative and _NVIDIA_RATE_LIMITED_UNTIL <= now
                and max(now, gemini_ready) + 120 < nvidia_ready):
            try:
                print("[IA] A respeitar a pausa da NVIDIA. A usar Gemini para este pedido.")
                return _gemini_chat_json(prompt, timeout=timeout)
            except RuntimeError as exc:
                if now < _NVIDIA_RETRY_AT:
                    raise NvidiaModelError("NVIDIA em pausa e Gemini indisponível; repetir numa execução futura.") from exc
                # A normal cooldown is finite. If Gemini is unavailable, wait
                # for NVIDIA's scheduled slot instead of abandoning the edition.
                use_alternative = False
        
        # Rotate only when the caller asks for the default pool. Explicitly
        # selected current models must be honored as-is.
        use_pool_models = (model is None or model == DEFAULT_NVIDIA_MODEL or model in LEGACY_NVIDIA_MODELS)
        
        while True:
            if use_pool_models:
                model_to_use = self.models[self.current_model_index]
            else:
                model_to_use = model

            try:
                backoff = 3.0
                for attempt in range(max_retries):
                    try:
                        req_json = {
                            "model": model_to_use,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": "You are a careful editorial assistant. Keep internal reasoning very brief and return only valid JSON and no markdown.",
                                },
                                {"role": "user", "content": prompt},
                            ],
                            "temperature": 0.35,
                            "response_format": {"type": "json_object"},
                            "max_tokens": max(1000, int(os.environ.get("NVIDIA_MAX_OUTPUT_TOKENS", "6500"))),
                        }
                        if model_to_use.startswith("nvidia/"):
                            req_json["chat_template_kwargs"] = {"enable_thinking": False}
                        elif model_to_use.startswith(("openai/", "minimaxai/")):
                            req_json["reasoning_effort"] = "low"
                        try:
                            request_cooldown = max(
                                0.0,
                                float(os.environ.get("NVIDIA_REQUEST_COOLDOWN_SECONDS", "90")),
                            )
                        except ValueError:
                            request_cooldown = 30.0
                        with _NVIDIA_REQUEST_LOCK:
                            elapsed = time.monotonic() - _NVIDIA_LAST_REQUEST_STARTED
                            interval = _NVIDIA_INTERVAL if _NVIDIA_INTERVAL is not None else request_cooldown
                            wait_seconds = max(0.0, interval - elapsed, _NVIDIA_RETRY_AT - time.monotonic())
                            if wait_seconds:
                                time.sleep(wait_seconds)
                            _NVIDIA_LAST_REQUEST_STARTED = time.monotonic()
                        response = requests.post(
                            NVIDIA_API_URL,
                            headers={
                                "Authorization": f"Bearer {self.api_keys[self.current_index]}",
                                "Content-Type": "application/json",
                            },
                            json=req_json,
                            timeout=(
                                min(20.0, max(5.0, float(timeout))),
                                min(
                                    max(15.0, float(timeout)),
                                    max(30.0, float(os.environ.get("NVIDIA_MAX_REQUEST_TIMEOUT_SECONDS", "120"))),
                                ),
                            ),
                        )
                    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as net_err:
                        print(f"\n[NVIDIA] Erro de rede/timeout ({net_err}) para {model_to_use} na chave #{self.current_index + 1}.")
                        if use_alternative:
                            # Avoid paying the same network timeout on every
                            # subsequent editorial batch while NVIDIA is down.
                            _NVIDIA_RETRY_AT = time.monotonic() + 300
                            print("[NVIDIA] A tentar Gemini após a falha de ligação.")
                            try:
                                return _gemini_chat_json(prompt, timeout=timeout)
                            except RuntimeError as alternative_error:
                                print(f"[Gemini] Alternativa indisponível ({type(alternative_error).__name__}).")
                        # A network timeout affects the endpoint, not just this model.
                        # Stop this run instead of waiting through every model in the pool.
                        _NVIDIA_RETRY_AT = time.monotonic() + 300
                        raise RuntimeError("Serviço NVIDIA indisponível; progresso preservado para nova tentativa.") from net_err

                    if response.status_code >= 500:
                        print(f"\n[NVIDIA] Erro de servidor ({response.status_code}) para {model_to_use} na chave #{self.current_index + 1}.")
                        if attempt == 0:
                            time.sleep(2.0)
                            continue
                        raise NvidiaModelError(f"HTTP {response.status_code}")

                    if response.status_code == 429:
                        err_msg = ""
                        try:
                            err_json = response.json()
                            err_msg = err_json.get("error", {}).get("message", "")
                        except Exception:
                            err_msg = response.text
                        err_msg_lower = err_msg.lower()
                        
                        is_daily = any(marker in err_msg_lower for marker in ("requests per day", "tokens per day", "rpd", "tpd", "daily", "quota", "credit"))
                        if is_daily:
                            raise NvidiaQuotaExceeded(f"NVIDIA API quota exceeded: {err_msg}")

                        import random
                        retry_after = 0.0
                        try:
                            retry_after = max(0.0, float(response.headers.get("Retry-After", "0")))
                        except (TypeError, ValueError):
                            pass
                        _NVIDIA_INTERVAL = _interval("NVIDIA", request_cooldown, 30, _NVIDIA_INTERVAL,
                                                     retry_after=max(60, retry_after))
                        _NVIDIA_RETRY_AT = time.monotonic() + _NVIDIA_INTERVAL
                        _NVIDIA_RATE_LIMITED_UNTIL = _NVIDIA_RETRY_AT
                        if attempt >= 1:
                            raise NvidiaModelError(f"HTTP 429 repeatedly for {model_to_use}")
                        jitter = random.uniform(2.0, 6.0)
                        sleep_seconds = max(backoff, request_cooldown, retry_after, 60.0) + jitter
                        print(
                            f"\n[NVIDIA] HTTP 429 em {model_to_use}: {err_msg[:180]}. "
                            f"A aguardar {sleep_seconds:.1f}s e a tentar mais uma vez antes de rodar o modelo."
                        )
                        time.sleep(sleep_seconds)
                        backoff = min(max(backoff * 2.0, sleep_seconds), 60.0)
                        continue

                    if response.status_code in (404, 422):
                        print(f"\n[NVIDIA] Modelo {model_to_use} indisponivel (HTTP {response.status_code}).")
                        raise NvidiaModelError(f"HTTP {response.status_code}: model unavailable")

                    if response.status_code >= 400:
                        err_msg = ""
                        try:
                            err_json = response.json()
                            err_msg = err_json.get("error", {}).get("message", "").lower()
                        except Exception:
                            err_msg = response.text.lower()
                        
                        is_daily = any(marker in err_msg for marker in ("requests per day", "tokens per day", "rpd", "tpd", "daily", "quota", "credit"))
                        if is_daily:
                            raise NvidiaQuotaExceeded(f"NVIDIA API quota exceeded: {err_msg}")
                        
                        raise RuntimeError(f"NVIDIA API {response.status_code}: {response.text[:500]}")

                    data = response.json()
                    message = data["choices"][0].get("message") or {}
                    content = message.get("content") or ""
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                    if not content:
                        reasoning = message.get("reasoning_content") or ""
                        reasoning = re.sub(r"<think>.*?</think>", "", reasoning, flags=re.DOTALL).strip()
                        if "{" in reasoning and "}" in reasoning:
                            content = reasoning
                    if not content:
                        raise NvidiaModelError("Resposta vazia do modelo")
                    repaired = _repair_model_json(content)
                    try:
                        json.loads(repaired)
                        _NVIDIA_INTERVAL = _interval("NVIDIA", request_cooldown, 30, _NVIDIA_INTERVAL, success=True)
                        _NVIDIA_RATE_LIMITED_UNTIL = 0.0
                        return repaired
                    except Exception as parse_err:
                        raise NvidiaModelError(f"JSON inválido do modelo: {parse_err}") from parse_err
                    
                raise RuntimeError("NVIDIA API 429: Excedido o número de tentativas sob limite de rate limit (429).")

            except NvidiaQuotaExceeded as exc:
                if use_pool_models and self.current_model_index + 1 < len(self.models):
                    old_model = self.models[self.current_model_index]
                    self.current_model_index += 1
                    new_model = self.models[self.current_model_index]
                    print(f"\n[NVIDIA] Quota esgotada para o modelo {old_model} na chave #{self.current_index + 1}.")
                    print(f"[NVIDIA] A rodar para o modelo seguinte: {new_model}...")
                    continue
                else:
                    if use_pool_models:
                        self.current_model_index = 0
                    try:
                        return _gemini_chat_json(prompt, timeout=timeout)
                    except Exception as gemini_exc:
                        raise NvidiaQuotaExceeded(
                            f"{exc}; o fallback Gemini também falhou: {gemini_exc}"
                        ) from gemini_exc

            except NvidiaModelError as exc:
                if use_pool_models and self.current_model_index + 1 < len(self.models):
                    old_model = self.models[self.current_model_index]
                    self.current_model_index += 1
                    new_model = self.models[self.current_model_index]
                    print(f"\n[NVIDIA] Falha temporaria no modelo {old_model}. A rodar para o modelo seguinte: {new_model}...")
                    continue
                else:
                    if use_pool_models:
                        self.current_model_index = 0
                    try:
                        return _gemini_chat_json(prompt, timeout=timeout)
                    except Exception as gemini_exc:
                        raise NvidiaModelError(
                            f"{exc}; o fallback Gemini também falhou: {gemini_exc}"
                        ) from gemini_exc
