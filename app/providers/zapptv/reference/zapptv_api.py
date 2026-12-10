#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZappTV (com.yyt.zapptv v1.0.29) - cliente de referencia da API de catalogo e reproducao.
Engenharia reversa a partir do APK (jadx + analise do libtool.so).

Dependencias: pip install cryptography protobuf
Uso:  python zapptv_api.py <comando> [args]

Suporte a TMDB ID:
  * `detail`, `episodes` e `playback` aceitam referencias `tmdb:<id>`,
    `tmdb:movie:<id>` e `tmdb:tv:<id>` alem do resid normal;
  * `tmdb` agrupa busca, resolucao nos dois sentidos, vinculo manual e
    import/export do mapa resid <-> tmdb_id (tmdb_map.json);
  * a camada TMDB vive em zapptv_tmdb.py e usa a API v3 (TMDB_API_KEY).
"""
import argparse
import base64
import gzip
import hashlib
import hmac
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:
    if __package__:
        from . import zapptv_pb2 as pb
    else:
        import zapptv_pb2 as pb
except ImportError:
    pb = None

try:
    if __package__:
        from . import zapptv_tmdb as tmdbs
    else:
        import zapptv_tmdb as tmdbs
except ImportError:
    tmdbs = None

TMDB_ERROR = tmdbs.TmdbError if tmdbs is not None else RuntimeError

# ---------------------------------------------------------------- constantes
BASES = [
    "http://api.myzapptv.com/api/v1/",
    "http://api.zapptv.co/api/v1/",
    "http://api.zapptv.fun/api/v1/",
    "http://43.157.169.79/api/v1/",
    "http://43.157.147.213/api/v1/",
]
AES_KEY = b"Vk7_GSV5qrMlB^dC"   # libtool.so getFlag1()  -> AES-128-ECB
HMAC_KEY = b"93r053fRpr$03q"    # libtool.so getFlag2()  -> HMAC-SHA256
SIGN_KEY = hashlib.md5(HMAC_KEY).hexdigest()   # chave efetiva do HMAC das URLs de midia
APP_ID = "f5a8c0603d1f4441a24f81bd1e62c0fa"
CHANNEL = "S002"
VER_CODE, VER_NAME = "1029", "1.0.29"   # versao que o servidor aceita
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".zapptv_state.json")

_TMDB_REF = re.compile(r"^tmdb(?:[: -](movie|tv|series|show))?[: -](\d+)$", re.IGNORECASE)


def out(*a):
    print(*a)


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=1, default=str))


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

    # ------------------------------------------------------------- headers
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

    # ------------------------------------------------------------- HTTP
    def raw(self, path, method="GET", body=None, extra_headers=None, timeout=None):
        timeout = timeout if timeout is not None else getattr(self, "timeout", 30)
        url = path if path.startswith("http") else self.base + path.lstrip("/")
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=self.headers(extra_headers))
        # ``_open`` é um gancho: o adaptador do Kydra injeta um cliente com
        # pooling de conexões; sem ele, mantém-se o urlopen padrão.
        opener = getattr(self, "_open", None) or urllib.request.urlopen
        try:
            with opener(req, timeout=timeout) as r:
                return r.status, r.read(), url
        except urllib.error.HTTPError as e:
            return e.code, e.read(), url

    def api(self, path, msg_name=None, method="GET", body=None, extra_headers=None, quiet=False):
        st, raw, url = self.raw(path, method, body, extra_headers)
        try:
            env = envelope(raw)
        except Exception:
            return {"http": st, "code": st, "message": raw.decode("utf-8", "replace")[:200],
                    "data": None, "sign": ""}
        data = parse_msg(env["plain"], msg_name)
        if not quiet:
            out(f"HTTP {st}  code={env['code']}  {env['message']}  sign={env['sign'] or '-'}")
        return {"http": st, **env, "data": data}

    # ------------------------------------------------------------- sessao
    def guest_login(self, quiet=False):
        r = self.api("guest/login", "LoginResponse", quiet=quiet)
        if r["data"] is None:
            raise SystemExit("guest/login falhou: %s" % r["message"])
        self.token = r["data"].token
        self.refresh = r["data"].refreshtoken
        self.guest_id = r["data"].userinfo.guestid
        if not quiet:
            out(f"token={self.token[:24]}...  guestId={self.guest_id}")
        self.policy(quiet)
        return r["data"]

    def policy(self, quiet=True):
        r = self.api("policy?vendor=0", "PolicyInfo", quiet=True)
        if r["data"] is not None:
            self.client_ip = r["data"].clientip
            self.server_time = r["data"].servertime
            if not quiet:
                out(f"clientIP={self.client_ip}  serverTime={self.server_time}  domain={r['data'].domain}")
        return r

    def refresh_token(self):
        body = json.dumps({"refreshToken": self.refresh}).encode()
        r = self.api("token/refresh", "RefreshResponse", method="POST", body=body,
                     extra_headers={"Content-Type": "application/json"})
        if r["data"] is not None:
            self.token = r["data"].token
            self.refresh = r["data"].refreshtoken
        return r

    # ------------------------------------------------------------- midia
    def sign_media_url(self, url, vid="", ep_id="", token=None, ts=None, guest_id=None,
                       client_ip=None, device_id=None, app_version=None):
        """Reproduz md.a.k() + BoxJNI.b(): assina uma URL de midia (segmento/m3u8).
        O servidor valida: path real, presenca de token/ts/nonce/path/deviceId/clientIP/
        guestId/vid/epId/sign e HMAC-SHA256(chave=md5(flag2), dados=valores concatenados)."""
        token = self.token if token is None else token
        ts = int(self.server_time or time.time()) if ts is None else ts
        guest_id = self.guest_id if guest_id is None else guest_id
        client_ip = self.client_ip if client_ip is None else client_ip
        device_id = self.device_id if device_id is None else device_id
        app_version = VER_NAME if app_version is None else app_version
        p = urlsplit(url)
        path = unquote(p.path)          # Uri.getPath() do Android devolve decodificado
        orig = parse_qsl(p.query, keep_blank_values=True)
        base = f"{p.scheme}://{p.netloc}{p.path}"
        params = [("token", token), ("ts", str(ts)),
                  ("nonce", uuid.uuid4().hex + str(time.time_ns())), ("path", path),
                  ("deviceId", device_id), ("osModel", "Pixel"), ("osBrand", "google"),
                  ("os", "Android"), ("osVersion", "13"), ("appVersion", app_version),
                  ("uid", ""), ("clientIP", client_ip), ("vid", vid), ("epId", ep_id),
                  ("guestId", guest_id), ("sign", SIGN_KEY)]
        params += orig
        sig = hmac.new(SIGN_KEY.encode(), "".join(v for k, v in params).encode(),
                       hashlib.sha256).hexdigest()
        final = [(k, sig if k == "sign" else v) for k, v in params]
        return base + "?" + urlencode(final, quote_via=quote)

    def fetch_media(self, url, timeout=30):
        opener = getattr(self, "_open", None) or urllib.request.urlopen
        try:
            with opener(urllib.request.Request(url, headers={"User-Agent": "okhttp/3.12.13"}),
                        timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""

    # ------------------------------------------------------------- metadados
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
        if season is None and tmdbs is not None:
            season = tmdbs.split_season(title)[1]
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
        r = self.api(path, "SearchResults", quiet=True)
        data = r["data"]
        if data is None:
            return []
        return [{"resid": it.resid, "title": it.title, "posterurl": it.posterurl,
                 "vipflag": it.vipflag, "restype": it.restype} for it in data.results]

    def episodes_items(self, resid):
        r = self.api("video/episodes?id=%s" % quote(str(resid), safe=""), "Episodes", quiet=True)
        data = r["data"]
        if data is None:
            return []
        return [{"num": e.num, "resid": e.baseinfo.resid, "title": e.baseinfo.title,
                 "vipflag": e.baseinfo.vipflag, "posterurl": e.baseinfo.posterurl}
                for e in data.episodes]

    def playback_info(self, resid, ep="", audio=""):
        path = ("video/playback/v5?id=%s&epId=%s&resume=false&audioLang=%s"
                % (quote(str(resid), safe=""), quote(str(ep or ""), safe=""), quote(audio or "", safe="")))
        r = self.api(path, "Playback", quiet=True)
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
                         "islogin": s.islogin, "type": s.type, "url": s.url}
                        for s in data.streams],
            "subtitles": [{"language": s.language, "label": s.label, "url": s.url,
                           "format": getattr(s, "exoformat", "")}
                          for s in data.subtitles],
            "audios": [{"language": a.language, "label": a.label} for a in data.audios],
        })
        return info

    # ------------------------------------------------------------- estado
    def save(self):
        json.dump({"base": self.base, "token": self.token, "refresh": self.refresh,
                   "guest_id": self.guest_id, "uuid": self.uuid, "device_id": self.device_id,
                   "mac": self.mac, "wlan_mac": self.wlan_mac, "client_ip": self.client_ip,
                   "server_time": self.server_time}, open(STATE, "w", encoding="utf-8"), indent=1)

    @classmethod
    def load(cls):
        if not os.path.exists(STATE):
            return None
        d = json.load(open(STATE, encoding="utf-8"))
        c = cls(base=d.get("base"))
        for k, v in d.items():
            if hasattr(c, k):
                setattr(c, k, v)
        return c


# ------------------------------------------------------------------ contexto
def tmdb_require() -> None:
    if tmdbs is None:
        raise SystemExit("zapptv_tmdb.py nao encontrado: mantenha os dois modulos na mesma pasta")


class Context:
    """Cliente + mapa TMDB + resolvedor usados pelos comandos."""

    def __init__(self, client, args):
        self.client = client
        self.args = args
        self.tmdb = None
        self.mapping = None
        self._resolver = None
        if tmdbs is None:
            return
        key = args.tmdb_key or os.environ.get("TMDB_API_KEY")
        bearer = args.tmdb_bearer or os.environ.get("TMDB_BEARER")
        if key or bearer:
            try:
                self.tmdb = tmdbs.TmdbClient(api_key=key, bearer=bearer,
                                             language=args.tmdb_lang)
            except tmdbs.TmdbError:
                self.tmdb = None
        self.mapping = tmdbs.TmdbMap(args.map or tmdbs.default_map_path())

    @property
    def resolver(self):
        if self._resolver is None:
            self._resolver = tmdbs.TmdbResolver(
                self.client, self.tmdb, self.mapping,
                threshold=self.args.threshold or tmdbs.DEFAULT_THRESHOLD,
                language=self.args.tmdb_lang)
        return self._resolver

    def tmdb_entry(self, resid, resolve=False):
        """Vinculo TMDB ja conhecido (mapa) ou resolvido agora, se houver chave."""
        if self.mapping is None:
            return None
        entry = self.mapping.get_by_resid(str(resid))
        if entry:
            return entry
        if not resolve or self.tmdb is None or self.args.no_tmdb:
            return None
        try:
            self.resolver.resolve_resid(str(resid))
        except tmdbs.TmdbError:
            return None
        return self.mapping.get_by_resid(str(resid))


def parse_ref(ref, kind=None):
    """Interpreta `tmdb:550`, `tmdb:movie:550`, `tmdb:tv:1399` ou um resid comum."""
    text = str(ref or "").strip()
    match = _TMDB_REF.match(text)
    if not match:
        return {"resid": text}
    ref_kind = (match.group(1) or kind or "movie").lower()
    if tmdbs is not None:
        ref_kind = tmdbs.normalize_kind(ref_kind)
    else:
        ref_kind = "tv" if ref_kind in ("tv", "series", "show") else "movie"
    return {"tmdb_id": int(match.group(2)), "kind": ref_kind}


def resolve_ref(ctx, ref):
    """Devolve (resid, resultado_tmdb|None) para uma referencia de id."""
    parsed = parse_ref(ref, getattr(ctx.args, "kind", None))
    if "resid" in parsed:
        return parsed["resid"], None
    tmdb_require()
    result = ctx.resolver.resolve_tmdb_id(parsed["tmdb_id"], parsed["kind"],
                                          season=getattr(ctx.args, "season", None),
                                          force=getattr(ctx.args, "force", False))
    best = result.get("best")
    if not best:
        raise SystemExit(
            "TMDB %s:%s sem correspondencia no catalogo (limiar %.2f). "
            "Tente --threshold menor, --force, ou vincule manualmente com "
            "`tmdb link <resid> %s`"
            % (parsed["kind"], parsed["tmdb_id"], ctx.resolver.threshold, parsed["tmdb_id"]))
    return best["resid"], result


# ------------------------------------------------------------------ comandos
def cmd_blocks(ctx):
    r = ctx.client.api("blocks", "BlockInfoList", quiet=True)
    data = r["data"]
    if data is None:
        return []
    return [{"blockid": b.blockid, "blockname": b.blockname, "blocktype": b.blocktype,
             "style": b.style, "isdefault": b.isdefault} for b in data.blocks]


def cmd_block(ctx, block_type, count=8):
    r = ctx.client.api(
        "block/optimize/%s?index=0&count=%d&itemsPerRow=16" % (quote(block_type), count),
        "FullScrollBlock", quiet=True)
    data = r["data"]
    result = {"block": block_type, "carousels": [], "rows": []}
    if data is None:
        return result
    result["carousels"] = [{"resid": c.resid, "title": c.title, "vipflag": c.vipflag}
                           for c in data.carousels]
    for row in data.resrows:
        result["rows"].append({"rowid": row.rowid, "rowname": row.rowname,
                               "items": [{"resid": it.resid, "title": it.title,
                                          "vipflag": it.vipflag} for it in row.resinfos]})
    return result


def cmd_detail(ctx, ref):
    resid, _ = resolve_ref(ctx, ref)
    info = ctx.client.detail_info(resid)
    entry = ctx.tmdb_entry(resid, resolve=True)
    if entry:
        info["tmdb"] = entry
    return info


def cmd_episodes(ctx, ref):
    resid, _ = resolve_ref(ctx, ref)
    info = ctx.client.detail_info(resid)
    result = {"resid": resid, "title": info.get("title", ""),
              "episodes": ctx.client.episodes_items(resid)}
    entry = ctx.tmdb_entry(resid)
    if entry:
        result["tmdb"] = entry
    return result


def cmd_playback(ctx, ref, ep="", audio=""):
    resid, _ = resolve_ref(ctx, ref)
    info = ctx.client.playback_info(resid, ep, audio)
    entry = ctx.tmdb_entry(resid)
    if entry:
        info["tmdb"] = entry
    return info


def cmd_search(ctx, keyword, people=False, count=20):
    query_type = 0 if people else 1
    path = "search?keyword=%s&queryType=%d&index=0&count=%d&category=all" % (
        quote(keyword), query_type, count)
    r = ctx.client.api(path, "SearchResults", quiet=True)
    data = r["data"]
    if data is None:
        return []
    items = []
    for it in data.results:
        item = {"resid": it.resid, "title": it.title, "posterurl": it.posterurl,
                "vipflag": it.vipflag}
        entry = ctx.tmdb_entry(it.resid)
        if entry:
            item["tmdb"] = entry
        items.append(item)
    return items


def cmd_live(ctx):
    r = ctx.client.api("live/channels", "ChannelList", quiet=True)
    data = r["data"]
    if data is None:
        return []
    return [{"rowid": row.rowid, "rowname": row.rowname,
             "channels": [{"channelnum": ch.channelnum, "channelid": ch.channelid,
                           "name": ch.channelname, "vipflag": ch.vipflag}
                          for ch in row.channels]} for row in data.channelrows]


# ------------------------------------------------------------- comandos TMDB
def cmd_tmdb_search(ctx, query, limit=10):
    if ctx.tmdb is None:
        raise SystemExit("informe a chave do TMDB: --tmdb-key, TMDB_API_KEY ou TMDB_BEARER")
    return ctx.tmdb.multi(query)[:limit]


def cmd_tmdb_resolve(ctx, tmdb_id, kind=None, season=None):
    kind = tmdbs.normalize_kind(kind or ctx.args.kind or "movie")
    if season is None:
        season = getattr(ctx.args, "season", None)
    return ctx.resolver.resolve_tmdb_id(tmdb_id, kind, season=season,
                                        force=ctx.args.force)


def cmd_tmdb_lookup(ctx, tmdb_id, kind=None, season=None, ep="", playback=True):
    result = cmd_tmdb_resolve(ctx, tmdb_id, kind, season)
    best = result.get("best")
    if not best:
        raise SystemExit("TMDB %s:%s sem correspondencia no catalogo" % (result["kind"], result["tmdb_id"]))
    resid = best["resid"]
    detail = ctx.client.detail_info(resid)
    data = {"tmdb": result.get("meta") or {"id": result["tmdb_id"], "kind": result["kind"]},
            "match": best,
            "detail": detail,
            "episodes": ctx.client.episodes_items(resid)}
    if playback:
        data["playback"] = ctx.client.playback_info(resid, ep)
    return data


def cmd_tmdb_link(ctx, resid, tmdb_id, kind=None, season=None):
    info = ctx.client.detail_info(resid)
    if kind is None:
        kind = "tv" if info.get("is_series") else "movie"
    entry = ctx.mapping.set(resid, tmdb_id, kind, title=info.get("title", ""),
                            year=info.get("year", 0),
                            season=season if season is not None else info.get("season"),
                            confidence=1.0, source="manual",
                            poster_path=tmdbs.tmdb_image_path(info.get("posterurl"),
                                                              info.get("bgposterurl")))
    ctx.mapping.save()
    return entry


def cmd_tmdb_unlink(ctx, resid):
    removed = ctx.mapping.remove(resid)
    if removed:
        ctx.mapping.save()
    return {"resid": str(resid), "removed": bool(removed)}


def cmd_tmdb_info(ctx, resid):
    info = ctx.client.detail_info(resid)
    return {"resid": str(resid), "detail": info,
            "tmdb": ctx.mapping.get_by_resid(str(resid)),
            "poster_path": tmdbs.tmdb_image_path(info.get("posterurl"),
                                                info.get("bgposterurl"))}


def cmd_tmdb_map(ctx, resid):
    return ctx.resolver.resolve_resid(resid, force=ctx.args.force)


def cmd_tmdb_export(ctx, path=None):
    payload = ctx.mapping.export_to(path)
    return payload if path is None else {"file": payload, "stats": ctx.mapping.stats()}


def cmd_tmdb_import(ctx, path):
    try:
        added = ctx.mapping.merge(path, overwrite=ctx.args.force)
    except OSError as exc:
        raise SystemExit("nao foi possivel ler %s: %s" % (path, exc))
    if added:
        ctx.mapping.save()
    return {"file": path, "added": added, "stats": ctx.mapping.stats()}


# ------------------------------------------------------------------ saida
def human_blocks(items):
    if not items:
        out("nenhum bloco")
    for b in items:
        out(f"{b['blockid']:>3}  {b['blocktype']:<14} {b['style']:<12} {b['blockname']}")


def human_block(data):
    for car in data["carousels"]:
        out(f"[carousel] {car['resid']} {car['title']}  vip={car['vipflag']}")
    for row in data["rows"]:
        out(f"[row {row['rowid']}] {row['rowname']}  ({len(row['items'])} itens)")
        for it in row["items"][:5]:
            out(f"    {it['resid']:<12} vip={it['vipflag']} {it['title']}")


def human_detail(info):
    if not info.get("found"):
        out(info.get("message") or "video nao encontrado")
        return
    keys = ["resid", "title", "year", "region", "genres", "duration", "totalepisodes",
            "score", "vipflag", "season", "is_series", "posterurl"]
    out(json.dumps({k: info.get(k) for k in keys}, ensure_ascii=False, indent=1))
    entry = info.get("tmdb")
    if entry:
        out("tmdb: %s:%s  confianca=%.2f  origem=%s"
            % (entry.get("kind"), entry.get("tmdb_id"), entry.get("confidence", 0),
               entry.get("source", "")))


def human_episodes(data):
    out(f"{data['title']}  ({data['resid']})")
    for e in data["episodes"]:
        out(f"S{e['num']:02d}  id={e['resid']:<10} vip={e['vipflag']} {e['title']}")
    entry = data.get("tmdb")
    if entry:
        out("tmdb: %s:%s" % (entry.get("kind"), entry.get("tmdb_id")))


def human_playback(info):
    if info.get("code") != 200:
        out("%s (code=%s)" % (info.get("message") or "playback indisponivel", info.get("code")))
        return
    out(f"titulo={info['title']}  episodios={info['totalepisodes']}  "
        f"videoVip={info['videovipflag']}  preview={info['previewduration']}")
    for s in info["streams"]:
        out(f"  {s['quality']:<4} {s['label']:<14} vip={s['vipflag']} login={s['islogin']} "
            f"tipo={s['type']} url={'SIM' if s['url'] else 'NAO'}")
        if s["url"]:
            out("      " + s["url"][:160])
    entry = info.get("tmdb")
    if entry:
        out("tmdb: %s:%s" % (entry.get("kind"), entry.get("tmdb_id")))


def human_search(items):
    if not items:
        out("nenhum resultado")
    for it in items:
        extra = ""
        entry = it.get("tmdb")
        if entry:
            extra = "  tmdb=%s:%s" % (entry.get("kind"), entry.get("tmdb_id"))
        out(f"{it['resid']:<12} {it['title']}{extra}")


def human_live(rows):
    for row in rows:
        out(f"[{row['rowname']}]")
        for ch in row["channels"]:
            out(f"{ch['channelnum']:>3}  {ch['channelid']:<18} vip={ch['vipflag']}  {ch['name']}")


def human_tmdb_search(items):
    for it in items:
        out(f"{it['kind']:<5} {it['id']:<8} {it['year'] or '-'}  {it['title']}  (nota {it['score']})")


def human_tmdb_resolve(result):
    meta = result.get("meta") or {}
    if meta:
        out("TMDB %s:%s  %s (%s)" % (result["kind"], result["tmdb_id"],
                                     meta.get("title"), meta.get("year") or "-"))
    else:
        out("TMDB %s:%s  (mapa local)" % (result["kind"], result["tmdb_id"]))
    if not result.get("matches"):
        out("  nenhum resid acima do limiar")
        return
    for m in result["matches"]:
        season = ("S%s" % m["season"]) if m.get("season") else "-"
        out("  %-12s %-45s %-3s conf=%.2f" % (m["resid"], m["title"][:45], season,
                                              m["confidence"]))


def human_tmdb_map(result):
    detail = result.get("detail") or {}
    out("%s (%s)  resid=%s" % (detail.get("title") or "?", detail.get("year") or "-",
                               result["resid"]))
    matches = result.get("matches") or []
    if not matches:
        out("  nenhum TMDB id acima do limiar")
        return
    for m in matches[:5]:
        out("  tmdb %s:%-8s %s (%s)  conf=%.2f"
            % (m["kind"], m["tmdb_id"], m["title"][:45], m["year"] or "-", m["confidence"]))


def human_tmdb_link(entry):
    out("vinculado: resid %s -> tmdb %s:%s  (temporada %s)"
        % (entry.get("resid"), entry.get("kind"), entry.get("tmdb_id"),
           entry.get("season") or "-"))


def human_tmdb_lookup(data):
    meta = data.get("tmdb") or {}
    match = data["match"]
    detail = data["detail"]
    out("TMDB %s:%s -> resid %s" % (meta.get("kind", match.get("kind")),
                                    meta.get("id", match.get("tmdb_id")), match["resid"]))
    out(f"{detail.get('title')}  ({detail.get('year')})  temporada={detail.get('season')}  conf={match['confidence']:.2f}")
    episodes = data.get("episodes") or []
    out(f"episodios: {len(episodes)}")
    for e in episodes[:15]:
        out(f"  S{e['num']:02d} id={e['resid']} {e['title']}")
    playback = data.get("playback") or {}
    if playback:
        human_playback(playback)


def human_tmdb_info(data):
    detail = data["detail"]
    out(f"{detail.get('title')}  ({detail.get('year')})  resid={data['resid']}")
    out("poster TMDB: %s" % (data.get("poster_path") or "-"))
    entry = data.get("tmdb")
    if entry:
        out("vinculo: tmdb %s:%s  temporada=%s  conf=%.2f  origem=%s"
            % (entry.get("kind"), entry.get("tmdb_id"), entry.get("season") or "-",
               entry.get("confidence", 0), entry.get("source")))
    else:
        out("sem vinculo no mapa (use `tmdb map <resid>` ou `tmdb link`)" )


def human_tmdb_export(payload):
    if isinstance(payload, dict) and "file" in payload:
        out("exportado: %s  (%s)" % (payload["file"], payload["stats"]))
        return
    print_json(payload)


def human_tmdb_import(result):
    out("importados: %d  (%s)" % (result["added"], result["stats"]))


def cmd_verify(c):
    """Bateria de verificacoes empiricas (catalogo, reproducao e assinatura)."""
    res = []

    def check(name, ok, detail=""):
        res.append((name, ok, detail))
        out(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

    # 1) envelope + AES
    st, raw, _ = c.raw("blocks")
    env = envelope(raw)
    check("envelope/AES do catalogo", env["code"] == 200 and len(env["plain"]) > 50,
          f"{len(env['plain'])} bytes")

    # 2) catalogo
    r = c.api("blocks", "BlockInfoList", quiet=True)
    check("catalogo: /blocks", r["data"] is not None and len(r["data"].blocks) > 0,
          f"{len(r['data'].blocks) if r['data'] else 0} blocos")
    r = c.api("block/optimize/Home?index=0&count=8&itemsPerRow=16", "FullScrollBlock", quiet=True)
    d = r["data"]
    check("catalogo: /block/optimize/Home", d is not None and (len(d.resrows) + len(d.carousels)) > 0,
          f"{len(d.resrows) if d else 0} linhas / {len(d.carousels) if d else 0} carrosseis")
    vid = d.carousels[0].resid if d and d.carousels else "3221234451"
    r = c.api(f"video/detail?id={vid}", "ResDetail", quiet=True)
    check("catalogo: /video/detail", r["data"] is not None and r["data"].baseinfo.resid == vid)
    ser = c.api("block/optimize/Series?index=0&count=2&itemsPerRow=16", "FullScrollBlock", quiet=True)
    series_id = ser["data"].carousels[0].resid if ser["data"] is not None and ser["data"].carousels else vid
    r = c.api(f"video/episodes?id={series_id}", "Episodes", quiet=True)
    n_ep = len(r["data"].episodes) if r["data"] is not None else 0
    check("catalogo: /video/episodes", n_ep > 0, f"{n_ep} episodios de {series_id}")

    # 3) login convidado + headers
    if not c.token:
        c.guest_login()
    r = c.api("user/info", "UserInfo", quiet=True)
    check("auth: guest/login + user/info", r["data"] is not None,
          f"isvip={r['data'].isvip}" if r["data"] else r["message"])

    # 4) reproducao VOD (com guestId => trial VIP entrega URLs)
    r = c.api(f"video/playback/v5?id={vid}&epId=&resume=false&audioLang=", "Playback", quiet=True)
    p = r["data"]
    urls = [s.url for s in p.streams if s.url] if p else []
    check("reproducao: /video/playback/v5 (autenticado)", p is not None and bool(urls),
          f"{len(urls)} URLs")

    # 5) URL entregue e aberta no CDN
    if urls:
        u = urls[0]
        st2, body = c.fetch_media(_ascii_url(u))
        check("midia: master playlist acessivel sem assinatura", st2 == 200 and b"#EXTM3U" in body,
              f"HTTP {st2}")

    # 6) URL de preview assinada + forja de assinatura de segmento
    anon = ZappTV(device=c.device_id)
    anon.base = c.base
    anon.guest_login(quiet=True)
    anon.guest_id = ""              # sem guestId => perfil anonimo (preview)
    # a temporada de serie pode devolver preview com assinatura diferente; usa um filme
    preview_vid = vid
    for car in d.carousels[:6]:
        if not c.detail_info(car.resid)["is_series"]:
            preview_vid = car.resid
            break
    r = anon.api(f"video/playback/v5?id={preview_vid}&epId=&resume=false&audioLang=", "Playback", quiet=True)
    p = r["data"]
    prev = next((s.url for s in p.streams if s.url and s.vipflag == 0), "") if p else ""
    check("reproducao: URL de preview assinada", bool(prev))
    if prev:
        st2, _ = c.fetch_media(_ascii_url(prev))
        check("preview: master valido", st2 == 200, f"HTTP {st2}")
        st3, _ = c.fetch_media(_ascii_url(prev.replace("nonce=", "nonce=00")))
        check("preview: nonce alterado rejeitado", st3 == 403, f"HTTP {st3}")
        seg = urljoin(_ascii_url(prev), "video/index.m3u8")
        st4, body = c.fetch_media(seg)
        segs = [l for l in body.decode("utf-8", "replace").splitlines() if l and not l.startswith("#")]
        if segs and st4 == 200:
            seg_url = urljoin(seg, segs[0])
            st5, _ = c.fetch_media(seg_url)
            check("preview: segmento sem assinatura bloqueado", st5 == 403, f"HTTP {st5}")
            st6, _ = c.fetch_media(_ascii_url(c.sign_media_url(seg_url, vid, "")))
            check("preview: segmento com assinatura forjada (chave do .so)", st6 == 200, f"HTTP {st6}")

    # 7) live e sport abertos
    r = c.api("live/playback/live?id=live:6120663", "LivePlayback", quiet=True)
    if r["data"] is not None and r["data"].streams:
        st7, body = c.fetch_media(_ascii_url(r["data"].streams[0].url))
        check("live: playlist aberta", st7 == 200 and b"#EXTM3U" in body, f"HTTP {st7}")

    out("")
    ok = sum(1 for _, o, _ in res if o)
    out(f"RESULTADO: {ok}/{len(res)} verificacoes OK")
    return 0 if ok == len(res) else 1


def _ascii_url(u):
    p = urlsplit(u)
    return f"{p.scheme}://{p.netloc}{quote(p.path, safe='/%')}" + (("?" + p.query) if p.query else "")


# ------------------------------------------------------------------ CLI
def add_ref_options(parser):
    parser.add_argument("--kind", choices=["movie", "tv"], default=argparse.SUPPRESS)
    parser.add_argument("--season", type=int, default=argparse.SUPPRESS)
    parser.add_argument("--force", action="store_true", default=argparse.SUPPRESS)


def build_parser():
    ap = argparse.ArgumentParser(description="Cliente/verificador da API ZappTV (com suporte a TMDB ID)")
    ap.add_argument("--base", default=None, help="base URL (default: 1a da lista)")
    ap.add_argument("--device", default=None, help="deviceId (ANDROID_ID)")
    ap.add_argument("--map", default=None, help="mapa resid<->tmdb (default: tmdb_map.json)")
    ap.add_argument("--tmdb-key", default=None, help="api_key v3 do TMDB (ou $TMDB_API_KEY)")
    ap.add_argument("--tmdb-bearer", default=None, help="token v4 do TMDB (ou $TMDB_BEARER)")
    ap.add_argument("--tmdb-lang", default="pt-BR", help="idioma das consultas ao TMDB")
    ap.add_argument("--threshold", type=float, default=None,
                    help="confianca minima do casamento (default 0.60)")
    ap.add_argument("--kind", choices=["movie", "tv"], default=None, help="tipo do id TMDB")
    ap.add_argument("--season", type=int, default=None, help="temporada (series)")
    ap.add_argument("--force", action="store_true", help="ignora o mapa e rebusca")
    ap.add_argument("--no-tmdb", action="store_true", help="nao consulta o TMDB automaticamente")
    ap.add_argument("--json", action="store_true", help="saida JSON (uso programatico)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("blocks")
    p = sub.add_parser("block")
    p.add_argument("type")
    p.add_argument("--count", type=int, default=8)
    p = sub.add_parser("detail")
    p.add_argument("id")
    add_ref_options(p)
    p = sub.add_parser("episodes")
    p.add_argument("id")
    add_ref_options(p)
    p = sub.add_parser("playback")
    p.add_argument("id")
    p.add_argument("ep", nargs="?", default="")
    p.add_argument("--audio", default="")
    add_ref_options(p)
    p = sub.add_parser("search")
    p.add_argument("keyword")
    p.add_argument("--people", action="store_true", help="busca pessoas (queryType=0)")
    p.add_argument("--count", type=int, default=20)
    sub.add_parser("live")
    sub.add_parser("verify")
    p = sub.add_parser("sign")
    p.add_argument("url")
    p.add_argument("vid")
    p.add_argument("ep", nargs="?", default="")

    p = sub.add_parser("tmdb", help="mapa resid <-> TMDB id")
    tp = p.add_subparsers(dest="tmdb_cmd", required=True)
    q = tp.add_parser("search", help="busca titulos no TMDB")
    q.add_argument("query")
    q.add_argument("--limit", type=int, default=10)
    q = tp.add_parser("resolve", help="TMDB id -> resid")
    q.add_argument("id")
    add_ref_options(q)
    q = tp.add_parser("lookup", help="TMDB id -> detalhe + episodios + playback")
    q.add_argument("id")
    q.add_argument("--ep", default="")
    q.add_argument("--no-playback", action="store_true")
    add_ref_options(q)
    q = tp.add_parser("map", help="resid -> TMDB id")
    q.add_argument("resid")
    q.add_argument("--force", action="store_true", default=argparse.SUPPRESS)
    q = tp.add_parser("link", help="vinculo manual resid -> TMDB id")
    q.add_argument("resid")
    q.add_argument("tmdb_id")
    add_ref_options(q)
    q = tp.add_parser("unlink")
    q.add_argument("resid")
    q = tp.add_parser("info", help="detalhe + vinculo TMDB")
    q.add_argument("resid")
    q = tp.add_parser("export", help="exporta o mapa")
    q.add_argument("file", nargs="?", default=None)
    q = tp.add_parser("import", help="importa um mapa")
    q.add_argument("file")
    return ap


def emit(args, data, human):
    if args.json:
        print_json(data)
    else:
        human(data)


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.cmd == "login":
        client = ZappTV(args.base, args.device)
        client.guest_login(quiet=args.json)
        client.save()
        if args.json:
            print_json({"base": client.base, "guest_id": client.guest_id,
                        "token": client.token[:24] + "..."})
        return 0

    client = ZappTV.load()
    if client is None:
        client = ZappTV(args.base, args.device)
        client.guest_login(quiet=args.json)
        client.save()
    if args.base:
        client.base = args.base
    if args.device:
        client.device_id = args.device

    if args.cmd == "verify":
        sys.exit(cmd_verify(client))

    ctx = Context(client, args)
    try:
        dispatch(ctx, args)
    except TMDB_ERROR as exc:
        sys.stderr.write("erro TMDB: %s\n" % exc)
        return 2
    return 0


def dispatch(ctx, args):
    if args.cmd == "blocks":
        emit(args, cmd_blocks(ctx), human_blocks)
    elif args.cmd == "block":
        emit(args, cmd_block(ctx, args.type, args.count), human_block)
    elif args.cmd == "detail":
        emit(args, cmd_detail(ctx, args.id), human_detail)
    elif args.cmd == "episodes":
        emit(args, cmd_episodes(ctx, args.id), human_episodes)
    elif args.cmd == "playback":
        emit(args, cmd_playback(ctx, args.id, args.ep, args.audio), human_playback)
    elif args.cmd == "search":
        emit(args, cmd_search(ctx, args.keyword, args.people, args.count), human_search)
    elif args.cmd == "live":
        emit(args, cmd_live(ctx), human_live)
    elif args.cmd == "sign":
        vid, _ = resolve_ref(ctx, args.vid)
        out(ctx.client.sign_media_url(args.url, vid, args.ep))
    elif args.cmd == "tmdb":
        command = args.tmdb_cmd
        if command == "search":
            emit(args, cmd_tmdb_search(ctx, args.query, args.limit), human_tmdb_search)
        elif command == "resolve":
            emit(args, cmd_tmdb_resolve(ctx, args.id), human_tmdb_resolve)
        elif command == "lookup":
            emit(args, cmd_tmdb_lookup(ctx, args.id, ep=args.ep, playback=not args.no_playback),
                 human_tmdb_lookup)
        elif command == "map":
            emit(args, cmd_tmdb_map(ctx, args.resid), human_tmdb_map)
        elif command == "link":
            emit(args, cmd_tmdb_link(ctx, args.resid, args.tmdb_id), human_tmdb_link)
        elif command == "unlink":
            emit(args, cmd_tmdb_unlink(ctx, args.resid), lambda d: out("desvinculado" if d["removed"] else "nao havia vinculo"))
        elif command == "info":
            emit(args, cmd_tmdb_info(ctx, args.resid), human_tmdb_info)
        elif command == "export":
            emit(args, cmd_tmdb_export(ctx, args.file), human_tmdb_export)
        elif command == "import":
            emit(args, cmd_tmdb_import(ctx, args.file), human_tmdb_import)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
