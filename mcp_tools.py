# -*- coding: utf-8 -*-
"""MCP 工具层：把晓寒AI回复系统的能力暴露为 MCP 工具。
被 HTTP /mcp 路由与 stdio MCP Server（mcp_server.py）共用。
JSON-RPC 2.0 手写实现（MCP 协议 2024-11-05），零第三方依赖。"""
import base64, json, os, time

TOOLS = [
    {"name": "generate_reply", "description": "按知识库+生成引擎处理客户问题。reply 永远是客户可见文本；智能体大脑且公司自动外发关闭时，智能体原文只进待粘贴队列，返回 paste_required/paste_item_id，不可把待粘贴结果当已发送回复。",
     "inputSchema": {"type": "object", "properties": {
         "message": {"type": "string", "description": "客户问题"},
         "session_id": {"type": "string", "description": "会话标识（可选）"},
         "channel": {"type": "string", "description": "渠道标识（可选，如 mcp/openclaw）"},
         "company_id": {"type": "string", "description": "公司 id（可选，默认 default；知识库按公司隔离）"},
         "shop": {"type": "string", "description": "店铺名（可选，待粘贴/发送记录用）"},
         "platform": {"type": "string", "description": "平台名（可选，如 淘宝/拼多多/微信客服）"},
         "folder_id": {"type": "string", "description": "检索范围文件夹 id（可选，不传=全公司）"},
         "include_subtree": {"type": "boolean", "default": True}},
         "required": ["message"]}},
    {"name": "invoke_agent", "description": "调用指定 Agent智能体生成结果并存入待粘贴队列（员工复制粘贴到对应店铺；手动调用不自动外发）",
     "inputSchema": {"type": "object", "properties": {
         "message": {"type": "string", "description": "客户问题"},
         "agent_id": {"type": "string", "description": "智能体 id（可选，默认当前智能体）"},
         "company_id": {"type": "string"}, "shop": {"type": "string"}, "platform": {"type": "string"},
         "context_note": {"type": "string"}, "session_id": {"type": "string"}},
         "required": ["message"]}},
    {"name": "list_paste_queue", "description": "列出智能体待粘贴/发送记录（可按公司/店铺/平台/状态筛选）",
     "inputSchema": {"type": "object", "properties": {
         "company_id": {"type": "string"}, "shop": {"type": "string"}, "platform": {"type": "string"},
         "status": {"type": "string", "description": "pending/done/ignored/sent/all，默认 pending"},
         "limit": {"type": "integer", "default": 50}}}},
    {"name": "mark_paste", "description": "标记待粘贴项为已粘贴或已忽略（已粘贴表示员工已在店铺后台人工发送，不调用连接器）",
     "inputSchema": {"type": "object", "properties": {
         "paste_id": {"type": "string"}, "status": {"type": "string", "description": "done 或 ignored"},
         "by": {"type": "string", "description": "处理人（可选）"}},
         "required": ["paste_id", "status"]}},
    {"name": "search_kb", "description": "检索知识库，返回相关片段与来源（可按公司/文件夹范围）",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "top_k": {"type": "integer", "default": 4},
         "company_id": {"type": "string"}, "folder_id": {"type": "string"},
         "include_subtree": {"type": "boolean", "default": True}},
         "required": ["query"]}},
    {"name": "add_faq", "description": "新增一条 FAQ 精确问答到知识库",
     "inputSchema": {"type": "object", "properties": {
         "question": {"type": "string"}, "answer": {"type": "string"},
         "keywords": {"type": "array", "items": {"type": "string"}},
         "company_id": {"type": "string"}, "folder_id": {"type": "string"}},
         "required": ["question", "answer"]}},
    {"name": "add_document", "description": "导入一篇文档到知识库（纯文本内容，自动分块建索引）",
     "inputSchema": {"type": "object", "properties": {
         "filename": {"type": "string", "description": "文件名，如 售后政策.txt"},
         "content": {"type": "string", "description": "文档全文（纯文本）"},
         "content_b64": {"type": "string", "description": "或：文件字节的 base64（pdf/docx 用）"},
         "company_id": {"type": "string"}, "folder_id": {"type": "string"}},
         "required": ["filename"]}},
    {"name": "list_conversations", "description": "列出最近的会话记录（按 session 聚合）",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}}},
    {"name": "get_conversation", "description": "查看某个会话的全部问答记录",
     "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}}, "required": ["session_id"]}},
    {"name": "request_handoff", "description": "把某会话标记为需要人工处理（进入待人工队列）",
     "inputSchema": {"type": "object", "properties": {
         "session_id": {"type": "string"}, "question": {"type": "string"}, "reason": {"type": "string"}},
         "required": ["session_id"]}},
    {"name": "get_stats", "description": "获取系统统计：知识库规模、模型用量、待人工数、今日对话数",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "dict_lookup", "description": "晓寒词典查词（中英双向）：英文词返回音标/中文释义/英文释义/例句/词形；中文词/成语/汉字返回英文译法/拼音/释义/例句",
     "inputSchema": {"type": "object", "properties": {
         "word": {"type": "string", "description": "要查的英文词/词组或中文词/成语/汉字"},
         "lang": {"type": "string", "description": "回复语言 zh/en（可选，默认中文）"},
         "company_id": {"type": "string", "description": "公司 id（可选，公司术语优先）"}},
         "required": ["word"]}},
    {"name": "translate_terms", "description": "术语翻译对齐：找出文本中的中英术语对照（术语表+晓寒词典），保证译法一致；也可给单个术语查对照译法",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "含术语的文本（中英文均可）"},
         "limit": {"type": "integer", "default": 12}, "company_id": {"type": "string"}},
         "required": ["text"]}},
]

