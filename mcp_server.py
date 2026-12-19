# -*- coding: utf-8 -*-
"""晓寒AI回复系统 MCP Server（stdio 传输）。
供 Claude Code / OpenClaw / Hermes 等 MCP 客户端以子进程方式接入。
用法：python3 mcp_server.py
客户端配置示例见 docs/智能体接入指南.md。日志走 stderr，stdout 只走 JSON-RPC。"""
import json, os, sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import app as engine
from mcp_tools import MCPTools, handle_jsonrpc

def main():
    engine.seed_if_empty()
    tools = MCPTools(engine)
    print("xiaohan-ai-reply MCP server (stdio) ready", file=sys.stderr)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        resp = handle_jsonrpc(tools, req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()

if __name__ == "__main__":
    main()
