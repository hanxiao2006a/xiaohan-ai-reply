# -*- coding: utf-8 -*-
"""知识库：文档解析、分块、BM25 检索、可选向量检索。纯标准库。"""
import base64, csv as _csv, io, json, math, os, re, shutil, time, zipfile, zlib
from html.parser import HTMLParser
from collections import Counter

# ---------- 文本提取 ----------
def extract_text(filename, raw_bytes):
    ext = os.path.splitext(filename)[1].lower()
    if ext in (".txt", ".md", ".markdown", ".log"):
        for enc in ("utf-8", "gb18030", "latin-1"):
            try:
                return raw_bytes.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw_bytes.decode("utf-8", "ignore")
    if ext == ".csv":
        headers, rows = parse_table(filename, raw_bytes)
        return rows_to_text(headers, rows)
    if ext in (".xlsx", ".xls"):
        headers, rows = parse_table(filename, raw_bytes)
        return rows_to_text(headers, rows)
    if ext in (".html", ".htm"):
        return _html_text(raw_bytes)
    if ext == ".json":
        return _json_text(raw_bytes)
    if ext == ".docx":
        return _docx_text(raw_bytes)
    if ext == ".pdf":
        return _pdf_text(raw_bytes)
    # 兜底：按文本解码
    return raw_bytes.decode("utf-8", "ignore")

