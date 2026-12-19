# -*- coding: utf-8 -*-
"""通用 Webhook 连接器：任意平台/自建渠道把消息 POST 进来，系统回 POST。

入站：POST /api/connectors/webhook
  请求头（可选）：X-Connector-Token: <配置的令牌>
  请求体：{"message":"客户问题","user_id":"u123","session_id":"可选","reply_url":"可选，回复回调地址"}
  响应：{"ok":true,"reply":"...","handoff":false,"mode":"faq","sources":[...]}
  若带 reply_url，系统还会把同样的结果 POST 到 reply_url（异步语义由调用方处理）。
出站回复：send_reply 把 {user_id, text, session_id} POST 到配置的 reply_url。
转人工：把 {event:"handoff", user_id, session_id, reason} POST 到 reply_url（若配置）。
"""
import json, urllib.request

try:
    from .base import BaseConnector
except ImportError:
    from base import BaseConnector

class WebhookConnector(BaseConnector):
    id = "webhook"
    name = "通用 Webhook"

    def check_token(self, token):
        want = (self.cfg.get("token") or "").strip()
        return (not want) or (token == want)

    def _post(self, url, payload, timeout=15):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if self.cfg.get("token"):
            req.add_header("X-Connector-Token", self.cfg["token"])
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status

    def handle_webhook(self, body):
        user_id = str(body.get("user_id") or "anonymous")
        text = str(body.get("message") or "")
        session_id = body.get("session_id") or f"webhook:{user_id}"
        r = self.handle_incoming(user_id, text, session_id=session_id)
        out = {"ok": True, "reply": r["reply"], "handoff": r["handoff"], "mode": r["mode"],
               "sources": r.get("sources", []), "session_id": session_id}
        reply_url = body.get("reply_url") or self.cfg.get("reply_url")
        if reply_url:
            try:
                self._post(reply_url, {"user_id": user_id, "text": r["reply"],
                                       "session_id": session_id, "handoff": r["handoff"],
                                       "event": "handoff" if r["handoff"] else "reply"})
            except Exception as e:
                self.logger(f"[webhook] 回调 reply_url 失败: {e}")
        return out

    def send_reply(self, user_id, text, session_id=None):
        url = self.cfg.get("reply_url")
        if not url:
            return {"ok": False, "error": "未配置 reply_url"}
        try:
            code = self._post(url, {"user_id": user_id, "text": text,
                                    "session_id": session_id or f"webhook:{user_id}", "event": "reply"})
            return {"ok": 200 <= code < 300, "status": code}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def transfer_to_human(self, user_id, session_id=None, reason=""):
        url = self.cfg.get("reply_url")
        if url:
            try:
                self._post(url, {"user_id": user_id, "session_id": session_id or f"webhook:{user_id}",
                                 "event": "handoff", "reason": reason})
            except Exception as e:
                self.logger(f"[webhook] 转人工通知失败: {e}")
        return super().transfer_to_human(user_id, session_id, reason)

    def status(self):
        s = super().status()
        s.update({"reply_url": self.cfg.get("reply_url", ""), "token_set": bool(self.cfg.get("token"))})
        return s
