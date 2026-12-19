# -*- coding: utf-8 -*-
"""OCR 模块：本地 Tesseract（chi_sim+eng，离线）为默认；可选百度/腾讯云 OCR。
图片直接识别；扫描版 PDF（无文本层）逐页渲染（pdftoppm）后识别。"""
import base64, hashlib, hmac, json, os, shutil, subprocess, tempfile, time, urllib.request, urllib.parse

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")

INSTALL_HINT = ("本地 OCR 引擎未安装。安装方法：Linux 执行 sudo apt install tesseract-ocr tesseract-ocr-chi-sim；"
                "Windows 到 github.com/UB-Mannheim/tesseract/wiki 下载安装包（勾选中文简体）；"
                "macOS 执行 brew install tesseract tesseract-lang。装好后重启本系统即可。也可以在设置里启用云 OCR。")

def tesseract_available():
    return shutil.which("tesseract") is not None

def _variants(image_path):
    """生成 OCR 候选图：原图 + 放大二值化版，取识别效果最好者。"""
    paths = [image_path]
    try:
        from PIL import Image
        img = Image.open(image_path).convert("L")
        if img.width < 1800:
            scale = 1800 / max(1, img.width)
            img = img.resize((1800, int(img.height * scale)), Image.LANCZOS)
        img = img.point(lambda p: 255 if p > 160 else 0)
        out = image_path + ".prep.png"
        img.save(out)
        paths.append(out)
    except Exception:
        pass
    return paths

def _score_text(t):
    import re as _re
    return len(_re.findall(r"[\u4e00-\u9fff0-9]", t))

def _run_tesseract(image_path, lang="chi_sim+eng"):
    if not tesseract_available():
        raise RuntimeError(INSTALL_HINT)
    best = ""
    for p in _variants(image_path):
        for psm in ("6", "3"):
            r = subprocess.run(["tesseract", p, "stdout", "-l", lang, "--psm", psm],
                               capture_output=True, timeout=120)
            if r.returncode == 0:
                t = r.stdout.decode("utf-8", "ignore").strip()
                if _score_text(t) > _score_text(best):
                    best = t
    if best:
        return best
    r = subprocess.run(["tesseract", image_path, "stdout", "-l", lang, "--psm", "6"],
                       capture_output=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("Tesseract 识别失败：" + r.stderr.decode("utf-8", "ignore")[:200])
    return r.stdout.decode("utf-8", "ignore").strip()

def ocr_image_bytes(raw, ext=".png", cfg=None):
    cfg = cfg or {}
    engine = cfg.get("engine", "local")
    if engine == "baidu":
        return _baidu_ocr(raw, cfg)
    if engine == "tencent":
        return _tencent_ocr(raw, cfg)
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
        f.write(raw)
        path = f.name
    try:
        return _run_tesseract(path)
    finally:
        for p in (path, path + ".prep.png"):
            try:
                os.unlink(p)
            except Exception:
                pass

def ocr_pdf_bytes(raw, cfg=None, max_pages=20):
    """扫描版 PDF：pdftoppm 渲染逐页 OCR。"""
    if not shutil.which("pdftoppm"):
        raise RuntimeError("缺少 pdftoppm（poppler-utils），无法渲染扫描版 PDF。Linux: sudo apt install poppler-utils")
    with tempfile.TemporaryDirectory() as td:
        pdf_path = os.path.join(td, "in.pdf")
        open(pdf_path, "wb").write(raw)
        r = subprocess.run(["pdftoppm", "-png", "-r", "300", "-f", "1", "-l", str(max_pages), pdf_path, os.path.join(td, "p")],
                           capture_output=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError("PDF 渲染失败：" + r.stderr.decode("utf-8", "ignore")[:200])
        pages = sorted(f for f in os.listdir(td) if f.endswith(".png"))
        texts = []
        for i, p in enumerate(pages):
            t = _run_tesseract(os.path.join(td, p))
            texts.append(f"【第{i+1}页】{t}")
        return "\n\n".join(texts)

def _baidu_token(cfg):
    url = ("https://aip.baidubce.com/oauth/2.0/token?grant_type=client_credentials"
           f"&client_id={urllib.parse.quote(cfg.get('baidu_api_key',''))}"
           f"&client_secret={urllib.parse.quote(cfg.get('baidu_secret_key',''))}")
    with urllib.request.urlopen(url, timeout=20) as r:
        obj = json.loads(r.read().decode())
    if not obj.get("access_token"):
        raise RuntimeError(f"百度 OCR 获取 token 失败: {obj}")
    return obj["access_token"]

def _baidu_ocr(raw, cfg):
    token = _baidu_token(cfg)
    url = f"https://aip.baidubce.com/rest/2.0/ocr/v1/general_basic?access_token={token}"
    data = urllib.parse.urlencode({"image": base64.b64encode(raw).decode(), "language_type": "CHN_ENG"}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=60) as r:
        obj = json.loads(r.read().decode())
    if obj.get("error_code"):
        raise RuntimeError(f"百度 OCR 失败: {obj.get('error_msg')}")
    return "\n".join(w.get("words", "") for w in obj.get("words_result", []))

def _tencent_ocr(raw, cfg):
    # TC3-HMAC-SHA256 签名，GeneralBasicOCR
    secret_id = cfg.get("tencent_secret_id", "")
    secret_key = cfg.get("tencent_secret_key", "")
    service, host, region, action, version = "ocr", "ocr.tencentcloudapi.com", "ap-guangzhou", "GeneralBasicOCR", "2018-11-19"
    payload = json.dumps({"ImageBase64": base64.b64encode(raw).decode()})
    ts = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))
    ct = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(payload.encode()).hexdigest()
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = f"TC3-HMAC-SHA256\n{ts}\n{scope}\n{hashlib.sha256(canonical_request.encode()).hexdigest()}"
    def _hmac(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()
    k_date = _hmac(("TC3" + secret_key).encode(), date)
    k_service = _hmac(k_date, service)
    k_signing = _hmac(k_service, "tc3_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
    authorization = (f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
                     f"SignedHeaders={signed_headers}, Signature={signature}")
    req = urllib.request.Request(f"https://{host}", data=payload.encode(), method="POST")
    req.add_header("Content-Type", ct)
    req.add_header("Authorization", authorization)
    req.add_header("X-TC-Action", action)
    req.add_header("X-TC-Timestamp", str(ts))
    req.add_header("X-TC-Version", version)
    req.add_header("X-TC-Region", region)
    with urllib.request.urlopen(req, timeout=60) as r:
        obj = json.loads(r.read().decode())
    resp = obj.get("Response", {})
    if resp.get("Error"):
        raise RuntimeError(f"腾讯云 OCR 失败: {resp['Error'].get('Message')}")
    return "\n".join(d.get("DetectedText", "") for d in resp.get("TextDetections", []))

def ocr_status(cfg=None):
    cfg = cfg or {}
    return {"engine": cfg.get("engine", "local"), "tesseract": tesseract_available(),
            "pdftoppm": bool(shutil.which("pdftoppm")), "install_hint": INSTALL_HINT}
