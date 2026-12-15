"""Cliente mínimo da API ZappTV usado pelo adaptador do Kydra.

Derivado do arquivo de referência fornecido; inclui catálogo, detalhes,
episódios e playback. Não inclui utilitários para assinar URLs de mídia,
verificar segmentos ou contornar estados de acesso.
"""
import base64
import hashlib
import struct
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import quote

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .matching import split_season
from .reference import zapptv_pb2 as pb

BASES = [
    "http://api.myzapptv.com/api/v1/",
    "http://api.zapptv.co/api/v1/",
    "http://api.zapptv.fun/api/v1/",
    "http://43.157.169.79/api/v1/",
    "http://43.157.147.213/api/v1/",
]
AES_KEY = b"Vk7_GSV5qrMlB^dC"
APP_ID = "f5a8c0603d1f4441a24f81bd1e62c0fa"
CHANNEL = "S002"
VER_CODE, VER_NAME = "1029", "1.0.29"

def wire(b):
    i, res = 0, []
    while i < len(b):
        key, i = _varint(b, i)
        f, w = key >> 3, key & 7
        if w == 0:
            v, i = _varint(b, i)
        elif w == 2:
            l, i = _varint(b, i)
            v, i = b[i:i + l], i + l
        elif w == 5:
            v, i = b[i:i + 4], i + 4
        elif w == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError("wire %d" % w)
        res.append((f, w, v))
    return res

def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if not x & 0x80:
            return r, i

def aes_decrypt(data_b64: bytes) -> bytes:
    """Response.data = base64(AES-128-ECB/PKCS5(protobuf))"""
    raw = base64.b64decode(data_b64)
    d = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
    pt = d.update(raw) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(pt) + u.finalize()

def envelope(raw: bytes):
    flds = wire(raw)
    code = next((v for f, w, v in flds if f == 1), None)
    msg = next((v.decode("utf-8", "replace") for f, w, v in flds if f == 2), "")
    data = next((v for f, w, v in flds if f == 3), b"")
    sign = next((v.decode("utf-8", "replace") for f, w, v in flds if f == 4), "")
    plain = aes_decrypt(data) if data else b""
    return {"code": code, "message": msg, "sign": sign, "plain": plain}

def parse_msg(plain: bytes, msg_name: str):
    if not plain:
        return None
    if pb is not None and msg_name:
        m = getattr(pb, msg_name, None)
        if m is not None:
            obj = m()
            obj.ParseFromString(plain)
            return obj
    return decode_generic(plain)

def decode_generic(b):
    out_ = {}
    for f, w, v in wire(b):
        if w == 2:
            try:
                s = v.decode("utf-8")
                v = s if s.isprintable() else decode_generic(v)
            except Exception:
                v = decode_generic(v)
        out_.setdefault(str(f), []).append(v)
    return out_

def _as_float(value):
    if isinstance(value, bytes) and len(value) == 4:
        return struct.unpack("<f", value)[0]
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0

