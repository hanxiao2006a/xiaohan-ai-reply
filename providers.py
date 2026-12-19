# -*- coding: utf-8 -*-
"""Agent智能体网关：提供方注册表 + OpenAI 兼容协议统一接入（v1.5.1）。
注册表分两区：大模型（kind=model）与 Agent 智能体（kind=agent：OpenClaw/WorkBuddy/Codex/豆包/Gemini/Hermes/Webhook）；后台可新增自定义提供方。
健康检查、失败自动切换（跨提供方）、用量统计。纯标准库（urllib）。"""
import json, os, time, urllib.request, urllib.error

# 提供方注册表：id / 名称 / base_url / 默认模型 / 模型列表 / 是否需Key / Key申请入口 / 价格参考
PROVIDER_REGISTRY = [
    {"id": "deepseek", "kind": "model", "name": "DeepSeek 深度求索", "base_url": "https://api.deepseek.com/v1",
     "model": "deepseek-flash", "models": ["deepseek-flash", "deepseek-v4-pro"],
     "need_key": True, "key_url": "https://platform.deepseek.com/api_keys",
     "note": "价格参考（2026-12-20 核对官网价目）：deepseek-flash 空闲时段输入¥1/输出¥4 每百万token（缓存命中¥0.02），工作日9-12点、14-18点高峰翻倍；deepseek-v4-pro 约4.5倍。旧名 deepseek-chat/reasoner 已退役，勿再填。", "api_key": "", "enabled": True},
    {"id": "kimi", "kind": "model", "name": "Kimi 月之暗面", "base_url": "https://api.moonshot.cn/v1",
     "model": "moonshot-v1-8k", "models": ["moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k", "kimi-k2"],
     "need_key": True, "key_url": "https://platform.moonshot.cn/console/api-keys",
     "note": "价格参考：v1-8k 输入约¥12/百万token，长上下文更贵，以官网为准。", "api_key": "", "enabled": True},
    {"id": "qwen", "kind": "model", "name": "通义千问（阿里百炼）", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-turbo", "models": ["qwen-turbo", "qwen-plus", "qwen-max", "qwen-long"],
     "need_key": True, "key_url": "https://bailian.console.aliyun.com/?apiKey=1",
     "note": "价格参考：qwen-turbo 输入约¥0.3/百万token起，plus/max 更高；新用户有免费额度，以官网为准。", "api_key": "", "enabled": True},
    {"id": "glm", "kind": "model", "name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "model": "glm-4-flash", "models": ["glm-4-flash", "glm-4-air", "glm-4-plus", "glm-4-long"],
     "need_key": True, "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
     "note": "价格参考：glm-4-flash 免费额度多，plus 约¥50/百万token量级，以官网为准。", "api_key": "", "enabled": True},
    {"id": "doubao", "kind": "model", "name": "豆包（火山方舟）", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
     "model": "doubao-1-5-lite-32k", "models": ["doubao-1-5-lite-32k", "doubao-1-5-pro-32k"],
     "need_key": True, "key_url": "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
     "note": "注意：方舟需先在控制台开通模型并创建推理接入点，模型名可填接入点ID（ep-开头）。价格参考：lite 输入约¥0.3/百万token起，以官网为准。", "api_key": "", "enabled": True},
    {"id": "ernie", "kind": "model", "name": "文心一言（百度千帆）", "base_url": "https://qianfan.baidubce.com/v2",
     "model": "ernie-speed-128k", "models": ["ernie-speed-128k", "ernie-4.5-turbo-128k", "ernie-lite-8k"],
     "need_key": True, "key_url": "https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
     "note": "价格参考：ERNIE Speed/Lite 有免费额度，4.5 系列按量计费，以官网为准。", "api_key": "", "enabled": True},
    {"id": "hunyuan", "kind": "model", "name": "腾讯混元", "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
     "model": "hunyuan-lite", "models": ["hunyuan-lite", "hunyuan-turbo", "hunyuan-standard"],
     "need_key": True, "key_url": "https://console.cloud.tencent.com/hunyuan/api-key",
     "note": "价格参考：hunyuan-lite 免费，turbo/standard 按量计费，以官网为准。", "api_key": "", "enabled": True},
    {"id": "minimax", "kind": "model", "name": "MiniMax", "base_url": "https://api.minimax.chat/v1",
     "model": "MiniMax-Text-01", "models": ["MiniMax-Text-01", "abab6.5s-chat"],
     "need_key": True, "key_url": "https://platform.minimaxi.com/user-center/basic-information/interface-key",
     "note": "价格参考：Text-01 输入约¥8/百万token量级，以官网为准。", "api_key": "", "enabled": True},
    {"id": "openai", "kind": "model", "name": "OpenAI GPT", "base_url": "https://api.openai.com/v1",
     "model": "gpt-4o-mini", "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
     "need_key": True, "key_url": "https://platform.openai.com/api-keys",
     "note": "价格参考：gpt-4o-mini 输入$0.15/输出$0.6 每百万token，以官网为准。国内直连可能受限。", "api_key": "", "enabled": True},
    {"id": "openclaw", "kind": "agent", "name": "OpenClaw 智能体（小龙虾）", "base_url": "http://127.0.0.1:18789/v1",
     "model": "openclaw/default", "models": ["openclaw/default"], "type": "agent",
     "need_key": False, "key_url": "https://docs.openclaw.ai/gateway",
     "note": "Agent智能体：OpenClaw 本地网关走 OpenAI 兼容接口。先启动 OpenClaw 网关并开启兼容接口；网关开了鉴权才需要填 Token（填在 API Key 处），没开可留空。系统会把知识库检索结果随问题一起发给智能体；结果默认进待粘贴，公司开启自动外发后才经连接器发送。默认关闭，网关跑起来后再启用。", "api_key": "", "enabled": False},
    {"id": "workbuddy", "kind": "agent", "name": "WorkBuddy 智能体（腾讯）", "base_url": "",
     "model": "", "models": [], "type": "agent",
     "need_key": True, "key_url": "",
     "note": "Agent智能体：腾讯 WorkBuddy 智能体平台。接口地址、Key、模型名按平台控制台给出的 OpenAI 兼容接入信息填写；若平台给的是非兼容接口，改用下方通用 Agent Webhook 对接。默认关闭，填好后再启用。", "api_key": "", "enabled": False},
    {"id": "codex", "kind": "agent", "name": "Codex 智能体（OpenAI）", "base_url": "https://api.openai.com/v1",
     "model": "gpt-5-codex", "models": ["gpt-5-codex"], "type": "agent",
     "need_key": True, "key_url": "https://platform.openai.com/api-keys",
     "note": "Agent智能体：OpenAI Codex 编程智能体模型，走 OpenAI 兼容接口，填 OpenAI API Key（ChatGPT 订阅不等于 API 额度）。模型名可按账号可用模型改。适合技术类问答生成；普通客服问答更推荐 DeepSeek/GPT。智能体结果默认进待粘贴，公司开启自动外发后才经连接器发送。", "api_key": "", "enabled": False},
    {"id": "doubao-agent", "kind": "agent", "name": "豆包 Agent（火山方舟）", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
     "model": "", "models": ["doubao-1-5-pro-32k", "doubao-1-5-lite-32k"], "type": "agent",
     "need_key": True, "key_url": "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
     "note": "Agent智能体：豆包走火山方舟 OpenAI 兼容接口。先在方舟控制台开通模型并创建推理接入点，模型名填接入点 ID（ep-开头）或模型名，Key 填方舟 API Key。与大模型区「豆包」共用同一把 Key 时两处都要填。", "api_key": "", "enabled": False},
    {"id": "gemini", "kind": "agent", "name": "谷歌 Gemini 智能体", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "model": "gemini-2.5-flash", "models": ["gemini-2.5-flash", "gemini-2.5-pro"], "type": "agent",
     "need_key": True, "key_url": "https://aistudio.google.com/apikey",
     "note": "Agent智能体：谷歌 Gemini 走 AI Studio 的 OpenAI 兼容端点，Key 填 AI Studio 生成的 API Key，模型名可改。国内直连可能受限，连不上时检查网络。", "api_key": "", "enabled": False},
    {"id": "hermes", "kind": "agent", "name": "Hermes Agent", "base_url": "http://127.0.0.1:9001/agent/chat",
     "model": "hermes", "models": ["hermes"], "type": "agent-webhook",
     "need_key": False, "key_url": "",
     "note": "Agent智能体：Hermes Agent 按 Webhook 协议对接——系统 POST {question, context, company, lang} 到你的 Hermes 端点，期望返回 {reply}（也认 text/content/choices）。地址按你的 Hermes 实际监听改；端点要鉴权时把令牌填 API Key（Bearer 发送）。默认关闭。", "api_key": "", "enabled": False},
    {"id": "agent-webhook", "kind": "agent", "name": "通用 Agent Webhook", "base_url": "http://127.0.0.1:9000/agent/chat",
     "model": "agent", "models": ["agent"], "type": "agent-webhook",
     "need_key": False, "key_url": "",
     "note": "Agent智能体兜底接入：把任意外部智能体端点当生成器。系统 POST {question, context, company, lang, message, session_id, messages, kb_context}，期望返回 {reply}（也认 text/content/output/answer/choices 或纯文本）。Key 作为 Bearer 鉴权头发送（可留空），也支持自定义 headers。默认关闭，端点就绪后再启用。", "api_key": "", "enabled": False},
    {"id": "local", "kind": "model", "name": "本地模型（Ollama/LM Studio/vLLM）", "base_url": "http://localhost:11434/v1",
     "model": "qwen2.5:3b", "models": ["qwen2.5:3b", "qwen2.5:1.5b", "qwen2.5:7b", "llama3.1:8b"],
     "need_key": False, "key_url": "https://ollama.com/download",
     "note": "免费离线。先装 Ollama 并 ollama pull qwen2.5:3b；LM Studio/vLLM 把地址改成其本地端口即可。", "api_key": "ollama", "enabled": True},
]

