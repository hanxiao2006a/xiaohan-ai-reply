# -*- coding: utf-8 -*-
"""晓寒AI回复系统 v1.5.1 —— 主程序（Agent智能体只生成待粘贴结果，不直接参与客户回复）。
启动：python3 app.py [--port 8765] [--host 127.0.0.1]
管理后台：http://127.0.0.1:8765/
对外接口：POST /api/chat（详见 docs/接口文档.md）
纯标准库；PDF 解析可选 pypdf（requirements.txt）。"""
import argparse, base64, copy, hashlib, hmac, json, os, re, secrets, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote as _quote

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from kb import KnowledgeBase, CompanyManager, extract_text, parse_faq_file
import ocr as ocr_mod
from providers import Gateway, PRESETS
from connectors.wechat_kf import WeChatKFConnector
from connectors.webhook import WebhookConnector
from mcp_tools import MCPTools, handle_jsonrpc, TOOLS as MCP_TOOL_DEFS
from mcp_client import run_configured_tools
from dict_engine import DictEngine
import urllib.request as _urlreq

APP_VERSION = "1.5.1"
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(BASE, "data")
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_PATH = os.path.join(DATA_DIR, "logs.jsonl")

DEFAULT_CONFIG = {
    "providers": copy.deepcopy(PRESETS),
    "fallback_order": ["local", "deepseek", "qwen", "glm", "kimi", "doubao", "ernie", "hunyuan", "minimax", "openai"],
    "agent": {"brain_mode": False, "current_agent_id": "", "auto_send_default": False, "auto_send_by_company": {}},
    "embedding": {"enabled": False, "provider_id": "openai", "model": "text-embedding-3-small"},
    "persona": {
        "name": "晓寒客服",
        "style": "友好、简洁、专业。用中文回答。只根据提供的知识库资料回答；资料里没有的就如实说不清楚，并建议转人工。不要编造价格、功能或承诺。",
    },
    "welcome": "您好，我是晓寒AI客服，请问有什么可以帮您？",
    "handoff_text": "这个问题我暂时没有把握，已为您转人工客服，请稍等。您也可以补充更多信息，我再帮您查。",
    "offline_text": "您好，现在是非工作时间，智能客服先为您记录问题，人工客服上班后会第一时间回复。您也可以先描述问题，我先帮您查资料。",
    "work_hours": {"enabled": False, "start": "09:00", "end": "21:00"},
    "sensitive_words": ["内部价", "保证赚钱", "稳赚"],
    "kb_min_score": 2.0,
    "temperature": 0.3,
    "show_sources": True,
    "handoff_notify_url": "",
    "api_keys": [],
    "events": {"webhook_url": "", "new_message": True, "handoff_needed": True, "reply_sent": True, "agent_paste_ready": True},
    "mcp_tools": [],
    "employee_kb_edit": False,
    "language": {"reply_language": "zh-first", "cross_lang": True},
    "dict": {"enabled": True, "lookup_reply": True, "term_align": True},
    "ocr": {"engine": "local", "baidu_api_key": "", "baidu_secret_key": "", "tencent_secret_id": "", "tencent_secret_key": ""},
    "persona_en": {"name": "Xiaohan Support", "style": "Friendly, concise, professional. Answer in English. Base answers only on the provided knowledge base; if it does not cover the question, say so and suggest human support. Never invent prices, features or promises."},
    "handoff_text_en": "I'm not fully sure about this one, so I've transferred you to a human agent. Please wait a moment, or add more details and I'll check again.",
    "welcome_en": "Hello, I'm the Xiaohan AI assistant. How can I help you?",
    "connectors": {
        "wechat-kf": {"enabled": False, "corpid": "", "secret": "", "token": "", "encoding_aes_key": "", "open_kfid": "", "api_base": "https://qyapi.weixin.qq.com"},
        "webhook": {"enabled": True, "token": "", "reply_url": ""},
    },
}

def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
            merged = copy.deepcopy(DEFAULT_CONFIG)
            merged.update(cfg)
            # 注册表新增的预置提供方自动补入（保留用户已填的 Key 与修改）
            have = {p["id"] for p in merged.get("providers", [])}
            preset_by_id = {p["id"]: p for p in PRESETS}
            for p in merged.get("providers", []):
                preset = preset_by_id.get(p.get("id"))
                if preset:
                    p.setdefault("kind", preset.get("kind", "model"))
                    p.setdefault("type", preset.get("type", "openai"))
                    p.setdefault("models", preset.get("models", []))
                    p.setdefault("key_url", preset.get("key_url", ""))
                    p.setdefault("need_key", preset.get("need_key", True))
                    if preset.get("kind") == "agent":
                        p["kind"] = "agent"
            for preset in PRESETS:
                if preset["id"] not in have:
                    merged["providers"].append(copy.deepcopy(preset))
            agent_cfg = merged.get("agent") or {}
            merged["agent"] = {"brain_mode": bool(agent_cfg.get("brain_mode", False)),
                               "current_agent_id": agent_cfg.get("current_agent_id", "")}
            return merged
        except Exception:
            pass
    return copy.deepcopy(DEFAULT_CONFIG)

