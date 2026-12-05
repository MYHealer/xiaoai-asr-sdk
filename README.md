# XiaoAI ASR SDK (rpcproxy)

[![License: personal study only](LICENSE)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)](https://github.com/MYHealer/xiaoai-asr-sdk/pulls)

A small, dependency-free **Python** SDK for the six Xiaomi XiaoAI ASR `rpcproxy` endpoints — fast transcription (V1/V2), result fetching, AI polishing and share-link creation. It uses the anonymous **DAA-TOKEN-V1** credential chain behind `ai.engine.miui.com/api/rpcproxy/*`: no QR login, no user credential and no miclaw membership credit is consumed.

> **Personal / research project only. Not affiliated with or endorsed by Xiaomi. Commercial use is prohibited.** Use it only with a service you are entitled to access. You accept all risks and responsibilities.

This is a **Python SDK**, sibling to `xiaoai-mcp-sdk`, `xiaomi-gallery-sdk`, `xiaomi-recorder-sdk` and `xiaomi-notes-sdk`. It is not a Node / wasm / KMP project.

## Table of contents

- [What this is, and what it is not](#what-this-is-and-what-it-is-not)
- [Installation](#installation)
- [Authentication (anonymous DAA token)](#authentication-anonymous-daa-token)
- [Quick start](#quick-start)
- [Methods](#methods)
- [How it works](#how-it-works)
- [Security](#security)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)
- [Related projects](#related-projects)
- [中文说明](#中文说明)

## What this is, and what it is not

**It is:**

- Six thin wrappers around the ASR `rpcproxy` HTTP surface, with an injectable transport for offline testing.
- Anonymous: the DAA access token is obtained at runtime; nothing is copied from a browser and no QR login is needed.
- Standard-library only, including a pure-Python AES-128 (FIPS-197) implementation for the token request — no `cryptography`, `pycryptodome` or `requests`.
- Read-first: results are scrubbed, and signed download/share URLs from `share_link` are replaced with `[redacted]`.

**It is not:**

- An official Xiaomi SDK, and not a replacement for the Xiaomi app.
- The `hyperos_sec_common` text-AI surface (`aiNote` / `aiRecord`): transcription polishing here goes through `rpcproxy/llmPolish` only.
- A QR-login / cookie / user-credential SDK: no `serviceToken`, `passToken` or `ssecurity` is involved.

## Installation

Python 3.9 or newer is required. No third-party packages are needed.

```bash
git clone https://github.com/MYHealer/xiaoai-asr-sdk.git
cd xiaoai-asr-sdk
```

No account data is needed to install or to run the offline self-test.

## Authentication (anonymous DAA token)

`DaaTokenProvider` obtains an anonymous app token and caches it under `.runtime/daa_token.json` (excluded by `.gitignore`). The token is refreshed automatically before expiry. You do not need to log in or supply any credential.

The device id is derived from the local machine at runtime (`pc_<md5-of-machine-id>`). To pin it to a value of your own, set `XIAOMI_DEVICE_ID`:

```bash
export XIAOMI_DEVICE_ID=my-own-pc-id       # Windows: set XIAOMI_DEVICE_ID=my-own-pc-id
```

All application-level public constants (client id, API key, sign secret, MD5/SHA256 signs and the native AES key/IV) are overridable by environment variables so you can supply your own values:

| Variable | Purpose |
|---|---|
| `XIAOMI_ASR_CLIENT_ID` | DAA client id |
| `XIAOMI_ASR_API_KEY` | DAA API key |
| `XIAOMI_ASR_SIGN_SECRET` | body-signature secret |
| `XIAOMI_ASR_MD5_SIGN` | app MD5 sign |
| `XIAOMI_ASR_SHA256_SIGN` | app SHA256 sign |
| `XIAOMI_ASR_PACKAGE` | package name (default `com.miui.notes`) |
| `XIAOMI_ASR_AES_KEY` / `XIAOMI_ASR_AES_IV` | native AES-128 key / IV (hex) |
| `XIAOMI_ASR_RUNTIME` / `XIAOMI_ASR_TOKEN_FILE` | cache directory / token file |

## Quick start

```python
from asr_client import AsrClient

client = AsrClient()

# 1. Upload a local WAV file for fast transcription.
r = client.fast_transcribe("sample.wav", language="zh")
print(r)  # {"ok": True, "http": 200, "data": {"code": 0, "task_id": "..."}}

# 2. Fetch the transcription result.
r = client.fetch_transcribe_result(r["data"]["task_id"])
print(r["data"])

# 3. (Optional) polish the transcription with AI, then fetch the polished text.
p = client.llm_polish('{"durationMilliseconds": 5000, "phrases": []}')
print(client.asr_polish_result(p["data"]["task_id"]))

# 4. (Optional) create a share link. Signed URLs are always redacted.
print(client.share_link("transcript", "summary", "file-id"))
```

Every method returns `{"ok": bool, "http": int, "data": ...}` on a parsed response, or `{"ok": False, "http": 0, "error": ...}` on a transport error. `share_link` results pass through an extra URL redactor.

You can inject your own HTTP transport for testing or custom networking:

```python
def http(method, url, headers, body, timeout):
    # return (status_code: int, raw_body: bytes)
    ...

client = AsrClient(http=http)
```

## Methods

| Method | HTTP surface | Purpose |
|---|---|---|
| `fast_transcribe(audio_path, language="zh")` | `POST /api/rpcproxy/fasttranscribe` | Upload an audio file (multipart) for quick ASR |
| `fast_transcribe_v2(audio_path, language="zh")` | `POST /api/rpcproxy/fasttranscribeV2` | Same, V2 endpoint |
| `fetch_transcribe_result(task_id)` | `GET /api/rpcproxy/fetchtranscriberesult` | Fetch the transcription for a task id |
| `llm_polish(transcribe_result_json)` | `POST /api/rpcproxy/llmPolish` | Submit a transcription result for AI polishing; returns a task id |
| `asr_polish_result(task_id)` | `GET /api/rpcproxy/asrPolishResult` | Fetch the polished text |
| `share_link(transcribe_text, summary_text, file_id)` | `POST /api/rpcproxy/shareLink` | Create a share link; signed URLs are redacted |

`llm_polish` accepts either a JSON string in the `rpcproxy` result format or plain text; plain text is wrapped into a minimal `phrases` structure before posting.

## How it works

The token request signs its body with a SHA-1-style DAA signature and encrypts the API key with AES-128-CBC using **space (`0x20`) padding** — not PKCS#7 — matching the native library. `asr_auth.py` implements the FIPS-197 key expansion and block encryption in pure Python, verified against the standard known-answer vector in the self-test.

Request headers carry only `Authorization`, `User-Agent`, `Accept` and (where needed) `Content-Type`. **No `X-E2EE` header is ever sent.**

```
Authorization: DAA-TOKEN-V1 client_id:...,api_key:...,access_token:...,signature:...
```

## Security

- No real token, device id, user path or credential is present in the source. The token cache lives only in `.runtime/`, excluded by `.gitignore`.
- Every tool result passes through `scrub()`, which recursively removes fields named `accessToken`, `access_token`, `serviceToken`, `Cookie`, `downloadUrl`, `uploadUrl` and similar.
- Signed download/share URLs returned by `share_link` are additionally replaced with `[redacted]` before the result is returned.
- Never add an `X-E2EE` header: accounts without E2EE provisioning switch to an unconfigured branch and may answer `服务维护中`.

## Testing

An offline self-test needs no network and no credentials. It checks compilation of both modules, the AES FIPS-197 vector, space padding, DAA signature formats, recursive scrubbing, dynamic device id, fake-HTTP parsing of all six endpoints, multipart fields, URL redaction, absence of `X-E2EE`, and that sources contain no hardcoded secrets, paths or fid.

```bash
python tests/test_selftest.py
# ALL OK (offline)
```

## Troubleshooting

**`DAA token HTTP ...` / `DAA token code=...`** — the anonymous token endpoint rejected the request. Verify the application constants (or your env overrides) and the device id; no user credential is involved.

**`ok: false` with `http: 0`** — a transport exception occurred (network/DNS/timeout). Inspect the `error` field.

**Empty `data` from `fetch_transcribe_result`** — the task may still be running; retry with the same `task_id`.

**Signed URLs missing from `share_link`** — this is intentional. They are redacted and are never returned.

## Contributing

Issues and pull requests are welcome. Keep changes scoped to the six `rpcproxy` endpoints: no user-credential login, no new `hyperos_sec_common` surface, and every result must pass through `scrub()`. Run `python tests/test_selftest.py` before opening a PR.

## License

Personal study & research only, no commercial use. See [LICENSE](LICENSE).

## Related projects

- [xiaoai-mcp-sdk](https://github.com/MYHealer/xiaoai-mcp-sdk) — read-first MCP server for the miclaw agent-api.
- [xiaomi-notes-sdk](https://github.com/MYHealer/xiaomi-notes-sdk) — cloud notes / todos / attachments.
- [xiaomi-gallery-sdk](https://github.com/MYHealer/xiaomi-gallery-sdk) — gallery / photo endpoints.
- [xiaomi-recorder-sdk](https://github.com/MYHealer/xiaomi-recorder-sdk) — recorder cloud sync / KSS RC4 download.
- [python-miio](https://github.com/rytilahti/python-miio) — Python library and CLI for Xiaomi smart appliances.

---

## 中文说明

面向小米小爱 **ASR `rpcproxy`** 六个端点的轻量 **Python** SDK：快速转写（V1/V2）、结果查询、AI 润色与分享链接。采用匿名 **DAA-TOKEN-V1** 鉴权链，无需扫码登录、无需用户凭据、不消耗 miclaw 会员积分。

> **仅个人学习研究，非小米官方项目，禁止商用；风险自负。**

本 SDK 为 Python 项目，与 `xiaoai-mcp-sdk` / `xiaomi-gallery-sdk` / `xiaomi-recorder-sdk` / `xiaomi-notes-sdk` 同级；不属于 node / wasm / KMP 任务线。

### 安装与鉴权

```bash
git clone https://github.com/MYHealer/xiaoai-asr-sdk.git
cd xiaoai-asr-sdk
python tests/test_selftest.py      # 无需网络与凭据
```

零第三方依赖；AES-128 用纯 Python 实现（FIPS-197，自测向量验证）。匿名 token 运行时获取并缓存在 `.runtime/daa_token.json`（已被 `.gitignore` 排除），到期自动刷新。`deviceId` 运行时从本机派生（`pc_<md5>`），可用 `XIAOMI_DEVICE_ID` 覆盖；所有应用级公开常量（client id / API key / 签名密钥 / AES key+IV 等）均可用 `XIAOMI_ASR_*` 环境变量覆盖。

### 快速开始

```python
from asr_client import AsrClient

client = AsrClient()
r = client.fast_transcribe("sample.wav", language="zh")   # 上传音频
r = client.fetch_transcribe_result(r["data"]["task_id"])  # 取转写结果
p = client.llm_polish('{"durationMilliseconds":5000,"phrases":[]}')
client.asr_polish_result(p["data"]["task_id"])            # 取润色结果
client.share_link("text", "summary", "file-id")           # 分享链接（签名 URL 已 redact）
```

每个方法返回 `{"ok", "http", "data"}`（或出错时 `{"ok": False, "http": 0, "error"}`）。HTTP 传输可注入 `(method,url,headers,body,timeout)->(status,raw_bytes)` 便于离线测试。

### 六个方法

| 方法 | 说明 |
|---|---|
| `fast_transcribe(audio_path, language="zh")` | 上传 WAV 快速转写（multipart） |
| `fast_transcribe_v2(audio_path, language="zh")` | 同上，V2 端点 |
| `fetch_transcribe_result(task_id)` | 按任务 ID 查询转写结果 |
| `llm_polish(transcribe_result_json)` | 提交结果做 AI 润色，返回 task id（纯文本会自动包成 phrases 结构） |
| `asr_polish_result(task_id)` | 查询润色结果 |
| `share_link(transcribe_text, summary_text, file_id)` | 生成分享链接，签名 URL 一律 redact |

### 安全与边界

- 源码不含任何真实 token / 凭据 / deviceId / 用户路径；结果递归 `scrub()` 删除敏感字段，签名下载/分享 URL 一律替换为 `[redacted]`。
- **绝不发送 `X-E2EE` 头**——未开通 E2EE 的账号可能返回 `服务维护中`。
- 不涉及扫码登录链的 `serviceToken` / `passToken` / `ssecurity`；也不包含 `hyperos_sec_common` 文本 AI（aiNote/aiRecord）面。

### 自测

```bash
python tests/test_selftest.py      # ALL OK (offline)：AES 向量 / 签名 / scrub / 动态 ID / 6 端点 fake HTTP / 无硬编码
```

### 许可

仅个人学习研究，禁止商用，详见 [LICENSE](LICENSE)。
