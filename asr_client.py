#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
asr_client.py — Client for the six Xiaomi XiaoAI ASR ``rpcproxy`` endpoints.

All calls use the anonymous DAA-TOKEN-V1 chain implemented in ``asr_auth.py``:
no QR login, no user credential, no miclaw membership credit is consumed.

The HTTP transport is injectable so the whole surface can be tested offline::

    http(method, url, headers, body, timeout) -> (status: int, body: bytes)

Signed download/share URLs returned by ``share_link`` are redacted and are
never included in any return value.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
import uuid

from asr_auth import AI_ENGINE, PC_UA, make_provider, scrub

# Only these six rpcproxy paths are exposed. No hyperos_sec_common text-AI
# surface (aiNote / aiRecord) belongs to this SDK.
PATH_FAST_TRANSCRIBE = "/api/rpcproxy/fasttranscribe"
PATH_FAST_TRANSCRIBE_V2 = "/api/rpcproxy/fasttranscribeV2"
PATH_FETCH_TRANSCRIBE_RESULT = "/api/rpcproxy/fetchtranscriberesult"
PATH_LLM_POLISH = "/api/rpcproxy/llmPolish"
PATH_ASR_POLISH_RESULT = "/api/rpcproxy/asrPolishResult"
PATH_SHARE_LINK = "/api/rpcproxy/shareLink"

_REDACT = "[redacted]"


def _redact_urls(obj):
    """Remove signed URLs / links from a shareLink response before returning."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            low = str(k).lower()
            if any(tok in low for tok in ("url", "link", "share")) and isinstance(v, str):
                out[k] = _REDACT if v.startswith(("http://", "https://")) else v
            else:
                out[k] = _redact_urls(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_redact_urls(v) for v in obj]
    return obj


class AsrClient:
    """Thin, read-first wrapper around the six DAA-authenticated ASR endpoints."""

    def __init__(self, provider=None, http=None):
        self.provider = provider or make_provider()
        self.http = http or urllib_default_http

    # -- low level ---------------------------------------------------------
    def _headers(self, content_type=None):
        h = {
            "Authorization": self.provider.auth_header(),
            "User-Agent": PC_UA,
            "Accept": "*/*",
        }
        if content_type:
            h["Content-Type"] = content_type
        return h

    def _request(self, method, path, headers, body, timeout, redact=False):
        url = AI_ENGINE + path
        try:
            status, raw = self.http(method, url, headers, body, timeout)
        except Exception as exc:
            return {"ok": False, "http": 0, "error": repr(exc)[:300]}
        if status != 200:
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            return {"ok": False, "http": status, "error": text[:300]}
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = {"raw_text": text}
        data = scrub(data)
        if redact:
            data = _redact_urls(data)
        return {"ok": True, "http": status, "data": data}

    def _get(self, path, params, redact=False):
        query = urllib.parse.urlencode(params)
        return self._request("GET", path + "?" + query, self._headers(),
                             None, 30, redact=redact)

    def _post_json(self, path, payload, redact=False):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = self._headers("application/json")
        return self._request("POST", path, headers, body, 60, redact=redact)

    def _post_multipart(self, path, audio_path, language):
        boundary = uuid.uuid4().hex
        filename = os.path.basename(audio_path) or "audio.wav"
        with open(audio_path, "rb") as f:
            audio_data = f.read()
        parts = [
            ("--" + boundary + "\r\n"
             'Content-Disposition: form-data; name="language"\r\n\r\n'
             + language + "\r\n").encode("utf-8"),
            ("--" + boundary + "\r\n"
             'Content-Disposition: form-data; name="audio"; filename="'
             + filename + '"\r\nContent-Type: audio/wav\r\n\r\n').encode("utf-8"),
            audio_data,
            ("\r\n--" + boundary + "--\r\n").encode("utf-8"),
        ]
        body = b"".join(parts)
        headers = self._headers("multipart/form-data; boundary=" + boundary)
        return self._request("POST", path, headers, body, 120)

    # -- public endpoint wrappers ------------------------------------------
    def fast_transcribe(self, audio_path, language="zh"):
        """Upload an audio file for quick ASR transcription."""
        try:
            return self._post_multipart(PATH_FAST_TRANSCRIBE, audio_path, language)
        except OSError as exc:
            return {"ok": False, "http": 0, "error": repr(exc)[:300]}

    def fast_transcribe_v2(self, audio_path, language="zh"):
        """Upload an audio file for quick ASR transcription (V2)."""
        try:
            return self._post_multipart(PATH_FAST_TRANSCRIBE_V2, audio_path, language)
        except OSError as exc:
            return {"ok": False, "http": 0, "error": repr(exc)[:300]}

    def fetch_transcribe_result(self, task_id):
        """Fetch the transcription result for a task id."""
        return self._get(PATH_FETCH_TRANSCRIBE_RESULT, {"task_id": task_id})

    def llm_polish(self, transcribe_result_json):
        """Submit a transcription result for AI polishing; returns a task id."""
        try:
            result_obj = json.loads(transcribe_result_json)
        except (ValueError, TypeError):
            result_obj = {
                "durationMilliseconds": 5000,
                "phrases": [{
                    "text": transcribe_result_json,
                    "sentences": [{
                        "text": transcribe_result_json,
                        "words": [{"text": transcribe_result_json,
                                   "offsetMilliseconds": 0,
                                   "durationMilliseconds": 5000}],
                        "offsetMilliseconds": 0,
                        "durationMilliseconds": 5000,
                    }],
                    "offsetMilliseconds": 0,
                    "durationMilliseconds": 5000,
                }],
            }
        return self._post_json(PATH_LLM_POLISH, {
            "result": json.dumps(result_obj, ensure_ascii=False)})

    def asr_polish_result(self, task_id):
        """Fetch the polished text produced by ``llm_polish``."""
        return self._get(PATH_ASR_POLISH_RESULT, {"task_id": task_id})

    def share_link(self, transcribe_text, summary_text, file_id):
        """Create a share link. Signed URLs are redacted from the result."""
        return self._post_json(PATH_SHARE_LINK, {
            "transcribe_text": transcribe_text,
            "summary_text": summary_text,
            "file_id": file_id,
        }, redact=True)


def urllib_default_http(method, url, headers, body, timeout):
    """Default urllib transport; matches the injectable signature."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()