def save_config(cfg):
    json.dump(cfg, open(CONFIG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except Exception:
        pass

CFG = load_config()
COMPANIES = CompanyManager(DATA_DIR)
KB = COMPANIES.kb("default")  # 默认公司知识库（兼容旧引用）
GW = Gateway(DATA_DIR)
DICT = DictEngine(DATA_DIR)

def resolve_company(company_id=None, channel=""):
    """公司上下文解析：显式参数 > 连接器绑定 > 默认公司。"""
    if company_id:
        return COMPANIES.resolve(company_id)
    ccfg = CFG.get("connectors", {}).get(channel, {})
    if ccfg.get("company_id"):
        return COMPANIES.resolve(ccfg["company_id"])
    return COMPANIES.resolve("default")

def user_companies(user):
    """用户可访问的公司 id 列表；管理员=None 表示全部。"""
    if not user:
        return []
    if user.get("role") == "admin":
        return None
    return user.get("companies") or []

def user_can_company(user, cid):
    allowed = user_companies(user)
    return allowed is None or cid in allowed
LOCK = threading.Lock()

def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")

def is_agent_provider(p):
    return p.get("kind") == "agent" or p.get("type") in ("agent", "agent-webhook")

def agent_providers():
    return [p for p in CFG["providers"] if is_agent_provider(p)]

def agent_provider_by_id(agent_id):
    return next((p for p in agent_providers() if p["id"] == agent_id), None)

def current_agent():
    aid = (CFG.get("agent") or {}).get("current_agent_id", "")
    return agent_provider_by_id(aid)

def model_providers():
    """自动回复只允许大模型提供方；Agent 智能体永不进入客户自动回复链。"""
    by_id = {p["id"]: p for p in CFG["providers"]}
    models = [by_id[i] for i in CFG.get("fallback_order", []) if i in by_id and not is_agent_provider(by_id[i])]
    models += [p for p in CFG["providers"] if not is_agent_provider(p) and p not in models]
    return models

def ordered_providers():
    """兼容旧调用名：只返回可参与自动回复的大模型链。"""
    return model_providers()

def effective_provider():
    """当前实际生成方式：智能体生成待粘贴，或大模型自动回复。

    智能体模式下当前智能体不可用时才回退大模型自动回复；大模型模式下
    即使全部大模型不可用，也不会把智能体结果直接发给客户。
    """
    cur = current_agent()
    if (CFG.get("agent") or {}).get("brain_mode") and cur and GW.usable(cur):
        return cur
    return next((p for p in model_providers() if GW.usable(p)), None)

def agent_auto_send(company_id=None):
    """智能体自动外发开关：默认关；可设全局默认，也可按公司独立覆盖。"""
    agent_cfg = CFG.get("agent") or {}
    cid = COMPANIES.resolve(company_id or "default")
    by_company = agent_cfg.get("auto_send_by_company") or {}
    if cid in by_company:
        return bool(by_company[cid])
    return bool(agent_cfg.get("auto_send_default", False))

def agent_auto_send_map():
    return {c["id"]: agent_auto_send(c["id"]) for c in COMPANIES.companies}

def set_agent_auto_send(enabled, company_id=None):
    agent_cfg = CFG.setdefault("agent", {})
    if company_id:
        cid = COMPANIES.resolve(company_id)
        agent_cfg.setdefault("auto_send_by_company", {})[cid] = bool(enabled)
        save_config(CFG)
        return cid, agent_auto_send(cid)
    agent_cfg["auto_send_default"] = bool(enabled)
    save_config(CFG)
    return "", bool(enabled)

def agent_status(company_id=None):
    cur = current_agent()
    brain_mode = bool((CFG.get("agent") or {}).get("brain_mode", False))
    eff = effective_provider()
    cid = COMPANIES.resolve(company_id or "default")
    auto_send = agent_auto_send(cid)
    return {"brain": "agent" if brain_mode else "model",
            "generation_mode": "agent_paste" if brain_mode else "model_auto_reply",
            "agent_delivery": "auto_send" if auto_send else "paste",
            "agent_auto_reply": auto_send,
            "auto_send": auto_send,
            "auto_send_default": bool((CFG.get("agent") or {}).get("auto_send_default", False)),
            "auto_send_by_company": agent_auto_send_map(),
            "auto_send_company_id": cid,
            "effective_brain": ({"kind": "agent" if is_agent_provider(eff) else "model",
                                 "id": eff["id"], "name": eff.get("name", eff["id"]),
                                 "model": eff.get("model", ""),
                                 "delivery": ("auto_send" if auto_send else "paste") if is_agent_provider(eff) else "auto_reply",
                                 "auto_reply": auto_send if is_agent_provider(eff) else True} if eff else None),
            "brain_mode": brain_mode,
            "current_agent_id": cur["id"] if cur else "",
            "current_agent": ({"id": cur["id"], "name": cur.get("name", cur["id"]),
                               "model": cur.get("model", ""), "type": cur.get("type", "agent"),
                               "usable": GW.usable(cur), "delivery": "auto_send" if auto_send else "paste",
                               "auto_reply": auto_send} if cur else None),
            "agents": [{"id": p["id"], "name": p.get("name", p["id"]), "model": p.get("model", ""),
                        "type": p.get("type", "agent"), "enabled": bool(p.get("enabled", True)),
                        "usable": GW.usable(p), "is_current": bool(cur and p["id"] == cur["id"]),
                        "delivery": "auto_send" if auto_send else "paste", "auto_reply": auto_send}
                       for p in agent_providers()]}

def brain_label(company_id=None):
    eff = effective_provider()
    if not eff:
        return "知识库模式（无可用大模型；智能体可手动调用生成）"
    if is_agent_provider(eff):
        mode = "自动外发" if agent_auto_send(company_id) else "待粘贴"
        return f"智能体生成（{mode}）：{eff.get('name', eff['id'])}"
    return f"大模型自动回复：{eff.get('name', eff['id'])}"

def brain_block(company_id=None):
    cur = current_agent()
    eff = effective_provider()
    brain_mode = bool((CFG.get("agent") or {}).get("brain_mode", False))
    auto_send = agent_auto_send(company_id)
    return {"agent_id": cur["id"] if cur else "",
            "agent_name": (cur.get("name", cur["id"]) if cur else (eff.get("name", "") if eff else "")),
            "brain_mode": brain_mode,
            "generation_mode": "agent_paste" if brain_mode else "model_auto_reply",
            "agent_delivery": "auto_send" if auto_send else "paste", "agent_auto_reply": auto_send,
            "auto_send": auto_send, "auto_send_by_company": agent_auto_send_map(),
            "effective_kind": ("agent" if is_agent_provider(eff) else "model") if eff else "",
            "label": brain_label(company_id)}

def mp_agents_payload(company_id=None):
    cur = current_agent()
    cid = COMPANIES.resolve(company_id or "default")
    auto_send = agent_auto_send(cid)
    items = []
    for p in CFG["providers"]:
        conn = GW.conn_state(p)
        is_agent = is_agent_provider(p)
        items.append({"id": p["id"], "name": p.get("name", p["id"]),
                      "kind": "agent" if is_agent else "model",
                      "desc": p.get("note", ""), "model": p.get("model", ""),
                      "configured": GW.usable(p), "connected": conn["connected"],
                      "latency_ms": conn["latency_ms"], "error": conn["error"],
                      "delivery": ("auto_send" if auto_send else "paste") if is_agent else "auto_reply",
                      "auto_reply": auto_send if is_agent else True})
    return {"ok": True, "server_version": APP_VERSION,
            "current_agent": cur["id"] if cur else "",
            "current_agent_detail": ({"id": cur["id"], "name": cur.get("name", cur["id"]),
                                      "model": cur.get("model", ""), "delivery": "auto_send" if auto_send else "paste",
                                      "auto_reply": auto_send} if cur else None),
            "brain_mode": bool((CFG.get("agent") or {}).get("brain_mode", False)),
            "generation_mode": "agent_paste" if (CFG.get("agent") or {}).get("brain_mode") else "model_auto_reply",
            "agent_delivery": "auto_send" if auto_send else "paste", "agent_auto_reply": auto_send,
            "auto_send": auto_send, "auto_send_company_id": cid,
            "auto_send_default": bool((CFG.get("agent") or {}).get("auto_send_default", False)),
            "auto_send_by_company": agent_auto_send_map(),
            "brain_label": brain_label(cid), "agents": items}

def embed_fn(text):
    emb = CFG.get("embedding", {})
    if not emb.get("enabled"):
        return None
    by_id = {p["id"]: p for p in CFG["providers"]}
    p = by_id.get(emb.get("provider_id", ""))
    if not p or not GW.usable(p):
        return None
    return GW.embed(p, text, emb.get("model", "text-embedding-3-small"))

def in_work_hours():
    wh = CFG.get("work_hours", {})
    if not wh.get("enabled"):
        return True
    cur = time.strftime("%H:%M")
    return wh.get("start", "00:00") <= cur <= wh.get("end", "23:59")

def sensitive_hit(text):
    for w in CFG.get("sensitive_words", []):
        if w and w in text:
            return w
    return None

def log_chat(entry):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

# ---------------- Agent 智能体待粘贴队列 ----------------
PASTE_PATH = os.path.join(DATA_DIR, "paste_queue.json")
PASTE_STATUS_LABELS = {"pending": "待粘贴", "done": "已粘贴", "ignored": "已忽略", "sent": "已自动外发"}

def load_paste_items():
    if os.path.exists(PASTE_PATH):
        try:
            items = json.load(open(PASTE_PATH, encoding="utf-8"))
            return items if isinstance(items, list) else []
        except Exception:
            return []
    return []

def save_paste_items(items):
    json.dump(items[-1000:], open(PASTE_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

def _company_name(company_id):
    cid = COMPANIES.resolve(company_id or "default")
    for c in COMPANIES.companies:
        if c.get("id") == cid:
            return c.get("name", cid)
    return cid

def _shop_name(company_id, shop=""):
    return (shop or "").strip() or _company_name(company_id)

def _paste_sources(sources):
    out = []
    for s in sources or []:
        if not isinstance(s, dict):
            continue
        out.append({"doc": s.get("doc", ""), "idx": s.get("idx", 0),
                    "text": (s.get("text", "") or "")[:500], "score": s.get("score", 0),
                    "folder_id": s.get("folder_id", "")})
    return out[:8]

def paste_view(item):
    if not item:
        return None
    cid = item.get("company_id", "default")
    status = item.get("status", "pending")
    result = item.get("result", "") or item.get("agent_result", "") or ""
    return {"id": item.get("id", ""), "time": item.get("time", ""), "created_at": item.get("created_at", item.get("time", "")),
            "company_id": cid, "company_name": item.get("company_name") or _company_name(cid),
            "shop": item.get("shop") or _shop_name(cid), "platform": item.get("platform") or item.get("channel", ""),
            "channel": item.get("channel", ""), "session": item.get("session", ""),
            "question": item.get("question", ""), "result": result, "agent_result": result,
            "copy_text": result, "agent_id": item.get("agent_id", ""), "agent_name": item.get("agent_name", ""),
            "agent_model": item.get("agent_model", ""), "source_type": item.get("source_type", "agent"),
            "source_label": item.get("source_label", ""), "sources": item.get("sources", []),
            "context_note": item.get("context_note", ""), "status": status,
            "status_label": PASTE_STATUS_LABELS.get(status, status), "assignee": item.get("assignee", ""),
            "created_by": item.get("created_by", ""), "handled_by": item.get("handled_by", ""),
            "handled_at": item.get("handled_at", ""), "handoff_id": item.get("handoff_id", ""),
            "sent_at": item.get("sent_at", ""), "send_via": item.get("send_via", item.get("channel", "")),
            "send_result": item.get("send_result", None), "send_error": item.get("send_error", ""),
            "delivery": "agent_auto_send" if item.get("auto_sent") else "manual_paste",
            "auto_sent": bool(item.get("auto_sent"))}

def create_paste_item(question, result, company_id="default", shop="", platform="", channel="",
                      session_id="", agent=None, source_type="agent", source_label="",
                      sources=None, context_note="", handoff_id="", assignee="", created_by="system",
                      auto_sent=False, send_result=None):
    cid = COMPANIES.resolve(company_id or "default")
    agent = agent or {}
    sent = bool(auto_sent)
    item = {"id": f"p{int(time.time()*1000)}", "time": now(), "created_at": now(),
            "company_id": cid, "company_name": _company_name(cid),
            "shop": _shop_name(cid, shop), "platform": (platform or channel or "").strip(),
            "channel": channel or platform or "", "session": session_id or "",
            "question": (question or "").strip(), "result": (result or "").strip(),
            "agent_id": agent.get("id", "") if isinstance(agent, dict) else "",
            "agent_name": agent.get("name", "") if isinstance(agent, dict) else "",
            "agent_model": agent.get("model", "") if isinstance(agent, dict) else "",
            "source_type": source_type or "agent", "source_label": source_label or "",
            "sources": _paste_sources(sources), "context_note": context_note or "",
            "status": "sent" if sent else "pending", "assignee": assignee or "",
            "created_by": created_by or "system",
            "handled_by": "system" if sent else "", "handled_at": now() if sent else "",
            "handoff_id": handoff_id or "",
            "sent_at": now() if sent else "", "send_via": channel or platform or "",
            "send_result": send_result, "send_error": "",
            "delivery": "agent_auto_send" if sent else "manual_paste", "auto_sent": sent}
    with LOCK:
        items = load_paste_items()
        items.append(item)
        save_paste_items(items)
    return item

def paste_counts(items=None):
    items = load_paste_items() if items is None else items
    return {"pending": sum(1 for i in items if i.get("status", "pending") == "pending"),
            "done": sum(1 for i in items if i.get("status") == "done"),
            "ignored": sum(1 for i in items if i.get("status") == "ignored"),
            "sent": sum(1 for i in items if i.get("status") == "sent"),
            "total": len(items)}

def _paste_visible_items(user, company_id="", shop="", platform="", status="pending"):
    items = load_paste_items()
    allowed = user_companies(user) if user else None
    if allowed is not None:
        items = [i for i in items if i.get("company_id", "default") in allowed]
    if company_id:
        cid = COMPANIES.resolve(company_id)
        items = [i for i in items if i.get("company_id", "default") == cid]
    if shop:
        needle = shop.strip().lower()
        items = [i for i in items if needle in (i.get("shop", "") or "").lower()
                 or needle in (i.get("company_name", "") or "").lower()]
    if platform:
        items = [i for i in items if (i.get("platform") or i.get("channel", "")) == platform]
    if status and status != "all":
        items = [i for i in items if i.get("status", "pending") == status]
    return items

def update_paste_status(paste_id, status, user):
    if status not in ("done", "ignored"):
        return None, "状态只能是 done（已粘贴）或 ignored（已忽略）"
    with LOCK:
        items = load_paste_items()
        target = next((i for i in items if i.get("id") == paste_id), None)
        if not target:
            return None, "未找到该待粘贴项"
        if user and not user_can_company(user, target.get("company_id", "default")):
            return None, "该待粘贴项属于未分配给你的公司"
        old = target.get("status", "pending")
        if old != status:
            if old != "pending":
                return None, f"该项已是「{PASTE_STATUS_LABELS.get(old, old)}」，不能再变更"
            target["status"] = status
            target["handled_by"] = user["username"] if user else ""
            target["handled_at"] = now()
            save_paste_items(items)
            # 已粘贴意味着员工已在对应店铺后台人工发送；关联转人工同步结单，但不调用任何连接器。
            if status == "done" and target.get("handoff_id"):
                handoffs = load_handoffs()
                for h in handoffs:
                    if h.get("id") == target["handoff_id"] and h.get("status") == "pending":
                        h["status"] = "done"
                        h["handled_at"] = target["handled_at"]
                        h["handled_via"] = "paste"
                        h["paste_id"] = target["id"]
                        if not h.get("assignee"):
                            h["assignee"] = target["handled_by"]
                        save_handoffs(handoffs)
                        break
    return target, ""

def _paste_item_by_id(paste_id):
    return next((i for i in load_paste_items() if i.get("id") == paste_id), None)

def mark_agent_send_result(paste_id, send_result):
    """连接器实际发送后回填发送记录；发送失败则自动回落为待粘贴，避免结果丢失。"""
    if not paste_id or not isinstance(send_result, dict):
        return None
    with LOCK:
        items = load_paste_items()
        target = next((i for i in items if i.get("id") == paste_id), None)
        if not target:
            return None
        # 待粘贴项的连接器发送结果只是等待语发送结果，不能把智能体原文误标为已外发。
        if not target.get("auto_sent") and target.get("status") != "sent" and target.get("delivery") != "agent_auto_send":
            return target
        target["send_result"] = send_result
        if send_result.get("ok"):
            target["status"] = "sent"
            target["auto_sent"] = True
            target["delivery"] = "agent_auto_send"
            target["sent_at"] = target.get("sent_at") or now()
            target["send_error"] = ""
        else:
            target["status"] = "pending"
            target["auto_sent"] = False
            target["delivery"] = "manual_paste"
            target["send_error"] = str(send_result.get("error") or send_result.get("result") or "连接器发送失败")[:300]
            target["handled_by"] = ""
            target["handled_at"] = ""
            if not target.get("handoff_id"):
                h = enqueue_handoff(target.get("session", ""), target.get("channel", ""),
                                    target.get("question", ""), "agent-paste", target.get("company_id", "default"))
                target["handoff_id"] = h.get("id", "")
                target["assignee"] = h.get("assignee", "")
        save_paste_items(items)
        return target


def _extract_answer(chunk, query):
    """知识库模式：从片段里挑与问题最相关的句子组织答案。"""
    from kb import tokenize
    parts = [p.strip() for p in re.split(r"(?<=[。！？\n])", chunk) if p.strip()]
    if len(parts) <= 2:
        return chunk.strip()
    qt = set(tokenize(query))
    scored = []
    for i, p in enumerate(parts):
        pt = set(tokenize(p))
        scored.append((len(qt & pt), i, p))
    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = sorted(scored[:3], key=lambda x: x[1])
    picked = [p for s, i, p in picked if s > 0] or [parts[0]]
    return "".join(picked)

EN_ZH = {"download": "下载", "install": "安装", "price": "价格 多少钱", "cost": "价格 多少钱", "free": "免费",
         "refund": "退款", "return": "退货 退款", "shipping": "发货 物流 快递", "delivery": "发货 物流",
         "order": "订单", "account": "账号 账户", "password": "密码", "login": "登录", "register": "注册",
         "contact": "联系 作者", "support": "客服 联系", "android": "安卓", "iphone": "苹果 iPhone", "ios": "苹果",
         "update": "更新 升级", "upgrade": "升级 更新", "backup": "备份", "progress": "进度", "sound": "声音 发音",
         "voice": "发音 声音", "game": "游戏", "games": "游戏", "word": "单词", "words": "单词", "vocabulary": "单词 词库",
         "dictionary": "词典", "app": "应用 软件", "phone": "手机", "computer": "电脑", "windows": "Windows 电脑",
         "mac": "Mac 苹果电脑", "harmonyos": "鸿蒙", "huawei": "华为 鸿蒙", "wechat": "微信 小程序", "mini": "小程序",
         "broken": "损坏", "error": "错误 损坏", "fail": "失败", "problem": "问题", "help": "帮助", "how": "",
         "warranty": "保修", "invoice": "发票", "payment": "付款 支付", "pay": "付款", "coupon": "优惠券",
         "size": "尺寸 大小", "color": "颜色", "stock": "库存 有货", "available": "有货 可用"}

def detect_language(msg):
    """中文优先：明确英文才判 en，混合/不明判 zh。"""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", msg))
    latin = len(re.findall(r"[A-Za-z]", msg))
    if latin >= 4 and cjk == 0:
        return "en"
    if latin >= 10 and cjk <= 2 and latin / max(1, latin + cjk) > 0.8:
        return "en"
    return "zh"

def reply_language(msg):
    mode = CFG.get("language", {}).get("reply_language", "zh-first")
    if mode == "zh":
        return "zh"
    if mode == "en":
        return "en"
    return detect_language(msg)  # zh-first / auto 均以中文为兜底

def expand_query(msg, lang, company_id=""):
    if lang != "en" or not CFG.get("language", {}).get("cross_lang", True):
        return msg
    extra = []
    for w in re.findall(r"[a-z]+", msg.lower()):
        if w in EN_ZH and EN_ZH[w]:
            extra.append(EN_ZH[w])
    out = msg + " " + " ".join(extra) if extra else msg
    # 晓寒词典术语对齐：英文术语 -> 中文，提高中文知识库检索命中（公司术语优先）
    dc = CFG.get("dict", {})
    if dc.get("enabled", True) and dc.get("term_align", True) and DICT.loaded:
        out = DICT.expand_en_query(out, company_id)
    return out

# ---------------- 回复引擎 ----------------
def reply(message, session_id="default", channel="web", company_id=None, folder_id=None, include_subtree=True, record=True,
          shop="", platform="", context_note="", force_agent_id="", agent_only=False, created_by="system"):
    """company_id：公司上下文（None 时按连接器绑定/默认公司解析）；folder_id：检索范围（None=全公司，''=未分类，id=该文件夹）。

    Agent 智能体双模式：公司自动外发开关关闭时，智能体结果只进待粘贴队列，
    reply 字段只放给客户看的等待语；开启时智能体结果才作为 reply 交连接器外发，
    并在 _finish 中留下发送记录。大模型/FAQ/词典/知识库自动回复不受此开关影响。
    """
    t0 = time.time()
    cid = resolve_company(company_id, channel)
    kb = COMPANIES.kb(cid)
    folder_ids = kb.scope_folder_ids(folder_id, include_subtree)
    result = {"reply": "", "customer_reply": "", "agent_result": "", "suggestion": "",
              "sources": [], "model_used": None, "provider": None, "provider_id": None,
              "agent": None, "agent_name": "", "source_label": "",
              "faq_hit": False, "handoff": False, "mode": "", "latency_ms": 0, "usage": None, "language": "zh",
              "company_id": cid, "shop": _shop_name(cid, shop), "platform": platform or channel,
              "paste_required": False, "paste_item_id": "", "paste_status": "",
              "agent_auto_send": agent_auto_send(cid), "auto_sent": False, "delivery": "auto_reply",
              "send_record_id": ""}
    msg = (message or "").strip()
    lang = reply_language(msg) if msg else "zh"
    result["language"] = lang
    if not msg:
        result["reply"] = CFG["welcome_en"] if lang == "en" else CFG["welcome"]
        result["mode"] = "welcome"
        return _stamp_source(result)

    if any(k in msg for k in ["转人工", "人工客服", "真人客服", "找人工", "人工服务"]):
        result["reply"] = "Sure, transferring you to a human agent now." if lang == "en" else "好的，正在为您转接人工客服，请稍等。"
        result["handoff"] = True; result["mode"] = "user-request"
        (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
        return result

    hit = sensitive_hit(msg)
    if hit:
        result["reply"] = "您的问题涉及需要人工确认的内容，已为您转人工客服，请稍等。"
        result["handoff"] = True; result["mode"] = "sensitive"
        (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
        return result

    # 0) 晓寒词典查词意图（中英双向，词典全局共享、公司术语优先）：命中直接按词典作答
    dc = CFG.get("dict", {})
    if not agent_only and dc.get("enabled", True) and dc.get("lookup_reply", True) and DICT.loaded:
        det = DICT.detect_lookup(msg)
        if det:
            q, direction = det
            dhit = DICT.lookup_zh(q, cid) if direction == "zh2en" else DICT.lookup_en(q)
            if dhit:
                dhit["direction"] = direction
                result["reply"] = DICT.format_lookup_reply(dhit, lang)
                result["mode"] = "dict"
                result["sources"] = [{"doc": "晓寒词典", "idx": 0,
                                      "text": dhit.get("word") or dhit.get("term") or q, "score": 1.0}]
                (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
                return result

    # 1) FAQ 精确层（仅本公司、当前检索范围；英文先按原问句匹配，未中再用扩展词）
    faq, score, faq_exact = kb.faq_match(msg, folder_ids)
    if not faq and lang == "en":
        faq, score, faq_exact = kb.faq_match(expand_query(msg, lang, cid), folder_ids)

    # 2) 知识库检索（仅本公司、当前检索范围；用于与弱 FAQ 命中仲裁）
    qv = None
    try:
        qv = embed_fn(msg)
    except Exception:
        qv = None
    hits = kb.search(expand_query(msg, lang, cid), top_k=4, query_vector=qv, folder_ids=folder_ids)
    strong = [h for h in hits if h["score"] >= CFG.get("kb_min_score", 2.0)] if not qv else hits
    context = strong if strong else hits[:2]

    # 仲裁：FAQ 强命中（问句本身）直接答；弱命中（仅关键词）时若知识库有强命中则以知识库为准
    kb_strong = bool(strong) and (qv is not None or strong[0]["score"] >= 6.0)
    if not agent_only and faq and (faq_exact or score >= 0.85 or not kb_strong):
        result["reply"] = faq.get("a_en") if (lang == "en" and faq.get("a_en")) else faq["a"]
        result["faq_hit"] = True; result["mode"] = "faq"
        result["sources"] = [{"doc": "FAQ", "idx": 0, "text": faq["q"], "score": round(score, 3)}]
        (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
        return result

    # 3) 生成环节：大模型自动回复；Agent智能体按公司开关分流（待粘贴 / 自动外发）
    ctx_text = ""
    if context:
        ctx_text = "\n\n".join(f"【资料{i+1}｜{h['doc']} 第{h['idx']+1}段】{h['text']}" for i, h in enumerate(context))
    persona = CFG.get("persona_en") if lang == "en" else CFG["persona"]
    if lang == "en":
        base_sys_prompt = (f"You are {persona['name']}. {persona['style']}\n"
                           "Requirements: 1) Answer in English, based on the materials below (they may be in Chinese; translate faithfully), citing [source number] at sentence ends; "
                           "2) If materials do not cover it, say so and suggest human support; 3) Never invent facts.")
    else:
        base_sys_prompt = (f"你是{persona['name']}。{persona['style']}\n"
                           "回答要求：1) 优先依据下面资料回答，并在句末用[资料编号]标注来源；"
                           "2) 资料不足以回答时，明确说资料里没有，并建议转人工；3) 不要编造。")
    if dc.get("enabled", True) and dc.get("term_align", True) and DICT.loaded:
        tblock = DICT.terminology_block(msg, ctx_text, company_id=cid)
        if tblock:
            base_sys_prompt += "\n" + tblock
    user_prompt = (f"资料：\n{ctx_text}\n\n客户问题：{msg}" if ctx_text else f"（知识库未检索到相关资料）\n\n客户问题：{msg}")
    if context_note:
        user_prompt = f"背景补充：{context_note}\n\n" + user_prompt
    tool_results = run_configured_tools(CFG.get("mcp_tools", []), msg)
    if tool_results:
        tool_text = "\n\n".join(f"【工具·{n}】{t}" for n, t in tool_results)
        user_prompt = f"工具查询结果：\n{tool_text}\n\n" + user_prompt
    gw_context = {"raw_message": msg, "session_id": session_id, "kb_hits": context,
                  "company_id": cid, "company": _mp_company_names().get(cid, cid),
                  "shop": result["shop"], "platform": result["platform"],
                  "context_note": context_note, "lang": lang}

    def _agent_sys_prompt(auto_send):
        if lang == "en":
            delivery_note = ("Your result will be sent to the customer through the shop connector. "
                             "Write only the final customer-facing reply; do not mention tools or internal process."
                             if auto_send else
                             "Your result is only a draft for staff to copy and paste into the shop backend. "
                             "Write only the draft text staff can paste; do not claim it has been sent.")
        else:
            delivery_note = ("你的生成结果会经店铺连接器发送给客户。只输出可直接发送给客户的最终回复，不要提工具、系统或内部流程。"
                             if auto_send else
                             "你的生成结果只是给员工复制粘贴到对应店铺后台的草稿。只输出员工可直接粘贴的文本，不要声称已经发送，也不要写内部说明。")
        return base_sys_prompt + "\n智能体交付要求：" + delivery_note

    forced_agent = agent_provider_by_id(force_agent_id) if force_agent_id else None
    brain_agent = current_agent() if (CFG.get("agent") or {}).get("brain_mode") else None
    agent_to_call = forced_agent or brain_agent
    if agent_only and not agent_to_call:
        result["reply"] = CFG["handoff_text"] if lang != "en" else CFG.get("handoff_text_en", CFG["handoff_text"])
        result["handoff"] = True; result["mode"] = "agent-error"; result["delivery"] = "handoff"
        result["agent_error"] = "未找到可调用的智能体，请先在 Agent智能体 页设置当前智能体"
        (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
        return result
    if agent_to_call:
        if GW.usable(agent_to_call):
            auto_send = agent_auto_send(cid)
            text, provider, usage = GW.chat([agent_to_call], [
                {"role": "system", "content": _agent_sys_prompt(auto_send)},
                {"role": "user", "content": user_prompt},
            ], temperature=CFG.get("temperature", 0.3), context=gw_context)
            if text:
                if sensitive_hit(text):
                    result["reply"] = "已为您转人工客服，请稍等。"
                    result["handoff"] = True; result["mode"] = "sensitive"; result["delivery"] = "handoff"
                    result["agent"] = agent_to_call.get("id"); result["agent_name"] = agent_to_call.get("name", "")
                    result["provider"] = agent_to_call.get("name"); result["provider_id"] = agent_to_call.get("id")
                    result["model_used"] = agent_to_call.get("model"); result["usage"] = usage
                    result["sources"] = context
                    (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
                    return result
                result["agent_result"] = text
                result["suggestion"] = text
                result["model_used"] = provider.get("model")
                result["provider"] = provider.get("name")
                result["provider_id"] = provider.get("id")
                result["agent"] = provider.get("id")
                result["agent_name"] = provider.get("name", "")
                result["usage"] = usage
                result["sources"] = context
                result["agent_auto_send"] = auto_send
                if auto_send:
                    result["reply"] = text
                    result["mode"] = "agent-auto+kb" if context else "agent-auto"
                    result["delivery"] = "agent_auto_send"
                    result["auto_sent"] = True
                    result["paste_required"] = False
                    result["handoff"] = False
                else:
                    result["reply"] = ("Thanks for your message. A staff member is handling it for you." if lang == "en"
                                       else "已收到您的问题，客服正在为您处理，请稍等。")
                    result["mode"] = "agent-paste+kb" if context else "agent-paste"
                    result["delivery"] = "paste"
                    result["auto_sent"] = False
                    result["paste_required"] = True
                    result["handoff"] = True
                (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
                return result
            result["agent_error"] = "智能体调用失败或返回为空"
        else:
            result["agent_error"] = "当前智能体未启用或未配置完整"
        if agent_only:
            result["reply"] = CFG["handoff_text"] if lang != "en" else CFG.get("handoff_text_en", CFG["handoff_text"])
            result["handoff"] = True; result["mode"] = "agent-error"; result["delivery"] = "handoff"
            result["agent"] = agent_to_call.get("id"); result["agent_name"] = agent_to_call.get("name", "")
            result["provider"] = agent_to_call.get("name"); result["provider_id"] = agent_to_call.get("id")
            result["model_used"] = agent_to_call.get("model"); result["sources"] = context
            (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
            return result
        # 智能体大脑生成失败：回退大模型自动回复链（智能体结果不会被直接外发）

    providers = model_providers()
    if any(GW.usable(p) for p in providers):
        text, provider, usage = GW.chat(providers, [
            {"role": "system", "content": base_sys_prompt},
            {"role": "user", "content": user_prompt},
        ], temperature=CFG.get("temperature", 0.3), context=gw_context)
        if text:
            if sensitive_hit(text):
                text = "已为您转人工客服，请稍等。"
                result["handoff"] = True
                result["delivery"] = "handoff"
            result["reply"] = text
            result["model_used"] = provider.get("model")
            result["provider"] = provider.get("name")
            result["provider_id"] = provider.get("id")
            result["usage"] = usage
            result["mode"] = "model+kb" if context else "model"
            result["sources"] = context
            if not context:
                result["handoff"] = True
                if result.get("delivery") == "auto_reply":
                    result["delivery"] = "auto_reply"
            (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
            return result
        # 大模型全失败 -> 落入知识库模式

    # 4) 知识库模式（无模型/模型失败）：用检索片段组织答案
    if strong:
        top = strong[0]
        answer = _extract_answer(top["text"], expand_query(msg, lang, cid))
        if len(answer) > 600:
            answer = answer[:600] + "……"
        if lang == "en":
            # 英文兜底：英文框架 + 资料原文 + 晓寒词典关键术语英译
            terms = DICT.terms_in_text(answer, limit=8, company_id=cid) if (dc.get("enabled", True) and DICT.loaded) else []
            gloss = ""
            if terms:
                gloss = "\nKey terms: " + "; ".join(f"{z} = {e}" for z, e in terms)
            answer = ("According to our knowledge base:\n" + answer + gloss +
                      "\n(For a fully translated answer, please enable a language model in the admin console, or contact human support.)")
        result["reply"] = answer
        result["mode"] = "kb-only"
        result["sources"] = strong
        (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
        return result

    # 5) 无把握 -> 转人工
    if lang == "en":
        result["reply"] = CFG.get("handoff_text_en", CFG["handoff_text"])
    else:
        result["reply"] = CFG["offline_text"] if not in_work_hours() else CFG["handoff_text"]
    result["handoff"] = True; result["mode"] = "handoff"; result["delivery"] = "handoff"
    result["sources"] = hits
    (_finish(result, msg, session_id, channel, t0, cid, shop=shop, platform=platform, context_note=context_note, created_by=created_by) if record else _stamp_latency(result, t0))
    return result

USERS_PATH = os.path.join(DATA_DIR, "users.json")
AUDIT_PATH = os.path.join(DATA_DIR, "audit.jsonl")
SESSIONS = {}
MAX_EMPLOYEES = 10

def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000)
    return salt, dk.hex()

def load_users():
    if os.path.exists(USERS_PATH):
        try:
            users = json.load(open(USERS_PATH, encoding="utf-8"))
            for u in users:
                if "companies" not in u:
                    u["companies"] = ["default"] if u.get("role") == "employee" else []
            return users
        except Exception:
            return []
    return []

def save_users(users):
    json.dump(users, open(USERS_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    try:
        os.chmod(USERS_PATH, 0o600)
    except Exception:
        pass

def public_user(u):
    d = {k: u.get(k) for k in ("id", "username", "role", "enabled", "status", "created", "must_change", "last_seen")}
    d["companies"] = u.get("companies") or []
    d["can_export"] = True if u.get("role")=="admin" else bool(u.get("can_export", True))
    d["can_dashboard"] = True if u.get("role")=="admin" else bool(u.get("can_dashboard", True))
    d["export_scope"] = "all" if u.get("role")=="admin" else (u.get("export_scope") or "own")
    return d

def seed_admin():
    users = load_users()
    if users:
        return
    salt, h = hash_pw(os.environ.get("ADMIN_PASSWORD") or "xiaohan2026")
    users.append({"id": "u-admin", "username": "admin", "salt": salt, "pw_hash": h,
                  "role": "admin", "enabled": True, "status": "online",
                  "created": now(), "must_change": True, "last_seen": ""})
    save_users(users)
    print("已创建初始管理员账号：admin / xiaohan2026（首次登录必须改密）")

def audit(user, action, detail=""):
    try:
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": now(), "user": user, "action": action, "detail": str(detail)[:300]},
                               ensure_ascii=False) + "\n")
    except Exception:
        pass

def current_user(handler):
    token = ""
    auth = handler.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
    if not token:
        for part in handler.headers.get("Cookie", "").split(";"):
            part = part.strip()
            if part.startswith("xh_token="):
                token = part[len("xh_token="):]
    sess = SESSIONS.get(token)
    if not sess or sess["exp"] < time.time():
        return None
    for u in load_users():
        if u["id"] == sess["user_id"] and u.get("enabled", True):
            u["last_seen"] = now()
            return u
    return None

def employee_stats():
    items = load_handoffs()
    users = load_users()
    out = []
    for u in users:
        mine = [i for i in items if i.get("assignee") == u["username"]]
        done = [i for i in mine if i["status"] == "done"]
        resp = []
        for i in done:
            try:
                t0 = time.mktime(time.strptime(i["time"], "%Y-%m-%d %H:%M:%S"))
                t1 = time.mktime(time.strptime(i.get("handled_at", i["time"]), "%Y-%m-%d %H:%M:%S"))
                resp.append(max(0, t1 - t0))
            except Exception:
                pass
        out.append({"username": u["username"], "role": u["role"], "status": u.get("status", "offline"),
                    "enabled": u.get("enabled", True), "assigned": len(mine), "handled": len(done),
                    "pending": len(mine) - len(done),
                    "avg_response_s": int(sum(resp) / len(resp)) if resp else 0})
    return out

HANDOFF_PATH = os.path.join(DATA_DIR, "handoffs.json")

def load_handoffs():
    if os.path.exists(HANDOFF_PATH):
        try:
            return json.load(open(HANDOFF_PATH, encoding="utf-8"))
        except Exception:
            return []
    return []

def save_handoffs(items):
    json.dump(items, open(HANDOFF_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

def emit_event(event, data):
    ev = CFG.get("events", {})
    url = ev.get("webhook_url", "")
    if not url or not ev.get(event, True):
        return
    def _send():
        try:
            payload = json.dumps({"event": event, "time": now(), "data": data}).encode("utf-8")
            req = _urlreq.Request(url, data=payload, method="POST")
            req.add_header("Content-Type", "application/json")
            _urlreq.urlopen(req, timeout=8).read()
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()

def api_key_ok(handler):
    keys = [k for k in CFG.get("api_keys", []) if k.get("enabled", True)]
    if not keys:
        return True  # 未配置 Key 时本地开放（仅监听本机时安全）
    given = handler.headers.get("X-API-Key", "") or handler.headers.get("Authorization", "").replace("Bearer ", "")
    return any(given == k.get("key") for k in keys)

def stats():
    logs = []
    if os.path.exists(LOG_PATH):
        for ln in open(LOG_PATH, encoding="utf-8").read().strip().splitlines():
            try:
                logs.append(json.loads(ln))
            except Exception:
                pass
    today = time.strftime("%Y-%m-%d")
    todays = [l for l in logs if (l.get("time") or "").startswith(today)]
    auto = [l for l in todays if not l.get("handoff")]
    lat = [l.get("latency_ms", 0) for l in todays]
    by_day = {}
    for l in logs:
        d = (l.get("time") or "")[:10]
        if d:
            by_day[d] = by_day.get(d, 0) + 1
    days = sorted(by_day)[-7:]
    by_company = {}
    for l in todays:
        c = l.get("company_id", "default")
        by_company[c] = by_company.get(c, 0) + 1
    comp_stats = []
    for c in COMPANIES.list_with_counts():
        comp_stats.append({**c, "today_chats": by_company.get(c["id"], 0),
                           "pending_handoffs": sum(1 for i in load_handoffs()
                                                   if i["status"] == "pending" and i.get("company_id", "default") == c["id"]),
                           "paste_pending": sum(1 for i in load_paste_items()
                                                if i.get("status", "pending") == "pending" and i.get("company_id", "default") == c["id"]),
                           "agent_auto_send": agent_auto_send(c["id"])})
    return {"today_chats": len(todays), "total_chats": len(logs),
            "auto_rate": round(100 * len(auto) / len(todays), 1) if todays else 100.0,
            "handoffs_today": len(todays) - len(auto),
            "pending_handoffs": sum(1 for i in load_handoffs() if i["status"] == "pending"),
            "paste_counts": paste_counts(),
            "paste_pending": paste_counts()["pending"],
            "agent_auto_send_by_company": agent_auto_send_map(),
            "avg_latency_ms": int(sum(lat) / len(lat)) if lat else 0,
            "trend": [{"day": d, "count": by_day[d]} for d in days],
            "usage": GW.usage, "kb": KB.status(), "companies": comp_stats,
            "company_count": len(comp_stats),
            "providers": [{"id": p["id"], "name": p["name"], "usable": GW.usable(p), "model": p.get("model", "")} for p in CFG["providers"]],
            "employees": employee_stats()}



# ---------------- 数据导出 ----------------
import csv as _csv, io as _io, zipfile as _zip
def _csv_bytes(rows):
    buf=_io.StringIO()
    w=_csv.writer(buf)
    for r in rows: w.writerow(["" if c is None else c for c in r])
    return ("\ufeff"+buf.getvalue()).encode("utf-8")
def _xlsx_bytes(rows, sheet="数据"):
    def esc(x): return str("" if x is None else x).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;")
    def col(n):
        s=""
        while n>=0: s=chr(65+n%26)+s; n=n//26-1
        return s
    cells=[]
    for ri,r in enumerate(rows):
        cs=[]
        for ci,v in enumerate(r):
            ref=f"{col(ci)}{ri+1}"
            if isinstance(v,(int,float)) and not isinstance(v,bool):
                cs.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                cs.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{esc(v)}</t></is></c>')
        cells.append(f'<row r="{ri+1}">'+ "".join(cs) +"</row>")
    sheetxml='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+"".join(cells)+"</sheetData></worksheet>"
    wb='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="'+esc(sheet)+'" sheetId="1" r:id="rId1"/></sheets></workbook>'
    rels='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    rootrels='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ct='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'
    buf=_io.BytesIO()
    with _zip.ZipFile(buf,"w",_zip.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",ct); z.writestr("_rels/.rels",rootrels)
        z.writestr("xl/workbook.xml",wb); z.writestr("xl/_rels/workbook.xml.rels",rels)
        z.writestr("xl/worksheets/sheet1.xml",sheetxml)
    return buf.getvalue()
def _mask(v):
    if isinstance(v,dict): return {k:("***已隐藏***" if any(t in k.lower() for t in ("key","secret","token","password","aes")) and val else _mask(val)) for k,val in v.items()}
    if isinstance(v,list): return [_mask(x) for x in v]
    return v
def _can_export(user):
    return user.get("role")=="admin" or bool(user.get("can_export", True))
def _board_rows(board, d):
    if board=="analysis":
        rows=[["公司","会话量","自动回复率%","转人工率%","待处理","满意度%","平均延迟ms"]]+[[c["name"],c["chats"],c["auto_rate"],c["handoff_rate"],c["pending"],c.get("satisfaction_est",""),c.get("avg_latency_ms","")] for c in d["companies"]]
        rows.append([]); rows.append(["平台","会话量","自动回复率%","转人工","平均延迟ms"])
        rows+=[[p["name"],p["chats"],p["auto_rate"],p["handoffs"],p["avg_latency_ms"]] for p in d.get("platforms",[])]
        f=d.get("funnel",{}); rows.append([]); rows.append(["会话处理漏斗","数量"])
        rows+=[["总会话",f.get("total",0)],["AI自动解决",f.get("auto",0)],["转人工",f.get("handoff",0)],["人工已处理",f.get("handled",0)]]
        rows.append([]); rows.append(["星期×时段热力"]+[f"{h}时" for h in range(24)])
        for i,wd in enumerate(["周一","周二","周三","周四","周五","周六","周日"]):
            rows.append([wd]+list((d.get("heat") or [[0]*24]*7)[i]))
        return "多维分析", rows
    if board=="feed":
        return "实时会话流", [["时间","平台","公司","问题","状态","模型","延迟ms"]]+[[f["time"],f["channel"],f["company"],f["q"],"待粘贴" if f.get("paste_required") else ("智能体自动外发" if f.get("delivery")=="agent_auto_send" else ("转人工" if f["handoff"] else "AI已回复")),f["provider"],f["latency_ms"]] for f in d["feed"]]
    if board=="models":
        return "模型用量", [["提供方","模型","可用","调用","成功","失败","成功率%","Token","最近延迟ms"]]+[[m["name"],m["model"],"是" if m["usable"] else "否",m["calls"],m["ok"],m["fail"],m["success_rate"],m["tokens"],m["last_latency_ms"]] for m in d["models"]]
    if board=="companies":
        return "公司业绩", [["公司","会话量","自动回复率%","转人工率%","待处理","满意度%","平均延迟ms"]]+[[c["name"],c["chats"],c["auto_rate"],c["handoff_rate"],c["pending"],c.get("satisfaction_est",""),c.get("avg_latency_ms","")] for c in d["companies"]]
    if board=="staff":
        return "员工效能", [["员工","角色","状态","接待","已处理","待处理","平均响应s"]]+[[e["username"],e["role"],e["status"],e["assigned"]+e["handled"],e["handled"],e["pending"],e["avg_response_s"]] for e in d["employees"]]
    m=d["metrics"]
    return "指挥舱总览", [["指标","值"],["会话量",m["chats"]],["自动回复率%",m["auto_rate"]],["转人工",m["handoffs"]],["待人工",m["pending"]],["平均响应ms",m["avg_latency_ms"]],["满意度估算%",m["satisfaction_est"]]]+[[f"趋势:{x['label']}",x["chats"]] for x in d["series"]]
def _log_rows(user, company_id="", range_days=0):
    logs=[]
    if os.path.exists(LOG_PATH):
        for ln in open(LOG_PATH,encoding="utf-8").read().strip().splitlines():
            try: logs.append(json.loads(ln))
            except Exception: pass
    if range_days:
        today=time.strftime("%Y-%m-%d")
        def dn(d):
            try: return int(time.mktime(time.strptime(d,"%Y-%m-%d"))//86400)
            except Exception: return 0
        logs=[l for l in logs if dn(today)-dn((l.get("time") or "")[:10])<range_days]
    if company_id: logs=[l for l in logs if l.get("company_id","default")==company_id]
    if user.get("role")!="admin" and user.get("export_scope")!="all":
        allowed=set(user_companies(user))
        logs=[l for l in logs if l.get("company_id","default") in allowed]
    names={c["id"]:c.get("name",c["id"]) for c in COMPANIES.list_with_counts()}
    return [["时间","平台","公司","店铺","会话","客户问题","客户可见回复","智能体结果","模式","来源","交付方式","待粘贴ID","待粘贴状态","自动外发","转人工","延迟ms"]]+[[l.get("time",""),l.get("channel",""),names.get(l.get("company_id","default"),""),l.get("shop",""),l.get("session",""),l.get("q",""),l.get("a",""),l.get("agent_result",""),l.get("mode",""),l.get("source_label") or l.get("provider") or "",l.get("delivery","auto_reply"),l.get("paste_id",""),PASTE_STATUS_LABELS.get(l.get("paste_status",""),l.get("paste_status","")),"是" if l.get("auto_sent") else "否","是" if l.get("handoff") else "否",l.get("latency_ms",0)] for l in logs]
def _faq_rows(kb):
    return [["问题","答案","英文问题","英文答案","关键词","文件夹ID"]]+[[f.get("q",""),f.get("a",""),f.get("q_en",""),f.get("a_en",""),"、".join(f.get("keywords") or []),f.get("folder_id","")] for f in kb.faqs]
def _doc_rows(kb):
    return [["文档名","片段数","字数","导入时间","文件夹ID"]]+[[d.get("name",""),d.get("chunks",0),d.get("chars",0),d.get("added",""),d.get("folder_id","")] for d in kb.documents]
def _folder_rows(kb):
    return [["文件夹ID","名称","父级ID","层级","路径"]]+[[f.get("id",""),f.get("name",""),f.get("parent_id",""),f.get("depth",0),f.get("path","")] for f in kb.folders]
def _term_rows(cid):
    rows=[["中文术语","英文术语","来源","范围"]]
    for t in DICT.glossary_list(cid):
        rows.append([t.get("zh",""),t.get("en",""),t.get("src",""),"公司专有" if t.get("company_id") else "全局"])
    return rows
def _audit_rows():
    rows=[["时间","操作人","动作","详情"]]
    if os.path.exists(AUDIT_PATH):
        for ln in open(AUDIT_PATH,encoding="utf-8").read().strip().splitlines():
            try:
                a=json.loads(ln); rows.append([a.get("time",""),a.get("user",""),a.get("action",""),a.get("detail","")])
            except Exception: pass
    return rows

def dashboard(range_days=1):
    """动态数据看板聚合：range_days=1（今日，按小时）/7/30（按日）。"""
    logs=[]
    if os.path.exists(LOG_PATH):
        for ln in open(LOG_PATH,encoding="utf-8").read().strip().splitlines():
            try: logs.append(json.loads(ln))
            except Exception: pass
    today=time.strftime("%Y-%m-%d")
    def dnum(d):
        try: return int(time.mktime(time.strptime(d,"%Y-%m-%d"))//86400)
        except Exception: return 0
    t0=dnum(today)
    sel=[l for l in logs if t0-dnum((l.get("time") or "")[:10])<range_days]
    auto=[l for l in sel if not l.get("handoff")]
    lat=[l.get("latency_ms",0) for l in sel]
    auto_rate=round(100*len(auto)/len(sel),1) if sel else 100.0
    metrics={"chats":len(sel),"auto_rate":auto_rate,"handoffs":len(sel)-len(auto),
             "pending":sum(1 for i in load_handoffs() if i["status"]=="pending"),
             "paste_pending":paste_counts()["pending"],"paste_counts":paste_counts(),
             "agent_auto_send_by_company":agent_auto_send_map(),
             "avg_latency_ms":int(sum(lat)/len(lat)) if lat else 0,
             "satisfaction_est":round(min(99.0,70+auto_rate*0.29),1)}
    series=[]
    if range_days==1:
        for h in range(24):
            hh=[l for l in sel if (l.get("time") or "")[11:13]==f"{h:02d}"]
            series.append({"label":f"{h}时","chats":len(hh),"handoffs":sum(1 for l in hh if l.get("handoff"))})
    else:
        for i in range(range_days-1,-1,-1):
            d=time.strftime("%Y-%m-%d",time.localtime((t0-i)*86400))
            dd=[l for l in sel if (l.get("time") or "").startswith(d)]
            series.append({"label":d[5:],"chats":len(dd),"handoffs":sum(1 for l in dd if l.get("handoff"))})
    comp_names={c["id"]:c.get("name",c["id"]) for c in COMPANIES.list_with_counts()}
    companies=[]
    for c in COMPANIES.list_with_counts():
        cl=[l for l in sel if l.get("company_id","default")==c["id"]]
        ca=[l for l in cl if not l.get("handoff")]
        car=round(100*len(ca)/len(cl),1) if cl else 100.0
        companies.append({"id":c["id"],"name":c.get("name",c["id"]),"chats":len(cl),
          "auto_rate":car,
          "handoff_rate":round(100*(len(cl)-len(ca))/len(cl),1) if cl else 0.0,
          "satisfaction_est":round(min(99.0,70+car*0.29),1),
          "avg_latency_ms":int(sum(l.get("latency_ms",0) for l in cl)/len(cl)) if cl else 0,
          "pending":sum(1 for i in load_handoffs() if i["status"]=="pending" and i.get("company_id","default")==c["id"]),
          "paste_pending":sum(1 for i in load_paste_items() if i.get("status","pending")=="pending" and i.get("company_id","default")==c["id"]),
          "agent_auto_send":agent_auto_send(c["id"])})
    companies.sort(key=lambda x:-x["chats"])
    models=[]
    for pr in CFG["providers"]:
        u=GW.usage.get(pr["id"],{})
        calls=u.get("calls",0)
        models.append({"id":pr["id"],"name":pr["name"],"model":u.get("last_model") or pr.get("model",""),
          "usable":GW.usable(pr),"calls":calls,"ok":u.get("ok",0),"fail":u.get("fail",0),
          "tokens":u.get("prompt_tokens",0)+u.get("completion_tokens",0),
          "last_latency_ms":u.get("last_latency_ms",0),
          "success_rate":round(100*u.get("ok",0)/calls,1) if calls else 100.0})
    feed=[]
    for l in reversed(sel[-40:]):
        feed.append({"time":l.get("time",""),"channel":l.get("channel","web"),
          "company":comp_names.get(l.get("company_id","default"),l.get("company_id","")),
          "q":(l.get("q") or "")[:60],"handoff":bool(l.get("handoff")),"mode":l.get("mode",""),
          "provider":l.get("provider") or "","latency_ms":l.get("latency_ms",0),
          "paste_required":bool(l.get("paste_required")),"paste_id":l.get("paste_id",""),
          "paste_status":l.get("paste_status",""),"delivery":l.get("delivery","auto_reply"),
          "auto_sent":bool(l.get("auto_sent")),"source_label":l.get("source_label","")})
    # v1.4 聚合：平台 / 热力 / 漏斗 / 公司×平台交叉
    plats={}
    for l in sel:
        p=l.get("channel","web") or "web"
        d=plats.setdefault(p,{"name":p,"chats":0,"auto":0,"handoffs":0,"lat":0})
        d["chats"]+=1; d["lat"]+=l.get("latency_ms",0)
        if l.get("handoff"): d["handoffs"]+=1
        else: d["auto"]+=1
    platforms=[{"name":k,"chats":v["chats"],"auto_rate":round(100*v["auto"]/v["chats"],1) if v["chats"] else 100.0,
                "handoffs":v["handoffs"],"avg_latency_ms":int(v["lat"]/v["chats"]) if v["chats"] else 0} for k,v in plats.items()]
    platforms.sort(key=lambda x:-x["chats"])
    heat=[[0]*24 for _ in range(7)]
    for l in sel:
        try:
            tm=time.strptime((l.get("time") or "")[:19],"%Y-%m-%d %H:%M:%S")
            heat[tm.tm_wday][tm.tm_hour]+=1
        except Exception: pass
    hos=load_handoffs()
    done_n=sum(1 for i in hos if i["status"]=="done" and t0-dnum((i.get("time") or "")[:10])<range_days)
    funnel={"total":len(sel),"auto":len(auto),"handoff":len(sel)-len(auto),"handled":done_n,"pending":metrics["pending"]}
    cross={}
    for l in sel:
        cid=l.get("company_id","default"); p=l.get("channel","web") or "web"
        cross.setdefault(cid,{})[p]=cross.setdefault(cid,{}).get(p,0)+1
    return {"range":range_days,"metrics":metrics,"series":series,"companies":companies,
            "models":models,"employees":employee_stats(),"feed":feed,
            "platforms":platforms,"heat":heat,"funnel":funnel,"cross":cross,
            "kb":KB.status(),"generated_at":now()}

def enqueue_handoff(msg, session_id, channel, mode, company_id="default"):
    items = load_handoffs()
    item = {"id": f"h{int(time.time()*1000)}", "time": now(), "session": session_id,
            "channel": channel, "question": msg, "mode": mode, "status": "pending", "manual_reply": "",
            "assignee": "", "claimed_at": "", "company_id": company_id, "replies": []}
    # 自动分配：只分给被分配到该公司的在线员工（管理员也可接）
    online = [u for u in load_users() if u.get("enabled", True) and u.get("status") == "online"
              and (u.get("role") == "admin" or company_id in (u.get("companies") or []))]
    if online:
        load = {u["username"]: 0 for u in online}
        for i in items:
            if i["status"] == "pending" and i.get("assignee") in load:
                load[i["assignee"]] += 1
        item["assignee"] = min(load, key=load.get)
        item["claimed_at"] = now()
    items.append(item)
    save_handoffs(items[-500:])
    notify = CFG.get("handoff_notify_url", "")
    if notify:
        try:
            data = json.dumps({"event": "handoff", **item}).encode("utf-8")
            req = _urlreq.Request(notify, data=data, method="POST")
            req.add_header("Content-Type", "application/json")
            _urlreq.urlopen(req, timeout=8).read()
        except Exception:
            pass
    return item

def get_connector(cid):
    ccfg = CFG.get("connectors", {}).get(cid, {})
    bound_company = ccfg.get("company_id") or None
    if cid == "wechat-kf":
        return WeChatKFConnector(ccfg, lambda m, s, c, **kw: reply(m, s, c, company_id=kw.pop("company_id", None) or bound_company, **kw))
    if cid == "webhook":
        return WebhookConnector(ccfg, lambda m, s, c, **kw: reply(m, s, c, company_id=kw.pop("company_id", None) or bound_company, **kw))
    return None

def source_label_of(mode, provider_name="", provider_id=""):
    if mode in ("agent-paste", "agent-paste+kb"):
        return "智能体待粘贴 · " + (provider_name or provider_id or "")
    if mode in ("agent-auto", "agent-auto+kb"):
        return "智能体自动外发 · " + (provider_name or provider_id or "")
    if mode in ("agent", "agent+kb"):
        return "智能体 · " + (provider_name or provider_id or "")
    if mode in ("model", "model+kb"):
        return "大模型 · " + (provider_name or provider_id or "")
    return {"faq": "FAQ", "dict": "晓寒词典", "kb-only": "知识库", "welcome": "欢迎语",
            "handoff": "转人工", "sensitive": "转人工（敏感词）", "user-request": "转人工",
            "low-confidence": "转人工", "agent-error": "智能体生成失败"}.get(mode, mode or "")

def _stamp_source(result):
    result["source_label"] = source_label_of(result.get("mode", ""), result.get("provider") or "", result.get("provider_id") or "")
    result["customer_reply"] = result.get("reply", "")
    if not result.get("suggestion"):
        result["suggestion"] = result.get("agent_result") or result.get("reply", "")
    return result

def _stamp_latency(result, t0):
    result["latency_ms"] = int((time.time() - t0) * 1000)
    return _stamp_source(result)

def _finish(result, msg, session_id, channel, t0, company_id="default", shop="", platform="",
            context_note="", created_by="system"):
    _stamp_source(result)
    result["latency_ms"] = int((time.time() - t0) * 1000)
    emit_event("new_message", {"session": session_id, "channel": channel, "question": msg, "company_id": company_id})
    handoff_item = None
    if result["handoff"]:
        handoff_item = enqueue_handoff(msg, session_id, channel, result["mode"], company_id)
        emit_event("handoff_needed", {"session": session_id, "channel": channel, "question": msg, "mode": result["mode"], "company_id": company_id})
    agent_provider = None
    if result.get("agent"):
        agent_provider = {"id": result.get("agent", ""), "name": result.get("agent_name", ""),
                          "model": result.get("model_used") or ""}
    if result.get("paste_required"):
        item = create_paste_item(msg, result.get("agent_result", ""), company_id=company_id,
                                 shop=shop or result.get("shop", ""), platform=platform or result.get("platform", channel),
                                 channel=channel, session_id=session_id, agent=agent_provider,
                                 source_type="agent", source_label=result.get("source_label", ""),
                                 sources=result.get("sources", []), context_note=context_note,
                                 handoff_id=handoff_item.get("id", "") if handoff_item else "",
                                 assignee=handoff_item.get("assignee", "") if handoff_item else "",
                                 created_by=created_by)
        result["paste_item_id"] = item["id"]
        result["paste_status"] = item["status"]
        result["delivery"] = "paste"
        result["auto_sent"] = False
        emit_event("agent_paste_ready", {"session": session_id, "channel": channel, "mode": result["mode"],
                                         "provider": result["provider"], "company_id": company_id,
                                         "paste_item_id": item["id"], "shop": item["shop"],
                                         "platform": item["platform"], "auto_sent": False})
    elif result.get("delivery") == "agent_auto_send":
        item = create_paste_item(msg, result.get("agent_result", ""), company_id=company_id,
                                 shop=shop or result.get("shop", ""), platform=platform or result.get("platform", channel),
                                 channel=channel, session_id=session_id, agent=agent_provider,
                                 source_type="agent", source_label=result.get("source_label", ""),
                                 sources=result.get("sources", []), context_note=context_note,
                                 created_by=created_by, auto_sent=True)
        result["paste_item_id"] = item["id"]
        result["send_record_id"] = item["id"]
        result["paste_status"] = item["status"]
        result["auto_sent"] = True
        emit_event("reply_sent", {"session": session_id, "channel": channel, "mode": result["mode"],
                                  "provider": result["provider"], "handoff": result["handoff"],
                                  "company_id": company_id, "delivery": "agent_auto_send",
                                  "paste_item_id": item["id"], "auto_sent": True})
    else:
        emit_event("reply_sent", {"session": session_id, "channel": channel, "mode": result["mode"],
                                  "provider": result["provider"], "handoff": result["handoff"], "company_id": company_id})
    log_chat({"time": now(), "session": session_id, "channel": channel, "q": msg,
              "a": result["reply"][:500], "mode": result["mode"],
              "provider": result["provider"], "provider_id": result.get("provider_id"),
              "agent": result.get("agent"), "agent_name": result.get("agent_name", ""),
              "agent_result": (result.get("agent_result", "") or "")[:2000],
              "source_label": result.get("source_label", ""), "model": result["model_used"],
              "handoff": result["handoff"], "latency_ms": result["latency_ms"], "company_id": company_id,
              "shop": result.get("shop", ""), "platform": result.get("platform", channel),
              "paste_required": bool(result.get("paste_required")), "paste_id": result.get("paste_item_id", ""),
              "paste_status": result.get("paste_status", ""), "delivery": result.get("delivery", "auto_reply"),
              "auto_sent": bool(result.get("auto_sent")), "agent_auto_send": bool(result.get("agent_auto_send"))})

# ---------------- 种子数据 ----------------
SEED_FAQS = [
    {"q": "晓寒词典是什么", "q_en": "What is Xiaohan Dictionary", "a_en": "Xiaohan Dictionary is a graded vocabulary and Chinese-learning app: English section (textbook-synced words + exam vocabulary), Chinese section (idioms, characters, classical literature), 12 learning games, available on web, Android, Windows, Apple, HarmonyOS and WeChat mini program.", "a": "晓寒词典是一款分级背单词与语文学习应用，包含英文板块（教材同步+考试词库）和中文板块（成语、汉字、古典文学），还有12款学习小游戏，支持网页、安卓、Windows、苹果、鸿蒙和微信小程序。", "keywords": ["晓寒词典介绍", "这是什么软件"]},
    {"q": "怎么联系作者", "q_en": "How to contact the author", "a_en": "Tap 'Contact Author' in the app to copy the author's QQ: 710013903.", "a": "在应用里点「联系作者」即可复制作者QQ：710013903。", "keywords": ["联系方式", "作者QQ", "客服电话"]},
    {"q": "安卓版怎么下载", "q_en": "How to download the Android version", "a_en": "Download the latest APK (currently v2.47) from the GitHub releases page and install it over the old version; your learning progress is kept.", "a": "安卓版在 GitHub 发布页下载最新 APK（当前 v2.47），覆盖安装即可，学习进度会保留。", "keywords": ["安卓下载", "APK在哪"]},
    {"q": "iPhone能用吗", "q_en": "Does it work on iPhone", "a_en": "Yes. The Apple version provides an iPhone package (sideload with AltStore or Sideloadly) and a Mac version; you can also open the web version in Safari and add it to the home screen.", "a": "可以。苹果版提供 iPhone 安装包（需用 AltStore 或 Sideloadly 侧载）和 Mac 版；也可以直接用 Safari 打开网页版添加到主屏幕。", "keywords": ["苹果版", "iOS"]},
    {"q": "鸿蒙版怎么装", "q_en": "How to install on HarmonyOS", "a_en": "Open the project package in DevEco Studio, sign in with your Huawei developer account for auto-signing, then install. HarmonyOS 4.x phones can install the Android APK directly.", "a": "鸿蒙版需要用 DevEco Studio 打开工程包，登录华为开发者账号自动签名后安装到手机；鸿蒙4.x的手机可以直接装安卓APK。", "keywords": ["鸿蒙安装", "华为手机"]},
    {"q": "单词没有声音怎么办", "q_en": "No sound for word pronunciation", "a_en": "Check media volume and network; pronunciation uses an online voice service. You can also switch between US/UK voice in Settings.", "a": "请先确认手机媒体音量已打开、网络正常；朗读使用在线发音接口，网络不好时可能延迟。仍无声时可到设置里切换发音（美式/英式）再试。", "keywords": ["没声音", "发音不出声", "朗读没声"]},
    {"q": "学习进度会丢吗", "q_en": "Will I lose my progress", "a_en": "Installing a new version over the old one keeps your progress. You can also export a backup in the app and import it on a new phone.", "a": "覆盖安装新版本进度会保留。建议定期在应用里导出备份，换手机时导入即可。", "keywords": ["进度保留", "换手机", "数据备份"]},
    {"q": "有哪些游戏", "q_en": "What games are included", "a_en": "12 learning games including Thunder Fighter; earn records and generate PK challenge codes to play against friends.", "a": "共12款学习游戏，包括雷霆战机等，答题闯关攒战绩，还可以生成PK挑战码和朋友对战。", "keywords": ["游戏列表", "PK怎么玩"]},
    {"q": "微信小程序版有吗", "q_en": "Is there a WeChat mini program", "a_en": "Yes, with nearly the same features as the web version (without PK invites/share links per WeChat rules).", "a": "有微信小程序版，功能与网页版基本一致（按微信规则不含PK邀约和分享链接功能）。", "keywords": ["小程序", "微信版"]},
    {"q": "免费吗", "q_en": "Is it free", "a_en": "Xiaohan Dictionary is currently free to use, with all word lists and features available.", "a": "晓寒词典目前免费使用，全部词库和功能均可免费体验。", "keywords": ["收费吗", "多少钱", "价格"]},
]
SEED_DOCS = {
    "晓寒词典功能说明.txt": """晓寒词典功能说明

英文板块：教材同步覆盖32册教材、212个单元、约6941个单词；考试词库约27337词。支持分级背单词、收藏、笔记、例句、跟读练习和听写。
中文板块：成语词典约49639条，汉字约21058个；古典文学包含唐诗三百首、宋词、道德经、论语、孟子、春秋、山海经、聊斋等，带白话译文。
学习游戏：共12款，含雷霆战机等答题游戏；战绩页可生成PK挑战码与好友对战。
特色功能：截图翻译、浮动记事、定时提醒（含农历）、热更新、数据备份与恢复、深色/浅色主题切换。
发音：单词发音提供美式与英式两种，可在设置中切换；朗读循环可连续播放。
平台：网页版、安卓版、Windows版、苹果版（iPhone/Mac）、鸿蒙版、微信小程序版、手表版。
""",
    "常见问题处理手册.txt": """常见问题处理手册

问题：按钮点不动或页面空白。处理：先刷新页面；单文件HTML请用手机浏览器打开，不要在微信/QQ预览里直接运行；仍异常请截图发给作者QQ 710013903。
问题：覆盖安装提示安装包已损坏。处理：请从官方发布页重新下载最新版APK；新版已使用固定签名，可直接覆盖安装，旧版若签名不同需先卸载一次（进度建议先备份）。
问题：网页版打开慢。处理：网页版数据较多，首次加载需要几秒；建议用浏览器添加到主屏幕，下次打开更快。
问题：小程序搜不到。处理：小程序需完成微信审核后上架，上架前可通过体验版二维码进入；请关注作者通知。
问题：想反馈bug。处理：记录版本号、手机型号、复现步骤，截图后发QQ 710013903，作者会在开发者文档中记录修复进度。
""",
}

def seed_if_empty():
    if KB.faqs or KB.documents:
        return
    r = KB.create_folder("默认文件夹", "")
    fid = r["folder"]["id"] if r.get("ok") else ""
    KB.faqs = copy.deepcopy(SEED_FAQS)
    for f in KB.faqs:
        f["folder_id"] = fid
    for name, text in SEED_DOCS.items():
        KB.add_document(name, text.encode("utf-8"), added=now(), folder_id=fid)
    KB.save()

# ---------------- HTTP 服务 ----------------
def public_config():
    cfg = copy.deepcopy(CFG)
    for k in cfg.get("api_keys", []):
        key = k.get("key", "")
        k["key"] = ("••••" + key[-4:]) if len(key) > 4 else "••••"
    for p in cfg["providers"]:
        key = p.get("api_key", "")
        p["api_key_set"] = bool(key)
        p["api_key"] = ("••••" + key[-4:]) if len(key) > 4 else ("••••" if key else "")
    return cfg


# ---------------- 小程序（员工移动端）接口 ----------------
MP_SESSION_DAYS = 30

def _mp_wait_min(item):
    try:
        t0 = time.mktime(time.strptime(item.get("time",""), "%Y-%m-%d %H:%M:%S"))
        return max(0, int((time.time()-t0)//60))
    except Exception:
        return 0

def _mp_company_names():
    return {c["id"]: c.get("name", c["id"]) for c in COMPANIES.companies}

def _mp_handoff_view(item, detail=False):
    names = _mp_company_names()
    paste_items = [paste_view(i) for i in load_paste_items()
                   if i.get("handoff_id") == item.get("id") or (i.get("session") == item.get("session") and i.get("question") == item.get("question"))]
    pending_paste = [i for i in paste_items if i["status"] == "pending"]
    v = {"id": item["id"], "time": item.get("time",""), "session": item.get("session",""),
         "channel": item.get("channel","web"), "question": item.get("question",""),
         "summary": (item.get("question") or "")[:60], "mode": item.get("mode",""),
         "status": item.get("status","pending"), "assignee": item.get("assignee",""),
         "claimed": bool(item.get("assignee")) and item.get("status")=="pending",
         "company_id": item.get("company_id","default"),
         "company_name": names.get(item.get("company_id","default"), item.get("company_id","default")),
         "wait_min": _mp_wait_min(item), "manual_reply": item.get("manual_reply",""),
         "replies": item.get("replies", []), "handled_at": item.get("handled_at",""),
         "handled_via": item.get("handled_via",""), "paste_id": item.get("paste_id",""),
         "paste_items": paste_items, "paste_pending": len(pending_paste),
         "agent_auto_send": agent_auto_send(item.get("company_id","default"))}
    if detail:
        v["messages"] = _mp_session_messages(item.get("session",""), item)
    return v

def _mp_session_messages(session, handoff=None):
    msgs = []
    paste_by_id = {i["id"]: i for i in load_paste_items()}
    seen_paste = set()
    if os.path.exists(LOG_PATH):
        for ln in open(LOG_PATH, encoding="utf-8").read().strip().splitlines():
            try: l = json.loads(ln)
            except Exception: continue
            if l.get("session") != session: continue
            if l.get("q"): msgs.append({"role":"customer","text":l["q"],"time":l.get("time",""),
                                        "source_label":"客户","agent":None,"agent_name":""})
            pid = l.get("provider_id") or next((p["id"] for p in CFG["providers"] if p.get("name")==l.get("provider")), None)
            is_ag = bool(l.get("agent")) or (pid and any(p["id"]==pid and is_agent_provider(p) for p in CFG["providers"]))
            paste_id = l.get("paste_id", "")
            if paste_id and paste_id in paste_by_id:
                item = paste_by_id[paste_id]
                seen_paste.add(paste_id)
                pv = paste_view(item)
                role = "ai" if item.get("status") == "sent" else "paste"
                label = pv["source_label"] or source_label_of(l.get("mode",""), l.get("provider") or "", pid or "")
                if item.get("status") != "sent":
                    label = f"待粘贴 · {pv['agent_name'] or pv['source_label'] or '智能体'}"
                msgs.append({"role": role, "text": pv["result"], "time": pv["time"], "mode": l.get("mode",""),
                             "source_label": label, "agent": pv["agent_id"] or (pid if is_ag else None),
                             "agent_name": pv["agent_name"], "paste_id": paste_id,
                             "paste_status": pv["status"], "paste_status_label": pv["status_label"],
                             "delivery": pv["delivery"], "auto_sent": pv["auto_sent"],
                             "shop": pv["shop"], "platform": pv["platform"],
                             "customer_reply": l.get("a","")})
            elif l.get("a"):
                msgs.append({"role":"ai","text":l["a"],"time":l.get("time",""),"mode":l.get("mode",""),
                             "source_label": l.get("source_label") or source_label_of(l.get("mode",""), l.get("provider") or "", pid or ""),
                             "agent": (pid if is_ag else None),
                             "agent_name": (l.get("agent_name") or (l.get("provider") or "") if is_ag else ""),
                             "paste_id": paste_id, "paste_status": l.get("paste_status",""),
                             "delivery": l.get("delivery","auto_reply"), "auto_sent": bool(l.get("auto_sent"))})
    for item in load_paste_items():
        if item.get("session") != session or item.get("id") in seen_paste:
            continue
        pv = paste_view(item)
        msgs.append({"role": "ai" if item.get("status") == "sent" else "paste", "text": pv["result"],
                     "time": pv["time"], "mode": "agent-auto" if item.get("status") == "sent" else "agent-paste",
                     "source_label": pv["source_label"] or (f"待粘贴 · {pv['agent_name']}" if item.get("status") != "sent" else f"智能体自动外发 · {pv['agent_name']}"),
                     "agent": pv["agent_id"], "agent_name": pv["agent_name"], "paste_id": pv["id"],
                     "paste_status": pv["status"], "paste_status_label": pv["status_label"],
                     "delivery": pv["delivery"], "auto_sent": pv["auto_sent"],
                     "shop": pv["shop"], "platform": pv["platform"]})
    if handoff:
        for r in handoff.get("replies", []):
            msgs.append({"role":"staff","text":r.get("text",""),"time":r.get("time",""),"by":r.get("by",""),
                         "source_label":"人工客服","agent":None,"agent_name":""})
        if handoff.get("manual_reply") and not handoff.get("replies"):
            msgs.append({"role":"staff","text":handoff["manual_reply"],"time":handoff.get("handled_at",""),"by":handoff.get("assignee",""),
                         "source_label":"人工客服","agent":None,"agent_name":""})
    msgs.sort(key=lambda m: m.get("time",""))
    return msgs[-50:]

def _mp_conversations(user):
    allowed = user_companies(user)
    names = _mp_company_names()
    groups = {}
    if os.path.exists(LOG_PATH):
        for ln in open(LOG_PATH, encoding="utf-8").read().strip().splitlines():
            try: l = json.loads(ln)
            except Exception: continue
            cid = l.get("company_id","default")
            if allowed is not None and cid not in allowed: continue
            key = (l.get("session","default"), cid, l.get("channel","web"))
            g = groups.setdefault(key, {"session":key[0],"company_id":cid,"company_name":names.get(cid,cid),
                "channel":key[2],"count":0,"last_q":"","last_time":"","last_handoff":False})
            g["count"] += 1
            if l.get("q"): g["last_q"] = l["q"][:60]
            g["last_time"] = l.get("time",""); g["last_handoff"] = bool(l.get("handoff"))
    hos = {i.get("session"): i for i in load_handoffs() if i.get("status")=="pending"}
    paste_by_session = {}
    for i in load_paste_items():
        paste_by_session.setdefault(i.get("session",""), []).append(i)
    out = []
    for g in groups.values():
        h = hos.get(g["session"])
        pastes = paste_by_session.get(g["session"], [])
        g["pending"] = bool(h); g["handoff_id"] = h["id"] if h else ""
        g["assignee"] = h.get("assignee","") if h else ""
        g["paste_pending"] = sum(1 for i in pastes if i.get("status","pending")=="pending")
        g["paste_sent"] = sum(1 for i in pastes if i.get("status")=="sent")
        g["agent_auto_send"] = agent_auto_send(g["company_id"])
        out.append(g)
    out.sort(key=lambda x: x["last_time"], reverse=True)
    return out[:100]

def _mp_home(user):
    st = stats()
    allowed = user_companies(user)
    comps = st["companies"]
    if allowed is not None:
        comps = [c for c in comps if c["id"] in allowed]
    mine = [i for i in load_handoffs() if i.get("status")=="pending" and (allowed is None or i.get("company_id","default") in allowed)]
    paste_items = [i for i in load_paste_items() if allowed is None or i.get("company_id","default") in allowed]
    pc = paste_counts(paste_items)
    return {"brain": brain_block(),
            "today_chats": st["today_chats"], "auto_rate": st["auto_rate"],
            "handoffs_today": st["handoffs_today"], "pending": len(mine),
            "my_pending": sum(1 for i in mine if i.get("assignee")==user["username"]),
            "unclaimed": sum(1 for i in mine if not i.get("assignee")),
            "paste_pending": pc["pending"], "paste_counts": pc, "paste": pc,
            "agent_auto_send_by_company": agent_auto_send_map(),
            "avg_latency_ms": st["avg_latency_ms"], "trend": st["trend"],
            "companies": [{"id":c["id"],"name":c.get("name",c["id"]),"today_chats":c.get("today_chats",0),
                           "pending_handoffs":c.get("pending_handoffs",0),
                           "paste_pending": sum(1 for i in paste_items if i.get("status","pending")=="pending" and i.get("company_id","default")==c["id"]),
                           "agent_auto_send": agent_auto_send(c["id"])} for c in comps],
            "user": public_user(user)}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Key, X-Connector-Token")
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_OPTIONS(self):
        self._send(200, {})

    def _guard(self, path):
        """返回 (user, error_response_sent)。管理接口需登录；员工权限受限。"""
        if not path.startswith("/api/admin/"):
            return None, False
        user = current_user(self)
        if not user:
            self._send(401, {"ok": False, "error": "未登录", "need_login": True})
            return None, True
        if user["role"] == "admin":
            return user, False
        # 员工可访问清单
        allowed_get = ("/api/admin/dashboard", "/api/admin/stats", "/api/admin/kb", "/api/admin/handoffs", "/api/admin/me", "/api/admin/faq/template.csv", "/api/admin/faq/template.xlsx", "/api/admin/dict", "/api/admin/companies", "/api/admin/folders", "/api/admin/paste")
        allowed_post = ("/api/admin/handoffs/handle", "/api/admin/handoffs/claim", "/api/admin/presence", "/api/admin/kb/ocr", "/api/admin/dict/test", "/api/admin/suggest", "/api/admin/agents/generate", "/api/admin/paste/create", "/api/admin/paste/done", "/api/admin/paste/ignore")
        if path in allowed_get or path in allowed_post or path.startswith("/api/admin/export/") or path.startswith("/api/admin/paste/"):
            return user, False
        if path in ("/api/admin/kb/upload", "/api/admin/kb/delete", "/api/admin/faq", "/api/admin/kb/reindex-vectors", "/api/admin/kb/add-text", "/api/admin/faq/import", "/api/admin/folders") and CFG.get("employee_kb_edit"):
            return user, False
        self._send(403, {"ok": False, "error": "员工账号无此权限"})
        return None, True

    def _company_kb(self, user, cid):
        """解析并校验公司访问权。返回 (cid, kb)；无权时发送 403 并返回 (None, None)。"""
        cid = COMPANIES.resolve(cid) if cid else "default"
        if user and not user_can_company(user, cid):
            self._send(403, {"ok": False, "error": "该账号未被分配此公司，请联系管理员分配"})
            return None, None
        return cid, COMPANIES.kb(cid)

    def do_GET(self):
        path = urlparse(self.path).path
        user, blocked = self._guard(path)
        if blocked:
            return
        if path in ("/", "/index.html", "/admin"):
            html = open(os.path.join(BASE, "admin.html"), encoding="utf-8").read()
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/api/health":
            return self._send(200, {"ok": True, "version": APP_VERSION, "time": now(), "kb": KB.status(),
                                    "agent": agent_status(),
                                    "providers": [{"id": p["id"], "name": p["name"], "kind": p.get("kind", "model"), "usable": GW.usable(p)} for p in CFG["providers"]]})

        # ---- 小程序 GET ----
        if path.startswith("/api/mp/"):
            mu = current_user(self)
            if not mu:
                return self._send(401, {"ok": False, "error": "未登录", "need_login": True})
            q = parse_qs(urlparse(self.path).query)
            def qp(k, d=""): return q.get(k, [d])[0]
            if path == "/api/mp/me":
                return self._send(200, {"ok": True, "user": public_user(mu), "companies": _mp_home(mu)["companies"]})
            if path == "/api/mp/home":
                return self._send(200, {"ok": True, **_mp_home(mu)})
            if path == "/api/mp/companies":
                return self._send(200, {"ok": True, "companies": _mp_home(mu)["companies"]})
            if path == "/api/mp/handoffs":
                items = load_handoffs()
                allowed = user_companies(mu)
                if allowed is not None:
                    items = [i for i in items if i.get("company_id","default") in allowed]
                cid = qp("company"); stt = qp("status", "pending")
                if cid: items = [i for i in items if i.get("company_id","default")==cid]
                if stt != "all": items = [i for i in items if i.get("status")==stt]
                views = [_mp_handoff_view(i) for i in reversed(items[-200:])]
                return self._send(200, {"ok": True, "pending": sum(1 for v in views if v["status"]=="pending"),
                                        "unclaimed": sum(1 for v in views if v["status"]=="pending" and not v["assignee"]),
                                        "items": views})
            if path == "/api/mp/handoff":
                target = next((i for i in load_handoffs() if i["id"]==qp("id")), None)
                if not target: return self._send(404, {"ok": False, "error": "未找到该会话"})
                if not user_can_company(mu, target.get("company_id","default")):
                    return self._send(403, {"ok": False, "error": "该会话属于未分配给你的公司"})
                return self._send(200, {"ok": True, "item": _mp_handoff_view(target, detail=True)})
            if path == "/api/mp/conversations":
                return self._send(200, {"ok": True, "items": _mp_conversations(mu)})
            if path == "/api/mp/conversation":
                sess = qp("session"); cid = qp("company") or None
                if cid and not user_can_company(mu, COMPANIES.resolve(cid)):
                    return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
                h = next((i for i in load_handoffs() if i.get("session")==sess and i.get("status")=="pending"), None)
                return self._send(200, {"ok": True, "session": sess,
                                        "messages": _mp_session_messages(sess, h),
                                        "handoff": _mp_handoff_view(h) if h else None})
            if path == "/api/mp/dashboard":
                if mu.get("role")!="admin" and not mu.get("can_dashboard", True):
                    return self._send(403, {"ok": False, "error": "你没有看板权限，请联系管理员开通"})
                rd = qp("range","1"); rd = int(rd) if rd in ("1","7","30") else 1
                d = dashboard(rd)
                allowed = user_companies(mu)
                if allowed is not None:
                    d = {**d, "companies": [c for c in d["companies"] if c["id"] in allowed]}
                slim = {"range": d["range"], "metrics": d["metrics"], "series": d["series"],
                        "companies": d["companies"], "platforms": d["platforms"], "funnel": d["funnel"],
                        "employees": d["employees"], "generated_at": d["generated_at"]}
                return self._send(200, {"ok": True, **slim})
            if path == "/api/mp/agent":
                return self._send(200, {"ok": True, "version": APP_VERSION,
                                        "can_switch": mu.get("role") == "admin", **agent_status(qp("company_id") or qp("company"))})
            if path == "/api/mp/agents":
                return self._send(200, mp_agents_payload(qp("company_id") or qp("company")))
            if path == "/api/mp/paste":
                cid = qp("company_id") or qp("company")
                if cid and not user_can_company(mu, COMPANIES.resolve(cid)):
                    return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
                items = _paste_visible_items(mu, company_id=cid, shop=qp("shop"),
                                             platform=qp("platform"), status=qp("status", "pending"))
                all_items = _paste_visible_items(mu, company_id=cid, shop=qp("shop"), platform=qp("platform"), status="all")
                return self._send(200, {"ok": True, "items": [paste_view(i) for i in reversed(items[-200:])],
                                        "counts": paste_counts(all_items), "paste_pending": paste_counts(all_items)["pending"],
                                        "agent_auto_send_by_company": agent_auto_send_map()})
            if path == "/api/mp/users":
                if mu.get("role") != "admin":
                    return self._send(403, {"ok": False, "error": "仅管理员可查看员工管理"})
                return self._send(200, {"ok": True, "users": [public_user(u) for u in load_users()],
                                        "stats": employee_stats(), "max_employees": MAX_EMPLOYEES})
            return self._send(404, {"ok": False, "error": "not found"})
        if path == "/api/admin/config":
            return self._send(200, public_config())
        if path == "/api/admin/kb":
            q = parse_qs(urlparse(self.path).query)
            cid, kb = self._company_kb(user, q.get("company", [""])[0] or None)
            if kb is None:
                return
            folder_id = q.get("folder", [None])[0]
            subtree = q.get("subtree", ["1"])[0] != "0"
            fids = kb.scope_folder_ids(folder_id, subtree) if folder_id is not None else None
            docs = kb.documents_in(fids)
            faqs = kb.faqs_in(fids)
            st = kb.status()
            st = {**st, "documents": docs, "scoped_chunks": sum(1 for c in kb.chunks if fids is None or c.get("folder_id", "") in fids)}
            return self._send(200, {"company_id": cid, "status": st, "faqs": faqs,
                                    "folders": kb.folder_children(folder_id or ""),
                                    "breadcrumb": kb.folder_breadcrumb(folder_id) if folder_id else [],
                                    "folder_id": folder_id, "subtree": subtree,
                                    "ocr": ocr_mod.ocr_status(CFG.get("ocr", {}))})
        if path == "/api/admin/companies":
            comps = COMPANIES.list_with_counts()
            allowed = user_companies(user)
            if allowed is not None:
                comps = [c for c in comps if c["id"] in allowed]
            return self._send(200, {"companies": comps, "max_companies": 100,
                                    "limits": {"folder_children": 100, "folder_depth": 10}})
        if path == "/api/admin/folders":
            q = parse_qs(urlparse(self.path).query)
            cid, kb = self._company_kb(user, q.get("company", [""])[0] or None)
            if kb is None:
                return
            parent = q.get("parent", [""])[0]
            return self._send(200, {"company_id": cid, "parent_id": parent,
                                    "children": kb.folder_children(parent),
                                    "breadcrumb": kb.folder_breadcrumb(parent) if parent else [],
                                    "limits": {"children_max": 100, "depth_max": 10}})
        if path == "/api/admin/dict":
            q = parse_qs(urlparse(self.path).query)
            cid = q.get("company", [""])[0]
            return self._send(200, {"status": DICT.status(), "config": CFG.get("dict", {}),
                                    "glossary": DICT.glossary,
                                    "company_id": cid,
                                    "company_glossary": DICT.company_glossary(cid) if cid else []})
        if path == "/api/admin/usage":
            return self._send(200, GW.usage)
        if path == "/api/admin/logs":
            limit = int(parse_qs(urlparse(self.path).query).get("limit", ["100"])[0])
            logs = []
            if os.path.exists(LOG_PATH):
                lines = open(LOG_PATH, encoding="utf-8").read().strip().splitlines()
                for ln in lines[-limit:]:
                    try:
                        logs.append(json.loads(ln))
                    except Exception:
                        pass
            return self._send(200, list(reversed(logs)))
        if path == "/api/connectors/wechat-kf/callback":
            q = parse_qs(urlparse(self.path).query)
            conn = get_connector("wechat-kf")
            try:
                plain = conn.verify_url(q.get("msg_signature", [""])[0], q.get("timestamp", [""])[0],
                                        q.get("nonce", [""])[0], q.get("echostr", [""])[0])
                return self._send(200, plain, "text/plain; charset=utf-8")
            except Exception as e:
                return self._send(403, {"error": str(e)})
        if path == "/api/admin/connectors":
            return self._send(200, {"wechat-kf": get_connector("wechat-kf").status(),
                                    "webhook": get_connector("webhook").status(),
                                    "config": {k: {kk: ("••••" if kk in ("secret", "token", "encoding_aes_key") and vv else vv)
                                                   for kk, vv in v.items()} for k, v in CFG.get("connectors", {}).items()}})
        if path == "/api/admin/handoffs":
            items = load_handoffs()
            allowed = user_companies(user)
            if allowed is not None:
                items = [i for i in items if i.get("company_id", "default") in allowed]
            names = {c["id"]: c["name"] for c in COMPANIES.companies}
            for i in items:
                i["company_name"] = names.get(i.get("company_id", "default"), i.get("company_id", "default"))
                linked = [paste_view(p) for p in load_paste_items()
                          if p.get("handoff_id") == i.get("id") or (p.get("session") == i.get("session") and p.get("question") == i.get("question"))]
                i["paste_items"] = linked
                i["paste_pending"] = sum(1 for p in linked if p["status"] == "pending")
                i["agent_auto_send"] = agent_auto_send(i.get("company_id", "default"))
            return self._send(200, {"pending": sum(1 for i in items if i["status"] == "pending"),
                                    "paste_pending": paste_counts([p for p in load_paste_items() if allowed is None or p.get("company_id", "default") in allowed])["pending"],
                                    "items": list(reversed(items[-200:]))})
        if path == "/api/admin/me":
            return self._send(200, {"user": public_user(user) if user else None})
        if path == "/api/admin/users":
            return self._send(200, {"users": [public_user(u) for u in load_users()], "max_employees": MAX_EMPLOYEES})
        if path == "/api/admin/audit":
            rows = []
            if os.path.exists(AUDIT_PATH):
                for ln in open(AUDIT_PATH, encoding="utf-8").read().strip().splitlines()[-200:]:
                    try:
                        rows.append(json.loads(ln))
                    except Exception:
                        pass
            return self._send(200, list(reversed(rows)))
        if path == "/api/admin/faq/template.csv":
            csv_text = "问题,答案,关键词,英文问题,英文答案\n安卓版怎么下载,在发布页下载最新APK覆盖安装,安卓下载|APK,How to download Android,Download the latest APK and install over the old version\n"
            return self._send(200, "﻿" + csv_text, "text/csv; charset=utf-8")
        if path == "/api/admin/faq/template.xlsx":
            return self._send(200, make_faq_template_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        if path.startswith("/api/admin/export/"):
            if not _can_export(user):
                return self._send(403, {"ok": False, "error": "你没有导出权限，请联系管理员开通"})
            q = parse_qs(urlparse(self.path).query)
            def qp(k, d=""): return q.get(k, [d])[0]
            kind = path.rsplit("/",1)[-1]
            stamp = time.strftime("%Y%m%d")
            def dl(data, fname, ctype):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + _quote(fname))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
            def send_rows(name, rows, fmt):
                if fmt=="xlsx": dl(_xlsx_bytes(rows, name[:20]), f"晓寒AI回复-{name}-{stamp}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                else: dl(_csv_bytes(rows), f"晓寒AI回复-{name}-{stamp}.csv", "text/csv; charset=utf-8")
            fmt = "xlsx" if kind.endswith(".xlsx") else "csv"
            base = kind.rsplit(".",1)[0]
            if base=="board":
                d = dashboard(int(qp("range","1")) if qp("range","1") in ("1","7","30") else 1)
                if user.get("role")!="admin" and user.get("export_scope")!="all":
                    allowed=set(user_companies(user))
                    d["companies"]=[c for c in d["companies"] if c["id"] in allowed]
                    names={c["name"] for c in d["companies"]}
                    d["feed"]=[f for f in d["feed"] if f["company"] in names]
                    d["employees"]=[e for e in d["employees"] if e["username"]==user["username"]]
                name, rows = _board_rows(qp("board","overview"), d)
                audit(user["username"], "export.board", name)
                return send_rows(name, rows, fmt)
            if base=="logs":
                cid=qp("company_id")
                if cid and user.get("export_scope")!="all" and not user_can_company(user, cid): return self._send(403, {"ok": False, "error": "无权导出该公司数据"})
                audit(user["username"], "export.logs", cid or "全部")
                return send_rows("会话记录", _log_rows(user, cid, int(qp("range","0")) if qp("range","0").isdigit() else 0), fmt)
            if base=="kb":
                cid=qp("company_id","default")
                if user.get("export_scope")!="all" and not user_can_company(user, cid): return self._send(403, {"ok": False, "error": "无权导出该公司数据"})
                kb=COMPANIES.kb(cid); t=qp("type","faq")
                rows = _faq_rows(kb) if t=="faq" else (_doc_rows(kb) if t=="docs" else _term_rows(cid))
                nm = {"faq":"FAQ问答","docs":"知识库文档清单","terms":"术语表"}.get(t,"知识库")
                audit(user["username"], "export.kb", f"{cid}/{t}")
                return send_rows(nm, rows, fmt)
            if base=="employees":
                rows=[["员工","角色","状态","接待","已处理","待处理","平均响应s","导出权"]]
                for e in employee_stats():
                    if user.get("role")!="admin" and e["username"]!=user["username"]: continue
                    rows.append([e["username"],e["role"],e["status"],e["assigned"]+e["handled"],e["handled"],e["pending"],e["avg_response_s"],""])
                audit(user["username"], "export.employees", "")
                return send_rows("员工统计", rows, fmt)
            if base=="models":
                if user.get("role")!="admin": return self._send(403, {"ok": False, "error": "模型用量导出仅管理员"})
                name, rows = _board_rows("models", dashboard(1))
                audit(user["username"], "export.models", "")
                return send_rows(name, rows, fmt)
            if base=="audit":
                if user.get("role")!="admin": return self._send(403, {"ok": False, "error": "审计日志导出仅管理员"})
                audit(user["username"], "export.audit", "")
                return send_rows("审计日志", _audit_rows(), fmt)
            if base=="all":
                cid=qp("company_id")
                comps=COMPANIES.list_with_counts()
                if user.get("role")!="admin" and user.get("export_scope")!="all":
                    allowed=set(user_companies(user)); comps=[c for c in comps if c["id"] in allowed]
                if cid:
                    if user.get("export_scope")!="all" and not user_can_company(user, cid): return self._send(403, {"ok": False, "error": "无权导出该公司数据"})
                    comps=[c for c in comps if c["id"]==cid]
                buf=_io.BytesIO(); root=f"晓寒AI回复系统导出-{stamp}"
                with _zip.ZipFile(buf,"w",_zip.ZIP_DEFLATED) as z:
                    z.writestr(f"{root}/导出说明.txt", f"导出时间：{now()}\n导出人：{user['username']}\n范围：{'单公司 '+cid if cid else '全部公司（权限范围内）'}\n说明：配置清单中的 Key/Secret 均为掩码，不含明文。\n")
                    for c in comps:
                        kb=COMPANIES.kb(c["id"]); cdir=f"{root}/公司-{c.get('name',c['id'])}"
                        if os.path.isdir(kb.docs_dir):
                            for fn in sorted(os.listdir(kb.docs_dir)):
                                fp=os.path.join(kb.docs_dir,fn)
                                if os.path.isfile(fp): z.write(fp, f"{cdir}/知识库文档/{fn}")
                        z.writestr(f"{cdir}/文档清单.csv", _csv_bytes(_doc_rows(kb)))
                        z.writestr(f"{cdir}/FAQ问答.csv", _csv_bytes(_faq_rows(kb)))
                        z.writestr(f"{cdir}/术语表.csv", _csv_bytes(_term_rows(c["id"])))
                        z.writestr(f"{cdir}/文件夹结构.csv", _csv_bytes(_folder_rows(kb)))
                        z.writestr(f"{cdir}/会话记录.csv", _csv_bytes(_log_rows(user, c["id"])))
                    d=dashboard(7)
                    if user.get("role")!="admin" and user.get("export_scope")!="all":
                        allowed={c["id"] for c in comps}; d["companies"]=[x for x in d["companies"] if x["id"] in allowed]
                    z.writestr(f"{root}/统计报表-公司业绩.csv", _csv_bytes(_board_rows("companies", d)[1]))
                    z.writestr(f"{root}/统计报表-指挥舱总览.csv", _csv_bytes(_board_rows("overview", d)[1]))
                    if user.get("role")=="admin":
                        z.writestr(f"{root}/模型用量.csv", _csv_bytes(_board_rows("models", d)[1]))
                        erows=[["用户名","角色","启用","状态","负责公司","导出权"]]+[[u["username"],u["role"],"是" if u.get("enabled",True) else "否",u.get("status",""),"、".join(u.get("companies") or []),"是" if _can_export(u) else "否"] for u in load_users()]
                        z.writestr(f"{root}/员工清单.csv", _csv_bytes(erows))
                        z.writestr(f"{root}/审计日志.csv", _csv_bytes(_audit_rows()))
                        z.writestr(f"{root}/配置清单（掩码）.json", json.dumps(_mask(CFG), ensure_ascii=False, indent=1))
                audit(user["username"], "export.all", cid or "全部")
                return dl(buf.getvalue(), f"晓寒AI回复系统-数据导出-{stamp}.zip", "application/zip")
            return self._send(404, {"error": "not found"})
        if path == "/api/admin/dashboard":
            if user.get("role")!="admin" and not user.get("can_dashboard", True):
                return self._send(403, {"ok": False, "error": "你没有查看数据看板的权限，请联系管理员开通"})
            try: rd=int(parse_qs(urlparse(self.path).query).get("range",["1"])[0])
            except Exception: rd=1
            return self._send(200, dashboard(rd if rd in (1,7,30) else 1))
        if path == "/api/admin/stats":
            s = stats()
            if user and user["role"] != "admin":
                s["employees"] = [e for e in s["employees"] if e["username"] == user["username"]]
                allowed = user_companies(user) or []
                s["companies"] = [c for c in s.get("companies", []) if c["id"] in allowed]
                s["company_count"] = len(s["companies"])
                s["pending_handoffs"] = sum(c["pending_handoffs"] for c in s["companies"])
                s["paste_counts"] = paste_counts([i for i in load_paste_items() if i.get("company_id", "default") in allowed])
                s["paste_pending"] = s["paste_counts"]["pending"]
                s["agent_auto_send_by_company"] = {cid: agent_auto_send(cid) for cid in allowed}
            return self._send(200, s)
        if path == "/openapi.json":
            return self._send(200, openapi_spec())
        if path == "/docs":
            return self._send(200, DOCS_HTML, "text/html; charset=utf-8")
        if path == "/api/admin/paste":
            q = parse_qs(urlparse(self.path).query)
            def qp(k, d=""): return q.get(k, [d])[0]
            cid = qp("company_id") or qp("company")
            if cid and not user_can_company(user, COMPANIES.resolve(cid)):
                return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
            items = _paste_visible_items(user, company_id=cid, shop=qp("shop"),
                                         platform=qp("platform"), status=qp("status", "pending"))
            all_items = _paste_visible_items(user, company_id=cid, shop=qp("shop"), platform=qp("platform"), status="all")
            comps = COMPANIES.list_with_counts()
            allowed = user_companies(user)
            if allowed is not None:
                comps = [c for c in comps if c["id"] in allowed]
            return self._send(200, {"ok": True, "items": [paste_view(i) for i in reversed(items[-200:])],
                                    "counts": paste_counts(all_items), "paste_pending": paste_counts(all_items)["pending"],
                                    "companies": comps, "agent": agent_status(cid),
                                    "agent_auto_send_by_company": agent_auto_send_map()})
        if path == "/api/admin/agent":
            return self._send(200, {"api_keys": public_config().get("api_keys", []),
                                    "events": CFG.get("events", {}), "mcp_tools": CFG.get("mcp_tools", []),
                                    "agent": agent_status(),
                                    "mcp_tool_defs": MCP_TOOL_DEFS})
        if path == "/api/welcome":
            return self._send(200, {"welcome": CFG["welcome"]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        global CFG
        path = urlparse(self.path).path
        if path == "/api/connectors/wechat-kf/callback":
            q = parse_qs(urlparse(self.path).query)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8", "ignore") if n else ""
            conn = get_connector("wechat-kf")
            try:
                text, _results = conn.handle_callback(q.get("msg_signature", [""])[0],
                                                      q.get("timestamp", [""])[0],
                                                      q.get("nonce", [""])[0], raw)
                for _r in _results or []:
                    if _r.get("delivery") == "agent_auto_send" and _r.get("paste_item_id") and _r.get("send_result"):
                        mark_agent_send_result(_r["paste_item_id"], _r["send_result"])
                return self._send(200, text, "text/plain; charset=utf-8")
            except Exception as e:
                return self._send(403, {"error": str(e)})
        body = self._json_body()
        user, blocked = self._guard(path)
        if blocked:
            return
        if path == "/api/connectors/webhook":
            conn = get_connector("webhook")
            if not conn.enabled:
                return self._send(403, {"ok": False, "error": "Webhook 连接器未启用"})
            if not conn.check_token(self.headers.get("X-Connector-Token", "")):
                return self._send(401, {"ok": False, "error": "令牌错误"})
            out = conn.handle_webhook(body)
            if out.get("delivery") == "agent_auto_send" and out.get("paste_item_id") and out.get("send_result"):
                item = mark_agent_send_result(out["paste_item_id"], out["send_result"])
                if item:
                    out["paste_status"] = item.get("status", "")
                    out["auto_sent"] = bool(item.get("auto_sent"))
                    out["delivery"] = item.get("delivery", out.get("delivery", ""))
            return self._send(200, out)
        if path == "/api/admin/connectors":
            with LOCK:
                old = CFG.get("connectors", {})
                incoming = body.get("connectors", {})
                for cid, ccfg in incoming.items():
                    for k in ("secret", "token", "encoding_aes_key"):
                        if (ccfg.get(k) or "").startswith("••••"):
                            ccfg[k] = old.get(cid, {}).get(k, "")
                CFG["connectors"] = incoming
                if "handoff_notify_url" in body:
                    CFG["handoff_notify_url"] = body["handoff_notify_url"]
                save_config(CFG)
            return self._send(200, {"ok": True})
        if path == "/api/admin/handoffs/handle":
            items = load_handoffs()
            target = None
            for it in items:
                if it["id"] == body.get("id"):
                    target = it; break
            if not target:
                return self._send(404, {"ok": False, "error": "未找到该待人工项"})
            if not user_can_company(user, target.get("company_id", "default")):
                return self._send(403, {"ok": False, "error": "该会话属于未分配给你的公司"})
            manual = (body.get("reply") or "").strip()
            send_result = None
            if manual:
                target["manual_reply"] = manual
                ch = target.get("channel", "")
                user_id = target["session"].split(":", 1)[-1]
                if ch in ("wechat-kf", "webhook"):
                    try:
                        send_result = get_connector(ch).send_reply(user_id, manual, target["session"])
                    except Exception as e:
                        send_result = {"ok": False, "error": str(e)}
            target["status"] = "done"
            target["handled_at"] = now()
            if user:
                target["assignee"] = target.get("assignee") or user["username"]
                audit(user["username"], "handoff.handle", f"{target['id']} session={target['session']}")
            save_handoffs(items)
            return self._send(200, {"ok": True, "send_result": send_result})
        if path == "/api/chat":
            cu = current_user(self)
            if not api_key_ok(self) and not cu:
                return self._send(401, {"ok": False, "error": "API Key 无效（请求头 X-API-Key）"})
            cid_req = body.get("company_id") or None
            if cu and cid_req and not user_can_company(cu, COMPANIES.resolve(cid_req)):
                return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
            fid = body.get("folder_id")
            r = reply(body.get("message", ""), body.get("session_id", "default"), body.get("channel", "web"),
                      company_id=cid_req, folder_id=fid,
                      include_subtree=body.get("include_subtree", True) is not False,
                      shop=body.get("shop", ""), platform=body.get("platform", ""),
                      context_note=body.get("context_note", ""),
                      created_by=cu["username"] if cu else "api")
            if not CFG.get("show_sources", True):
                r = dict(r); r["sources"] = []
            if r.get("paste_item_id"):
                if cu:
                    r = dict(r); r["paste_item"] = paste_view(_paste_item_by_id(r["paste_item_id"]))
                else:
                    # API Key 调用方只拿到客户可见回复与待粘贴编号，智能体原文留在后台待粘贴队列。
                    r = dict(r); r.pop("agent_result", None); r.pop("suggestion", None)
            return self._send(200, r)
        if path == "/api/dict/lookup":
            if not api_key_ok(self) and not current_user(self):
                return self._send(401, {"ok": False, "error": "API Key 无效（请求头 X-API-Key）"})
            q = body.get("word") or body.get("query") or ""
            hit = DICT.lookup(q, body.get("company_id") or "") if DICT.loaded else None
            if not hit:
                return self._send(200, {"ok": True, "found": False, "query": q})
            lang = body.get("lang") or ("en" if hit.get("direction") == "en2zh" and not re.search(r"[\u4e00-\u9fff]", q) else "zh")
            return self._send(200, {"ok": True, "found": True, "result": hit,
                                    "formatted": DICT.format_lookup_reply(hit, lang)})
        if path == "/api/dict/terms":
            if not api_key_ok(self) and not current_user(self):
                return self._send(401, {"ok": False, "error": "API Key 无效（请求头 X-API-Key）"})
            pairs = DICT.terms_in_text(body.get("text", ""), limit=int(body.get("limit", 12)),
                                       company_id=body.get("company_id") or "") if DICT.loaded else []
            return self._send(200, {"ok": True, "terms": [{"zh": z, "en": e} for z, e in pairs]})
        if path == "/api/admin/dict/glossary":
            cid = body.get("company_id") or ""
            ok = DICT.glossary_upsert(body.get("zh", ""), body.get("en", ""), src="manual", company_id=cid)
            if ok and user:
                audit(user["username"], "dict.glossary.upsert", f"[{cid or '全局'}]{body.get('zh')}={body.get('en')}")
            return self._send(200, {"ok": ok, "glossary": DICT.glossary_list(cid), "company_id": cid})
        if path == "/api/admin/dict/glossary/delete":
            cid = body.get("company_id") or ""
            ok = DICT.glossary_delete(body.get("zh", ""), company_id=cid)
            if ok and user:
                audit(user["username"], "dict.glossary.delete", f"[{cid or '全局'}]{body.get('zh', '')}")
            return self._send(200, {"ok": ok, "glossary": DICT.glossary_list(cid), "company_id": cid})
        if path == "/api/admin/dict/autogen":
            cid = body.get("company_id") or ""
            kb = COMPANIES.kb(cid) if cid else KB
            text = "\n".join(c["text"] for c in kb.chunks)
            if not text:
                text = "\n".join(f.get("q", "") + f.get("a", "") for f in kb.faqs)
            added = DICT.autogen_from_text(text, company_id=cid) if DICT.loaded else []
            if user:
                audit(user["username"], "dict.autogen", f"[{cid or '全局'}]新增{len(added)}条")
            return self._send(200, {"ok": True, "added": added, "glossary": DICT.glossary_list(cid), "company_id": cid})
        if path == "/api/admin/dict/test":
            q = body.get("word") or body.get("query") or ""
            det = DICT.detect_lookup(q) if DICT.loaded else None
            hit = DICT.lookup(q, body.get("company_id") or "") if DICT.loaded else None
            if not hit and det:
                hit = DICT.lookup(det[0], body.get("company_id") or "")
            lang = body.get("lang") or reply_language(q)
            return self._send(200, {"ok": True, "found": bool(hit), "result": hit,
                                    "formatted": DICT.format_lookup_reply(hit, lang) if hit else ""})
        if path == "/api/admin/config":
            with LOCK:
                incoming = body
                old = {p["id"]: p for p in CFG["providers"]}
                for p in incoming.get("providers", []):
                    if (p.get("api_key") or "").startswith("••••"):
                        if p["id"] in old:
                            p["api_key"] = old[p["id"]].get("api_key", "")
                    p.pop("api_key_set", None)
                old_keys = {k["id"]: k for k in CFG.get("api_keys", [])}
                for k in incoming.get("api_keys", []):
                    if (k.get("key") or "").startswith("••••") and k["id"] in old_keys:
                        k["key"] = old_keys[k["id"]].get("key", "")
                if "dict" not in incoming:
                    incoming["dict"] = CFG.get("dict", {"enabled": True, "lookup_reply": True, "term_align": True})
                if "agent" not in incoming:
                    incoming["agent"] = CFG.get("agent", {"brain_mode": False, "current_agent_id": ""})
                CFG = incoming
                save_config(CFG)
            return self._send(200, {"ok": True})
        if path == "/api/admin/provider/test":
            by_id = {p["id"]: p for p in CFG["providers"]}
            saved = by_id.get(body.get("id", ""), {})
            p = {"id": body.get("id", "tmp"), "base_url": body.get("base_url") or saved.get("base_url", ""),
                 "api_key": body.get("api_key", ""), "model": body.get("model") or saved.get("model", ""),
                 "type": body.get("type") or saved.get("type", "openai"),
                 "kind": body.get("kind") or saved.get("kind", "model"),
                 "headers": body.get("headers") or saved.get("headers", {}),
                 "need_key": saved.get("need_key", True)}
            if (p["api_key"] or "").startswith("••••") or not p["api_key"]:
                p["api_key"] = saved.get("api_key", "")
            return self._send(200, GW.health(p))
        if path == "/api/admin/companies":
            action = body.get("action")
            if action == "create":
                r = COMPANIES.create(body.get("name", ""), body.get("note", ""))
                if r.get("ok") and user:
                    audit(user["username"], "company.create", r["company"]["name"])
                return self._send(200 if r.get("ok") else 400, r)
            if action == "update":
                r = COMPANIES.update(body.get("id", ""), body.get("name"), body.get("note"), body.get("enabled"))
                if r.get("ok") and user:
                    audit(user["username"], "company.update", r["company"]["name"])
                return self._send(200 if r.get("ok") else 400, r)
            if action == "delete":
                if not body.get("confirm"):
                    return self._send(400, {"ok": False, "error": "删除公司将删除其全部知识库，请确认后重试（confirm=true）"})
                r = COMPANIES.delete(body.get("id", ""))
                if r.get("ok") and user:
                    audit(user["username"], "company.delete", body.get("id", ""))
                return self._send(200 if r.get("ok") else 400, r)
            return self._send(400, {"ok": False, "error": "未知 action"})
        if path == "/api/admin/folders":
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            action = body.get("action")
            if action == "create":
                r = kb.create_folder(body.get("name", ""), body.get("parent_id", ""))
            elif action == "rename":
                r = kb.rename_folder(body.get("id", ""), body.get("name", ""))
            elif action == "move":
                r = kb.move_folder(body.get("id", ""), body.get("new_parent_id", ""))
            elif action == "delete":
                if not body.get("confirm"):
                    return self._send(400, {"ok": False, "error": "删除文件夹请二次确认（confirm=true），并选择文档处理方式 mode=move/delete"})
                r = kb.delete_folder(body.get("id", ""), body.get("mode", "move"))
            elif action == "search":
                return self._send(200, {"ok": True, "results": kb.search_folders(body.get("keyword", ""))})
            else:
                return self._send(400, {"ok": False, "error": "未知 action"})
            if r.get("ok") and user:
                audit(user["username"], f"folder.{action}", f"[{cid}]{body.get('name') or body.get('id')}")
            return self._send(200 if r.get("ok") else 400, r)
        if path == "/api/admin/kb/upload":
            name = body.get("filename", "未命名.txt")
            try:
                raw = base64.b64decode(body.get("content_b64", ""))
            except Exception:
                return self._send(400, {"ok": False, "error": "文件内容解码失败"})
            ext = os.path.splitext(name)[1].lower()
            if ext in ocr_mod.IMAGE_EXTS:
                try:
                    text = ocr_mod.ocr_image_bytes(raw, ext, CFG.get("ocr", {}))
                except Exception as e:
                    return self._send(400, {"ok": False, "error": str(e), "ocr_status": ocr_mod.ocr_status(CFG.get("ocr", {}))})
                return self._send(200, {"ok": True, "ocr_preview": True, "text": text, "chars": len(text),
                                        "note": "OCR 识别完成，请预览修正后确认入库"})
            if ext == ".pdf":
                probe = extract_text(name, raw)
                if len(probe.strip()) < 20:
                    try:
                        text = ocr_mod.ocr_pdf_bytes(raw, CFG.get("ocr", {}))
                    except Exception as e:
                        return self._send(400, {"ok": False, "error": "扫描版 PDF OCR 失败：" + str(e)})
                    return self._send(200, {"ok": True, "ocr_preview": True, "text": text, "chars": len(text),
                                            "note": "检测到扫描版 PDF，已 OCR，请预览修正后确认入库"})
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            ef = (lambda t: embed_fn(t)) if CFG.get("embedding", {}).get("enabled") else None
            r = kb.add_document(name, raw, embed_fn=ef, added=now(), folder_id=body.get("folder_id") or "")
            if r.get("ok"):
                audit(user["username"] if user else "?", "kb.upload", f"[{cid}]{name}")
            return self._send(200 if r.get("ok") else 400, r)
        if path == "/api/admin/kb/delete":
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            audit(user["username"] if user else "?", "kb.delete", f"[{cid}]{body.get('filename', '')}")
            return self._send(200, kb.delete_document(body.get("filename", "")))
        if path == "/api/admin/kb/ocr":
            name = body.get("filename", "image.png")
            try:
                raw = base64.b64decode(body.get("content_b64", ""))
            except Exception:
                return self._send(400, {"ok": False, "error": "文件内容解码失败"})
            ext = os.path.splitext(name)[1].lower()
            try:
                if ext == ".pdf":
                    text = ocr_mod.ocr_pdf_bytes(raw, CFG.get("ocr", {}))
                else:
                    text = ocr_mod.ocr_image_bytes(raw, ext or ".png", CFG.get("ocr", {}))
            except Exception as e:
                return self._send(400, {"ok": False, "error": str(e), "ocr_status": ocr_mod.ocr_status(CFG.get("ocr", {}))})
            audit(user["username"] if user else "?", "kb.ocr", name)
            return self._send(200, {"ok": True, "text": text, "chars": len(text), "engine": CFG.get("ocr", {}).get("engine", "local")})
        if path == "/api/admin/kb/add-text":
            text = body.get("text") or body.get("content") or ""
            if not text.strip():
                return self._send(400, {"ok": False, "error": "文本内容为空（请在 text 字段里传入要入库的文字）"})
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            r = kb.add_document(body.get("filename", "OCR导入.txt"), text.encode("utf-8"), added=now(),
                                folder_id=body.get("folder_id") or "")
            if r.get("ok"):
                audit(user["username"] if user else "?", "kb.add-text", f"[{cid}]{body.get('filename', '')}")
            return self._send(200 if r.get("ok") else 400, r)
        if path == "/api/admin/faq/import":
            name = body.get("filename", "")
            try:
                raw = base64.b64decode(body.get("content_b64", ""))
                new_faqs = parse_faq_file(name, raw)
            except Exception as e:
                return self._send(400, {"ok": False, "error": str(e)})
            if not new_faqs:
                return self._send(400, {"ok": False, "error": "未解析到问答对（请用模板：问题|答案两列）"})
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            fid = body.get("folder_id") or ""
            existing = {f["q"] for f in kb.faqs}
            added = [f for f in new_faqs if f["q"] not in existing]
            for f in added:
                f["folder_id"] = fid
            kb.faqs.extend(added)
            kb.save()
            audit(user["username"] if user else "?", "faq.import", f"[{cid}]{name} +{len(added)}")
            return self._send(200, {"ok": True, "added": len(added), "total": len(kb.faqs)})
        if path == "/api/admin/kb/reindex-vectors":
            if not CFG.get("embedding", {}).get("enabled"):
                return self._send(400, {"ok": False, "error": "未启用向量检索（在模型设置里开启并配置 embedding 模型）"})
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            n = kb.rebuild_vectors(lambda t: embed_fn(t))
            return self._send(200, {"ok": True, "vector_chunks": n})
        if path == "/api/admin/faq":
            faqs = body.get("faqs")
            if not isinstance(faqs, list):
                return self._send(400, {"ok": False, "error": "请求缺少 faqs 列表，未做任何修改（单条新增请用 FAQ 导入或 MCP add_faq）"})
            cid, kb = self._company_kb(user, body.get("company_id"))
            if kb is None:
                return
            fid = body.get("folder_id")
            cleaned = [f for f in faqs if isinstance(f, dict) and (f.get("q") or "").strip() and (f.get("a") or "").strip()]
            if fid is None:
                # 未指定文件夹：整表替换（兼容旧行为），保留各条原 folder_id
                for f in cleaned:
                    f.setdefault("folder_id", "")
                kb.faqs = cleaned
            else:
                # 指定文件夹：只替换该文件夹（含未分类 ""）的 FAQ，其他文件夹保留
                for f in cleaned:
                    f["folder_id"] = fid
                kb.faqs = [f for f in kb.faqs if f.get("folder_id", "") != fid] + cleaned
            kb.save()
            audit(user["username"] if user else "?", "faq.save", f"[{cid}]文件夹{fid or '全部'} {len(cleaned)}条")
            return self._send(200, {"ok": True, "count": len(kb.faqs), "dropped_empty": len(faqs) - len(cleaned)})
        if path == "/mcp":
            if not api_key_ok(self):
                return self._send(401, {"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32001, "message": "API Key 无效"}})
            resp = handle_jsonrpc(MCPTools(sys.modules[__name__]), body)
            if resp is None:
                return self._send(202, {})
            return self._send(200, resp)
        if path == "/api/admin/apikeys":
            action = body.get("action")
            with LOCK:
                keys = CFG.setdefault("api_keys", [])
                if action == "create":
                    import secrets as _secrets
                    new_key = "xh-" + _secrets.token_hex(16)
                    keys.append({"id": f"k{int(time.time()*1000)}", "name": body.get("name", "未命名"),
                                 "key": new_key, "created": now(), "enabled": True})
                    save_config(CFG)
                    return self._send(200, {"ok": True, "key": new_key, "note": "请立即保存，之后只显示掩码"})
                if action == "revoke":
                    CFG["api_keys"] = [k for k in keys if k["id"] != body.get("id")]
                    save_config(CFG)
                    return self._send(200, {"ok": True})
                if action == "toggle":
                    for k in keys:
                        if k["id"] == body.get("id"):
                            k["enabled"] = not k.get("enabled", True)
                    save_config(CFG)
                    return self._send(200, {"ok": True})
            return self._send(400, {"ok": False, "error": "未知 action"})
        if path == "/api/admin/agent":
            with LOCK:
                if "events" in body:
                    CFG["events"] = body["events"]
                if "mcp_tools" in body:
                    CFG["mcp_tools"] = body["mcp_tools"]
                if "agent" in body:
                    ag = body.get("agent") or {}
                    aid = ag.get("current_agent_id", "")
                    if aid and aid not in {p["id"] for p in agent_providers()}:
                        return self._send(400, {"ok": False, "error": "该 id 不是 Agent 智能体提供方"})
                    old_ag = dict(CFG.get("agent") or {})
                    old_ag.update({"brain_mode": bool(ag.get("brain_mode", False)), "current_agent_id": aid})
                    if "auto_send_default" in ag:
                        old_ag["auto_send_default"] = bool(ag.get("auto_send_default"))
                    if isinstance(ag.get("auto_send_by_company"), dict):
                        old_ag["auto_send_by_company"] = {COMPANIES.resolve(k): bool(v) for k, v in ag["auto_send_by_company"].items()}
                    CFG["agent"] = old_ag
                    if user:
                        audit(user["username"], "agent.settings", f"current={aid} brain={CFG['agent']['brain_mode']}")
                save_config(CFG)
            return self._send(200, {"ok": True, "agent": agent_status()})
        if path == "/api/admin/agents/autosend":
            if user.get("role") != "admin":
                return self._send(403, {"ok": False, "error": "仅管理员可设置智能体自动外发"})
            cid_req = body.get("company_id") or body.get("company") or ""
            with LOCK:
                cid, enabled = set_agent_auto_send(bool(body.get("enabled", False)), cid_req or None)
            audit(user["username"], "agent.autosend", f"company={cid or 'default'} enabled={enabled}")
            return self._send(200, {"ok": True, "company_id": cid, "auto_send": enabled,
                                    "auto_send_default": bool((CFG.get("agent") or {}).get("auto_send_default", False)),
                                    "auto_send_by_company": agent_auto_send_map(),
                                    "agent": agent_status(cid or None)})
        if path == "/api/admin/agents/generate":
            qtext = (body.get("question") or body.get("message") or "").strip()
            if not qtext:
                return self._send(400, {"ok": False, "error": "客户问题为空"})
            cid_req = body.get("company_id") or body.get("company") or None
            if cid_req and not user_can_company(user, COMPANIES.resolve(cid_req)):
                return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
            aid = body.get("agent_id", "") or (current_agent() or {}).get("id", "")
            if not aid:
                return self._send(400, {"ok": False, "error": "请先在 Agent智能体 页设置当前智能体"})
            r = reply(qtext, body.get("session_id") or f"admin-agent:{user['username']}", body.get("channel", "admin-agent"),
                      company_id=cid_req, record=False, shop=body.get("shop", ""),
                      platform=body.get("platform", ""), context_note=body.get("context_note", ""),
                      force_agent_id=aid, agent_only=True, created_by=user["username"])
            if not r.get("agent_result"):
                return self._send(502, {"ok": False, "error": r.get("agent_error") or "智能体未生成可用结果",
                                        "mode": r.get("mode", ""), "handoff": r.get("handoff", False)})
            agent = agent_provider_by_id(aid) or {}
            item = create_paste_item(qtext, r["agent_result"], company_id=r["company_id"],
                                     shop=body.get("shop", ""), platform=body.get("platform", ""),
                                     channel=body.get("channel", "admin-agent"), session_id=body.get("session_id", ""),
                                     agent=agent, source_type="agent", source_label=r.get("source_label", ""),
                                     sources=r.get("sources", []), context_note=body.get("context_note", ""),
                                     created_by=user["username"])
            audit(user["username"], "agent.generate", f"{aid} paste={item['id']} shop={item['shop']}")
            return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item),
                                    "agent_result": r["agent_result"], "suggestion": r["agent_result"],
                                    "mode": r.get("mode", ""), "source_label": r.get("source_label", ""),
                                    "agent_auto_send": agent_auto_send(r["company_id"]),
                                    "note": "手动调用生成已存入待粘贴；自动外发开关只影响客户会话中的智能体大脑结果。"})
        if path == "/api/admin/paste/create":
            qtext = (body.get("question") or "").strip()
            text = (body.get("result") or body.get("agent_result") or body.get("text") or "").strip()
            if not qtext or not text:
                return self._send(400, {"ok": False, "error": "客户问题和生成结果不能为空"})
            cid_req = body.get("company_id") or body.get("company") or None
            if cid_req and not user_can_company(user, COMPANIES.resolve(cid_req)):
                return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
            cid = COMPANIES.resolve(cid_req or "default")
            aid = body.get("agent_id", "")
            agent = agent_provider_by_id(aid) if aid else {}
            item = create_paste_item(qtext, text, company_id=cid, shop=body.get("shop", ""),
                                     platform=body.get("platform", ""), channel=body.get("channel", "admin"),
                                     session_id=body.get("session_id", ""), agent=agent,
                                     source_type=body.get("source_type", "agent" if aid else "suggest"),
                                     source_label=body.get("source_label", ""), sources=body.get("sources", []),
                                     context_note=body.get("context_note", ""), created_by=user["username"])
            audit(user["username"], "paste.create", item["id"])
            return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item)})
        if path in ("/api/admin/paste/done", "/api/admin/paste/ignore"):
            status = "done" if path.endswith("/done") else "ignored"
            item, err = update_paste_status(body.get("id", ""), status, user)
            if err:
                return self._send(400, {"ok": False, "error": err})
            audit(user["username"], f"paste.{status}", item["id"])
            return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item),
                                    "counts": paste_counts(_paste_visible_items(user, status="all"))})
        if path == "/api/admin/suggest":
            qtext = (body.get("question") or body.get("message") or "").strip()
            if not qtext:
                return self._send(400, {"ok": False, "error": "客户问题为空"})
            cid_req = body.get("company_id") or body.get("company") or None
            if cid_req and not user_can_company(user, COMPANIES.resolve(cid_req)):
                return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
            r = reply(qtext, body.get("session_id") or f"admin-suggest:{user['username']}", body.get("channel", "semi-auto"),
                      company_id=cid_req, record=False, shop=body.get("shop", ""),
                      platform=body.get("platform", ""), context_note=body.get("context_note", ""),
                      created_by=user["username"])
            suggestion = r.get("suggestion") or r.get("agent_result") or r.get("reply", "")
            paste_item = None
            if body.get("save_to_paste"):
                if r.get("mode") in ("handoff", "sensitive", "user-request", "agent-error") or not suggestion:
                    return self._send(400, {"ok": False, "error": "当前结果需要人工处理，不能存入待粘贴"})
                agent = agent_provider_by_id(r.get("agent") or "") if r.get("agent") else {}
                item = create_paste_item(qtext, suggestion, company_id=r["company_id"], shop=body.get("shop", ""),
                                         platform=body.get("platform", ""), channel=body.get("channel", "semi-auto"),
                                         session_id=body.get("session_id", ""), agent=agent,
                                         source_type="agent" if r.get("agent") else "suggest",
                                         source_label=r.get("source_label", ""), sources=r.get("sources", []),
                                         context_note=body.get("context_note", ""), created_by=user["username"])
                paste_item = paste_view(item)
                audit(user["username"], "suggest.save_paste", item["id"])
            return self._send(200, {"ok": True, "suggestion": suggestion, "reply": r.get("reply", ""),
                                    "agent_result": r.get("agent_result", ""), "mode": r.get("mode", ""),
                                    "source_label": r.get("source_label", ""), "agent": r.get("agent"),
                                    "agent_name": r.get("agent_name", ""), "provider": r.get("provider"),
                                    "provider_id": r.get("provider_id"), "handoff": r.get("handoff", False),
                                    "paste_required": r.get("paste_required", False),
                                    "delivery": r.get("delivery", "auto_reply"), "sources": r.get("sources", [])[:3],
                                    "company_id": r.get("company_id"), "paste_item": paste_item})

        # ---- 小程序 POST ----
        if path == "/api/mp/login":
            users = load_users()
            u = next((x for x in users if x["username"] == body.get("username")), None)
            if not u or not u.get("enabled", True):
                return self._send(401, {"ok": False, "error": "账号不存在或已停用"})
            _s, h = hash_pw(body.get("password", ""), u["salt"])
            if not hmac.compare_digest(h, u["pw_hash"]):
                return self._send(401, {"ok": False, "error": "密码错误"})
            token = secrets.token_urlsafe(32)
            SESSIONS[token] = {"user_id": u["id"], "exp": time.time() + MP_SESSION_DAYS*24*3600, "kind": "mp"}
            u["last_seen"] = now()
            if u.get("status") == "offline": u["status"] = "online"
            save_users(users); audit(u["username"], "mp.login")
            return self._send(200, {"ok": True, "token": token, "expires_days": MP_SESSION_DAYS,
                                    "user": public_user(u), "companies": _mp_home(u)["companies"]})
        if path.startswith("/api/mp/"):
            mu = current_user(self)
            if not mu:
                return self._send(401, {"ok": False, "error": "未登录", "need_login": True})
            if path == "/api/mp/logout":
                tok = self.headers.get("Authorization","").replace("Bearer ","")
                SESSIONS.pop(tok, None)
                return self._send(200, {"ok": True})
            if path == "/api/mp/presence":
                users = load_users(); u = next((x for x in users if x["id"]==mu["id"]), None)
                if u: u["status"] = body.get("status","online"); u["last_seen"] = now(); save_users(users)
                return self._send(200, {"ok": True})
            if path == "/api/mp/change-password":
                users = load_users(); u = next(x for x in users if x["id"]==mu["id"])
                _s, h = hash_pw(body.get("old_password",""), u["salt"])
                if not hmac.compare_digest(h, u["pw_hash"]):
                    return self._send(401, {"ok": False, "error": "原密码错误"})
                if len(body.get("new_password","")) < 6:
                    return self._send(400, {"ok": False, "error": "新密码至少 6 位"})
                u["salt"], u["pw_hash"] = hash_pw(body["new_password"]); u["must_change"] = False
                save_users(users); audit(u["username"], "mp.password.change")
                return self._send(200, {"ok": True})
            if path == "/api/mp/agent":
                if mu.get("role") != "admin":
                    return self._send(403, {"ok": False, "error": "仅管理员可切换智能体"})
                action = body.get("action", "")
                with LOCK:
                    ag = dict(CFG.get("agent") or {"brain_mode": False, "current_agent_id": ""})
                    if action == "set_current":
                        aid = body.get("id", "")
                        if aid and aid not in {p["id"] for p in agent_providers()}:
                            return self._send(400, {"ok": False, "error": "该 id 不是 Agent 智能体提供方"})
                        ag["current_agent_id"] = aid
                    elif action == "set_brain":
                        ag["brain_mode"] = bool(body.get("brain_mode", False))
                    elif action == "set_autosend":
                        cid_req = body.get("company_id") or body.get("company") or ""
                        if cid_req:
                            ag.setdefault("auto_send_by_company", {})[COMPANIES.resolve(cid_req)] = bool(body.get("enabled", False))
                        else:
                            ag["auto_send_default"] = bool(body.get("enabled", False))
                    else:
                        return self._send(400, {"ok": False, "error": "未知 action（set_current / set_brain / set_autosend）"})
                    CFG["agent"] = ag
                    save_config(CFG)
                audit(mu["username"], "mp.agent." + action, str(body.get("id", ag.get("brain_mode"))))
                return self._send(200, {"ok": True, "can_switch": True, **agent_status()})
            if path == "/api/mp/agents/select":
                if mu.get("role") != "admin":
                    return self._send(403, {"ok": False, "error": "仅管理员可切换智能体"})
                aid = body.get("agent_id", "")
                if aid and aid not in {p["id"] for p in agent_providers()}:
                    return self._send(400, {"ok": False, "error": "该 id 不是 Agent 智能体提供方"})
                with LOCK:
                    ag = dict(CFG.get("agent") or {"brain_mode": False, "current_agent_id": ""})
                    ag["current_agent_id"] = aid
                    for p in CFG["providers"]:
                        if p["id"] == aid:
                            p["enabled"] = True
                    CFG["agent"] = ag
                    save_config(CFG)
                audit(mu["username"], "mp.agents.select", aid)
                return self._send(200, {"ok": True, "current_agent": aid, "brain_label": brain_label()})
            if path == "/api/mp/agents/brain":
                if mu.get("role") != "admin":
                    return self._send(403, {"ok": False, "error": "仅管理员可切换生成方式"})
                with LOCK:
                    ag = dict(CFG.get("agent") or {"brain_mode": False, "current_agent_id": ""})
                    ag["brain_mode"] = bool(body.get("enabled", False))
                    CFG["agent"] = ag
                    save_config(CFG)
                audit(mu["username"], "mp.agents.brain", str(ag["brain_mode"]))
                return self._send(200, {"ok": True, "brain_mode": ag["brain_mode"], "brain_label": brain_label()})
            if path == "/api/mp/agents/test":
                aid = body.get("agent_id", "")
                p = next((x for x in CFG["providers"] if x["id"] == aid), None)
                if not p:
                    return self._send(404, {"ok": False, "error": "未找到该提供方"})
                r = GW.health(p)
                GW.record_test(p, bool(r.get("ok")), r.get("latency_ms", 0), r.get("error", ""))
                return self._send(200, {"ok": True, "connected": bool(r.get("ok")),
                                        "latency_ms": r.get("latency_ms", 0), "error": r.get("error", "")})
            if path == "/api/mp/agents/autosend":
                if mu.get("role") != "admin":
                    return self._send(403, {"ok": False, "error": "仅管理员可设置智能体自动外发"})
                cid_req = body.get("company_id") or body.get("company") or ""
                with LOCK:
                    cid, enabled = set_agent_auto_send(bool(body.get("enabled", False)), cid_req or None)
                audit(mu["username"], "mp.agents.autosend", f"company={cid or 'default'} enabled={enabled}")
                return self._send(200, {"ok": True, "company_id": cid, "auto_send": enabled,
                                        "auto_send_default": bool((CFG.get("agent") or {}).get("auto_send_default", False)),
                                        "auto_send_by_company": agent_auto_send_map(),
                                        "brain_label": brain_label(cid or None)})
            if path == "/api/mp/agents/generate":
                qtext = (body.get("question") or body.get("message") or "").strip()
                if not qtext:
                    return self._send(400, {"ok": False, "error": "客户问题为空"})
                cid_req = body.get("company_id") or body.get("company") or None
                if cid_req and not user_can_company(mu, COMPANIES.resolve(cid_req)):
                    return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
                aid = body.get("agent_id", "") or (current_agent() or {}).get("id", "")
                if not aid:
                    return self._send(400, {"ok": False, "error": "请先设置当前智能体"})
                r = reply(qtext, body.get("session_id") or f"mp-agent:{mu['username']}", body.get("channel", "mp-agent"),
                          company_id=cid_req, record=False, shop=body.get("shop", ""),
                          platform=body.get("platform", ""), context_note=body.get("context_note", ""),
                          force_agent_id=aid, agent_only=True, created_by=mu["username"])
                if not r.get("agent_result"):
                    return self._send(502, {"ok": False, "error": r.get("agent_error") or "智能体未生成可用结果"})
                item = create_paste_item(qtext, r["agent_result"], company_id=r["company_id"],
                                         shop=body.get("shop", ""), platform=body.get("platform", ""),
                                         channel=body.get("channel", "mp-agent"), session_id=body.get("session_id", ""),
                                         agent=agent_provider_by_id(aid) or {}, source_type="agent",
                                         source_label=r.get("source_label", ""), sources=r.get("sources", []),
                                         context_note=body.get("context_note", ""), created_by=mu["username"])
                audit(mu["username"], "mp.agent.generate", item["id"])
                return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item),
                                        "agent_result": r["agent_result"], "suggestion": r["agent_result"]})
            if path.startswith("/api/mp/paste/") and (path.endswith("/done") or path.endswith("/ignore")):
                paste_id = path.split("/")[4] if len(path.split("/")) > 4 else ""
                status = "done" if path.endswith("/done") else "ignored"
                item, err = update_paste_status(paste_id, status, mu)
                if err:
                    return self._send(400, {"ok": False, "error": err})
                audit(mu["username"], f"mp.paste.{status}", item["id"])
                return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item),
                                        "counts": paste_counts(_paste_visible_items(mu, status="all"))})
            if path == "/api/mp/paste":
                qtext = (body.get("question") or "").strip()
                text = (body.get("result") or body.get("agent_result") or body.get("text") or "").strip()
                if not qtext or not text:
                    return self._send(400, {"ok": False, "error": "客户问题和生成结果不能为空"})
                cid_req = body.get("company_id") or body.get("company") or None
                if cid_req and not user_can_company(mu, COMPANIES.resolve(cid_req)):
                    return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
                cid = COMPANIES.resolve(cid_req or "default")
                aid = body.get("agent_id", "")
                item = create_paste_item(qtext, text, company_id=cid, shop=body.get("shop", ""),
                                         platform=body.get("platform", ""), channel=body.get("channel", "mp"),
                                         session_id=body.get("session_id", ""),
                                         agent=agent_provider_by_id(aid) if aid else {},
                                         source_type=body.get("source_type", "agent" if aid else "suggest"),
                                         source_label=body.get("source_label", ""), sources=body.get("sources", []),
                                         context_note=body.get("context_note", ""), created_by=mu["username"])
                audit(mu["username"], "mp.paste.create", item["id"])
                return self._send(200, {"ok": True, "paste_item": paste_view(item), "item": paste_view(item)})
            if path == "/api/mp/suggest":
                qtext = (body.get("question") or body.get("message") or "").strip()
                if not qtext: return self._send(400, {"ok": False, "error": "问题为空"})
                cid_req = body.get("company_id") or None
                if cid_req and not user_can_company(mu, COMPANIES.resolve(cid_req)):
                    return self._send(403, {"ok": False, "error": "该账号未被分配此公司"})
                r = reply(qtext, body.get("session_id","mp-suggest"), "mp", company_id=cid_req, record=False,
                          shop=body.get("shop", ""), platform=body.get("platform", ""),
                          context_note=body.get("context_note", ""), created_by=mu["username"])
                _stamp_source(r)
                suggestion = r.get("suggestion") or r.get("agent_result") or r["reply"]
                paste_item = None
                if body.get("save_to_paste"):
                    if r.get("mode") in ("handoff", "sensitive", "user-request", "agent-error") or not suggestion:
                        return self._send(400, {"ok": False, "error": "当前结果需要人工处理，不能存入待粘贴"})
                    item = create_paste_item(qtext, suggestion, company_id=r["company_id"], shop=body.get("shop", ""),
                                             platform=body.get("platform", ""), channel="mp",
                                             session_id=body.get("session_id", ""),
                                             agent=agent_provider_by_id(r.get("agent") or "") if r.get("agent") else {},
                                             source_type="agent" if r.get("agent") else "suggest",
                                             source_label=r.get("source_label", ""), sources=r.get("sources", []),
                                             context_note=body.get("context_note", ""), created_by=mu["username"])
                    paste_item = paste_view(item)
                    audit(mu["username"], "mp.suggest.save_paste", item["id"])
                return self._send(200, {"ok": True, "suggestion": suggestion, "reply": r["reply"],
                                        "agent_result": r.get("agent_result", ""), "mode": r["mode"],
                                        "source_label": r.get("source_label", ""),
                                        "agent": r.get("agent"), "agent_name": r.get("agent_name", ""),
                                        "provider": r.get("provider"), "provider_id": r.get("provider_id"),
                                        "handoff": r["handoff"], "paste_required": r.get("paste_required", False),
                                        "delivery": r.get("delivery", "auto_reply"), "auto_sent": r.get("auto_sent", False),
                                        "sources": r["sources"][:3], "company_id": r["company_id"],
                                        "paste_item": paste_item})
            if path in ("/api/mp/handoffs/claim", "/api/mp/handoffs/reply", "/api/mp/handoffs/close"):
                items = load_handoffs()
                target = next((i for i in items if i["id"]==body.get("id")), None)
                if not target: return self._send(404, {"ok": False, "error": "未找到该会话"})
                if not user_can_company(mu, target.get("company_id","default")):
                    return self._send(403, {"ok": False, "error": "该会话属于未分配给你的公司"})
                if path == "/api/mp/handoffs/claim":
                    if body.get("assign_to") and mu["role"]=="admin":
                        target["assignee"] = body["assign_to"]
                    else:
                        target["assignee"] = mu["username"]
                    target["claimed_at"] = now(); save_handoffs(items)
                    audit(mu["username"], "mp.handoff.claim", target["id"])
                    return self._send(200, {"ok": True, "item": _mp_handoff_view(target, detail=True)})
                if path == "/api/mp/handoffs/reply":
                    text = (body.get("reply") or "").strip()
                    if not text: return self._send(400, {"ok": False, "error": "回复不能为空"})
                    if not target.get("assignee"):
                        target["assignee"] = mu["username"]; target["claimed_at"] = now()
                    send_result = None
                    ch = target.get("channel",""); user_id = target["session"].split(":",1)[-1]
                    if ch in ("wechat-kf","webhook"):
                        try: send_result = get_connector(ch).send_reply(user_id, text, target["session"])
                        except Exception as e: send_result = {"ok": False, "error": str(e)}
                    target.setdefault("replies", []).append({"by": mu["username"], "text": text, "time": now()})
                    target["manual_reply"] = text
                    if body.get("close"):
                        target["status"] = "done"; target["handled_at"] = now()
                    save_handoffs(items); audit(mu["username"], "mp.handoff.reply", f"{target['id']} close={bool(body.get('close'))}")
                    return self._send(200, {"ok": True, "send_result": send_result, "item": _mp_handoff_view(target, detail=True)})
                target["status"] = "done"; target["handled_at"] = now()
                if not target.get("assignee"): target["assignee"] = mu["username"]
                save_handoffs(items); audit(mu["username"], "mp.handoff.close", target["id"])
                return self._send(200, {"ok": True, "item": _mp_handoff_view(target, detail=True)})
            return self._send(404, {"ok": False, "error": "not found"})
        if path == "/api/auth/login":
            users = load_users()
            u = next((x for x in users if x["username"] == body.get("username")), None)
            if not u or not u.get("enabled", True):
                return self._send(401, {"ok": False, "error": "账号不存在或已停用"})
            _s, h = hash_pw(body.get("password", ""), u["salt"])
            if not hmac.compare_digest(h, u["pw_hash"]):
                return self._send(401, {"ok": False, "error": "密码错误"})
            token = secrets.token_hex(24)
            SESSIONS[token] = {"user_id": u["id"], "exp": time.time() + 12 * 3600}
            u["last_seen"] = now()
            if u.get("status") == "offline":
                u["status"] = "online"
            save_users(users)
            audit(u["username"], "login")
            return self._send(200, {"ok": True, "token": token, "user": public_user(u)})
        if path == "/api/auth/logout":
            token = self.headers.get("Authorization", "").replace("Bearer ", "")
            SESSIONS.pop(token, None)
            return self._send(200, {"ok": True})
        if path == "/api/auth/change-password":
            me = current_user(self)
            if not me:
                return self._send(401, {"ok": False, "error": "未登录"})
            users = load_users()
            u = next(x for x in users if x["id"] == me["id"])
            _s, h = hash_pw(body.get("old_password", ""), u["salt"])
            if not hmac.compare_digest(h, u["pw_hash"]):
                return self._send(401, {"ok": False, "error": "原密码错误"})
            new_pw = body.get("new_password", "")
            if len(new_pw) < 6:
                return self._send(400, {"ok": False, "error": "新密码至少 6 位"})
            u["salt"], u["pw_hash"] = hash_pw(new_pw)
            u["must_change"] = False
            save_users(users)
            audit(u["username"], "password.change")
            return self._send(200, {"ok": True})
        if path == "/api/admin/users":
            action = body.get("action")
            users = load_users()
            if action == "create":
                employees = [x for x in users if x["role"] == "employee"]
                if len(employees) >= MAX_EMPLOYEES:
                    return self._send(400, {"ok": False, "error": f"员工账号已达上限 {MAX_EMPLOYEES} 个"})
                uname = (body.get("username") or "").strip()
                if not uname or any(x["username"] == uname for x in users):
                    return self._send(400, {"ok": False, "error": "用户名为空或已存在"})
                if len(body.get("password", "")) < 6:
                    return self._send(400, {"ok": False, "error": "初始密码至少 6 位"})
                salt, h = hash_pw(body["password"])
                comps = [c for c in (body.get("companies") or ["default"]) if COMPANIES.get(c)]
                users.append({"id": f"u{int(time.time()*1000)}", "username": uname, "salt": salt,
                              "pw_hash": h, "role": "employee", "enabled": True, "status": "offline",
                              "created": now(), "must_change": True, "last_seen": "", "companies": comps})
                save_users(users)
                audit(user["username"], "user.create", uname)
                return self._send(200, {"ok": True})
            target = next((x for x in users if x["id"] == body.get("id")), None)
            if not target:
                return self._send(404, {"ok": False, "error": "用户不存在"})
            if target["role"] == "admin" and action in ("delete", "disable"):
                return self._send(400, {"ok": False, "error": "不能删除/停用管理员账号"})
            if action == "delete":
                users = [x for x in users if x["id"] != target["id"]]
                audit(user["username"], "user.delete", target["username"])
            elif action == "toggle":
                target["enabled"] = not target.get("enabled", True)
                audit(user["username"], "user.toggle", target["username"])
            elif action == "set-companies":
                comps = [c for c in (body.get("companies") or []) if COMPANIES.get(c)]
                target["companies"] = comps
                audit(user["username"], "user.set-companies", f"{target['username']} -> {','.join(comps)}")
            elif action == "toggle-dashboard":
                target["can_dashboard"] = not target.get("can_dashboard", True)
                audit(user["username"], "user.toggle-dashboard", f"{target['username']} -> {target['can_dashboard']}")
            elif action == "set-export-scope":
                target["export_scope"] = "all" if body.get("scope")=="all" else "own"
                audit(user["username"], "user.set-export-scope", f"{target['username']} -> {target['export_scope']}")
            elif action == "toggle-export":
                target["can_export"] = not target.get("can_export", True)
                audit(user["username"], "user.toggle-export", f"{target['username']} -> {target['can_export']}")
            elif action == "reset-password":
                if len(body.get("password", "")) < 6:
                    return self._send(400, {"ok": False, "error": "新密码至少 6 位"})
                target["salt"], target["pw_hash"] = hash_pw(body["password"])
                target["must_change"] = True
                audit(user["username"], "user.reset-password", target["username"])
            else:
                return self._send(400, {"ok": False, "error": "未知 action"})
            save_users(users)
            return self._send(200, {"ok": True})
        if path == "/api/admin/presence":
            users = load_users()
            u = next((x for x in users if x["id"] == user["id"]), None)
            if u:
                u["status"] = body.get("status", "online")
                u["last_seen"] = now()
                save_users(users)
            return self._send(200, {"ok": True})
        if path == "/api/admin/handoffs/claim":
            items = load_handoffs()
            target = next((i for i in items if i["id"] == body.get("id")), None)
            if not target:
                return self._send(404, {"ok": False, "error": "未找到"})
            if not user_can_company(user, target.get("company_id", "default")):
                return self._send(403, {"ok": False, "error": "该会话属于未分配给你的公司"})
            if body.get("assign_to") and user["role"] == "admin":
                target["assignee"] = body["assign_to"]
                audit(user["username"], "handoff.assign", f"{target['id']} -> {body['assign_to']}")
            else:
                target["assignee"] = user["username"]
                audit(user["username"], "handoff.claim", target["id"])
            target["claimed_at"] = now()
            save_handoffs(items)
            return self._send(200, {"ok": True, "assignee": target["assignee"]})
        if path == "/api/admin/logs/clear":
            open(LOG_PATH, "w", encoding="utf-8").close()
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})

def make_faq_template_xlsx():
    import io as _io, zipfile as _zf
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    rows = [["问题", "答案", "关键词", "英文问题", "英文答案"],
            ["安卓版怎么下载", "在发布页下载最新APK覆盖安装", "安卓下载,APK", "How to download Android", "Download the latest APK and install over the old version"],
            ["怎么联系作者", "点联系作者复制QQ 710013903", "联系方式", "How to contact the author", "Tap Contact Author to copy QQ 710013903"]]
    def col(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s
    sheet_rows = ""
    for ri, row in enumerate(rows, 1):
        cells = "".join(f'<c r="{col(ci)}{ri}" t="inlineStr"><is><t>{esc(v)}</t></is></c>' for ci, v in enumerate(row))
        sheet_rows += f'<row r="{ri}">{cells}</row>'
    sheet = f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{sheet_rows}</sheetData></worksheet>'
    buf = _io.BytesIO()
    with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="FAQ模板" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()

def openapi_spec():
    return {"openapi": "3.0.3", "info": {"title": "晓寒AI回复系统 API", "version": "1.5.1",
            "description": "AI 回复引擎：知识库检索 + 大模型自动回复 + Agent智能体双模式（默认待粘贴，公司开启自动外发后经连接器发送并留记录）+ 晓寒词典中英切换 + 转人工。鉴权：请求头 X-API-Key（后台生成）。"},
        "servers": [{"url": "http://127.0.0.1:8765"}],
        "components": {"securitySchemes": {"ApiKeyAuth": {"type": "apiKey", "in": "header", "name": "X-API-Key"}}},
        "paths": {
            "/api/chat": {"post": {"summary": "生成客户可见回复（智能体待粘贴模式下 reply 只是等待语，智能体原文进待粘贴队列）", "security": [{"ApiKeyAuth": []}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object",
                    "properties": {"message": {"type": "string"}, "session_id": {"type": "string"}, "channel": {"type": "string"},
                        "company_id": {"type": "string", "description": "公司 id（默认 default；连接器可绑定）"},
                        "shop": {"type": "string", "description": "店铺名（待粘贴/发送记录）"},
                        "platform": {"type": "string", "description": "平台名（待粘贴/发送记录）"},
                        "folder_id": {"type": "string", "description": "检索范围文件夹 id（空=未分类，不传=全公司）"},
                        "include_subtree": {"type": "boolean", "default": True}},
                    "required": ["message"]}}}},
                "responses": {"200": {"description": "回复结果（reply/customer_reply/handoff/mode/sources/delivery/paste_required/paste_item_id/auto_sent）"}}}},
            "/api/health": {"get": {"summary": "健康检查", "responses": {"200": {"description": "状态"}}}},
            "/api/dict/lookup": {"post": {"summary": "晓寒词典查词（中英双向）", "security": [{"ApiKeyAuth": []}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object",
                    "properties": {"word": {"type": "string"}, "lang": {"type": "string"}},
                    "required": ["word"]}}}},
                "responses": {"200": {"description": "查词结果（音标/释义/例句/译法）"}}}},
            "/api/dict/terms": {"post": {"summary": "术语翻译对齐（文本中的中英术语对照）", "security": [{"ApiKeyAuth": []}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object",
                    "properties": {"text": {"type": "string"}, "limit": {"type": "integer"}},
                    "required": ["text"]}}}},
                "responses": {"200": {"description": "术语对照列表"}}}},
            "/api/admin/dict": {"get": {"summary": "词典状态与术语表（需登录）", "responses": {"200": {"description": "状态/开关/术语表"}}}},
            "/api/admin/companies": {"get": {"summary": "公司列表（含知识库计数，上限100）", "responses": {"200": {"description": "公司列表"}}},
                "post": {"summary": "公司新建/改名/启停/删除（管理员）", "responses": {"200": {"description": "结果"}}}},
            "/api/admin/folders": {"get": {"summary": "文件夹子级列表（懒加载）+面包屑", "responses": {"200": {"description": "子文件夹"}}},
                "post": {"summary": "文件夹新建/重命名/移动/删除/搜索（每层≤100子级，深度≤10）", "responses": {"200": {"description": "结果"}}}},
            "/api/admin/dict/glossary": {"post": {"summary": "新增/更新术语（管理员）", "responses": {"200": {"description": "更新后的术语表"}}}},
            "/api/admin/dict/autogen": {"post": {"summary": "从知识库自动生成术语（管理员）", "responses": {"200": {"description": "新增术语列表"}}}},
            "/api/connectors/webhook": {"post": {"summary": "通用 Webhook 连接器入站",
                "responses": {"200": {"description": "回复结果"}}}},
            "/mcp": {"post": {"summary": "MCP JSON-RPC 入口（tools/list, tools/call 等）", "security": [{"ApiKeyAuth": []}],
                "responses": {"200": {"description": "JSON-RPC 响应"}}}},
            "/api/admin/stats": {"get": {"summary": "仪表盘统计", "responses": {"200": {"description": "统计"}}}},
            "/api/mp/agent": {"get": {"summary": "Agent智能体状态（当前智能体/可用列表/生成模式/自动外发状态）", "responses": {"200": {"description": "智能体状态"}}},
                "post": {"summary": "切换当前智能体/生成模式/自动外发（仅管理员）", "responses": {"200": {"description": "更新后的状态"}}}},
            "/api/mp/agents": {"get": {"summary": "小程序智能体契约：当前智能体/生成标签/智能体与大模型列表/auto_send 状态", "responses": {"200": {"description": "agents 列表"}}}},
            "/api/mp/agents/select": {"post": {"summary": "小程序选择当前智能体（仅管理员）", "responses": {"200": {"description": "current_agent/brain_label"}}}},
            "/api/mp/agents/brain": {"post": {"summary": "小程序切换生成模式（大模型自动回复/智能体生成，仅管理员）", "responses": {"200": {"description": "brain_mode/brain_label"}}}},
            "/api/mp/agents/test": {"post": {"summary": "小程序测试智能体/模型连接", "responses": {"200": {"description": "connected/latency_ms/error"}}}},
            "/api/mp/agents/autosend": {"post": {"summary": "小程序设置智能体自动外发开关（仅管理员；company_id 可选，不传设全局默认）", "responses": {"200": {"description": "auto_send/auto_send_by_company"}}}},
            "/api/mp/agents/generate": {"post": {"summary": "小程序调用智能体生成并存入待粘贴", "responses": {"200": {"description": "paste_item"}}}},
            "/api/mp/paste": {"get": {"summary": "小程序待粘贴/发送记录列表（company/shop/platform/status 筛选）", "responses": {"200": {"description": "items/counts"}}},
                "post": {"summary": "小程序把生成结果存入待粘贴", "responses": {"200": {"description": "paste_item"}}}},
            "/api/mp/paste/{id}/done": {"post": {"summary": "小程序标记已粘贴", "responses": {"200": {"description": "paste_item"}}}},
            "/api/mp/paste/{id}/ignore": {"post": {"summary": "小程序忽略待粘贴项", "responses": {"200": {"description": "paste_item"}}}},
            "/api/admin/paste": {"get": {"summary": "后台待粘贴/发送记录列表（需登录）", "responses": {"200": {"description": "items/counts/agent"}}}},
            "/api/admin/agents/autosend": {"post": {"summary": "后台设置智能体自动外发开关（仅管理员；按公司独立）", "responses": {"200": {"description": "auto_send/auto_send_by_company"}}}},
            "/api/admin/agents/generate": {"post": {"summary": "后台调用智能体生成并存入待粘贴", "responses": {"200": {"description": "paste_item"}}}},
            "/api/admin/suggest": {"post": {"summary": "后台话术助手生成（可 save_to_paste 存入待粘贴）", "responses": {"200": {"description": "suggestion/paste_item"}}}},
            "/api/admin/agent": {"get": {"summary": "智能体接入状态与 API Key", "responses": {"200": {"description": "状态"}}},
                "post": {"summary": "保存智能体设置（current_agent_id/brain_mode/auto_send）", "responses": {"200": {"description": "结果"}}}},
        }}