# ---------- 表格（xlsx/xls/csv）：保留表头，按行转文本 ----------
def parse_table(filename, raw):
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".csv":
        text = raw.decode("utf-8-sig", "ignore")
        if text.count("�") > 5:
            text = raw.decode("gb18030", "ignore")
        sample = text[:2048]
        try:
            dialect = _csv.Sniffer().sniff(sample, delimiters=",;\t")
        except Exception:
            dialect = _csv.excel
        rows = [r for r in _csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    elif ext == ".xlsx":
        rows = _xlsx_rows(raw)
    elif ext == ".xls":
        rows = _xls_rows(raw)
    else:
        raise ValueError(f"不支持的表格格式: {ext}")
    if not rows:
        return [], []
    headers = [str(c).strip() for c in rows[0]]
    return headers, rows[1:]

def rows_to_text(headers, rows, per_chunk_rows=8):
    """每行转成「表头: 值」文本，多行一段，检索时能定位到具体行。"""
    lines = []
    for r in rows:
        cells = [str(c).strip() for c in r]
        if not any(cells):
            continue
        if headers and len(headers) == len(cells):
            lines.append("；".join(f"{h}: {v}" for h, v in zip(headers, cells) if v))
        else:
            lines.append("；".join(c for c in cells if c))
    out = []
    for i in range(0, len(lines), per_chunk_rows):
        out.append("\n".join(lines[i:i+per_chunk_rows]))
    return "\n\n".join(out)

def _xlsx_rows(raw):
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        ws = wb.active
        return [[("" if c is None else str(c)) for c in row] for row in ws.iter_rows(values_only=True)]
    except ImportError:
        pass
    # 标准库解析：sharedStrings + 首个 sheet
    z = zipfile.ZipFile(io.BytesIO(raw))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        sxml = z.read("xl/sharedStrings.xml").decode("utf-8", "ignore")
        for si in re.findall(r"<si>(.*?)</si>", sxml, re.S):
            shared.append("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S)))
    sheet_name = next((n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)), None)
    if not sheet_name:
        return []
    sxml = z.read(sheet_name).decode("utf-8", "ignore")
    rows = []
    for row_xml in re.findall(r"<row[^>]*>(.*?)</row>", sxml, re.S):
        cells = {}
        for m in re.finditer(r'<c r="([A-Z]+)(\d+)"([^>]*)>(.*?)</c>', row_xml, re.S):
            col = 0
            for ch in m.group(1):
                col = col * 26 + (ord(ch) - 64)
            col -= 1
            attrs, inner = m.group(3), m.group(4)
            vm = re.search(r"<v>(.*?)</v>", inner, re.S)
            if 't="s"' in attrs and vm:
                val = shared[int(vm.group(1))] if int(vm.group(1)) < len(shared) else ""
            elif 't="inlineStr"' in attrs:
                val = "".join(re.findall(r"<t[^>]*>(.*?)</t>", inner, re.S))
            else:
                val = vm.group(1) if vm else ""
            cells[col] = _xml_unescape(val)
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows

def _xls_rows(raw):
    try:
        import xlrd
    except ImportError:
        raise ValueError("旧版 .xls 需要 xlrd 库解析（pip install xlrd），或先用 Excel/WPS 另存为 .xlsx/.csv 再导入")
    wb = xlrd.open_workbook(file_contents=raw)
    ws = wb.sheet_by_index(0)
    return [[str(ws.cell_value(r, c)) for c in range(ws.ncols)] for r in range(ws.nrows)]

def _xml_unescape(s):
    return (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&apos;", "'"))

# ---------- HTML ----------
class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        if tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())

def _html_text(raw):
    p = _TextExtractor()
    p.feed(raw.decode("utf-8", "ignore"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(p.parts))

# ---------- JSON ----------
def _json_text(raw):
    obj = json.loads(raw.decode("utf-8", "ignore"))
    lines = []
    def walk(o, prefix=""):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, f"{prefix}{k}: " if not isinstance(v, (dict, list)) else f"{prefix}{k} ")
        elif isinstance(o, list):
            for item in o:
                walk(item, prefix)
                lines.append("")
        else:
            lines.append(f"{prefix}{o}")
    walk(obj)
    return "\n".join(lines)

def parse_faq_file(filename, raw):
    """从 xlsx/xls/csv/json 解析 FAQ 问答对。返回 [{q,a,keywords,q_en,a_en}]。"""
    ext = os.path.splitext(filename)[1].lower()
    faqs = []
    if ext == ".json":
        obj = json.loads(raw.decode("utf-8", "ignore"))
        items = obj if isinstance(obj, list) else obj.get("faqs", obj.get("items", []))
        for it in items:
            if isinstance(it, dict):
                q = it.get("q") or it.get("question") or it.get("问题") or ""
                a = it.get("a") or it.get("answer") or it.get("答案") or ""
                if q and a:
                    faqs.append({"q": str(q), "a": str(a), "keywords": it.get("keywords", []),
                                 "q_en": str(it.get("q_en") or it.get("question_en") or ""),
                                 "a_en": str(it.get("a_en") or it.get("answer_en") or "")})
        return faqs
    headers, rows = parse_table(filename, raw)
    def find_col(names):
        for i, h in enumerate(headers):
            if any(n in h for n in names):
                return i
        return None
    qi = find_col(["问题", "question", "q"]) or 0
    ai = find_col(["答案", "answer", "a"]) 
    if ai is None:
        ai = 1 if len(headers) > 1 else 0
    ki = find_col(["关键词", "keywords"])
    qei = find_col(["英文问题", "q_en", "question_en"])
    aei = find_col(["英文答案", "a_en", "answer_en"])
    for r in rows:
        cells = [str(c).strip() for c in r]
        q = cells[qi] if qi < len(cells) else ""
        a = cells[ai] if ai < len(cells) else ""
        if q and a:
            kw = []
            if ki is not None and ki < len(cells) and cells[ki]:
                kw = [x.strip() for x in re.split(r"[,，;；]", cells[ki]) if x.strip()]
            faqs.append({"q": q, "a": a, "keywords": kw,
                         "q_en": cells[qei] if qei is not None and qei < len(cells) else "",
                         "a_en": cells[aei] if aei is not None and aei < len(cells) else ""})
    return faqs

def _docx_text(raw):
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return ""
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    xml = (xml.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&apos;", "'"))
    return xml

def _pdf_text(raw):
    # 优先 pypdf
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        pass
    # 标准库兜底：解 Flate 流并抽 Tj/TJ 字符串（适用于简单 PDF）
    texts = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        data = m.group(1)
        try:
            data = zlib.decompress(data)
        except Exception:
            pass
        for s in re.findall(rb"\((?:[^()\\]|\\.)*\)\s*Tj", data):
            texts.append(_pdf_unescape(s[1:s.rfind(b")")]))
        for arr in re.findall(rb"\[(.*?)\]\s*TJ", data, re.S):
            parts = [_pdf_unescape(p[1:-1]) for p in re.findall(rb"\((?:[^()\\]|\\.)*\)", arr)]
            if parts:
                texts.append("".join(parts))
    return "\n".join(t for t in texts if t.strip())

def _pdf_unescape(b):
    b = b.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
    try:
        return b.decode("utf-8")
    except Exception:
        return b.decode("latin-1", "ignore")

# ---------- 分块 ----------
def chunk_text(text, max_len=400, overlap=60):
    text = re.sub(r"\r\n?", "\n", text)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paras:
        paras = [text.strip()] if text.strip() else []
    chunks, cur = [], ""
    for p in paras:
        pieces = [p[i:i+max_len] for i in range(0, len(p), max_len)] if len(p) > max_len else [p]
        for piece in pieces:
            if len(cur) + len(piece) + 1 <= max_len:
                cur = (cur + "\n" + piece) if cur else piece
            else:
                if cur:
                    chunks.append(cur)
                cur = (cur[-overlap:] + "\n" + piece) if cur and overlap else piece
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]

# ---------- 分词（中文二元 + 英文词） ----------
def tokenize(text):
    text = text.lower()
    toks = []
    for w in re.findall(r"[a-z0-9]+", text):
        toks.append(w)
    cjk = re.findall(r"[一-鿿]", text)
    toks.extend(cjk)
    toks.extend("".join(cjk[i:i+2]) for i in range(len(cjk) - 1))
    return toks

# ---------- BM25 ----------
class BM25:
    def __init__(self, docs_tokens):
        self.docs = docs_tokens
        self.N = len(docs_tokens)
        self.avgdl = (sum(len(d) for d in docs_tokens) / self.N) if self.N else 0
        self.df = Counter()
        for d in docs_tokens:
            for t in set(d):
                self.df[t] += 1
        self.idf = {t: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for t, n in self.df.items()}
        self.tf = [Counter(d) for d in docs_tokens]

    def search(self, query, top_k=5, k1=1.5, b=0.75):
        if not self.N:
            return []
        qt = tokenize(query)
        scores = []
        for i, tf in enumerate(self.tf):
            dl = len(self.docs[i]) or 1
            s = 0.0
            for t in qt:
                if t in tf:
                    idf = self.idf.get(t, 0)
                    s += idf * (tf[t] * (k1 + 1)) / (tf[t] + k1 * (1 - b + b * dl / (self.avgdl or 1)))
            if s > 0:
                scores.append((i, s))
        scores.sort(key=lambda x: -x[1])
        return scores[:top_k]

def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0

# ---------- 知识库存储 ----------
MAX_FOLDER_CHILDREN = 100   # 每层每个文件夹下最多子文件夹数
MAX_FOLDER_DEPTH = 10       # 嵌套深度上限（顶层=1）
MAX_COMPANIES = 100         # 公司上限

class KnowledgeBase:
    """单公司知识库：文档/FAQ/文件夹树。文件夹用物化路径 path（/id1/id2/）做子树查询。"""
    def __init__(self, data_dir):
        self.dir = data_dir
        self.docs_dir = os.path.join(data_dir, "docs")
        os.makedirs(self.docs_dir, exist_ok=True)
        self.index_path = os.path.join(data_dir, "index.json")
        self.faq_path = os.path.join(data_dir, "faq.json")
        self.chunks = []      # [{doc, idx, text, folder_id, vector?}]
        self.documents = []   # [{name, chunks, chars, added, folder_id}]
        self.faqs = []        # [{q,a,keywords,q_en,a_en,folder_id}]
        self.folders = []     # [{id,name,parent_id,depth,path,created}]
        self.bm25 = None
        self.load()

    def load(self):
        if os.path.exists(self.index_path):
            try:
                d = json.load(open(self.index_path, encoding="utf-8"))
                self.chunks = d.get("chunks", [])
                self.documents = d.get("documents", [])
                self.folders = d.get("folders", [])
            except Exception:
                self.chunks, self.documents, self.folders = [], [], []
        if os.path.exists(self.faq_path):
            try:
                self.faqs = json.load(open(self.faq_path, encoding="utf-8"))
            except Exception:
                self.faqs = []
        for c in self.chunks:
            c.setdefault("folder_id", "")
        for d in self.documents:
            d.setdefault("folder_id", "")
        for f in self.faqs:
            f.setdefault("folder_id", "")
        self._rebuild_bm25()

    def save(self):
        json.dump({"chunks": self.chunks, "documents": self.documents, "folders": self.folders},
                  open(self.index_path, "w", encoding="utf-8"), ensure_ascii=False)
        json.dump(self.faqs, open(self.faq_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # ---------- 文件夹树 ----------
    def folder_by_id(self, fid):
        for f in self.folders:
            if f["id"] == fid:
                return f
        return None

    def folder_children(self, parent_id=""):
        kids = [f for f in self.folders if f.get("parent_id", "") == (parent_id or "")]
        out = []
        for f in kids:
            out.append({**f, "child_count": sum(1 for x in self.folders if x.get("parent_id") == f["id"]),
                        "doc_count": sum(1 for d in self.documents if d.get("folder_id") == f["id"]),
                        "faq_count": sum(1 for q in self.faqs if q.get("folder_id") == f["id"])})
        return out

    def create_folder(self, name, parent_id=""):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "文件夹名称不能为空"}
        parent = self.folder_by_id(parent_id) if parent_id else None
        if parent_id and not parent:
            return {"ok": False, "error": "上级文件夹不存在"}
        depth = (parent["depth"] + 1) if parent else 1
        if depth > MAX_FOLDER_DEPTH:
            return {"ok": False, "error": f"已达到最大嵌套深度 {MAX_FOLDER_DEPTH} 层，不能再建子文件夹"}
        siblings = [f for f in self.folders if f.get("parent_id", "") == (parent_id or "")]
        if len(siblings) >= MAX_FOLDER_CHILDREN:
            return {"ok": False, "error": f"本层子文件夹已满（{MAX_FOLDER_CHILDREN}/{MAX_FOLDER_CHILDREN}），请换个位置或删除不用的文件夹"}
        if any(f["name"] == name for f in siblings):
            return {"ok": False, "error": "同层已有同名文件夹"}
        fid = "f" + format(int(time.time() * 1000), "x") + format(len(self.folders), "x")
        path = ((parent["path"] if parent else "/") + fid + "/")
        folder = {"id": fid, "name": name, "parent_id": parent_id or "", "depth": depth,
                  "path": path, "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.folders.append(folder)
        self.save()
        return {"ok": True, "folder": folder}

    def rename_folder(self, fid, name):
        f = self.folder_by_id(fid)
        if not f:
            return {"ok": False, "error": "文件夹不存在"}
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "名称不能为空"}
        if any(x["name"] == name and x["id"] != fid for x in self.folders if x.get("parent_id", "") == f.get("parent_id", "")):
            return {"ok": False, "error": "同层已有同名文件夹"}
        f["name"] = name
        self.save()
        return {"ok": True, "folder": f}

    def _subtree(self, fid):
        f = self.folder_by_id(fid)
        if not f:
            return []
        return [x for x in self.folders if x["path"].startswith(f["path"])]

    def subtree_ids(self, fid):
        return {x["id"] for x in self._subtree(fid)}

    def move_folder(self, fid, new_parent_id=""):
        f = self.folder_by_id(fid)
        if not f:
            return {"ok": False, "error": "文件夹不存在"}
        parent = self.folder_by_id(new_parent_id) if new_parent_id else None
        if new_parent_id and not parent:
            return {"ok": False, "error": "目标文件夹不存在"}
        if parent and parent["path"].startswith(f["path"]):
            return {"ok": False, "error": "不能把文件夹移动到它自己的子文件夹里"}
        subtree = self._subtree(fid)
        height = max(x["depth"] for x in subtree) - f["depth"] + 1
        new_depth = (parent["depth"] + 1) if parent else 1
        if new_depth + height - 1 > MAX_FOLDER_DEPTH:
            return {"ok": False, "error": f"移动后将超过最大深度 {MAX_FOLDER_DEPTH} 层（该子树高 {height} 层）"}
        siblings = [x for x in self.folders if x.get("parent_id", "") == (new_parent_id or "") and x["id"] != fid]
        if len(siblings) >= MAX_FOLDER_CHILDREN:
            return {"ok": False, "error": f"目标层子文件夹已满（{MAX_FOLDER_CHILDREN}/{MAX_FOLDER_CHILDREN}）"}
        if any(x["name"] == f["name"] for x in siblings):
            return {"ok": False, "error": "目标层已有同名文件夹"}
        old_path = f["path"]
        new_path = ((parent["path"] if parent else "/") + fid + "/")
        delta = new_depth - f["depth"]
        for x in subtree:
            x["path"] = new_path + x["path"][len(old_path):]
            x["depth"] += delta
        f["parent_id"] = new_parent_id or ""
        self.save()
        return {"ok": True, "folder": f}

    def delete_folder(self, fid, mode="move"):
        """mode=move：文档/FAQ 移至未分类；mode=delete：连同文档/FAQ 一并删。子文件夹一并删除（其内容按 mode 处理）。"""
        f = self.folder_by_id(fid)
        if not f:
            return {"ok": False, "error": "文件夹不存在"}
        ids = self.subtree_ids(fid)
        moved_docs = deleted_docs = 0
        if mode == "delete":
            names = {d["name"] for d in self.documents if d.get("folder_id") in ids}
            deleted_docs = len(names)
            self.chunks = [c for c in self.chunks if c.get("folder_id") not in ids]
            self.documents = [d for d in self.documents if d.get("folder_id") not in ids]
            self.faqs = [q for q in self.faqs if q.get("folder_id") not in ids]
        else:
            for c in self.chunks:
                if c.get("folder_id") in ids:
                    c["folder_id"] = ""
            for d in self.documents:
                if d.get("folder_id") in ids:
                    d["folder_id"] = ""; moved_docs += 1
            for q in self.faqs:
                if q.get("folder_id") in ids:
                    q["folder_id"] = ""
        self.folders = [x for x in self.folders if x["id"] not in ids]
        self._rebuild_bm25()
        self.save()
        return {"ok": True, "deleted_folders": len(ids), "moved_docs": moved_docs, "deleted_docs": deleted_docs}

    def folder_breadcrumb(self, fid):
        f = self.folder_by_id(fid)
        if not f:
            return []
        ids = [x for x in f["path"].strip("/").split("/") if x]
        return [{"id": i, "name": (self.folder_by_id(i) or {}).get("name", i)} for i in ids]

    def search_folders(self, keyword):
        kw = (keyword or "").strip()
        if not kw:
            return []
        out = []
        for f in self.folders:
            if kw in f["name"]:
                out.append({**f, "breadcrumb": [b["name"] for b in self.folder_breadcrumb(f["id"])]})
        return out[:50]

    def scope_folder_ids(self, folder_id=None, include_subtree=True):
        """检索范围：None=全公司；''=未分类；fid=该文件夹（include_subtree 时含全部子集）。"""
        if folder_id is None:
            return None
        if folder_id == "":
            return {""}
        if include_subtree:
            return self.subtree_ids(folder_id)
        return {folder_id}

    def _rebuild_bm25(self):
        self.bm25 = BM25([tokenize(c["text"]) for c in self.chunks])

    def add_document(self, filename, raw_bytes, embed_fn=None, added="", folder_id=""):
        text = extract_text(filename, raw_bytes)
        if not text.strip():
            return {"ok": False, "error": "未能从文件中提取到文本"}
        if folder_id and not self.folder_by_id(folder_id):
            return {"ok": False, "error": "目标文件夹不存在"}
        safe = re.sub(r"[^\w.\-一-鿿]", "_", filename)
        with open(os.path.join(self.docs_dir, safe), "wb") as f:
            f.write(raw_bytes)
        self.chunks = [c for c in self.chunks if c["doc"] != filename]
        parts = chunk_text(text)
        new_chunks = []
        for i, p in enumerate(parts):
            item = {"doc": filename, "idx": i, "text": p, "folder_id": folder_id or ""}
            if embed_fn:
                try:
                    item["vector"] = embed_fn(p)
                except Exception:
                    pass
            new_chunks.append(item)
        self.chunks.extend(new_chunks)
        self.documents = [d for d in self.documents if d["name"] != filename]
        self.documents.append({"name": filename, "chunks": len(parts), "chars": len(text), "added": added,
                               "folder_id": folder_id or ""})
        self._rebuild_bm25()
        self.save()
        return {"ok": True, "chunks": len(parts), "chars": len(text)}

    def delete_document(self, filename):
        self.chunks = [c for c in self.chunks if c["doc"] != filename]
        self.documents = [d for d in self.documents if d["name"] != filename]
        self._rebuild_bm25()
        self.save()
        return {"ok": True}

    def rebuild_vectors(self, embed_fn):
        n = 0
        for c in self.chunks:
            try:
                c["vector"] = embed_fn(c["text"]); n += 1
            except Exception:
                c.pop("vector", None)
        self.save()
        return n

    def search(self, query, top_k=4, query_vector=None, folder_ids=None):
        """返回 [{doc, idx, text, score, folder_id}]。folder_ids=None 全公司；否则只搜这些文件夹。"""
        def in_scope(c):
            return folder_ids is None or c.get("folder_id", "") in folder_ids
        if query_vector and any("vector" in c for c in self.chunks):
            scored = []
            for c in self.chunks:
                if "vector" in c and in_scope(c):
                    scored.append((c, cosine(query_vector, c["vector"])))
            scored.sort(key=lambda x: -x[1])
            return [{"doc": c["doc"], "idx": c["idx"], "text": c["text"], "score": round(s, 4),
                     "folder_id": c.get("folder_id", "")}
                    for c, s in scored[:top_k] if s > 0.15]
        hits = self.bm25.search(query, top_k=max(top_k * 4, top_k))
        out = []
        for i, s in hits:
            c = self.chunks[i]
            if not in_scope(c):
                continue
            out.append({"doc": c["doc"], "idx": c["idx"], "text": c["text"], "score": round(s, 3),
                        "folder_id": c.get("folder_id", "")})
            if len(out) >= top_k:
                break
        return out

    # ---------- FAQ ----------
    def faq_match(self, query, folder_ids=None):
        """返回 (faq, score, exact)。exact=True 表示命中问句本身（强匹配）。folder_ids 限定检索范围。"""
        q = re.sub(r"\s+", "", query.lower())
        best, best_score, best_exact = None, 0.0, False
        for f in self.faqs:
            if folder_ids is not None and f.get("folder_id", "") not in folder_ids:
                continue
            for c, is_q in [(f.get("q", ""), True), (f.get("q_en", ""), True)] + [(k, False) for k in f.get("keywords", [])]:
                cc = re.sub(r"\s+", "", str(c).lower())
                if not cc:
                    continue
                if cc == q:
                    return f, 1.0, True
                if cc in q or q in cc:
                    score = min(len(cc), len(q)) / max(len(cc), len(q))
                    if is_q:
                        score = max(score, 0.85)
                else:
                    qt, ct = set(tokenize(query)), set(tokenize(str(c)))
                    score = len(qt & ct) / max(1, len(qt | ct))
                    if is_q and score >= 0.4:
                        score = max(score, 0.7)
                if score > best_score:
                    best, best_score, best_exact = f, score, is_q
        if best and best_score >= 0.55:
            return best, best_score, best_exact
        return None, best_score, False

    def status(self):
        return {"documents": self.documents, "chunk_count": len(self.chunks),
                "faq_count": len(self.faqs),
                "vector_chunks": sum(1 for c in self.chunks if "vector" in c),
                "folder_count": len(self.folders)}

    def documents_in(self, folder_ids):
        if folder_ids is None:
            return self.documents
        return [d for d in self.documents if d.get("folder_id", "") in folder_ids]

    def faqs_in(self, folder_ids):
        if folder_ids is None:
            return self.faqs
        return [f for f in self.faqs if f.get("folder_id", "") in folder_ids]

# ---------- 多公司管理 ----------
class CompanyManager:
    """公司上限 100；每公司独立目录 data/companies/<id>/（index/faq/docs/glossary）。"""
    def __init__(self, data_dir):
        self.dir = data_dir
        self.companies_dir = os.path.join(data_dir, "companies")
        os.makedirs(self.companies_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "companies.json")
        self.companies = []
        self._kbs = {}
        self._load_or_migrate()

    def _load_or_migrate(self):
        if os.path.exists(self.path):
            try:
                self.companies = json.load(open(self.path, encoding="utf-8"))
                if self.companies:
                    return
            except Exception:
                pass
        # 首次：建默认公司，并把旧版根目录知识库迁入
        default = {"id": "default", "name": "默认公司", "note": "由 v1.1 单公司知识库迁移", "enabled": True,
                   "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.companies = [default]
        cdir = os.path.join(self.companies_dir, "default")
        os.makedirs(cdir, exist_ok=True)
        legacy_index = os.path.join(self.dir, "index.json")
        legacy_faq = os.path.join(self.dir, "faq.json")
        legacy_docs = os.path.join(self.dir, "docs")
        migrated = False
        if os.path.exists(legacy_index):
            shutil.move(legacy_index, os.path.join(cdir, "index.json")); migrated = True
        if os.path.exists(legacy_faq):
            shutil.move(legacy_faq, os.path.join(cdir, "faq.json")); migrated = True
        if os.path.isdir(legacy_docs):
            target = os.path.join(cdir, "docs")
            os.makedirs(target, exist_ok=True)
            for fn in os.listdir(legacy_docs):
                shutil.move(os.path.join(legacy_docs, fn), os.path.join(target, fn))
            try:
                os.rmdir(legacy_docs)
            except Exception:
                pass
        self._save()
        if migrated:
            kb = self.kb("default")
            if kb.documents or kb.faqs:
                r = kb.create_folder("默认文件夹", "")
                fid = r["folder"]["id"] if r.get("ok") else ""
                if fid:
                    for c in kb.chunks:
                        c["folder_id"] = fid
                    for d in kb.documents:
                        d["folder_id"] = fid
                    for f in kb.faqs:
                        f["folder_id"] = fid
                    kb.save()

    def _save(self):
        json.dump(self.companies, open(self.path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def get(self, cid):
        for c in self.companies:
            if c["id"] == cid:
                return c
        return None

    def kb(self, cid):
        if not self.get(cid):
            cid = "default"
        if cid not in self._kbs:
            self._kbs[cid] = KnowledgeBase(os.path.join(self.companies_dir, cid))
        return self._kbs[cid]

    def resolve(self, cid):
        """校验公司存在且启用；无效时回落默认公司。返回 company_id。"""
        c = self.get(cid) if cid else None
        if c and c.get("enabled", True):
            return c["id"]
        d = self.get("default")
        return d["id"] if d else (self.companies[0]["id"] if self.companies else "default")

    def create(self, name, note=""):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "公司名称不能为空"}
        if len(self.companies) >= MAX_COMPANIES:
            return {"ok": False, "error": f"公司数量已达上限（{MAX_COMPANIES}/{MAX_COMPANIES}），请先删除不用的公司"}
        if any(c["name"] == name for c in self.companies):
            return {"ok": False, "error": "已有同名公司"}
        cid = "c" + format(int(time.time() * 1000), "x")
        comp = {"id": cid, "name": name, "note": (note or "").strip(), "enabled": True,
                "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.companies.append(comp)
        self._save()
        return {"ok": True, "company": comp}

    def update(self, cid, name=None, note=None, enabled=None):
        c = self.get(cid)
        if not c:
            return {"ok": False, "error": "公司不存在"}
        if name is not None:
            name = name.strip()
            if not name:
                return {"ok": False, "error": "公司名称不能为空"}
            if any(x["name"] == name and x["id"] != cid for x in self.companies):
                return {"ok": False, "error": "已有同名公司"}
            c["name"] = name
        if note is not None:
            c["note"] = note.strip()
        if enabled is not None:
            c["enabled"] = bool(enabled)
        self._save()
        return {"ok": True, "company": c}

    def delete(self, cid):
        if cid == "default":
            return {"ok": False, "error": "默认公司不能删除（可停用）"}
        c = self.get(cid)
        if not c:
            return {"ok": False, "error": "公司不存在"}
        self.companies = [x for x in self.companies if x["id"] != cid]
        self._kbs.pop(cid, None)
        cdir = os.path.join(self.companies_dir, cid)
        if os.path.isdir(cdir):
            shutil.rmtree(cdir, ignore_errors=True)
        self._save()
        return {"ok": True}

    def list_with_counts(self):
        out = []
        for c in self.companies:
            kb = self.kb(c["id"])
            out.append({**c, "doc_count": len(kb.documents), "faq_count": len(kb.faqs),
                        "folder_count": len(kb.folders), "chunk_count": len(kb.chunks)})
        return out