PRESETS = PROVIDER_REGISTRY  # 兼容旧引用

class ProviderError(Exception):
    pass

def _request(url, payload=None, api_key="", timeout=60, method=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", "Bearer " + api_key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300]
        raise ProviderError(f"HTTP {e.code}: {body}")
    except Exception as e:
        raise ProviderError(str(e))

class Gateway:
    def __init__(self, data_dir):
        self.usage_path = os.path.join(data_dir, "usage.json")
        self.usage = {}
        if os.path.exists(self.usage_path):
            try:
                self.usage = json.load(open(self.usage_path, encoding="utf-8"))
            except Exception:
                self.usage = {}

    def _save_usage(self):
        json.dump(self.usage, open(self.usage_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def _record(self, pid, model, prompt_tokens, completion_tokens, ok, latency_ms, error=""):
        u = self.usage.setdefault(pid, {"calls": 0, "ok": 0, "fail": 0,
                                        "prompt_tokens": 0, "completion_tokens": 0,
                                        "last_model": "", "last_latency_ms": 0, "last_time": ""})
        u["calls"] += 1
        u["ok" if ok else "fail"] += 1
        u["prompt_tokens"] += prompt_tokens or 0
        u["completion_tokens"] += completion_tokens or 0
        u["last_model"] = model
        u["last_latency_ms"] = latency_ms
        u["last_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        u["last_ok"] = bool(ok)
        u["last_error"] = "" if ok else str(error)[:200]
        self._save_usage()

    def record_test(self, p, ok, latency_ms, error=""):
        self._record(p["id"], p.get("model", ""), 0, 0, ok, latency_ms, error)

    def conn_state(self, p):
        u = self.usage.get(p["id"], {})
        if not u.get("calls"):
            return {"connected": False, "latency_ms": 0, "error": ""}
        return {"connected": bool(u.get("last_ok")), "latency_ms": u.get("last_latency_ms", 0),
                "error": u.get("last_error", "")}

    @staticmethod
    def usable(p):
        if not p.get("enabled", True):
            return False
        if p.get("type") == "agent-webhook":
            return bool((p.get("base_url") or "").strip())
        if not (p.get("base_url") or "").strip():
            return False
        if not p.get("need_key", True):
            return True
        base = (p.get("base_url") or "")
        if "localhost" in base or "127.0.0.1" in base:
            return True
        return bool((p.get("api_key") or "").strip())

    def health(self, p, timeout=10):
        base = (p.get("base_url") or "").rstrip("/")
        t0 = time.time()
        if not base:
            return {"ok": False, "latency_ms": 0, "error": "未填写接口地址（base_url），填好再测连接"}
        if p.get("need_key", True) and not (p.get("api_key") or "").strip() \
                and "localhost" not in base and "127.0.0.1" not in base:
            return {"ok": False, "latency_ms": 0, "error": "未填写 API Key，先填 Key 再测连接（本地模型不用填）"}
        if p.get("type") == "agent-webhook":
            try:
                text, _u = self._agent_chat(p, [{"role": "user", "content": "ping"}],
                                            {"raw_message": "ping", "session_id": "health"}, timeout)
                return {"ok": True, "latency_ms": int((time.time() - t0) * 1000), "models": [p.get("model", "agent")],
                        "note": "智能体端点响应正常：" + text[:60]}
            except Exception as e:
                return {"ok": False, "latency_ms": int((time.time() - t0) * 1000), "error": str(e)[:200]}
        try:
            r = _request(base + "/models", api_key=p.get("api_key", ""), timeout=timeout)
            models = [m.get("id", "") for m in r.get("data", [])][:30]
            return {"ok": True, "latency_ms": int((time.time() - t0) * 1000), "models": models}
        except Exception as e:
            msg = str(e)
            if "Connection refused" in msg or "Errno 111" in msg or "WinError 10061" in msg:
                msg = "连不上这个地址：本地模型请先启动 Ollama（运行 ollama serve 或打开 Ollama 程序）再测；云端模型请检查地址是否填对"
            elif "401" in msg or "Unauthorized" in msg:
                msg = "接口拒绝了请求（401）：API Key 不对或没开通该模型，请核对 Key"
            elif "timed out" in msg or "timeout" in msg.lower():
                msg = "连接超时：网络不通或服务未响应，稍后再试"
            return {"ok": False, "latency_ms": int((time.time() - t0) * 1000), "error": msg[:200]}

    def _agent_chat(self, p, messages, context, timeout):
        url = (p.get("base_url") or "").strip()
        ctx = context or {}
        kb_hits = ctx.get("kb_hits", [])
        context_text = "\n\n".join(f"【{h.get('doc','')} 第{h.get('idx',0)+1}段】{h.get('text','')}" for h in kb_hits)
        payload = {"question": ctx.get("raw_message", ""), "context": context_text,
                   "company": ctx.get("company", ""), "company_id": ctx.get("company_id", ""),
                   "lang": ctx.get("lang", "zh"),
                   "message": ctx.get("raw_message", ""), "session_id": ctx.get("session_id", ""),
                   "messages": messages, "kb_context": kb_hits, "sources": kb_hits,
                   "model": p.get("model", "")}
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if p.get("api_key"):
            req.add_header("Authorization", "Bearer " + p["api_key"])
        for hk, hv in (p.get("headers") or {}).items():
            req.add_header(hk, hv)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "ignore")
        try:
            obj = json.loads(raw)
            text = obj.get("reply") or obj.get("text") or obj.get("content") or obj.get("output") or obj.get("answer") or ""
            if not text and obj.get("choices"):
                text = obj["choices"][0]["message"]["content"]
        except Exception:
            text = raw.strip()
        if not text:
            raise ProviderError("智能体端点未返回回复文本")
        usage = {}
        try:
            usage = json.loads(raw).get("usage") or {}
        except Exception:
            pass
        return text, usage

    def chat(self, providers, messages, temperature=0.3, max_tokens=800, timeout=90, context=None):
        """按 providers 顺序尝试，失败自动跨提供方切换。返回 (text, provider, usage) 或 (None, None, errors)。"""
        errors = []
        for p in providers:
            if not self.usable(p):
                continue
            base = (p.get("base_url") or "").rstrip("/")
            payload = {"model": p.get("model", ""), "messages": messages,
                       "temperature": temperature, "max_tokens": max_tokens}
            t0 = time.time()
            try:
                if p.get("type") == "agent-webhook":
                    text, usage = self._agent_chat(p, messages, context, timeout)
                else:
                    r = _request(base + "/chat/completions", payload, p.get("api_key", ""), timeout=timeout)
                    text = r["choices"][0]["message"]["content"]
                    usage = r.get("usage") or {}
                latency = int((time.time() - t0) * 1000)
                self._record(p["id"], p.get("model", ""), usage.get("prompt_tokens", 0),
                             usage.get("completion_tokens", 0), True, latency)
                return text, p, {"prompt_tokens": usage.get("prompt_tokens", 0),
                                 "completion_tokens": usage.get("completion_tokens", 0),
                                 "latency_ms": latency}
            except Exception as e:
                latency = int((time.time() - t0) * 1000)
                self._record(p["id"], p.get("model", ""), 0, 0, False, latency, str(e))
                errors.append(f"{p.get('name', p['id'])}: {e}")
        return None, None, errors

    def embed(self, provider, text, model, timeout=60):
        base = (provider.get("base_url") or "").rstrip("/")
        r = _request(base + "/embeddings", {"model": model, "input": text},
                     provider.get("api_key", ""), timeout=timeout)
        return r["data"][0]["embedding"]