class ZappTV:
    def __init__(self, base=None, device=None):
        self.base = base or BASES[0]
        self.token = ""
        self.refresh = ""
        self.guest_id = ""
        self.client_ip = ""
        self.server_time = 0
        self.uuid = hashlib.md5((str(uuid.uuid4()) + str(time.time())).encode()).hexdigest()
        self.device_id = device or "9774d56d682e549c"
        self.mac = "DA:1F:2B:3C:4D:5E"
        self.wlan_mac = "DA:1F:2B:3C:4D:5E"
        self.umid = "unknown"
        self.lang = "pt_BR"

    def headers(self, extra=None):
        h = {
            "Content-Encoding": "gzip",
            "serialId": "unknown",
            "appId": APP_ID,
            "uuid": self.uuid,
            "verCode": VER_CODE,
            "verName": VER_NAME,
            "osVerCode": "33",
            "osVerName": "13",
            "hwBrand": "google",
            "hwModel": "Pixel",
            "umid": self.umid,
            "channel": CHANNEL,
            "deviceId": self.device_id,
            "mac": self.mac,
            "wlanMac": self.wlan_mac,
            "lang": self.lang,
            "User-Agent": "okhttp/3.12.13",
        }
        if self.token:
            h["token"] = self.token
        if self.guest_id:
            h["guestId"] = self.guest_id
        if extra:
            h.update(extra)
        return h

    def raw(self, path, method="GET", body=None, extra_headers=None, timeout=None):
        timeout = timeout if timeout is not None else getattr(self, "timeout", 30)
        url = path if path.startswith("http") else self.base + path.lstrip("/")
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=self.headers(extra_headers))
        opener = getattr(self, "_open", None) or urllib.request.urlopen
        try:
            with opener(req, timeout=timeout) as response:
                return response.status, response.read(), url
        except urllib.error.HTTPError as error:
            return error.code, error.read(), url

    def api(self, path, msg_name=None, method="GET", body=None, extra_headers=None):
        st, raw, url = self.raw(path, method, body, extra_headers)
        try:
            env = envelope(raw)
        except Exception:
            return {"http": st, "code": st, "message": raw.decode("utf-8", "replace")[:200],
                    "data": None, "sign": ""}
        data = parse_msg(env["plain"], msg_name)
        return {"http": st, **env, "data": data}

    def guest_login(self):
        r = self.api("guest/login", "LoginResponse")
        if r["data"] is None:
            raise SystemExit("guest/login falhou: %s" % r["message"])
        self.token = r["data"].token
        self.refresh = r["data"].refreshtoken
        self.guest_id = r["data"].userinfo.guestid
        self.policy()
        return r["data"]

    def policy(self):
        r = self.api("policy?vendor=0", "PolicyInfo")
        if r["data"] is not None:
            self.client_ip = r["data"].clientip
            self.server_time = r["data"].servertime
        return r

    def detail_info(self, resid):
        """Metadados normalizados de video/detail, incluindo campos fora do .proto.

        O envelope traz campos que o zapptv.proto reconstruido nao declara: 25 e a
        temporada da serie e 26 indica serie (1) ou filme (0)."""
        st, raw, _ = self.raw("video/detail?id=%s" % quote(str(resid), safe=""))
        env = envelope(raw)
        info = {"http": st, "code": env["code"], "message": env["message"],
                "resid": str(resid), "title": "", "description": "", "category": 0,
                "year": 0, "region": "", "genres": [], "directors": [], "actors": [],
                "duration": 0, "totalepisodes": 0, "extratag": "", "score": 0.0,
                "posterurl": "", "bgposterurl": "", "vipflag": 0, "season": None,
                "is_series": False, "found": False}
        if not env["plain"]:
            return info
        generic = decode_generic(env["plain"])
        block = generic.get("1") or []
        base = block[0] if block else {}
        if not isinstance(base, dict):
            return info

        def text(field, default=""):
            values = base.get(str(field)) or []
            value = values[0] if values else default
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else value

        def number(field, default=0):
            try:
                return int(text(field, default))
            except (TypeError, ValueError):
                return default

        def strings(field):
            values = []
            for value in base.get(str(field)) or []:
                values.append(value.decode("utf-8", "replace") if isinstance(value, bytes) else value)
            return values

        title = text(2)
        category = number(4)
        season = number(25) or None
        if season is None:
            season = split_season(title)[1]
        info.update({
            "title": title, "description": text(3), "category": category,
            "year": number(6), "region": text(7), "genres": strings(8),
            "directors": strings(9), "actors": strings(10),
            "posterurl": text(11), "bgposterurl": text(12),
            "duration": number(13), "totalepisodes": number(14),
            "extratag": text(15),
            "score": round(_as_float((base.get("17") or [0])[0]), 2),
            "vipflag": number(21), "season": season,
            "is_series": category == 2 or bool(number(26)),
            "found": bool(title),
        })
        return info

    def search_items(self, keyword, category="all", count=20, query_type=1, index=0):
        """Resultados de /search. query_type=1 busca conteudo; 0 busca pessoas."""
        path = "search?keyword=%s&queryType=%d&index=%d&count=%d&category=%s" % (
            quote(keyword), query_type, index, count, quote(category))
        r = self.api(path, "SearchResults")
        data = r["data"]
        if data is None:
            return []
        return [{"resid": it.resid, "title": it.title, "posterurl": it.posterurl,
                 "vipflag": it.vipflag, "restype": it.restype} for it in data.results]

    def episodes_items(self, resid):
        r = self.api("video/episodes?id=%s" % quote(str(resid), safe=""), "Episodes")
        data = r["data"]
        if data is None:
            return []
        return [{"num": e.num, "resid": e.baseinfo.resid, "title": e.baseinfo.title,
                 "vipflag": e.baseinfo.vipflag, "posterurl": e.baseinfo.posterurl}
                for e in data.episodes]

    def playback_info(self, resid, ep="", audio=""):
        path = ("video/playback/v5?id=%s&epId=%s&resume=false&audioLang=%s"
                % (quote(str(resid), safe=""), quote(str(ep or ""), safe=""), quote(audio or "", safe="")))
        r = self.api(path, "Playback")
        data = r["data"]
        info = {"http": r["http"], "code": r["code"], "message": r["message"],
                "resid": str(resid), "ep": str(ep or ""), "title": "", "posterurl": "",
                "duration": 0, "totalepisodes": 0, "videovipflag": 0, "uservipflag": 0,
                "previewduration": 0, "streams": [], "subtitles": [], "audios": []}
        if data is None:
            return info
        info.update({
            "title": data.title, "posterurl": data.posterurl, "duration": data.duration,
            "totalepisodes": data.totalepisodes, "videovipflag": data.videovipflag,
            "uservipflag": data.uservipflag, "previewduration": data.previewduration,
            "streams": [{"quality": s.quality, "label": s.label, "vipflag": s.vipflag,
                         "islogin": s.islogin, "type": s.type, "language": s.language, "url": s.url}
                        for s in data.streams],
            "subtitles": [{"language": s.language, "label": s.label, "url": s.url,
                           "format": getattr(s, "exoformat", "")}
                          for s in data.subtitles],
            "audios": [{"language": a.language, "label": a.label} for a in data.audios],
        })
        return info
