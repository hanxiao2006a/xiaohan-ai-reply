# -*- coding: utf-8 -*-
"""MCP 客户端（HTTP JSON-RPC）：系统作为 MCP client 调用外部工具服务辅助回复。
配置示例（config.mcp_tools）：
[{"name":"查订单","url":"http://127.0.0.1:9100/mcp","tool":"query_order",
  "keywords":["订单","物流","快递"],"description":"按订单号查状态"}]
引擎在生成回复前，若问题命中 keywords，则调用该工具并把结果注入上下文。
"""
import json, urllib.request

class MCPClient:
    def __init__(self, url, timeout=15):
        self.url = url
        self.timeout = timeout
        self._id = 0
        self._inited = False

    def _rpc(self, method, params=None, notify=False):
        self._id += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            payload["id"] = self._id
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            body = r.read().decode("utf-8", "ignore")
        if notify or not body.strip():
            return None
        obj = json.loads(body)
        if "error" in obj:
            raise RuntimeError(f"MCP 错误: {obj['error']}")
        return obj.get("result")

    def ensure_init(self):
        if self._inited:
            return
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "xiaohan-ai-reply", "version": "1.0.0"}})
        self._rpc("notifications/initialized", {}, notify=True)
        self._inited = True

    def list_tools(self):
        self.ensure_init()
        return (self._rpc("tools/list") or {}).get("tools", [])

    def call_tool(self, name, arguments):
        self.ensure_init()
        r = self._rpc("tools/call", {"name": name, "arguments": arguments}) or {}
        parts = []
        for c in r.get("content", []):
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
        return "\n".join(parts)

def run_configured_tools(cfg_tools, query):
    """返回 [(工具名, 结果文本)]，仅运行关键词命中的工具；失败静默跳过并记录。"""
    out = []
    for t in cfg_tools or []:
        kws = t.get("keywords") or []
        if kws and not any(k in query for k in kws):
            continue
        try:
            client = MCPClient(t["url"])
            text = client.call_tool(t["tool"], {"query": query, "message": query})
            if text:
                out.append((t.get("name", t["tool"]), text[:1500]))
        except Exception as e:
            out.append((t.get("name", t.get("tool", "?")), f"(工具调用失败: {e})"))
    return out
