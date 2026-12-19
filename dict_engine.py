# -*- coding: utf-8 -*-
"""晓寒词典集成引擎：查词（中英双向）、术语对齐、术语表管理。
词典库：dict/xiaohan_dict.json.gz（源自晓寒词典 v53：英文词库+教材词、汉字、成语、外国人5000）。
纯标准库，启动时加载索引。"""
import gzip, json, os, re

BASE = os.path.dirname(os.path.abspath(__file__))
DICT_PATH = os.path.join(BASE, "dict", "xiaohan_dict.json.gz")

# 电商常用术语种子（管理员可在后台增删改；词典反查不准的以此处为准）
GLOSSARY_SEED = [
    ("保修", "warranty"), ("质保", "warranty"), ("保修期", "warranty period"),
    ("退货", "return"), ("换货", "exchange"), ("退换货", "returns and exchanges"),
    ("退款", "refund"), ("发货", "shipping"), ("物流", "logistics"),
    ("快递", "express delivery"), ("运费", "shipping fee"), ("包邮", "free shipping"),
    ("订单", "order"), ("支付", "payment"), ("付款", "payment"),
    ("发票", "invoice"), ("优惠券", "coupon"), ("折扣", "discount"),
    ("库存", "stock"), ("缺货", "out of stock"), ("有货", "in stock"),
    ("预售", "pre-order"), ("赠品", "free gift"), ("规格", "specification"),
    ("尺寸", "size"), ("尺码", "size"), ("颜色", "color"), ("材质", "material"),
    ("电池", "battery"), ("充电", "charging"), ("充电器", "charger"),
    ("防水", "waterproof"), ("安装", "installation"), ("说明书", "user manual"),
    ("维修", "repair"), ("售后", "after-sales service"), ("客服", "customer service"),
    ("更换", "replacement"), ("可更换", "replaceable"), ("拆卸", "detachable"),
    ("关税", "customs duty"), ("到货", "arrival"), ("签收", "signed for delivery"),
    ("地址", "address"), ("电话", "phone number"), ("账号", "account"),
    ("密码", "password"), ("登录", "log in"), ("注册", "register"),
    ("下载", "download"), ("更新", "update"), ("版本", "version"),
    ("价格", "price"), ("免费", "free"), ("试用", "trial"),
    ("保质期", "shelf life"), ("生产日期", "production date"), ("品牌", "brand"),
    ("型号", "model"), ("配件", "accessories"), ("包装", "packaging"),
    ("质量", "quality"), ("正品", "genuine product"), ("假货", "counterfeit"),
]

# 术语例句（词典无例句时用，电商场景常用句）
GLOSSARY_EXAMPLES = {
    "warranty": "The product comes with a two-year warranty.（本产品带两年保修。）",
    "battery": "The battery is replaceable.（电池可更换。）",
    "replaceable": "The battery is replaceable.（电池可更换。）",
    "refund": "You can apply for a refund within seven days.（七天内可申请退款。）",
    "return": "Please return the item within seven days.（请在七天内退货。）",
    "exchange": "We offer free exchanges for size issues.（尺码问题可免费换货。）",
    "shipping": "Shipping takes three to five days.（发货需三到五天。）",
    "delivery": "Delivery is free for orders over 99 yuan.（满99元免配送费。）",
    "order": "Your order has been shipped.（您的订单已发货。）",
    "payment": "Payment can be made by card or Alipay.（可刷卡或支付宝付款。）",
    "invoice": "We can issue an invoice for your order.（可为您的订单开具发票。）",
    "coupon": "Use the coupon at checkout.（结算时使用优惠券。）",
    "stock": "The item is in stock.（该商品有库存。）",
    "price": "The price includes shipping.（价格含运费。）",
    "size": "Please check the size chart before ordering.（下单前请查看尺码表。）",
    "color": "This model comes in three colors.（该型号有三种颜色。）",
    "waterproof": "The watch is waterproof.（这款手表防水。）",
    "repair": "Repairs are free during the warranty period.（保修期内免费维修。）",
    "download": "You can download the app for free.（可免费下载该应用。）",
    "update": "Please update to the latest version.（请更新到最新版。）",
    "account": "Please log in to your account.（请登录您的账号。）",
    "password": "Please reset your password.（请重置密码。）",
    "address": "Please confirm your delivery address.（请确认收货地址。）",
    "quality": "We guarantee the quality of every product.（我们保证每件产品质量。）",
    "brand": "This is an original brand product.（这是品牌正品。）",
    "model": "This model is our best seller.（该型号是畅销款。）",
}

