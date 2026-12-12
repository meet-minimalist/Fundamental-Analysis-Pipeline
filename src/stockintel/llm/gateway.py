"""LLM gateway: one entry point for all language-model work, local servers only.

Backends (configured in ``config/llm.yaml``):

* ``ollama`` - Ollama REST API: ``/api/chat`` (``format`` = JSON schema, ``options`` num_ctx /
  temperature / num_predict, ``think: false`` for reasoning models such as qwen3) and ``/api/embed``.
* ``openai_compatible`` - llama.cpp server, vLLM, LM Studio, ...: ``/chat/completions`` with
  ``response_format`` json_schema and ``/embeddings`` (``base_url`` already ends with ``/v1``).

No Claude / Anthropic / paid API. Usage::

    from stockintel.llm.gateway import get_llm
    llm = get_llm()
    out = llm.structured("extract", messages, MySchema)      # validated Pydantic object
    vecs = llm.embed(["text one", "text two"])

Structured output: the JSON schema goes to the server (constrained decoding) and, by default,
also into the system message. The answer is parsed and validated with Pydantic. On invalid
JSON or a schema error the gateway asks the model once to repair its answer; a second failure
raises ``LLMOutputError``. A server that is not reachable raises ``LLMUnavailable``.
"""

from __future__ import annotations

import copy
import functools
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from stockintel.core.config import load_yaml
from stockintel.core.logging import get_logger
from stockintel.llm.base import LLMError, LLMResult, T
from stockintel.llm.tokens import estimate_tokens

log = get_logger(__name__)


class LLMUnavailable(LLMError):
    """The LLM server cannot be reached (not running, wrong URL, connection refused)."""


class LLMOutputError(LLMError):
    """The model answer is not valid JSON for the requested schema (after one repair try)."""


# Model families that "think" before they answer. We switch thinking off for extraction
# (faster, and the JSON constraint works better). Override per task with ``think:`` in llm.yaml.
THINKING_MODEL_PREFIXES = ("qwen3", "deepseek-r1", "qwq", "magistral", "cogito")

_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}
_SEM_GUARD = threading.Lock()


def _semaphore(n: int) -> threading.BoundedSemaphore:
    """Process-wide limit of parallel LLM calls (one GPU)."""
    n = max(1, int(n))
    with _SEM_GUARD:
        if n not in _SEMAPHORES:
            _SEMAPHORES[n] = threading.BoundedSemaphore(n)
        return _SEMAPHORES[n]


# --------------------------------------------------------------------------- config


@dataclass(frozen=True)
class TaskConfig:
    name: str
    backend: str
    model: str
    temperature: float = 0.0
    num_ctx: int = 4096
    max_output_tokens: int = 1024
    think: bool | None = None  # None = automatic (off for known reasoning models)
    seed: int | None = None
    # extra backend options, e.g. Ollama {"num_gpu": 99}: put all layers on the GPU (Ollama's own
    # estimate is careful and can leave most layers on the CPU, which is many times slower)
    options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, data: dict[str, Any], default_backend: str) -> TaskConfig:
        return cls(
            name=name,
            backend=str(data.get("backend") or default_backend),
            model=str(data["model"]),
            temperature=float(data.get("temperature", 0.0)),
            num_ctx=int(data.get("num_ctx", 4096)),
            max_output_tokens=int(data.get("max_output_tokens", 1024)),
            think=data.get("think"),
            seed=data.get("seed"),
            options=dict(data.get("options") or {}),
        )

    def resolved_think(self) -> bool | None:
        if self.think is not None:
            return bool(self.think)
        base = self.model.lower().split("/")[-1]
        if base.startswith(THINKING_MODEL_PREFIXES):
            return False
        return None  # do not send the field


