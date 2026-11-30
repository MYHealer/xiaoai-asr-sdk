#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline self-test for xiaoai-asr-sdk — no network, no credentials."""
import os
import py_compile
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok -", msg)


class FakeProvider:
    """No network: auth_header is static for offline tests."""
    device_id = "pc_test-device"

    def auth_header(self):
        return "DAA-TOKEN-V1 fake-token-for-test"


def main():
    print("[compile] all modules")
    mods = ("asr_auth.py", "asr_client.py")
    for name in mods:
        py_compile.compile(os.path.join(ROOT, name), doraise=True)
    check(True, "py_compile 2 modules")

    import json
    import re
    import asr_auth as aa
    import asr_client as ac

    print("[asr_auth] AES-128 FIPS-197 vector")
    key = bytes(range(16))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    rk = aa._expand_key(key)
    check(aa._encrypt_block(pt, rk).hex() ==
          "69c4e0d86a7b0430d8cdb78070b4c55a",
          "AES block matches FIPS-197 known-answer vector")

    print("[asr_auth] space padding (0x20), not PKCS7")
    iv = bytes(16)
    check(len(aa.aes_cbc_encrypt(b"abc", key, iv)) == 16,
          "short input padded to one block with 0x20")
    check(len(aa.aes_cbc_encrypt(b"a" * 16, key, iv)) == 16,
          "exact block not padded to two blocks")
    check(len(aa.aes_cbc_encrypt(b"a" * 17, key, iv)) == 32,
          "17 bytes padded to two blocks")
    padded = aa.aes_cbc_encrypt(b"abc", key, iv)
    check(aa._encrypt_block(bytes(a ^ b for a, b in zip(b"abc" + b"\x20" * 13, iv)), rk)
          == padded, "padding byte is 0x20")

    print("[asr_auth] DAA signature formats")
    nonce = "0123456789abcdef"
    hs = aa._header_signature(nonce)
    check(len(hs) == 69 and ":" not in hs and hs == hs.lower(),
          "header signature: lowercase, no colon, rand3+nonce16+5+40+2+3")
    bs = aa._body_signature(nonce, "pc_dev")
    check(len(bs) == 77 and ":" not in bs and bs == bs.lower(),
          "body signature: lowercase, no colon, includes adler32(8)")
    check(len(aa._adler32_hex8("abc")) == 8, "adler32 hex is 8 chars")

    print("[asr_auth] scrub removes secrets recursively")
    payload = {"access_token": "a", "accessToken": "b", "downloadUrl": "u",
               "ok": True, "nested": {"Cookie": "c", "serviceToken": "s",
                                      "value": 42}}
    check(aa.scrub(payload) == {"ok": True, "nested": {"value": 42}},
          "scrub strips token/cookie/url keys at every depth")

    print("[asr_auth] dynamic device id, no hardcoded fid")
    saved = os.environ.get("XIAOMI_DEVICE_ID")
    os.environ["XIAOMI_DEVICE_ID"] = "my-own-pc"
    check(aa.get_device_id() == "my-own-pc", "XIAOMI_DEVICE_ID overrides")
    if saved is None:
        os.environ.pop("XIAOMI_DEVICE_ID", None)
    else:
        os.environ["XIAOMI_DEVICE_ID"] = saved
    did = aa.get_device_id()
    check(re.match(r"^pc_[0-9a-f]{32}$", did) is not None,
          "derived id is pc_<md5>, stable per machine")
    check(did != "pc_" + "5b441f841b04d031e54fcba518aff353",
          "no hardcoded fid carried into the SDK")

    print("[asr_client] fake HTTP across all six endpoints")
    calls = []

    def fake_http(method, url, headers, body, timeout):
        calls.append((method, url, dict(headers), body))
        assert "X-E2EE" not in headers, "no request sends X-E2EE"
        if "fasttranscribeV2" in url:
            return 200, b'{"code":0,"task_id":"v2"}'
        if "fasttranscribe" in url:
            return 200, b'{"code":0,"task_id":"v1"}'
        if "fetchtranscriberesult" in url:
            return 200, b'{"code":0,"text":"hello"}'
        if "llmPolish" in url:
            return 200, b'{"code":0,"task_id":"p1"}'
        if "asrPolishResult" in url:
            return 200, b'{"code":0,"text":"polished"}'
        if "shareLink" in url:
            return 200, (b'{"code":0,"url":"https://signed.example/x",'
                         b'"share_url":"https://signed.example/y",'
                         b'"downloadUrl":"https://signed.example/z"}')
        return 200, b"{}"

    client = ac.AsrClient(provider=FakeProvider(), http=fake_http)

    with tempfile.TemporaryDirectory() as td:
        audio = os.path.join(td, "sample.wav")
        with open(audio, "wb") as f:
            f.write(b"RIFFfake-audio-data")
        r = client.fast_transcribe(audio)
        check(r["ok"] and r["data"]["task_id"] == "v1",
              "fasttranscribe parsed")
        check(b'name="audio"; filename="sample.wav"' in calls[-1][3]
              and b"language" in calls[-1][3]
              and calls[-1][2]["Content-Type"].startswith("multipart/form-data"),
              "multipart body carries audio + language fields")
        r = client.fast_transcribe_v2(audio)
        check(r["ok"] and r["data"]["task_id"] == "v2",
              "fasttranscribeV2 parsed")

    check(client.fetch_transcribe_result("t1")["data"]["text"] == "hello",
          "fetchtranscriberesult parsed")
    check(client.llm_polish('{"durationMilliseconds":1,"phrases":[]}')
          ["data"]["task_id"] == "p1", "llmPolish parsed")
    posted = json.loads(calls[-1][3].decode("utf-8"))
    check("result" in posted and json.loads(posted["result"])["phrases"] == [],
          "llmPolish posts result as JSON string")
    client.llm_polish("plain text")
    posted = json.loads(calls[-1][3].decode("utf-8"))
    check("durationMilliseconds" in json.loads(posted["result"]),
          "llmPolish wraps invalid JSON into phrases structure")
    check(client.asr_polish_result("p1")["data"]["text"] == "polished",
          "asrPolishResult parsed")

    share = client.share_link("text", "summary", "f1")
    check(share["ok"] and share["data"]["code"] == 0, "shareLink parsed")
    check(all("signed.example" not in str(v) for v in share["data"].values()),
          "shareLink signed URLs redacted from result")
    check(all("X-E2EE" not in h for _, _, h, _ in calls),
          "no X-E2EE header on any request")

    print("[security] no hardcoded credentials in sources")
    bad = re.compile(
        r"C:\\Users\\|E:\\逆向工程|pc_[0-9a-f]{32}"
        r"|serviceToken=[A-Za-z0-9]{20,}(?!.*fake)"
        r"|ssecurity[\"']?\s*[:=]\s*[\"'][A-Za-z0-9+/=]{20,}",
        re.I,
    )
    for name in mods:
        text = open(os.path.join(ROOT, name), encoding="utf-8").read()
        check(not bad.search(text), f"{name}: no hardcoded credential / path / fid")

    print("ALL OK (offline)")


if __name__ == "__main__":
    main()
