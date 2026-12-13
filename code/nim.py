"""NIM JSON client. Cache only completed responses, never HTTP headers."""

import hashlib
import json
import os
import threading
import time
from uuid import uuid4

import requests
from evidence import ROOT

BASE = "https://integrate.api.nvidia.com/v1"
LOCK = threading.Lock()
NEXT = 0.0
BACKOFF = 0.0
MEDIA_LOCK = threading.Lock()


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def decode_reply(text):
    raw = (text or "").strip().removeprefix("```json").removesuffix("```").strip()
    # NIM occasionally repeats the same tool call. Reject any differing second action.
    decoder = json.JSONDecoder()
    obj, end = decoder.raw_decode(raw)
    while raw[end:].strip():
        raw = raw[end:].strip()
        other, end = decoder.raw_decode(raw)
        if other != obj:
            raise ValueError("Return exactly one unambiguous JSON object")
    return obj


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(compact(data), encoding="utf8")
    tmp.replace(path)


def config():
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text().splitlines():
            key, _, value = line.strip().partition("=")
            if key.startswith(("NIM_", "NVIDIA_API_KEY")):
                os.environ.setdefault(key, value.strip().strip("'\""))
    if not os.getenv("NVIDIA_API_KEY"):
        raise RuntimeError("NVIDIA_API_KEY missing. No inference performed.")
    models = (
        os.getenv("NIM_TEXT", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
        os.getenv("NIM_VISION", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    )
    response = requests.get(BASE + "/models", timeout=25)
    response.raise_for_status()
    available = {m["id"] for m in response.json()["data"]}
    if not set(models) <= available:
        raise RuntimeError("Configure listed NIM models")
    return models


def throttle():
    global NEXT, BACKOFF
    with LOCK:
        time.sleep(max(0, NEXT - time.monotonic()))
        NEXT = time.monotonic() + 60 / max(1, int(os.getenv("NIM_RPM", "30"))) + BACKOFF
        BACKOFF = max(0.0, BACKOFF - 0.01)


def slow_down(delay):
    global NEXT, BACKOFF
    with LOCK:
        NEXT = max(NEXT, time.monotonic() + delay)
        BACKOFF = min(3.0, BACKOFF + 0.4)


class Client:
    def __init__(self, models, run, case, replay=None):
        self.replay = replay
        self.models = models
        self.cache = ROOT / ".cache" / run
        self.path = self.cache / (case + ".jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events = []

    def record(self, **event):
        if self.replay is not None:
            return
        encoded = compact(event)
        self.events.append(json.loads(encoded))
        with self.path.open("a", encoding="utf8") as f:
            f.write(encoded + "\n")

    def ask(self, prompt, fields, image=None, check=None, schema=None):
        if image:
            with MEDIA_LOCK:
                return self._ask(prompt, fields, image, check, schema)
        return self._ask(prompt, fields, None, check, schema)

    def _ask(self, prompt, fields, image, check, schema):
        model = self.models[int(bool(image) or schema is not None)]
        content = (
            prompt
            if not image
            else [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}},
            ]
        )
        body = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": 1600 if image else 5500,
            "stream": False,
        }
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "decision", "strict": True, "schema": schema},
            }
            body["max_tokens"] = 2200
        if self.replay is not None:
            for recorded_model in self.replay:
                digest = hashlib.sha256(compact(dict(body, model=recorded_model)).encode()).hexdigest()
                if digest in self.replay[recorded_model]:
                    return parse_response(self.replay[recorded_model][digest], fields, image, check)
            raise ValueError("No matching recorded response for this request")
        digest = hashlib.sha256(compact(body).encode()).hexdigest()
        file = self.cache / (digest + ".json")
        # Recover completed tool calls across the two NIM models used in this run.
        alternates = {"nvidia/nemotron-3.5-lightning-30b-a3b", "nvidia/nemotron-3.5-super-vl-120b-a12b"}
        if not image and not schema and not file.exists() and model in alternates:
            previous = dict(body, model=next(iter(alternates - {model})))
            old = self.cache / (hashlib.sha256(compact(previous).encode()).hexdigest() + ".json")
            if old.exists():
                file = old
        for attempt in range(5):
            hit = file.exists()
            if hit:
                event = json.loads(file.read_text())
            else:
                throttle()
                start = time.monotonic()
                try:
                    res = requests.post(
                        BASE + "/chat/completions",
                        json=body,
                        timeout=(10, 150),
                        headers={"Authorization": "Bearer " + os.environ["NVIDIA_API_KEY"]},
                    )
                except requests.RequestException as exc:
                    self.record(model=model, error=type(exc).__name__, digest=digest)
                    time.sleep(2**attempt)
                    continue
                if not res.ok:
                    self.record(model=model, error=res.status_code, digest=digest)
                    if res.status_code not in (408, 429, 500, 502, 503, 504):
                        res.raise_for_status()
                    retry = res.headers.get("Retry-After", "")
                    delay = int(retry) if retry.isdigit() else 2**attempt
                    if res.status_code == 429:
                        slow_down(delay)
                    time.sleep(delay)
                    continue
                payload = res.json()
                event = {
                    "call_id": uuid4().hex,
                    "corrections": body["messages"][1:],
                    "model": model,
                    "digest": digest,
                    "prompt": prompt,
                    "seconds": round(time.monotonic() - start, 3),
                    "usage": payload.get("usage"),
                    "output": payload["choices"][0]["message"]["content"],
                }
            self.record(**event, cached=hit)
            try:
                result = parse_response(event["output"], fields, image, check)
                if not hit:
                    save(file, event)
                return result
            except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
                if hit:
                    file.unlink(missing_ok=True)
                if schema and "proposals" in schema["properties"]:
                    proposals = schema["properties"]["proposals"]
                    proposals.update(maxItems=1)
                    props = proposals["items"]["properties"]
                    props["arms"] = {**props["arms"], "minItems": 2, "maxItems": 2}
                    for field in ("varied", "held_fixed"):
                        props[field] = {**props[field], "minItems": 1}
                body["messages"].append(
                    {"role": "user", "content": "Return valid JSON only. Correct: " + str(exc)[:200]}
                )
        raise RuntimeError("NIM retries exhausted for " + model)


def parse_response(output, fields, image, check):
    result = decode_reply(output)
    if image and isinstance(result, list) and result:
        result = {"observation": "\n".join(item["observation"] for item in result)}
    if not isinstance(result, dict) or any(not isinstance(result.get(k), t) for k, t in fields.items()):
        raise ValueError("Wrong JSON shape")
    if check:
        check(result)
    return result
