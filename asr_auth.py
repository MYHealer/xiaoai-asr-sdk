#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
asr_auth.py — Xiaomi XiaoAI ASR (rpcproxy) anonymous auth chain.

Implements the DAA-TOKEN-V1 anonymous credential chain used by
``ai.engine.miui.com/api/rpcproxy/*`` (fasttranscribe, fetchtranscriberesult,
llmPolish, asrPolishResult, shareLink).

Design notes
------------
* No user credential is required: the token is obtained anonymously from
  ``account-preview.xiaomixiaoai.com/anonymous/app/auth/token``.
* Application-level constants below (client id / api key / sign secret /
  AES key+IV) are PUBLIC constants extracted from the released APK / native
  library. They are NOT user secrets. Every one of them can be overridden by
  an environment variable so a downstream user can supply their own values.
* The device id is derived at runtime from the local machine (or taken from
  ``XIAOMI_DEVICE_ID``); no PC fid is hardcoded.
* AES-128-CBC is implemented in pure Python (FIPS-197) so this module needs
  no third-party package. The encryption is verified against the standard
  FIPS-197 test vector in the offline self-test.

Personal study / research only. See LICENSE.
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import json
import os
import random
import string
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.environ.get("XIAOMI_ASR_RUNTIME", os.path.join(HERE, ".runtime"))

AI_ENGINE = "https://ai.engine.miui.com"
TOKEN_URL = "https://account-preview.xiaomixiaoai.com/anonymous/app/auth/token"
REFRESH_URL = "https://account-preview.xiaomixiaoai.com/anonymous/app/refresh/token"

PC_UA = ("APP/Xiaomi miclaw APPV/0.0.1-beta.114+a3e3203f "
         "Chrome/144.0.7559.111")

# ---- Application-level public constants (overridable via env) ------------
CLIENT_ID = os.environ.get("XIAOMI_ASR_CLIENT_ID", "1353384676173025280")
API_KEY = os.environ.get(
    "XIAOMI_ASR_API_KEY", "TF4dBTngGtrbaFja6C02hYc2pL1pqt11q9ZeD2kgVeU")
SIGN_SECRET = os.environ.get(
    "XIAOMI_ASR_SIGN_SECRET",
    "Db7mmwEUl78yZGKR5PwtrHKHDJXdHSq8_wzcAhdAKUkPyrF68nSeL4jVGxvR2GvHd_"
    "vMAjDa7d-WNJAZYk47ng")
MD5_SIGN = os.environ.get(
    "XIAOMI_ASR_MD5_SIGN",
    "70:14:78:a1:e3:b4:b7:e3:97:8e:a6:94:69:41:0f:13")
SHA256_SIGN = os.environ.get(
    "XIAOMI_ASR_SHA256_SIGN",
    "c9:00:9d:01:eb:f9:f5:d0:30:2b:c7:1b:2f:e9:aa:9a:47:a4:32:bb:a1:"
    "73:08:a3:11:1b:75:d7:b2:14:90:25")
PACKAGE_NAME = os.environ.get("XIAOMI_ASR_PACKAGE", "com.miui.notes")

# native AES-128-CBC key/IV (libaivs_jni.so rodata, public app constants)
_NATIVE_AES_KEY = bytes.fromhex(
    os.environ.get("XIAOMI_ASR_AES_KEY", "ffff000056817a4c8881caa1781feea2"))
_NATIVE_AES_IV = bytes.fromhex(
    os.environ.get("XIAOMI_ASR_AES_IV", "ffffff00aeea7c36008791cabb6ebf00"))

SENSITIVE_KEYS = {
    "accessToken", "access_token", "refreshToken", "refresh_token",
    "serviceToken", "ssecurity", "passToken", "Cookie", "cookie",
    "Authorization", "authorization", "downloadUrl", "uploadUrl",
}


def scrub(obj):
    """Recursively remove secret-looking keys from any dict/list structure."""
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k not in SENSITIVE_KEYS}
    if isinstance(obj, (list, tuple)):
        return [scrub(v) for v in obj]
    return obj


# --------------------------------------------------------------------------
# Machine-derived device id (never hardcoded)
# --------------------------------------------------------------------------
def _machine_id() -> str:
    candidates = [
        "/etc/machine-id",
        "/var/lib/dbus/machine-id",
    ]
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as f:
                line = f.readline().strip()
                if line:
                    return line
        except OSError:
            pass
    # Windows: MachineGuid from the registry via reg.exe (standard tooling).
    try:
        import subprocess
        out = subprocess.run(
            ["reg", "query", "HKLM\\SOFTWARE\\Microsoft\\Cryptography",
             "/v", "MachineGuid"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 3 and parts[0] == "MachineGuid":
                return parts[-1]
    except Exception:
        pass
    return ""


def get_device_id() -> str:
    """Stable per-machine device id, e.g. ``pc_<md5>``; overridable by env."""
    override = os.environ.get("XIAOMI_DEVICE_ID", "").strip()
    if override:
        return override
    mid = _machine_id()
    if not mid or len(mid) < 4:
        return "pc_probe"
    return "pc_" + hashlib.md5(mid.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Pure-Python AES-128 (FIPS-197) — encryption only, CBC mode
# --------------------------------------------------------------------------
_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16")


def _xtime(x: int) -> int:
    x <<= 1
    if x & 0x100:
        x = (x ^ 0x1B) & 0xFF
    return x


def _mul(a: int, b: int) -> int:
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _expand_key(key: bytes) -> list:
    """AES-128 key expansion: 44 words = 176 bytes."""
    assert len(key) == 16
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [_SBOX[t[1]], _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    rk = []
    for word in w:
        rk.extend(word)
    return rk


def _encrypt_block(block: bytes, rk: list) -> bytes:
    s = list(block)
    for i in range(16):
        s[i] ^= rk[i]
    for rnd in range(1, 11):
        s = [_SBOX[b] for b in s]
        # ShiftRows (state is column-major: index = row + 4*col)
        s[1], s[5], s[9], s[13] = s[5], s[9], s[13], s[1]
        s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
        s[3], s[7], s[11], s[15] = s[15], s[3], s[7], s[11]
        if rnd != 10:
            for c in range(4):
                i = 4 * c
                a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
                s[i] = _mul(a0, 2) ^ _mul(a1, 3) ^ a2 ^ a3
                s[i + 1] = a0 ^ _mul(a1, 2) ^ _mul(a2, 3) ^ a3
                s[i + 2] = a0 ^ a1 ^ _mul(a2, 2) ^ _mul(a3, 3)
                s[i + 3] = _mul(a0, 3) ^ a1 ^ a2 ^ _mul(a3, 2)
        off = 16 * rnd
        for i in range(16):
            s[i] ^= rk[off + i]
    return bytes(s)


def aes_cbc_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-128-CBC with space (0x20) padding — matches libaivs_jni.so."""
    rk = _expand_key(key)
    pad = (-len(data)) % 16
    padded = data + b"\x20" * pad
    out = bytearray()
    prev = iv
    for i in range(0, len(padded), 16):
        block = bytes(a ^ b for a, b in zip(padded[i:i + 16], prev))
        prev = _encrypt_block(block, rk)
        out.extend(prev)
    return bytes(out)


# --------------------------------------------------------------------------
# DAA-TOKEN-V1 signature helpers
# --------------------------------------------------------------------------
def _rand_hex(n: int) -> str:
    return "".join(random.choice("0123456789abcdef") for _ in range(n))


def _sha1_colon_hex(data: bytes) -> str:
    return ":".join(f"{b:02x}" for b in hashlib.sha1(data).digest())


def _adler32_hex8(s: str) -> str:
    a, b = 0, 1
    for ch in s.encode("utf-8"):
        a = (a + ch) % 65521
        b = (b + a) % 65521
    return f"{(b << 16) | a:08x}"


def _api_key_encrypted() -> str:
    nonce = _rand_hex(8)
    ct = aes_cbc_encrypt((nonce + API_KEY).encode("utf-8"),
                         _NATIVE_AES_KEY, _NATIVE_AES_IV)
    return base64.urlsafe_b64encode(ct).decode("ascii").rstrip("=")


def _header_signature(nonce: str) -> str:
    digest = _sha1_colon_hex((nonce + CLIENT_ID + API_KEY).encode("utf-8"))
    raw = (_rand_hex(3) + nonce + _rand_hex(5) + digest
           + _rand_hex(2) + _rand_hex(3))
    return raw.lower().replace(":", "")


def _body_signature(nonce: str, device_id: str) -> str:
    digest = _sha1_colon_hex(
        (nonce + CLIENT_ID + API_KEY + device_id + SIGN_SECRET).encode("utf-8"))
    adler = _adler32_hex8(nonce + device_id)
    raw = (_rand_hex(3) + nonce + _rand_hex(5) + digest
           + _rand_hex(2) + adler + _rand_hex(3))
    return raw.lower().replace(":", "")


# --------------------------------------------------------------------------
# Token (anonymous) with on-disk cache and injectable HTTP
# --------------------------------------------------------------------------
class DaaTokenProvider:
    """Obtains and caches the anonymous DAA access token."""

    def __init__(self, device_id: str | None = None, http=None,
                 cache_path: str | None = None):
        self.device_id = device_id or get_device_id()
        self.http = http or self._default_http
        self.cache_path = cache_path or os.environ.get(
            "XIAOMI_ASR_TOKEN_FILE", os.path.join(RUNTIME, "daa_token.json"))
        self._cache = {"access_token": None, "refresh_token": None,
                       "expire_at": 0}
        self._load_cache()

    # -- cache ------------------------------------------------------------
    def _load_cache(self):
        try:
            with open(self.cache_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("device_id") == self.device_id:
                self._cache.update({
                    "access_token": data.get("access_token"),
                    "refresh_token": data.get("refresh_token"),
                    "expire_at": data.get("expire_at", 0),
                })
        except (OSError, ValueError):
            pass

    def _save_cache(self):
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            payload = dict(self._cache)
            payload["device_id"] = self.device_id
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)
        except OSError:
            pass

    # -- HTTP -------------------------------------------------------------
    @staticmethod
    def _default_http(method, url, headers, body, timeout):
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()

    # -- token ------------------------------------------------------------
    def token(self, force: bool = False) -> str:
        now = time.time()
        cached = self._cache.get("access_token")
        if not force and cached and now < self._cache.get("expire_at", 0):
            return cached
        nonce = _rand_hex(8)
        body = urllib.parse.urlencode({
            "grant_type": "app_token",
            "client_id": CLIENT_ID,
            "api_key": _api_key_encrypted(),
            "device_id": self.device_id,
            "package_name": PACKAGE_NAME,
            "md5_sign": MD5_SIGN,
            "sha256_sign": SHA256_SIGN,
            "signature": _body_signature(nonce, self.device_id),
        }).encode("utf-8")
        status, raw = self.http("POST", TOKEN_URL, {
            "Date": email.utils.formatdate(usegmt=True),
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": PC_UA,
        }, body, 30)
        text = raw.decode("utf-8", "replace")
        if status != 200:
            raise RuntimeError(f"DAA token HTTP {status}: {text[:200]}")
        j = json.loads(text)
        if j.get("code") != 0:
            raise RuntimeError(f"DAA token code={j.get('code')}: {text[:200]}")
        result = j.get("result") or {}
        access = result.get("access_token", "")
        if not access:
            raise RuntimeError(f"DAA token empty: {text[:200]}")
        self._cache["access_token"] = access
        self._cache["refresh_token"] = result.get("refresh_token", "")
        self._cache["expire_at"] = now + int(result.get("expires_in", 3600)) - 60
        self._save_cache()
        return access

    def auth_header(self) -> str:
        token = self.token()
        nonce = _rand_hex(8)
        return (f"DAA-TOKEN-V1 client_id:{CLIENT_ID},"
                f"api_key:{_api_key_encrypted()},"
                f"access_token:{token},"
                f"signature:{_header_signature(nonce)}")


def make_provider(device_id: str | None = None, http=None):
    """Convenience factory."""
    return DaaTokenProvider(device_id=device_id, http=http)