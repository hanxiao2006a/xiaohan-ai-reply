# -*- coding: utf-8 -*-
"""平台连接器统一接口。

每个连接器实现四件事：
1. 收消息：把平台消息转成统一结构 {user_id, session_id, text, msg_id, raw}
2. 发回复：把引擎回复发回平台
3. 转人工：把会话切到人工接待（平台支持时走官方接口）
4. 会话状态同步：查询/同步会话接待状态（平台支持时）

连接器通过回调 on_message(user_id, text, session_id, channel) 调用核心引擎，
引擎返回 {reply, handoff, ...}；handoff=True 时连接器执行转人工。

Agent 智能体双模式约定：reply 永远是客户可见文本。公司自动外发开关关闭时，
智能体原文只在引擎的待粘贴队列里，reply 只是等待语，连接器绝不能发送智能体原文；
开关开启时 reply 才是智能体结果，连接器发送后应把 send_result 回填给引擎留发送记录。
"""

class BaseConnector:
    id = "base"
    name = "基础连接器"

    def __init__(self, cfg, on_message, logger=None):
        self.cfg = cfg or {}
        self.on_message = on_message
        self.logger = logger or (lambda msg: None)

    @property
    def enabled(self):
        return bool(self.cfg.get("enabled"))

    def handle_incoming(self, user_id, text, session_id=None, **kwargs):
        """统一入口：调引擎 -> 返回引擎结果。kwargs 可带 company_id/shop/platform/context_note。"""
        session_id = session_id or f"{self.id}:{user_id}"
        return self.on_message(text, session_id, self.id, **kwargs)

    def send_reply(self, user_id, text, session_id=None):
        raise NotImplementedError

    def transfer_to_human(self, user_id, session_id=None, reason=""):
        """默认无平台动作，仅记录；子类覆盖。"""
        self.logger(f"[{self.id}] 转人工 user={user_id} reason={reason}")
        return {"ok": True, "note": "无平台接口，已记录待人工队列"}

    def sync_session_state(self, user_id, session_id=None):
        return {"ok": True, "state": "unknown"}

    def status(self):
        return {"id": self.id, "name": self.name, "enabled": self.enabled}