@dataclass
class ChatRequest:
    model: str
    messages: list[dict[str, str]]
    schema: dict[str, Any] | None = None
    schema_name: str = "output"
    temperature: float = 0.0
    num_ctx: int | None = None
    max_tokens: int | None = None
    think: bool | None = None
    seed: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- JSON helpers


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a Pydantic JSON schema with ``$ref`` replaced by the definitions.

    Some servers (and grammar converters) handle flat schemas better than ``$defs``.
    """
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {}) or {}

    def resolve(node: Any, depth: int = 0) -> Any:
        if depth > 40:
            raise LLMError("JSON schema is too deep or recursive")
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = copy.deepcopy(defs[ref.split("/")[-1]])
                rest = {k: v for k, v in node.items() if k != "$ref"}
                target.update(rest)
                return resolve(target, depth + 1)
            return {k: resolve(v, depth + 1) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(v, depth + 1) for v in node]
        return node

    return resolve(schema)


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for constrained output. All top-level fields are marked required.

    With optional fields, small models under a JSON grammar often return the shortest valid object
    (for example only ``agency``) and skip every list. Required fields make the model write each
    field; it can still give an empty list or null.
    """
    schema = inline_refs(model.model_json_schema())
    props = schema.get("properties")
    if isinstance(props, dict) and props:
        schema["required"] = list(props)
    return schema


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_text(text: str) -> Any:
    """Parse the JSON object in a model answer (tolerates think blocks and code fences)."""
    cleaned = _THINK_RE.sub("", text or "").strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {exc.msg} at char {exc.pos}") from exc
    raise ValueError("no JSON object in the answer")


def validate_output(text: str, schema: type[T]) -> tuple[T | None, str | None]:
    """Return (object, None) or (None, error text)."""
    try:
        data = parse_json_text(text)
    except ValueError as exc:
        return None, str(exc)
    try:
        return schema.model_validate(data), None
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()[:8]
        )
        return None, f"schema error: {errors}"


# --------------------------------------------------------------------------- backends


PING_TIMEOUT = 20.0  # seconds for the model list (health check)