DOCS_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>晓寒AI回复系统 API 文档</title>
<style>body{font-family:system-ui,sans-serif;background:#0a0f1e;color:#e2e8f0;padding:24px;max-width:900px;margin:auto}
h1{color:#22d3ee}code{background:#1e293b;padding:2px 6px;border-radius:4px}.ep{border:1px solid #164e63;border-radius:10px;padding:12px;margin:10px 0;background:#0f172a}
.m{color:#a78bfa;font-weight:700}pre{background:#020617;padding:12px;border-radius:8px;overflow:auto}</style></head>
<body><h1>晓寒AI回复系统 · API 文档</h1><p>OpenAPI JSON：<code>/openapi.json</code>（可导入 Swagger UI / Postman / Apifox）。鉴权：请求头 <code>X-API-Key</code>，在管理后台「智能体接入」生成。</p><div id="eps">加载中…</div>
<h2>快速示例</h2><pre>curl -X POST http://127.0.0.1:8765/api/chat \
  -H "Content-Type: application/json" -H "X-API-Key: xh-你的Key" \
  -d '{"message":"安卓版怎么下载","session_id":"u1"}'</pre>
<script>fetch('/openapi.json').then(r=>r.json()).then(s=>{document.getElementById('eps').innerHTML=
Object.entries(s.paths).map(([p,ops])=>Object.entries(ops).map(([m,o])=>
'<div class="ep"><span class="m">'+m.toUpperCase()+'</span> <code>'+p+'</code> — '+(o.summary||'')+'</div>').join('')).join('');});</script>
</body></html>"""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    args = ap.parse_args()
    seed_if_empty()
    seed_admin()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"晓寒AI回复系统已启动：http://{args.host}:{args.port}/  （Ctrl+C 停止）")
    print(f"知识库：{len(KB.documents)} 篇文档 / {len(KB.chunks)} 个片段 / {len(KB.faqs)} 条FAQ")
    usable = [p["name"] for p in CFG["providers"] if GW.usable(p) and not is_agent_provider(p)]
    usable_agents = [p["name"] for p in agent_providers() if GW.usable(p)]
    print(f"晓寒AI回复系统 v{APP_VERSION}")
    print("可用模型：" + ("、".join(usable) if usable else "无（知识库模式运行，填 Key 或启动本地模型后自动启用）"))
    _cur = current_agent()
    print("可用智能体：" + ("、".join(usable_agents) if usable_agents else "无（在后台 Agent智能体 板块启用并测连接）")
          + (f"；当前智能体：{_cur['name']}；智能体生成：{'开' if CFG.get('agent',{}).get('brain_mode') else '关'}；自动外发：{agent_auto_send_map()}" if _cur else ""))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已停止")

if __name__ == "__main__":
    main()
