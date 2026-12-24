"""Model adapter. Only controlled vocabulary can go to a project-approved remote service."""
import http.client
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

from app.ai_bridge import load_ai_module
from app.batch_index import fingerprint
from app.crypto_utils import now_str
from app.governance import RequestError

SLOTS = threading.BoundedSemaphore(1)
OFF = {"mode": "off", "model": ""}


def config(tid):
    path = os.getenv("PILOT_MAPPING_CONFIG")
    if not path:
        return OFF
    try:
        cfg = json.loads(Path(path).read_text())
        url = urlsplit(cfg["baseUrl"].rstrip("/"))
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or not re.fullmatch(r"(?:/[\w-]+)*/v1", url.path)
                or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,96}", cfg["model"])):
            return OFF
        if cfg["mode"] == "local":
            if url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1"):
                return OFF
        elif cfg["mode"] == "external":
            limit = cfg.get("dailyLimit", 20)
            if (url.scheme != "https" or cfg.get("allowExternal") is not True
                    or type(limit) is not int or not 1 <= limit <= 10000
                    or not isinstance(cfg.get("tenantIds"), list) or tid not in cfg["tenantIds"]):
                return OFF
        else:
            return OFF
        keyfile = Path(cfg["keyFile"])
        if keyfile.stat().st_mode & 0o077:
            return OFF
        token = keyfile.read_text().strip()
        if not re.fullmatch(r"[!-~]{8,1024}", token):
            return OFF
        return dict(mode=cfg["mode"], model=cfg["model"], base=url.geturl()[:-3], key=token,
                    dailyLimit=limit if cfg["mode"] == "external" else 0)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return OFF


def status(tid, ctl=None):
    cfg = config(tid)
    public = {k: cfg[k] for k in OFF}
    if ctl and cfg["mode"] == "external":
        public.update(budget(ctl, cfg))
    return public


def budget(ctl, cfg):
    used, = ctl.conn.execute("""SELECT count(*) FROM audit_chain WHERE tenant_id=?
        AND action_code='MAPPING_EXTERNAL' AND created_at>=?""", (ctl.tid, now_str()[:10])).fetchone()
    return {"host": urlsplit(cfg["base"]).hostname, "dailyLimit": cfg["dailyLimit"],
            "remaining": max(0, cfg["dailyLimit"] - used)}


def reserve(ctl, task):
    # Commit one unit in the request transaction before network I/O, even if the provider times out.
    cfg = config(ctl.tid)
    if fingerprint(cfg) != task["binding"]:
        raise RequestError(409, "模型配置已变化，请刷新")
    available = budget(ctl, cfg)
    if not available["remaining"]:
        raise RequestError(429, "本项目今日外部比对次数已满，可继续使用本地规则")
    ctl.audit("MAPPING_EXTERNAL", task["context"]["key"],
              {"model": task["model"], "host": available["host"], "revision": task["context"]["revision"]})


def direct(req, timeout):
    """One bounded request. No process proxy, cookies, redirects or error body forwarding."""
    url = urlsplit(req.full_url)
    kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = kind(url.hostname, url.port, timeout=timeout)
    try:
        conn.request("POST", url.path, req.data, req.headers)
        res = conn.getresponse()
        if res.status != 200:
            return res.status, {}, b""
        raw = res.read(32769)
        if len(raw) > 32768:
            raise ValueError("response too large")
        return 200, {}, raw
    finally:
        conn.close()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def predict(job):
    if not SLOTS.acquire(blocking=False):
        return {"error": "模型正忙，可先用规则试跑"}
    try:
        cfg = config(job["tid"])
        if cfg["mode"] == "off" or fingerprint(cfg) != job["binding"]:
            return {"error": "模型配置已变化，请刷新"}
        if job["kind"] != "compare" and cfg["mode"] != "local":
            return {"error": "中文指令仅支持本机模型"}
        gateway = load_ai_module("qwen_gateway")
        client = gateway.VllmAscendClient(cfg["base"], cfg["key"], timeout_seconds=25, transport=direct)
        response = client.chat_completions({
            "model": cfg["model"], "messages": job["messages"], "max_tokens": 160,
            "temperature": 0, "stream": False, "response_format": {"type": "json_object"},
        })
        choice, = response["choices"]
        if choice.get("finish_reason", "stop") != "stop":
            raise ValueError("incomplete")
        obj = json.loads(choice["message"]["content"], object_pairs_hook=unique)
        if not isinstance(obj, dict) or any(not isinstance(v, str) for v in obj.values()):
            raise ValueError("bad shape")
        return {"value": obj}
    except Exception:
        # Remote errors can contain credentials, echoed prompts or unsupported fields.
        return {"error": "模型未响应或回答格式无效，可继续使用规则和人工核对"}
    finally:
        SLOTS.release()


def job(tid, kind, system, data, context, confirmed):
    cfg = config(tid)
    if cfg["mode"] == "off":
        raise RequestError(409, "该项目未配置模型，可使用离线规则")
    if cfg["mode"] == "external" and (kind != "compare" or confirmed is not True):
        raise RequestError(403, "外部接口只允许确认后比较标准词条，不发送输入文本")
    return {"tid": tid, "kind": kind, "mode": cfg["mode"], "model": cfg["model"],
            "binding": fingerprint(cfg), "context": context,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]}