class Backend:
    """Base class: HTTP plumbing and error mapping."""

    kind = "base"

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        timeout_seconds: float = 900.0,
        connect_timeout: float = 5.0,
        api_key: str | None = None,
        extra_body: dict[str, Any] | None = None,
        transport: httpx.BaseTransport | None = None,
        max_retries: int = 0,
    ):
        self.name = name
        self.max_retries = max_retries
        self.base_url = base_url.rstrip("/")
        self.timeout = httpx.Timeout(timeout_seconds, connect=connect_timeout)
        self.extra_body = dict(extra_body or {})
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(base_url=self.base_url, headers=headers, timeout=self.timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    RETRY_STATUS = (429, 500, 502, 503, 504)

    def _request(self, method: str, path: str, *, json_body: Any = None, timeout: float | None = None) -> httpx.Response:
        """One HTTP call. Cloud APIs: 429 / 5xx are retried with back-off (Retry-After is respected)."""
        for attempt in range(self.max_retries + 1):
            resp = self._request_once(method, path, json_body=json_body, timeout=timeout)
            if resp.status_code not in self.RETRY_STATUS or attempt == self.max_retries:
                return resp
            wait = _retry_after(resp) or min(60.0, 2.0 * 2**attempt)
            log.warning("%s: HTTP %s on %s, retry %d in %.0fs", self.name, resp.status_code, path, attempt + 1, wait)
            time.sleep(wait)
        return resp

    def _request_once(self, method: str, path: str, *, json_body: Any = None, timeout: float | None = None) -> httpx.Response:
        kwargs: dict[str, Any] = {"json": json_body}
        if timeout is not None:  # passing timeout=None to httpx would switch timeouts off
            kwargs["timeout"] = httpx.Timeout(timeout, connect=3.0)
        try:
            resp = self._client.request(method, path, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise LLMUnavailable(f"{self.name}: cannot connect to {self.base_url} ({type(exc).__name__})") from exc
        except httpx.TimeoutException as exc:
            raise LLMError(f"{self.name}: timeout after {self.timeout.read}s on {path}") from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"{self.name}: HTTP error on {path}: {exc}") from exc
        return resp

    @staticmethod
    def _error_text(resp: httpx.Response) -> str:
        try:
            body = resp.json()
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    return str(err.get("message") or err)
                if err:
                    return str(err)
            return resp.text[:500]
        except ValueError:
            return resp.text[:500]

    def _check(self, resp: httpx.Response, what: str) -> dict[str, Any]:
        if resp.status_code >= 400:
            msg = self._error_text(resp)
            hint = ""
            if resp.status_code == 404 and "model" in msg.lower():
                hint = " (pull the model first, for example `ollama pull <model>`)"
            raise LLMError(f"{self.name}: {what} failed with HTTP {resp.status_code}: {msg}{hint}")
        try:
            return resp.json()
        except ValueError as exc:
            raise LLMError(f"{self.name}: {what} returned no JSON") from exc

    # interface
    def chat(self, req: ChatRequest) -> LLMResult:  # pragma: no cover - abstract
        raise NotImplementedError

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:  # pragma: no cover - abstract
        raise NotImplementedError

    def list_models(self) -> list[str]:  # pragma: no cover - abstract
        raise NotImplementedError

    def ping(self, attempts: int = 3) -> bool:
        """True when the server answers. A busy local server can be slow: a few tries, 20 s each."""
        for i in range(attempts):
            try:
                self.list_models()
                return True
            except LLMError as exc:
                if i + 1 < attempts:
                    log.info("%s: no answer to the health check (%s), try %d of %d", self.name, exc, i + 2, attempts)
                    time.sleep(2.0)
        return False


class OllamaBackend(Backend):
    kind = "ollama"

    def chat(self, req: ChatRequest) -> LLMResult:
        options: dict[str, Any] = {"temperature": req.temperature}
        if req.num_ctx:
            options["num_ctx"] = req.num_ctx
        if req.max_tokens:
            options["num_predict"] = req.max_tokens
        if req.seed is not None:
            options["seed"] = req.seed
        options.update(req.extra.get("options", {}))
        payload: dict[str, Any] = {"model": req.model, "messages": req.messages, "stream": False, "options": options}
        if req.schema is not None:
            payload["format"] = req.schema
        if req.think is not None:
            payload["think"] = req.think
        payload.update(self.extra_body)
        started = time.monotonic()
        resp = self._request("POST", "/api/chat", json_body=payload)
        if resp.status_code == 400 and "think" in payload and "think" in self._error_text(resp).lower():
            # Older Ollama or a model without the thinking switch: retry without the field.
            payload.pop("think")
            resp = self._request("POST", "/api/chat", json_body=payload)
        data = self._check(resp, "chat")
        message = data.get("message") or {}
        return LLMResult(
            text=str(message.get("content") or ""),
            model=str(data.get("model") or req.model),
            prompt_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            duration_s=round(time.monotonic() - started, 3),
            raw={
                "backend": self.name,
                "done_reason": data.get("done_reason"),
                "total_duration_ns": data.get("total_duration"),
            },
        )

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._check(self._request("POST", "/api/embed", json_body={"model": model, "input": texts}), "embed")
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise LLMError(f"{self.name}: embed returned {len(vectors or [])} vectors for {len(texts)} texts")
        return [[float(x) for x in v] for v in vectors]

    def list_models(self) -> list[str]:
        data = self._check(self._request("GET", "/api/tags", timeout=PING_TIMEOUT), "list models")
        return [str(m.get("name") or m.get("model")) for m in data.get("models", [])]

    def version(self) -> str | None:
        try:
            return str(self._check(self._request("GET", "/api/version", timeout=5.0), "version").get("version"))
        except LLMError:
            return None


class OpenAICompatibleBackend(Backend):
    kind = "openai_compatible"

    def chat(self, req: ChatRequest) -> LLMResult:
        payload: dict[str, Any] = {
            "model": req.model,
            "messages": req.messages,
            "temperature": req.temperature,
            "stream": False,
        }
        if req.max_tokens:
            payload["max_tokens"] = req.max_tokens
        if req.seed is not None:
            payload["seed"] = req.seed
        if req.schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": req.schema_name[:64], "schema": req.schema, "strict": False},
            }
        payload.update(req.extra.get("body", {}))
        payload.update(self.extra_body)
        started = time.monotonic()
        resp = self._request("POST", "/chat/completions", json_body=payload)
        if resp.status_code == 400 and "response_format" in payload:
            err = self._error_text(resp).lower()
            if "response_format" in err or "json_schema" in err or "schema" in err:
                payload["response_format"] = {"type": "json_object"}  # server without json_schema support
                resp = self._request("POST", "/chat/completions", json_body=payload)
        data = self._check(resp, "chat")
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"{self.name}: chat returned no choices")
        usage = data.get("usage") or {}
        return LLMResult(
            text=str((choices[0].get("message") or {}).get("content") or ""),
            model=str(data.get("model") or req.model),
            prompt_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            duration_s=round(time.monotonic() - started, 3),
            raw={"backend": self.name, "finish_reason": choices[0].get("finish_reason")},
        )

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._check(self._request("POST", "/embeddings", json_body={"model": model, "input": texts}), "embed")
        items = sorted(data.get("data") or [], key=lambda d: d.get("index", 0))
        if len(items) != len(texts):
            raise LLMError(f"{self.name}: embeddings returned {len(items)} vectors for {len(texts)} texts")
        return [[float(x) for x in d["embedding"]] for d in items]

    def list_models(self) -> list[str]:
        data = self._check(self._request("GET", "/models", timeout=PING_TIMEOUT), "list models")
        return [str(m.get("id")) for m in data.get("data", [])]


