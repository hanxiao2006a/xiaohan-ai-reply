# -*- coding: utf-8 -*-
"""微信客服连接器（官方 API，kf.weixin.qq.com / 企业微信客服接口）。

官方流程：
- 回调 URL 验证：GET 带 msg_signature/timestamp/nonce/echostr，验签后解密 echostr 原样返回。
- 消息回调：POST 加密 XML，事件 kf_msg_or_event 带 token；收到后调用
  POST /cgi-bin/kf/sync_msg 拉取消息列表。
- 发消息：POST /cgi-bin/kf/send_msg {touser, open_kfid, msgtype:"text", text:{content}}
- 转人工：POST /cgi-bin/kf/service_state/trans {open_kfid, external_userid, service_state}
  service_state: 0未处理 1智能助手接待 2待接入池排队 3人工接待 4已结束。
  转人工用 2（进入待接入池，客服在微信客服后台接入）。

配置：corpid（企业ID）、secret（客服 Secret）、token、encoding_aes_key、open_kfid。
api_base 可覆盖（默认 https://qyapi.weixin.qq.com），便于模拟测试。
"""
import json, re, time, urllib.request, urllib.error
import xml.etree.ElementTree as ET

try:
    from .base import BaseConnector
    from .wxcrypto import WXBizMsgCrypt
except ImportError:
    from base import BaseConnector
    from wxcrypto import WXBizMsgCrypt

class WeChatKFConnector(BaseConnector):
    id = "wechat-kf"
    name = "微信客服（官方API）"

    def __init__(self, cfg, on_message, logger=None):
        super().__init__(cfg, on_message, logger)
        self._token = ""
        self._token_exp = 0
        self._cursor = ""
        self.crypt = None
        if self.cfg.get("encoding_aes_key") and self.cfg.get("token") and self.cfg.get("corpid"):
            try:
                self.crypt = WXBizMsgCrypt(self.cfg["token"], self.cfg["encoding_aes_key"], self.cfg["corpid"])
            except Exception as e:
                self.logger(f"[wechat-kf] 加解密初始化失败: {e}")

    @property
    def api_base(self):
        return (self.cfg.get("api_base") or "https://qyapi.weixin.qq.com").rstrip("/")

    def configured(self):
        return bool(self.cfg.get("corpid") and self.cfg.get("secret") and self.crypt)

    # ---------- 官方 API ----------
    def _get_token(self):
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        url = f"{self.api_base}/cgi-bin/gettoken?corpid={self.cfg['corpid']}&corpsecret={self.cfg['secret']}"
        r = self._http_json(url)
        if r.get("errcode") not in (0, None) or not r.get("access_token"):
            raise RuntimeError(f"获取 access_token 失败: {r}")
        self._token = r["access_token"]
        self._token_exp = time.time() + int(r.get("expires_in", 7200))
        return self._token

    def _http_json(self, url, payload=None, timeout=20):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def sync_msg(self, token="", limit=100):
        at = self._get_token()
        payload = {"cursor": self._cursor, "token": token, "limit": limit, "voice_format": 0}
        if self.cfg.get("open_kfid"):
            payload["open_kfid"] = self.cfg["open_kfid"]
        r = self._http_json(f"{self.api_base}/cgi-bin/kf/sync_msg?access_token={at}", payload)
        if r.get("errcode") not in (0, None):
            raise RuntimeError(f"sync_msg 失败: {r}")
        self._cursor = r.get("next_cursor", self._cursor)
        return r.get("msg_list", [])

    def send_reply(self, user_id, text, session_id=None):
        at = self._get_token()
        payload = {"touser": user_id, "open_kfid": self.cfg.get("open_kfid", ""),
                   "msgtype": "text", "text": {"content": text[:2048]}}
        r = self._http_json(f"{self.api_base}/cgi-bin/kf/send_msg?access_token={at}", payload)
        return {"ok": r.get("errcode") in (0, None), "result": r}

    def transfer_to_human(self, user_id, session_id=None, reason=""):
        at = self._get_token()
        payload = {"open_kfid": self.cfg.get("open_kfid", ""), "external_userid": user_id,
                   "service_state": 2}  # 待接入池排队，人工客服在微信客服后台接入
        r = self._http_json(f"{self.api_base}/cgi-bin/kf/service_state/trans?access_token={at}", payload)
        ok = r.get("errcode") in (0, None)
        self.logger(f"[wechat-kf] 转人工 user={user_id} ok={ok} reason={reason}")
        return {"ok": ok, "result": r}

    def sync_session_state(self, user_id, session_id=None):
        at = self._get_token()
        payload = {"open_kfid": self.cfg.get("open_kfid", ""), "external_userid": user_id}
        r = self._http_json(f"{self.api_base}/cgi-bin/kf/service_state/get?access_token={at}", payload)
        return {"ok": r.get("errcode") in (0, None), "state": r.get("service_state"), "result": r}

    # ---------- 回调处理 ----------
    def verify_url(self, msg_signature, timestamp, nonce, echostr):
        if not self.crypt:
            raise RuntimeError("微信客服连接器未配置完整")
        if not self.crypt.verify(msg_signature, timestamp, nonce, echostr):
            raise RuntimeError("回调验签失败")
        plain, _ = self.crypt.decrypt(echostr)
        return plain

    def handle_callback(self, msg_signature, timestamp, nonce, body_xml):
        """处理 POST 回调：验签解密 -> 拉消息 -> 逐条回复/转人工。返回要回给微信的文本。"""
        if not self.crypt:
            raise RuntimeError("微信客服连接器未配置完整")
        root = ET.fromstring(body_xml)
        encrypt = root.findtext("Encrypt") or ""
        if not self.crypt.verify(msg_signature, timestamp, nonce, encrypt):
            raise RuntimeError("回调验签失败")
        plain, _ = self.crypt.decrypt(encrypt)
        ev = ET.fromstring(plain)
        event = ev.findtext("Event") or ""
        results = []
        if event == "kf_msg_or_event":
            token = ev.findtext("Token") or ""
            msgs = self.sync_msg(token=token)
            for m in msgs:
                if m.get("msgtype") != "text":
                    continue
                user_id = m.get("external_userid", "")
                text = (m.get("text") or {}).get("content", "")
                if not user_id or not text:
                    continue
                r = self.handle_incoming(user_id, text, session_id=f"wechat-kf:{user_id}",
                                         shop=self.cfg.get("shop", ""), platform="wechat-kf",
                                         created_by="wechat-kf")
                # reply 是客户可见文本：待粘贴模式下只是等待语；自动外发模式下才是智能体结果。
                send_result = self.send_reply(user_id, r["reply"])
                transfer_result = None
                if r.get("handoff"):
                    transfer_result = self.transfer_to_human(user_id, reason=r.get("mode", ""))
                results.append({"user": user_id, "mode": r.get("mode"), "handoff": r.get("handoff"),
                                "delivery": r.get("delivery", "auto_reply"),
                                "paste_required": bool(r.get("paste_required")),
                                "paste_item_id": r.get("paste_item_id", ""),
                                "auto_sent": bool(r.get("auto_sent")),
                                "send_result": send_result, "transfer_result": transfer_result})
        return "success", results

    def status(self):
        s = super().status()
        s.update({"configured": self.configured(), "open_kfid": self.cfg.get("open_kfid", "")})
        return s