class DictEngine:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.en = {}; self.variants = {}; self.zh = {}; self.chars = {}; self.idioms = {}
        self.meta = {}
        self.loaded = False
        self.glossary_path = os.path.join(data_dir, "glossary.json")
        self.glossary = []
        self._load()
        self._load_glossary()

    def _load(self):
        try:
            with gzip.open(DICT_PATH, "rt", encoding="utf-8") as f:
                d = json.load(f)
            self.en = d.get("en", {}); self.variants = d.get("variants", {})
            self.zh = d.get("zh", {}); self.chars = d.get("chars", {})
            self.idioms = d.get("idioms", {}); self.meta = d.get("meta", {})
            self.loaded = True
        except Exception:
            self.loaded = False

    # ---------- 术语表 ----------
    def _load_glossary(self):
        if os.path.exists(self.glossary_path):
            try:
                self.glossary = json.load(open(self.glossary_path, encoding="utf-8"))
                return
            except Exception:
                pass
        self.glossary = [{"zh": z, "en": e, "src": "seed"} for z, e in GLOSSARY_SEED]
        self._save_glossary()

    def _save_glossary(self):
        try:
            json.dump(self.glossary, open(self.glossary_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass

    # 公司专有术语表（data/companies/<id>/glossary.json），与全局表合并，公司优先
    def _company_glossary_path(self, company_id):
        return os.path.join(self.data_dir, "companies", company_id, "glossary.json")

    def company_glossary(self, company_id):
        if not company_id:
            return []
        p = self._company_glossary_path(company_id)
        if os.path.exists(p):
            try:
                return json.load(open(p, encoding="utf-8"))
            except Exception:
                return []
        return []

    def _save_company_glossary(self, company_id, items):
        p = self._company_glossary_path(company_id)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        json.dump(items, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def glossary_map(self, company_id=""):
        m = {g["zh"]: g["en"] for g in self.glossary if g.get("zh") and g.get("en")}
        for g in self.company_glossary(company_id):
            if g.get("zh") and g.get("en"):
                m[g["zh"]] = g["en"]  # 公司专有优先
        return m

    def glossary_list(self, company_id=""):
        """company_id 为空返回全局表；否则返回该公司专有表。"""
        return self.company_glossary(company_id) if company_id else self.glossary

    def glossary_upsert(self, zh, en, src="manual", company_id=""):
        zh = (zh or "").strip(); en = (en or "").strip()
        if not zh or not en:
            return False
        if company_id:
            items = self.company_glossary(company_id)
            for g in items:
                if g["zh"] == zh:
                    g["en"] = en; g["src"] = src
                    self._save_company_glossary(company_id, items); return True
            items.append({"zh": zh, "en": en, "src": src})
            self._save_company_glossary(company_id, items); return True
        for g in self.glossary:
            if g["zh"] == zh:
                g["en"] = en; g["src"] = src
                self._save_glossary(); return True
        self.glossary.append({"zh": zh, "en": en, "src": src})
        self._save_glossary(); return True

    def glossary_delete(self, zh, company_id=""):
        if company_id:
            items = self.company_glossary(company_id)
            new = [g for g in items if g["zh"] != zh]
            self._save_company_glossary(company_id, new)
            return len(new) < len(items)
        before = len(self.glossary)
        self.glossary = [g for g in self.glossary if g["zh"] != zh]
        self._save_glossary()
        return len(self.glossary) < before

    def autogen_from_text(self, text, company_id=""):
        """从知识库文本自动发现术语：文本中出现、词典有英译、且不在术语表中的中文词。"""
        have = self.glossary_map(company_id)
        added = []
        found = {}
        for n in (4, 3, 2):
            for i in range(len(text) - n + 1):
                w = text[i:i+n]
                if w in found or w in have:
                    continue
                if re.fullmatch(r"[\u4e00-\u9fff]+", w):
                    e = self.zh.get(w)
                    if e and e.get("en") and len(e["en"]) <= 40 and re.search(r"[A-Za-z]", e["en"]):
                        found[w] = e["en"]
        target = self.company_glossary(company_id) if company_id else self.glossary
        for w, e in sorted(found.items(), key=lambda x: -len(x[0])):
            if any(w in a or a in w for a in added):
                continue
            target.append({"zh": w, "en": e, "src": "auto"})
            added.append(w)
            if len(added) >= 100:
                break
        if added:
            if company_id:
                self._save_company_glossary(company_id, target)
            else:
                self._save_glossary()
        return added

    # ---------- 查词 ----------
    def _lemma(self, w):
        w = w.lower().strip().strip("'\".,!?")
        if w in self.en:
            return w
        if w in self.variants:
            return self.variants[w]
        for suf, rep in [("ies", "y"), ("ied", "y"), ("es", ""), ("s", ""), ("ing", ""), ("ing", "e"),
                         ("ed", ""), ("ed", "e"), ("er", ""), ("est", ""), ("ly", ""), ("ness", ""), ("ment", "")]:
            if w.endswith(suf) and len(w) > len(suf) + 2:
                cand = w[:-len(suf)] + rep
                if cand in self.en:
                    return cand
                if suf == "ing" and len(cand) >= 2 and cand[-1] == cand[-2] and cand[:-1] in self.en:
                    return cand[:-1]
        return None

    def lookup_en(self, word):
        """英文词 -> {word,p,m,d,ex,forms} 或 None。支持词组。"""
        w = (word or "").strip().lower()
        if not w:
            return None
        if w in self.en:
            v = self.en[w]
            return {"word": w, "p": v["p"], "m": v["m"], "d": v["d"],
                    "ex": v["ex"] or GLOSSARY_EXAMPLES.get(w, ""), "forms": v["forms"], "src": "晓寒词典"}
        lem = self._lemma(w)
        if lem:
            v = self.en[lem]
            return {"word": lem, "asked": w, "p": v["p"], "m": v["m"], "d": v["d"],
                    "ex": v["ex"] or GLOSSARY_EXAMPLES.get(lem, ""), "forms": v["forms"], "src": "晓寒词典"}
        return None

    def lookup_zh(self, term, company_id=""):
        """中文词/成语/汉字 -> {term,en,py,def,ex,src} 或 None。术语表优先（公司专有优先于全局）。"""
        t = (term or "").strip()
        if not t:
            return None
        gm = self.glossary_map(company_id)
        if t in gm:
            hit = self.lookup_en(gm[t].split()[0]) if gm[t] else None
            ex = (hit or {}).get("ex", "") or GLOSSARY_EXAMPLES.get(gm[t].lower(), "")
            return {"term": t, "en": gm[t], "py": (self.zh.get(t) or {}).get("py", ""),
                    "def": (self.zh.get(t) or {}).get("def", ""),
                    "ex": ex, "p": (hit or {}).get("p", ""), "src": "术语表"}
        if t in self.idioms:
            v = self.idioms[t]
            return {"term": t, "en": v.get("en", ""), "py": v["py"], "def": v["def"], "ex": v["ex"], "src": "晓寒词典·成语"}
        if t in self.zh:
            v = self.zh[t]
            hit = self.lookup_en(v["en"].split()[0]) if v.get("en") else None
            return {"term": t, "en": v.get("en", ""), "alts": v.get("alts", []), "py": v.get("py", ""),
                    "def": v.get("def", ""), "ex": (hit or {}).get("ex", ""), "p": (hit or {}).get("p", ""), "src": "晓寒词典"}
        if len(t) == 1 and t in self.chars:
            v = self.chars[t]
            return {"term": t, "en": v.get("en", ""), "py": v["py"], "def": v["def"], "ex": "", "src": "晓寒词典·汉字"}
        # 子串兜底：找最长命中的子词
        for n in range(min(len(t), 4), 1, -1):
            for i in range(len(t) - n + 1):
                sub = t[i:i+n]
                if sub in self.zh and self.zh[sub].get("en"):
                    v = self.zh[sub]
                    return {"term": sub, "asked": t, "en": v["en"], "py": v.get("py", ""), "def": v.get("def", ""), "ex": "", "src": "晓寒词典"}
        return None

    def lookup(self, query, company_id=""):
        """自动判断中英并查词。返回统一结构或 None。"""
        q = (query or "").strip()
        if not q:
            return None
        if re.search(r"[\u4e00-\u9fff]", q):
            r = self.lookup_zh(q, company_id)
            if r:
                r["direction"] = "zh2en"
            return r
        r = self.lookup_en(q)
        if r:
            r["direction"] = "en2zh"
        return r

    # ---------- 查词意图识别 ----------
    _EN_PATTERNS = [
        r"what does ['\"]?([a-z][a-z\-' ]{0,30}?)['\"]? mean",
        r"meaning of ['\"]?([a-z][a-z\-' ]{0,30}?)['\"]?(?:\?|$)",
        r"define ['\"]?([a-z][a-z\-' ]{0,30}?)['\"]?(?:\?|$)",
        r"how (?:do you|to) say ['\"]?(.{1,20}?)['\"]? in (?:chinese|english)",
        r"translate ['\"]?(.{1,30}?)['\"]?(?:\?|$| into| to)",
        r"what is ['\"]?([a-z][a-z\-' ]{0,30}?)['\"]? in chinese",
    ]
    _ZH_PATTERNS = [
        r"([\u4e00-\u9fff]{1,8})是什么意思",
        r"([\u4e00-\u9fff]{1,8})用英文怎么说",
        r"([\u4e00-\u9fff]{1,8})的英文(?:是什么|怎么说)?",
        r"([\u4e00-\u9fff]{1,8})怎么读",
        r"翻译(?:一下)?[：:]?\s*([\u4e00-\u9fff]{1,8})",
        r"查(?:一下|词)?[：:]?\s*([\u4e00-\u9fff]{1,8})",
        r"([a-z][a-z\-']{1,30})是什么意思",
        r"([a-z][a-z\-']{1,30})怎么读",
    ]

    def detect_lookup(self, msg):
        """返回 (query, direction) 或 None。direction: en2zh / zh2en"""
        m = (msg or "").strip()
        low = m.lower()
        for pat in self._EN_PATTERNS:
            mm = re.search(pat, low)
            if mm:
                q = mm.group(1).strip()
                if re.search(r"[\u4e00-\u9fff]", q):
                    return (q, "zh2en")
                return (q, "en2zh")
        for pat in self._ZH_PATTERNS:
            mm = re.search(pat, m)
            if mm:
                q = mm.group(1).strip()
                if re.search(r"[\u4e00-\u9fff]", q):
                    return (q, "zh2en")
                return (q, "en2zh")
        return None

    def format_lookup_reply(self, hit, lang):
        """把查词结果组织成回复文本。"""
        if not hit:
            return ""
        if hit.get("direction") == "en2zh" or ("word" in hit):
            w = hit["word"]
            if lang == "en":
                parts = [f'"{w}"']
                if hit.get("p"): parts.append(f"({hit['p']})")
                line = " ".join(parts)
                if hit.get("d"): line += f" — {hit['d']}"
                if hit.get("m"): line += f"\nChinese meaning: {hit['m']}"
                if hit.get("ex"): line += f"\nExample: {hit['ex']}"
                if hit.get("forms"): line += f"\nForms: {hit['forms']}"
                return line + "\n(Source: Xiaohan Dictionary)"
            line = f"「{w}」"
            if hit.get("p"): line += f" {hit['p']}"
            if hit.get("m"): line += f"\n释义：{hit['m']}"
            if hit.get("d"): line += f"\n英文释义：{hit['d']}"
            if hit.get("ex"): line += f"\n例句：{hit['ex']}"
            if hit.get("forms"): line += f"\n词形：{hit['forms']}"
            return line + "\n（来源：晓寒词典）"
        t = hit["term"]
        if lang == "en":
            line = f'"{t}"'
            if hit.get("py"): line += f" ({hit['py']})"
            if hit.get("en"): line += f" means: {hit['en']}"
            elif hit.get("def"): line += f" — {hit['def']}"
            if hit.get("ex"): line += f"\nExample: {hit['ex']}"
            return line + "\n(Source: Xiaohan Dictionary)"
        line = f"「{t}」"
        if hit.get("py"): line += f"（{hit['py']}）"
        if hit.get("en"):
            line += f"英文是：{hit['en']}"
            if hit.get("p"): line += f" {hit['p']}"
            alts = [a for a in hit.get("alts", []) if a != hit["en"]]
            if alts: line += f"（也可用：{', '.join(alts[:3])}）"
        if hit.get("def"): line += f"\n释义：{hit['def']}"
        if hit.get("ex"): line += f"\n例句：{hit['ex']}"
        if not hit.get("en") and hit.get("def"):
            line += "\n（该词暂无词典英译，以上为中文释义）"
        return line + f"\n（来源：{hit.get('src','晓寒词典')}）"

    # ---------- 术语对齐 ----------
    def terms_in_text(self, text, limit=12, company_id=""):
        """找出文本中出现的中英术语对（术语表优先，公司专有优先，其次词典）。返回 [(zh,en),...]"""
        if not text:
            return []
        pairs = []
        seen = set()
        gm = self.glossary_map(company_id)
        # 中文术语（长词优先）
        for zh_t in sorted(gm.keys(), key=len, reverse=True):
            if zh_t in text and zh_t not in seen:
                pairs.append((zh_t, gm[zh_t])); seen.add(zh_t)
        # 英文术语 -> 中文
        low = text.lower()
        en2zh = {}
        for z, e in gm.items():
            en2zh.setdefault(e.lower(), z)
        for w in re.findall(r"[a-z][a-z\-']{2,}", low):
            if w in en2zh and en2zh[w] not in seen:
                pairs.append((en2zh[w], w)); seen.add(en2zh[w])
        # 词典补充：英文词的中文首义
        if len(pairs) < limit:
            for w in re.findall(r"[a-z][a-z\-']{3,}", low):
                if len(pairs) >= limit:
                    break
                hit = self.lookup_en(w)
                if hit and hit.get("m"):
                    gloss = re.split(r"[；;，,]", re.sub(r"^[a-z]+\.\s*", "", hit["m"]))[0].strip()
                    gloss = re.sub(r"\[[^\]]*\]", "", gloss).strip()
                    if gloss and gloss not in seen and len(gloss) <= 8:
                        pairs.append((gloss, hit["word"])); seen.add(gloss)
        return pairs[:limit]

    def expand_en_query(self, msg, company_id=""):
        """英文问题 -> 追加中文术语/释义，提升中文知识库检索命中。"""
        extra = []
        for zh_t, en_t in self.terms_in_text(msg, limit=10, company_id=company_id):
            extra.append(zh_t)
        return (msg + " " + " ".join(extra)).strip() if extra else msg

    def terminology_block(self, *texts, company_id=""):
        """生成注入模型提示词的术语对照块。"""
        pairs = []
        seen = set()
        for t in texts:
            for zh_t, en_t in self.terms_in_text(t or "", limit=12, company_id=company_id):
                if zh_t not in seen:
                    pairs.append((zh_t, en_t)); seen.add(zh_t)
        if not pairs:
            return ""
        lines = "；".join(f"{z} = {e}" for z, e in pairs[:14])
        return f"术语对照（翻译时以此为准，保证译法一致）：{lines}"

    def status(self):
        return {"loaded": self.loaded, "en_count": len(self.en), "zh_count": len(self.zh),
                "idiom_count": len(self.idioms), "char_count": len(self.chars),
                "glossary_count": len(self.glossary), "source": self.meta.get("source", "")}