BACKEND_KINDS: dict[str, type[Backend]] = {
    OllamaBackend.kind: OllamaBackend,
    OpenAICompatibleBackend.kind: OpenAICompatibleBackend,
}


def _merge_extra(task_options: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Task options from llm.yaml go to the backend "options"; per-call extra values win."""
    out = dict(extra)
    if task_options:
        out["options"] = {**task_options, **(extra.get("options") or {})}
    return out


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return min(120.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        return None


def api_key_from_env(name: str | None) -> str | None:
    """API key from the environment, else from the .env file in the repository root (never from config)."""
    if not name:
        return None
    if os.environ.get(name):
        return os.environ[name]
    from dotenv import dotenv_values

    from stockintel.core.config import REPO_ROOT

    env_file = REPO_ROOT / ".env"
    return (dotenv_values(env_file).get(name) or None) if env_file.exists() else None


def make_backend(name: str, cfg: dict[str, Any], transport: httpx.BaseTransport | None = None) -> Backend:
    kind = cfg.get("kind", name)
    if kind not in BACKEND_KINDS:
        raise LLMError(f"Unknown LLM backend kind '{kind}' for '{name}' (use ollama or openai_compatible)")
    key_env = cfg.get("api_key_env")
    return BACKEND_KINDS[kind](
        name,
        str(cfg["base_url"]),
        timeout_seconds=float(cfg.get("timeout_seconds", 900)),
        api_key=api_key_from_env(key_env),
        extra_body=cfg.get("extra_body"),
        transport=transport,
        max_retries=int(cfg.get("max_retries", 0)),
    )


# --------------------------------------------------------------------------- gateway

SCHEMA_INSTRUCTION = (
    "Answer with one JSON object only. No text before or after it. "
    "The JSON object must match this JSON schema:\n{schema}"
)
REPAIR_INSTRUCTION = (
    "Your previous answer was not valid: {error}. Reply again with only one JSON object that "
    "matches the schema. Do not add any other text."
)


class LLMGateway:
    """Implements ``stockintel.llm.base.LLM`` from the ``config/llm.yaml`` settings."""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        backends: dict[str, Backend] | None = None,
    ):
        self.config = config if config is not None else load_yaml("llm")
        self.default_backend = str(self.config.get("default_backend", "ollama"))
        self._transport = transport
        self._backends: dict[str, Backend] = dict(backends or {})
        limits = self.config.get("limits") or {}
        self._sem = _semaphore(int(limits.get("llm_concurrency", 1)))
        self._available_cache: dict[str, tuple[float, bool]] = {}

    # ------------------------------------------------------------------ config access

    def task_config(self, task: str) -> TaskConfig:
        tasks = self.config.get("tasks") or {}
        if task not in tasks:
            raise LLMError(f"Unknown LLM task '{task}'. Known tasks: {', '.join(sorted(tasks))}")
        return TaskConfig.from_dict(task, tasks[task], self.default_backend)

    def model_for(self, task: str) -> str:
        return self.task_config(task).model

    @property
    def embedding_model(self) -> str:
        return str((self.config.get("embedding") or {}).get("model", ""))

    @property
    def embedding_dimension(self) -> int | None:
        dim = (self.config.get("embedding") or {}).get("dimension")
        return int(dim) if dim else None

    @property
    def max_section_tokens(self) -> int:
        return int((self.config.get("limits") or {}).get("max_section_tokens", 12000))

    def backend(self, name: str | None = None) -> Backend:
        name = name or self.default_backend
        if name not in self._backends:
            cfgs = self.config.get("backends") or {}
            if name not in cfgs:
                raise LLMError(f"LLM backend '{name}' is not configured in llm.yaml")
            self._backends[name] = make_backend(name, cfgs[name], self._transport)
        return self._backends[name]

    def close(self) -> None:
        for b in self._backends.values():
            b.close()

    # ------------------------------------------------------------------ LLM protocol

    def complete(
        self,
        task: str,
        messages: list[dict[str, str]],
        *,
        schema: type[BaseModel] | None = None,
        **options: Any,
    ) -> LLMResult:
        """Run a chat completion for ``task``. Options override llm.yaml values:
        temperature, num_ctx, max_output_tokens, think, seed, schema_in_prompt (default True),
        repair (default True)."""
        tc = self.task_config(task)
        backend = self.backend(tc.backend)
        num_ctx = int(options.get("num_ctx", tc.num_ctx))
        max_out = int(options.get("max_output_tokens", tc.max_output_tokens))
        msgs = [dict(m) for m in messages]
        json_schema = None
        if schema is not None:
            json_schema = schema_for(schema)
            if options.get("schema_in_prompt", True):
                msgs = _add_system_text(
                    msgs, SCHEMA_INSTRUCTION.format(schema=json.dumps(json_schema, separators=(",", ":")))
                )
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in msgs)
        # Ollama silently drops the start of a prompt that is longer than num_ctx: refuse instead.
        if backend.kind == "ollama" and int(prompt_tokens * 0.85) + max_out > num_ctx:
            raise LLMError(
                f"Prompt too long for task '{task}': about {prompt_tokens} tokens + {max_out} output "
                f"> num_ctx {num_ctx}. Split the input."
            )
        req = ChatRequest(
            model=str(options.get("model", tc.model)),
            messages=msgs,
            schema=json_schema,
            schema_name=schema.__name__ if schema is not None else "output",
            temperature=float(options.get("temperature", tc.temperature)),
            num_ctx=num_ctx,
            max_tokens=max_out,
            think=options["think"] if "think" in options else tc.resolved_think(),
            seed=options.get("seed", tc.seed),
            extra=_merge_extra(tc.options, options.get("extra", {})),
        )
        result = self._chat(backend, req)
        if schema is None:
            return result

        obj, error = validate_output(result.text, schema)
        attempts = 1
        if obj is None and options.get("repair", True):
            log.info("LLM task %s: invalid structured output (%s); asking for a repair", task, error)
            req.messages = [
                *msgs,
                {"role": "assistant", "content": result.text[:6000]},
                {"role": "user", "content": REPAIR_INSTRUCTION.format(error=error)},
            ]
            first = result
            result = self._chat(backend, req)
            attempts = 2
            obj, error = validate_output(result.text, schema)
            result.duration_s = round((first.duration_s or 0) + (result.duration_s or 0), 3)
        if obj is None:
            raise LLMOutputError(f"Task '{task}' ({req.model}): output does not match {schema.__name__}: {error}")
        result.data = obj.model_dump(mode="json")
        result.raw["attempts"] = attempts
        return result

    def structured(self, task: str, messages: list[dict[str, str]], schema: type[T], **options: Any) -> T:
        result = self.complete(task, messages, schema=schema, **options)
        return schema.model_validate(result.data)

    def embed(self, texts: list[str], *, batch_size: int = 16) -> list[list[float]]:
        if not texts:
            return []
        emb_cfg = self.config.get("embedding") or {}
        backend = self.backend(emb_cfg.get("backend"))
        model = self.embedding_model
        out: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            with self._sem:
                out.extend(backend.embed(model, texts[start : start + batch_size]))
        dim = self.embedding_dimension
        if dim and out and len(out[0]) != dim:
            raise LLMError(
                f"Embedding model {model} returns {len(out[0])} dimensions, llm.yaml expects {dim} "
                "(the database column needs the same size)"
            )
        return out

    # ------------------------------------------------------------------ health

    def is_available(self, task: str | None = "extract", *, ttl_seconds: float = 30.0) -> bool:
        """True when the backend of ``task`` (or the embedding backend for ``task=None``) answers."""
        if task is None:
            name = (self.config.get("embedding") or {}).get("backend") or self.default_backend
        else:
            name = self.task_config(task).backend
        cached = self._available_cache.get(name)
        if cached and time.monotonic() - cached[0] < ttl_seconds:
            return cached[1]
        try:
            ok = self.backend(name).ping()
        except LLMError:
            ok = False
        self._available_cache[name] = (time.monotonic(), ok)
        return ok

    def ping(self) -> dict[str, bool]:
        return {name: self.backend(name).ping() for name in (self.config.get("backends") or {})}

    # ------------------------------------------------------------------ internals

    def _chat(self, backend: Backend, req: ChatRequest) -> LLMResult:
        with self._sem:
            return backend.chat(req)


def _add_system_text(messages: list[dict[str, str]], text: str) -> list[dict[str, str]]:
    if messages and messages[0].get("role") == "system":
        first = dict(messages[0])
        first["content"] = f"{first.get('content', '').rstrip()}\n\n{text}"
        return [first, *messages[1:]]
    return [{"role": "system", "content": text}, *messages]


@functools.cache
def get_llm() -> LLMGateway:
    """The process-wide gateway built from ``config/llm.yaml``."""
    return LLMGateway()


def reset_llm() -> None:
    """For tests: forget the cached gateway."""
    get_llm.cache_clear()