class MCPTools:
    """engine: 提供 reply/KB/GW/load_handoffs/enqueue_handoff/now 的对象（app 模块）。"""
    def __init__(self, engine):
        self.e = engine

    def call(self, name, args):
        args = args or {}
        e = self.e
        if name == "generate_reply":
            r = e.reply(args.get("message", ""), args.get("session_id", "mcp"), args.get("channel", "mcp"),
                        company_id=args.get("company_id"), folder_id=args.get("folder_id"),
                        include_subtree=args.get("include_subtree", True) is not False,
                        shop=args.get("shop", ""), platform=args.get("platform", ""), created_by="mcp")
            return {"reply": r["reply"], "customer_reply": r.get("customer_reply", r["reply"]),
                    "handoff": r["handoff"], "mode": r["mode"], "delivery": r.get("delivery", "auto_reply"),
                    "paste_required": bool(r.get("paste_required")), "paste_item_id": r.get("paste_item_id", ""),
                    "paste_status": r.get("paste_status", ""), "auto_sent": bool(r.get("auto_sent")),
                    "agent_auto_send": bool(r.get("agent_auto_send")), "shop": r.get("shop", ""),
                    "platform": r.get("platform", ""), "provider": r["provider"], "model": r["model_used"],
                    "company_id": r.get("company_id"),
                    "sources": [{"doc": s["doc"], "chunk": s["idx"] + 1, "score": s["score"]} for s in r["sources"]]}
        if name == "invoke_agent":
            aid = args.get("agent_id", "") or (e.current_agent() or {}).get("id", "")
            if not aid:
                raise ValueError("未设置当前智能体")
            r = e.reply(args.get("message", ""), args.get("session_id", "mcp-agent"), "mcp-agent",
                        company_id=args.get("company_id"), record=False, shop=args.get("shop", ""),
                        platform=args.get("platform", ""), context_note=args.get("context_note", ""),
                        force_agent_id=aid, agent_only=True, created_by="mcp")
            if not r.get("agent_result"):
                raise ValueError(r.get("agent_error") or "智能体未生成可用结果")
            item = e.create_paste_item(args.get("message", ""), r["agent_result"], company_id=r["company_id"],
                                       shop=args.get("shop", ""), platform=args.get("platform", ""),
                                       channel="mcp-agent", session_id=args.get("session_id", ""),
                                       agent=e.agent_provider_by_id(aid) or {}, source_type="agent",
                                       source_label=r.get("source_label", ""), sources=r.get("sources", []),
                                       context_note=args.get("context_note", ""), created_by="mcp")
            return {"ok": True, "paste_item": e.paste_view(item), "agent_result": r["agent_result"]}
        if name == "list_paste_queue":
            items = e._paste_visible_items(None, company_id=args.get("company_id", ""), shop=args.get("shop", ""),
                                           platform=args.get("platform", ""), status=args.get("status", "pending"))
            return {"items": [e.paste_view(i) for i in reversed(items[-int(args.get("limit", 50)):])],
                    "counts": e.paste_counts(e._paste_visible_items(None, status="all")),
                    "agent_auto_send_by_company": e.agent_auto_send_map()}
        if name == "mark_paste":
            user = {"username": args.get("by", "mcp"), "role": "admin"}
            item, err = e.update_paste_status(args.get("paste_id", ""), args.get("status", ""), user)
            if err:
                raise ValueError(err)
            return {"ok": True, "paste_item": e.paste_view(item)}
        if name == "search_kb":
            kb = e.COMPANIES.kb(e.COMPANIES.resolve(args.get("company_id")))
            fids = kb.scope_folder_ids(args.get("folder_id"), args.get("include_subtree", True) is not False)
            hits = kb.search(args.get("query", ""), top_k=int(args.get("top_k", 4)), folder_ids=fids)
            return {"results": [{"doc": h["doc"], "chunk": h["idx"] + 1, "score": h["score"], "text": h["text"],
                                 "folder_id": h.get("folder_id", "")} for h in hits]}
        if name == "add_faq":
            kb = e.COMPANIES.kb(e.COMPANIES.resolve(args.get("company_id")))
            kb.faqs.append({"q": args.get("question", ""), "a": args.get("answer", ""),
                            "keywords": args.get("keywords", []), "folder_id": args.get("folder_id") or ""})
            kb.save()
            return {"ok": True, "faq_count": len(kb.faqs)}
        if name == "add_document":
            if args.get("content_b64"):
                raw = base64.b64decode(args["content_b64"])
            else:
                raw = (args.get("content") or "").encode("utf-8")
            kb = e.COMPANIES.kb(e.COMPANIES.resolve(args.get("company_id")))
            r = kb.add_document(args.get("filename", "未命名.txt"), raw, added=e.now(),
                                folder_id=args.get("folder_id") or "")
            return r
        if name == "list_conversations":
            logs = self._logs()
            by_session = {}
            for l in logs:
                s = l.get("session", "")
                by_session.setdefault(s, {"session_id": s, "channel": l.get("channel", ""),
                                          "turns": 0, "last_time": "", "last_question": ""})
                by_session[s]["turns"] += 1
                by_session[s]["last_time"] = l.get("time", "")
                by_session[s]["last_question"] = l.get("q", "")[:80]
            items = sorted(by_session.values(), key=lambda x: x["last_time"], reverse=True)
            return {"conversations": items[:int(args.get("limit", 20))]}
        if name == "get_conversation":
            sid = args.get("session_id", "")
            turns = [{"time": l.get("time"), "q": l.get("q"), "a": l.get("a"),
                      "agent_result": l.get("agent_result", ""), "mode": l.get("mode"), "handoff": l.get("handoff"),
                      "delivery": l.get("delivery", "auto_reply"), "paste_id": l.get("paste_id", ""),
                      "paste_status": l.get("paste_status", ""), "auto_sent": bool(l.get("auto_sent"))}
                     for l in self._logs() if l.get("session") == sid]
            return {"session_id": sid, "turns": turns}
        if name == "request_handoff":
            item = e.enqueue_handoff(args.get("question", "") or "(智能体请求转人工)",
                                     args.get("session_id", "mcp"), "mcp",
                                     "agent-request:" + (args.get("reason", "") or ""))
            return {"ok": True, "handoff_id": item["id"]}
        if name == "get_stats":
            logs = self._logs()
            today = time.strftime("%Y-%m-%d")
            return {"kb": e.KB.status(), "companies": e.COMPANIES.list_with_counts(), "usage": e.GW.usage,
                    "pending_handoffs": sum(1 for i in e.load_handoffs() if i["status"] == "pending"),
                    "paste_counts": e.paste_counts(), "agent_auto_send_by_company": e.agent_auto_send_map(),
                    "today_chats": sum(1 for l in logs if (l.get("time") or "").startswith(today)),
                    "total_chats": len(logs),
                    "dict": e.DICT.status() if hasattr(e, "DICT") else None}
        if name == "dict_lookup":
            q = args.get("word") or args.get("query") or ""
            hit = e.DICT.lookup(q, args.get("company_id") or "") if e.DICT.loaded else None
            if not hit:
                return {"found": False, "query": q}
            lang = args.get("lang") or "zh"
            return {"found": True, "result": hit, "formatted": e.DICT.format_lookup_reply(hit, lang)}
        if name == "translate_terms":
            pairs = e.DICT.terms_in_text(args.get("text", ""), limit=int(args.get("limit", 12)),
                                         company_id=args.get("company_id") or "") if e.DICT.loaded else []
            return {"terms": [{"zh": z, "en": en} for z, en in pairs],
                    "block": e.DICT.terminology_block(args.get("text", ""), company_id=args.get("company_id") or "") if e.DICT.loaded else ""}
        raise ValueError(f"未知工具: {name}")

    def _logs(self):
        out = []
        if os.path.exists(self.e.LOG_PATH):
            for ln in open(self.e.LOG_PATH, encoding="utf-8").read().strip().splitlines():
                try:
                    out.append(json.loads(ln))
                except Exception:
                    pass
        return out

def handle_jsonrpc(tools, req):
    """处理一条 JSON-RPC 请求，返回响应 dict 或 None（通知）。"""
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}
    def ok(result):
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    def err(code, message):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}
    if method == "initialize":
        return ok({"protocolVersion": "2024-11-05",
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "xiaohan-ai-reply", "version": "1.5.1"}})
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        try:
            result = tools.call(name, params.get("arguments") or {})
            return ok({"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                       "isError": False})
        except Exception as ex:
            return ok({"content": [{"type": "text", "text": f"工具调用失败: {ex}"}], "isError": True})
    if rid is None:
        return None
    return err(-32601, f"未知方法: {method}")
