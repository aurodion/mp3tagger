#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Core logic for Music Tagger (GUI-free). Extracted from music_tagger.py."""

import io
import os
import re
import json
import time
import copy
import shutil
import hashlib
import threading
import traceback
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image
import mutagen
from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TALB, TDRC, TCON, TRCK, TSRC, APIC
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm


APP_NAME = "Music Tagger"
APP_VERSION = "1.0"
UA = f"MusicTagger/{APP_VERSION} (https://github.com/aurodion/mp3tagger)"

# --------------------------------------------------------------------------- #
#  Константы
# --------------------------------------------------------------------------- #

# ключ, подпись в чекбоксах, короткое имя для плашек
SOURCES = [
    ("yandex", "Яндекс Музика", "Яндекс"),
    ("spotify", "Spotify", "Spotify"),
    ("deezer", "Deezer", "Deezer"),
    ("apple", "Apple Music", "Apple"),
    ("musicbrainz", "MusicBrainz", "MusicBrainz"),
    ("discogs", "Discogs", "Discogs"),
]
SOURCE_SHORT = {k: s for k, _, s in SOURCES}
PILL_ORDER = ["spotify", "deezer", "yandex", "apple", "musicbrainz", "discogs"]
GENRE_PRIORITY = ["apple", "discogs", "deezer", "yandex", "spotify", "musicbrainz"]

# ключ, подпись в «Что обновлять», подпись в таблице, слово в списке изменений
FIELDS = [
    ("cover", "Обложка", "Обложка", "обложка"),
    ("title", "Назва", "Назва", "назва"),
    ("artist", "Виконавці", "Виконавець", "виконавець"),
    ("album", "Альбом", "Альбом", "альбом"),
    ("date", "Дата вийду", "Дата вийду", "дата"),
    ("genre", "Жанр", "Жанр", "жанр"),
    ("track", "Номер треку", "Трек №", "номер треку"),
    ("isrc", "ISRC", "ISRC", "ISRC"),
]
FIELD_TABLE = {k: t for k, _, t, _ in FIELDS}
FIELD_WORD = {k: w for k, _, _, w in FIELDS}
TEXT_FIELDS = ["title", "artist", "album", "date", "genre", "track", "isrc"]

AUDIO_EXT = {".mp3": "MP3", ".flac": "FLAC", ".m4a": "M4A"}

OK_SCORE = 0.90
FUZZY_SCORE = 0.70
KEEP_SCORE = 0.55

COLORS = ["#c2410c", "#0e7490", "#6d28d9", "#15803d", "#be123c", "#b45309",
          "#1d4ed8", "#7c3aed", "#0f766e", "#a21caf", "#9a3412", "#4338ca"]

YANDEX_GENRES = {
    "rnb": "R&B", "rusrock": "Русский рок", "rock": "Rock", "pop": "Pop", "ruspop": "Русская поп-музыка",
    "rap": "Rap", "rusrap": "Русский рэп", "hiphop": "Hip-Hop", "foreignrap": "Rap", "electronics": "Electronic",
    "dance": "Dance", "indie": "Indie", "local-indie": "Инди", "alternative": "Alternative", "metal": "Metal",
    "jazz": "Jazz", "soul": "Soul", "soundtrack": "Soundtrack", "classical": "Classical", "folk": "Folk",
    "country": "Country", "reggae": "Reggae", "punk": "Punk", "blues": "Blues", "edmgenre": "EDM",
    "house": "House", "techno": "Techno", "trance": "Trance", "dnb": "Drum & Bass", "dubstep": "Dubstep",
    "lounge": "Lounge", "ambient": "Ambient", "estrada": "Эстрада", "shanson": "Шансон", "bard": "Авторская песня",
    "newwave": "New Wave", "postpunk": "Post-Punk", "hardrock": "Hard Rock", "posthardcore": "Post-Hardcore",
    "kpop": "K-Pop", "phonk": "Phonk", "videogame": "Video Game", "films": "Soundtrack", "tvseries": "Soundtrack",
}


# --------------------------------------------------------------------------- #
#  Утилиты
# --------------------------------------------------------------------------- #

def app_dir():
    # CONFIG_DIR is used in Docker/web mode. Keep legacy desktop location as fallback.
    cfg = os.environ.get("CONFIG_DIR")
    if cfg:
        d = cfg
    else:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "MusicTagger")
    os.makedirs(d, exist_ok=True)
    return d


def normalize_proxy(value):
    """Accept proxy URLs and paste-friendly forms like '92.51.13.112 8080 HTTP'."""
    px = (value or "").strip().strip(";,").strip()
    if not px:
        return ""
    if "://" in px:
        return px
    parts = [p for p in px.replace("\t", " ").split() if p]
    schemes = {"http": "http", "https": "https", "socks5": "socks5",
               "socks4": "socks4", "socks": "socks5"}
    scheme = next((schemes[p.lower()] for p in parts if p.lower() in schemes), "http")
    hosts = [p for p in parts if ":" in p or ("." in p and not p.isdigit())]
    if not hosts:
        return px
    host = hosts[0].strip("[]").split(":")[0]
    ports = [p for p in parts if p.isdigit() and p != hosts[0]]
    port = ports[0] if ports else (hosts[0].split(":", 1)[1] if ":" in hosts[0] else "")
    if not port or not port.isdigit():
        return px
    return f"{scheme}://{host}:{port}"


def plural(n, one, few, many):
    n = abs(int(n)) % 100
    n1 = n % 10
    if 10 < n < 20:
        return many
    if n1 == 1:
        return one
    if 2 <= n1 <= 4:
        return few
    return many


def tracks_word(n):
    return f"{n} {plural(n, 'трек', 'трека', 'треков')}"


def fmt_size(b):
    if b >= 1024 * 1024:
        return f"{max(1, round(b / 1024 / 1024))} МБ"
    return f"{max(1, round(b / 1024))} КБ"


def fmt_date(s):
    """2016-08-20 -> 20.08.2016"""
    if not s:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    m = re.match(r"^(\d{4})-(\d{2})$", s)
    if m:
        return f"{m.group(2)}.{m.group(1)}"
    return s


def parse_date(s):
    s = (s or "").strip()
    m = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.match(r"^(\d{1,2})\.(\d{4})$", s)
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    return s


def fmt_track(s):
    if not s:
        return ""
    m = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", s)
    if m:
        return f"{int(m.group(1))} из {int(m.group(2))}"
    return s


def parse_track(s):
    s = (s or "").strip()
    m = re.match(r"^(\d+)\s*(?:/|из|of)\s*(\d+)$", s, re.I)
    if m:
        return f"{int(m.group(1))}/{int(m.group(2))}"
    return s


def display_value(f, v):
    if not v:
        return ""
    if f == "date":
        return fmt_date(v)
    if f == "track":
        return fmt_track(v)
    return v


def parse_value(f, v):
    if f == "date":
        return parse_date(v)
    if f == "track":
        return parse_track(v)
    return (v or "").strip()


def color_for(text):
    h = int(hashlib.md5(text.encode("utf-8", "ignore")).hexdigest(), 16)
    return COLORS[h % len(COLORS)]


def short_err(e):
    s = str(e) or e.__class__.__name__
    if isinstance(e, requests.exceptions.ConnectionError):
        return "немає з'єднання"
    if isinstance(e, requests.exceptions.Timeout):
        return "таймаут"
    return s[:160]




# --------------------------------------------------------------------------- #
#  Настройки
# --------------------------------------------------------------------------- #

class Settings:
    DEFAULTS = {
        "sources": {k: True for k, _, _ in SOURCES},
        "fields": {k: True for k, *_ in FIELDS},
        "last_folder": "",
        "spotify_id": "",
        "spotify_secret": "",
        "yandex_token": "",
        "apple_country": "US",
        "discogs_token": "",
        "proxy": "",
        "yandex_proxy": "",   # окремий прокси тільки для Яндекс Музики
        "cover_max": 1200,
        "artist_sep": "; ",
        "id3_version": 3,
        "keep_days": 30,
        "auto_clean": True,
        "backup_covers": True,
        "backup_dir": "",
        "window": None,
    }

    def __init__(self):
        self.path = os.path.join(app_dir(), "settings.json")
        self.data = copy.deepcopy(self.DEFAULTS)
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            for k, v in loaded.items():
                if isinstance(v, dict) and isinstance(self.data.get(k), dict):
                    self.data[k].update(v)
                else:
                    self.data[k] = v
        except Exception:
            pass

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            traceback.print_exc()

    def backup_root(self):
        d = self.data.get("backup_dir") or os.path.join(app_dir(), "backups")
        os.makedirs(d, exist_ok=True)
        return d


# --------------------------------------------------------------------------- #
#  Чтение / запись тегов
# --------------------------------------------------------------------------- #

ID3_FRAMES = {"title": TIT2, "artist": TPE1, "album": TALB, "date": TDRC,
              "genre": TCON, "track": TRCK, "isrc": TSRC}
VORBIS_KEYS = {"title": "TITLE", "artist": "ARTIST", "album": "ALBUM", "date": "DATE",
               "genre": "GENRE", "isrc": "ISRC"}
MP4_KEYS = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "date": "\xa9day", "genre": "\xa9gen"}
MP4_ISRC = "----:com.apple.iTunes:ISRC"


def file_kind(path):
    return AUDIO_EXT.get(os.path.splitext(path)[1].lower())


def _join(vals, sep):
    vals = [str(v).strip() for v in vals if str(v).strip()]
    return sep.join(vals) if vals else None


def read_tags(path, sep="; "):
    """-> dict поле -> строка или None, плюс _duration"""
    kind = file_kind(path)
    out = {f: None for f in TEXT_FIELDS}
    out["_duration"] = 0.0
    if kind == "MP3":
        try:
            t = ID3(path)
        except ID3NoHeaderError:
            t = None
        if t is not None:
            for f, cls in ID3_FRAMES.items():
                frames = t.getall(cls.__name__)
                if not frames:
                    continue
                if f == "genre":
                    out[f] = _join(frames[0].genres, sep)
                else:
                    out[f] = _join(frames[0].text, sep)
        try:
            out["_duration"] = mutagen.File(path).info.length
        except Exception:
            pass
    elif kind == "FLAC":
        a = FLAC(path)
        tags = a.tags or {}
        for f, key in VORBIS_KEYS.items():
            if key in tags:
                out[f] = _join(tags[key], sep)
        num = tags.get("TRACKNUMBER", [None])[0] if "TRACKNUMBER" in tags else None
        tot = None
        for k in ("TRACKTOTAL", "TOTALTRACKS"):
            if k in tags:
                tot = tags[k][0]
                break
        if num:
            if "/" in num:
                out["track"] = num.strip()
            else:
                out["track"] = f"{num.strip()}/{tot.strip()}" if tot else num.strip()
        out["_duration"] = a.info.length
    elif kind == "M4A":
        a = MP4(path)
        tags = a.tags or {}
        for f, key in MP4_KEYS.items():
            if key in tags:
                out[f] = _join(tags[key], sep)
        if "trkn" in tags and tags["trkn"]:
            n, tot = tags["trkn"][0]
            if n:
                out["track"] = f"{n}/{tot}" if tot else str(n)
        if MP4_ISRC in tags:
            out["isrc"] = _join([bytes(x).decode("utf-8", "ignore") for x in tags[MP4_ISRC]], sep)
        out["_duration"] = a.info.length
    return out


def read_pictures(path):
    """-> список {data, mime, type, desc}; передняя обложка первой"""
    kind = file_kind(path)
    pics = []
    if kind == "MP3":
        try:
            t = ID3(path)
            for fr in t.getall("APIC"):
                pics.append({"data": fr.data, "mime": fr.mime or "image/jpeg", "type": int(fr.type), "desc": fr.desc or ""})
        except ID3NoHeaderError:
            pass
    elif kind == "FLAC":
        for p in FLAC(path).pictures:
            pics.append({"data": p.data, "mime": p.mime or "image/jpeg", "type": int(p.type), "desc": p.desc or ""})
    elif kind == "M4A":
        tags = MP4(path).tags or {}
        for c in tags.get("covr", []):
            mime = "image/png" if c.imageformat == MP4Cover.FORMAT_PNG else "image/jpeg"
            pics.append({"data": bytes(c), "mime": mime, "type": 3, "desc": ""})
    pics.sort(key=lambda p: 0 if p["type"] == 3 else 1)
    return pics


def write_tags(path, values, pictures=None, sep="; ", id3_version=3):
    """values: поле -> строка (None/'' = удалить). pictures: None = не трогать, [] = удалить все."""
    kind = file_kind(path)
    if kind == "MP3":
        try:
            t = ID3(path)
        except ID3NoHeaderError:
            t = ID3()
        for f, v in values.items():
            cls = ID3_FRAMES[f]
            t.delall(cls.__name__)
            if v:
                t.add(cls(encoding=3, text=[v]))
        if pictures is not None:
            t.delall("APIC")
            used = set()
            for p in pictures:
                desc = p.get("desc", "")
                while desc in used:  # у APIC ключ = desc, дубли затирают друг друга
                    desc += " "
                used.add(desc)
                t.add(APIC(encoding=3, mime=p["mime"], type=p.get("type", 3), desc=desc, data=p["data"]))
        t.save(path, v2_version=4 if id3_version == 4 else 3)
    elif kind == "FLAC":
        a = FLAC(path)
        if a.tags is None:
            a.add_tags()
        for f, v in values.items():
            if f == "track":
                for k in ("TRACKNUMBER", "TRACKTOTAL", "TOTALTRACKS"):
                    if k in a.tags:
                        del a.tags[k]
                if v:
                    num, _, tot = v.partition("/")
                    a.tags["TRACKNUMBER"] = num.strip()
                    if tot.strip():
                        a.tags["TRACKTOTAL"] = tot.strip()
                continue
            key = VORBIS_KEYS[f]
            if key in a.tags:
                del a.tags[key]
            if v:
                if f == "artist" and sep.strip() and sep in v:
                    a.tags[key] = [x.strip() for x in v.split(sep) if x.strip()]
                else:
                    a.tags[key] = v
        if pictures is not None:
            a.clear_pictures()
            for p in pictures:
                pic = Picture()
                pic.type = p.get("type", 3)
                pic.mime = p["mime"]
                pic.desc = p.get("desc", "")
                pic.data = p["data"]
                w, h = image_dims(p["data"])
                pic.width, pic.height, pic.depth = w, h, 24
                a.add_picture(pic)
        a.save()
    elif kind == "M4A":
        a = MP4(path)
        if a.tags is None:
            a.add_tags()
        for f, v in values.items():
            if f == "track":
                if "trkn" in a.tags:
                    del a.tags["trkn"]
                if v:
                    num, _, tot = v.partition("/")
                    try:
                        a.tags["trkn"] = [(int(num), int(tot) if tot.strip() else 0)]
                    except ValueError:
                        pass
                continue
            if f == "isrc":
                if MP4_ISRC in a.tags:
                    del a.tags[MP4_ISRC]
                if v:
                    a.tags[MP4_ISRC] = [MP4FreeForm(v.encode("utf-8"))]
                continue
            key = MP4_KEYS[f]
            if key in a.tags:
                del a.tags[key]
            if v:
                a.tags[key] = [v]
        if pictures is not None:
            if "covr" in a.tags:
                del a.tags["covr"]
            covs = []
            for p in pictures:
                fmt = MP4Cover.FORMAT_PNG if p["mime"] == "image/png" else MP4Cover.FORMAT_JPEG
                covs.append(MP4Cover(p["data"], imageformat=fmt))
            if covs:
                a.tags["covr"] = covs
        a.save()
    else:
        raise ValueError("неподдерживаемый формат")


def image_dims(data):
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        return (0, 0)


def prepare_cover(data, max_px):
    """-> (bytes, mime, w, h) — JPEG, уменьшенный до max_px по большей стороне"""
    im = Image.open(io.BytesIO(data))
    w, h = im.size
    if (not max_px or max(w, h) <= max_px) and im.format == "JPEG":
        return data, "image/jpeg", w, h
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if max_px and max(w, h) > max_px:
        im.thumbnail((max_px, max_px), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue(), "image/jpeg", im.size[0], im.size[1]


# --------------------------------------------------------------------------- #
#  Сопоставление
# --------------------------------------------------------------------------- #

_BRACKETS = re.compile(r"[\(\[].*?[\)\]]")
_FEAT = re.compile(r"\b(feat\.?|ft\.?|featuring)\b.*$", re.I)


def norm(s, strip_extra=False):
    s = unicodedata.normalize("NFKC", (s or "")).lower().replace("ё", "е")
    if strip_extra:
        s = _BRACKETS.sub(" ", s)
        s = _FEAT.sub(" ", s)
        s = re.sub(r"\s-\s.*(remaster|version|edit|mix|live|mono|stereo).*$", " ", s)
    s = re.sub(r"[^\w]+", " ", s).replace("_", " ")
    return " ".join(s.split())


def _ratio(a, b):
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def text_sim(a, b):
    best = 0.0
    for x, y in ((norm(a), norm(b)), (norm(a, True), norm(b, True))):
        if not x or not y:
            continue
        best = max(best, 1.0 if x == y else _ratio(x, y))
    return best


def _tokens(s):
    return set(norm(s).split())


def _coverage(part, whole):
    if not part:
        return 0.0
    hit = 0
    for t in part:
        if t in whole or (len(t) > 3 and any(_ratio(t, w) >= 0.85 for w in whole)):
            hit += 1
    return hit / len(part)


@dataclass
class Query:
    artist: str = ""
    title: str = ""
    free: str = ""
    duration: float = 0.0

    @property
    def structured(self):
        return bool(self.artist and self.title)

    def text(self):
        if self.title:
            return f"{self.artist} {self.title}".strip()
        return self.free


@dataclass
class Candidate:
    source: str
    title: str = ""
    artists: list = field(default_factory=list)
    album: str = ""
    date: str = ""
    genre: str = ""
    track_no: int = 0
    track_total: int = 0
    isrc: str = ""
    cover_url: str = ""
    cover_size: int = 0
    duration: float = 0.0
    score: float = 0.0
    ext: dict = field(default_factory=dict)

    @property
    def year(self):
        return (self.date or "")[:4]

    def album_label(self):
        al = self.album or "—"
        if self.year and self.year not in al:
            al += f" ({self.year})"
        return al


def score_candidate(q, c):
    if q.structured:
        t = text_sim(q.title, c.title)
        joined = ", ".join(c.artists)
        a = max([text_sim(q.artist, x) for x in c.artists] +
                [text_sim(q.artist, joined), _coverage(_tokens(joined), _tokens(q.artist)) * 0.95, 0.0])
        s = 0.6 * t + 0.4 * a
        if norm(q.title) != norm(c.title):
            s -= 0.01  # при равенстве предпочитаем вариант без «(Remastered)» и т.п.
    else:
        Q = _tokens(q.free)
        T = _tokens(norm(c.title, True))
        A = _tokens(" ".join(c.artists))
        tc = _coverage(T, Q)
        ac = _coverage(A, Q)
        prec = _coverage(Q, T | A | _tokens(c.title))
        s = 0.5 * tc + 0.3 * ac + 0.2 * prec
        if not _BRACKETS.search(q.free) and _BRACKETS.search(c.title or ""):
            s -= 0.01
    if q.duration and c.duration:
        d = abs(q.duration - c.duration)
        if d > 30:
            s *= 0.6
        elif d > 10:
            s *= 0.85
        elif d <= 3:
            s = min(1.0, s + 0.02)
    return round(min(s, 1.0), 3)


# --------------------------------------------------------------------------- #
#  Сеть и источники
# --------------------------------------------------------------------------- #

class NetError(Exception):
    pass


class Net:
    """HTTP client with a rotating proxy list (one proxy per line).

    A failed proxy is put on a short cooldown and the next one is used
    immediately. Empty yandex_proxy falls back to the general proxy list.
    """

    FAILED_COOLDOWN = 60
    BLOCK_STATUS = (403, 407)

    def __init__(self, settings, proxy_key="proxy"):
        self.settings = settings
        self.proxy_key = proxy_key
        self.local = threading.local()
        self.proxy_lock = threading.RLock()
        self.current = ""
        self.failed_until = {}

    def _raw_proxy(self):
        if hasattr(self.settings, "data"):
            v = self.settings.data.get(self.proxy_key) or ""
            if not v and self.proxy_key != "proxy":
                v = self.settings.data.get("proxy") or ""
        else:
            v = self.settings.get(self.proxy_key) or ""
            if not v and self.proxy_key != "proxy":
                v = self.settings.get("proxy") or ""
        return str(v)

    def proxy_list(self):
        raw = self._raw_proxy()
        chunks = re.split(r"[\r\n]+", raw)
        if len(chunks) == 1:
            chunks = re.split(r"[,;]+", raw)
        out = []
        for ch in chunks:
            ch = ch.strip()
            if not ch or ch.startswith("#"):
                continue
            px = normalize_proxy(ch)
            if px and px not in out:
                out.append(px)
        return out

    def proxy_status(self):
        lst = self.proxy_list()
        now = time.time()
        return {
            "current": self.current_proxy(),
            "proxies": lst,
            "failed": [p for p in lst if self.failed_until.get(p, 0) > now],
        }

    def current_proxy(self):
        lst = self.proxy_list()
        if not lst:
            self.current = ""
            return ""
        now = time.time()
        live = [p for p in lst if self.failed_until.get(p, 0) <= now] or lst
        with self.proxy_lock:
            if self.current not in live:
                self.current = live[0]
            return self.current

    def mark_proxy_failed(self, px):
        lst = self.proxy_list()
        if len(lst) < 2:
            return self.current_proxy()
        now = time.time()
        with self.proxy_lock:
            self.failed_until[px] = now + self.FAILED_COOLDOWN
            idx = lst.index(px) if px in lst else -1
            for step in range(1, len(lst) + 1):
                cand = lst[(idx + step) % len(lst)]
                if cand != px and self.failed_until.get(cand, 0) <= now:
                    self.current = cand
                    return cand
            self.failed_until.clear()
            self.current = lst[(idx + 1) % len(lst)] if idx >= 0 else lst[0]
            return self.current

    def session(self, proxy=None):
        s = getattr(self.local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers["User-Agent"] = UA
            self.local.s = s
        px = proxy if proxy is not None else self.current_proxy()
        s.proxies = {"http": px, "https": px} if px else {}
        return s

    def get(self, url, params=None, headers=None, timeout=20, retries=2, retry_status=(429, 500, 502, 503, 504)):
        proxies = self.proxy_list()
        attempts = retries + 1 + max(0, len(proxies) - 1)
        r = None
        last_err = None
        px = self.current_proxy()
        for attempt in range(attempts):
            try:
                r = self.session(px).get(url, params=params, headers=headers, timeout=timeout)
                if r.status_code in self.BLOCK_STATUS and len(proxies) > 1 and attempt < attempts - 1:
                    px = self.mark_proxy_failed(px)
                    continue
                if r.status_code in retry_status and attempt < attempts - 1:
                    try:
                        wait = float(r.headers.get("Retry-After") or 0)
                    except ValueError:
                        wait = 0
                    time.sleep(min(wait or (3 + attempt * 5), 30))
                    if len(proxies) > 1:
                        px = self.mark_proxy_failed(px)
                    continue
                return r
            except (requests.exceptions.ProxyError,
                    requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout,
                    requests.exceptions.SSLError) as e:
                last_err = e
                if len(proxies) <= 1 or attempt == attempts - 1:
                    raise
                px = self.mark_proxy_failed(px)
        if r is not None:
            return r
        raise last_err or NetError("немає доступного прокси")

    def json(self, url, **kw):
        r = self.get(url, **kw)
        if r.status_code != 200:
            raise NetError(f"HTTP {r.status_code}")
        return r.json()

    def content(self, url, timeout=30):
        r = self.get(url, timeout=timeout)
        if r.status_code != 200:
            raise NetError(f"HTTP {r.status_code}")
        return r.content


class Throttle:
    def __init__(self, interval):
        self.interval = interval
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self):
        if self.interval <= 0:
            return
        with self.lock:
            d = self.last + self.interval - time.monotonic()
            if d > 0:
                time.sleep(d)
            self.last = time.monotonic()


class Source:
    key = ""
    workers = 2
    interval = 0.0

    def __init__(self, net, settings):
        self.net = net
        self.settings = settings
        self.throttle = Throttle(self.interval)

    def available(self):
        return True

    def unavailable_reason(self):
        return ""

    def get_json(self, url, **kw):
        self.throttle.wait()
        return self.net.json(url, **kw)

    def search(self, q):
        cands = self._search(q)
        for c in cands:
            c.score = score_candidate(q, c)
        cands.sort(key=lambda c: -c.score)
        # убираем дубли (один и тот же альбом / название)
        seen, out = set(), []
        for c in cands:
            k = (norm(c.title), norm(c.album))
            if c.score < KEEP_SCORE or k in seen:
                continue
            seen.add(k)
            out.append(c)
        out = out[:4]
        for c in out[:2]:
            try:
                self._enrich(c)
            except Exception:
                pass
        return out

    def _search(self, q):
        return []

    def _enrich(self, c):
        pass


class DeezerSource(Source):
    key = "deezer"
    workers = 3
    interval = 0.12  # лимит Deezer — 50 запросов / 5 c

    def _search(self, q):
        js = self.get_json("https://api.deezer.com/search", params={"q": q.text(), "limit": 10})
        if "error" in js:
            raise NetError(js["error"].get("message", "помилка Deezer"))
        out = []
        for it in js.get("data", []):
            al = it.get("album") or {}
            out.append(Candidate(
                source=self.key, title=it.get("title", ""), artists=[(it.get("artist") or {}).get("name", "")],
                album=al.get("title", ""), duration=float(it.get("duration") or 0),
                cover_url=al.get("cover_xl") or al.get("cover_big") or "", cover_size=1000 if al.get("cover_xl") else 500,
                ext={"id": it.get("id"), "album_id": al.get("id")}))
        return out

    def _enrich(self, c):
        tr = self.get_json(f"https://api.deezer.com/track/{c.ext['id']}")
        if "error" not in tr:
            c.isrc = tr.get("isrc") or ""
            c.track_no = int(tr.get("track_position") or 0)
            c.date = tr.get("release_date") or ""
            names = [x.get("name") for x in tr.get("contributors") or [] if x.get("name")]
            if names:
                c.artists = list(dict.fromkeys(names))
        if c.ext.get("album_id"):
            al = self.get_json(f"https://api.deezer.com/album/{c.ext['album_id']}")
            if "error" not in al:
                c.track_total = int(al.get("nb_tracks") or 0)
                genres = [g.get("name") for g in (al.get("genres") or {}).get("data", []) if g.get("name")]
                if genres:
                    c.genre = genres[0]
                if not c.date or c.date.startswith("0000"):
                    c.date = al.get("release_date") or ""
        if c.date.startswith("0000"):
            c.date = ""


class AppleSource(Source):
    key = "apple"
    workers = 1
    interval = 3.1  # iTunes Search API пускает ~20 запросов в минуту

    def _search(self, q):
        country = (self.settings["apple_country"] or "US").strip() or "US"
        self.throttle.wait()
        r = self.net.get("https://itunes.apple.com/search",
                         params={"term": q.text(), "entity": "song", "limit": 10, "country": country},
                         retries=3, retry_status=(403, 429, 500, 502, 503))
        if r.status_code != 200:
            raise NetError(f"HTTP {r.status_code}")
        out = []
        for it in r.json().get("results", []):
            art = it.get("artworkUrl100") or ""
            big = art.replace("100x100bb", "3000x3000bb") if art else ""
            out.append(Candidate(
                source=self.key, title=it.get("trackName", ""), artists=[it.get("artistName", "")],
                album=it.get("collectionName", ""), date=(it.get("releaseDate") or "")[:10],
                genre=it.get("primaryGenreName", ""), track_no=int(it.get("trackNumber") or 0),
                track_total=int(it.get("trackCount") or 0), cover_url=big, cover_size=3000 if big else 0,
                duration=(it.get("trackTimeMillis") or 0) / 1000))
        return out


class SpotifySource(Source):
    key = "spotify"
    workers = 2
    interval = 0.15

    def __init__(self, net, settings):
        super().__init__(net, settings)
        self._lock = threading.Lock()
        self._tok = None
        self._exp = 0

    def available(self):
        return bool(self.settings["spotify_id"].strip() and self.settings["spotify_secret"].strip())

    def unavailable_reason(self):
        return "потрібні ключі"

    def _token(self):
        with self._lock:
            if self._tok and time.time() < self._exp - 60:
                return self._tok
            r = self.net.session().post("https://accounts.spotify.com/api/token",
                                        data={"grant_type": "client_credentials"},
                                        auth=(self.settings["spotify_id"].strip(), self.settings["spotify_secret"].strip()),
                                        timeout=20)
            if r.status_code != 200:
                raise NetError(f"ключи Spotify: HTTP {r.status_code}")
            js = r.json()
            self._tok = js["access_token"]
            self._exp = time.time() + int(js.get("expires_in", 3600))
            return self._tok

    def _search(self, q):
        js = self.get_json("https://api.spotify.com/v1/search",
                           params={"q": q.text(), "type": "track", "limit": 10},
                           headers={"Authorization": f"Bearer {self._token()}"})
        out = []
        for it in (js.get("tracks") or {}).get("items", []) or []:
            if not it:
                continue
            al = it.get("album") or {}
            imgs = al.get("images") or []
            date = al.get("release_date") or ""
            if al.get("release_date_precision") == "month":
                date = date[:7]
            elif al.get("release_date_precision") == "year":
                date = date[:4]
            out.append(Candidate(
                source=self.key, title=it.get("name", ""), artists=[a.get("name", "") for a in it.get("artists") or []],
                album=al.get("name", ""), date=date, track_no=int(it.get("track_number") or 0),
                track_total=int(al.get("total_tracks") or 0), isrc=(it.get("external_ids") or {}).get("isrc", ""),
                cover_url=imgs[0]["url"] if imgs else "", cover_size=int(imgs[0].get("width") or 640) if imgs else 0,
                duration=(it.get("duration_ms") or 0) / 1000))
        return out


class YandexSource(Source):
    key = "yandex"
    workers = 2
    interval = 0.3

    def _headers(self):
        h = {"X-Yandex-Music-Client": "YandexMusicAndroid/24023621", "Accept-Language": "ru"}
        tok = (self.settings["yandex_token"] or "").strip()
        if tok:
            h["Authorization"] = f"OAuth {tok}"
        return h

    def _search(self, q):
        js = self.get_json("https://api.music.yandex.net/search",
                           params={"text": q.text(), "type": "track", "page": 0, "nocorrect": "false"},
                           headers=self._headers())
        res = ((js.get("result") or {}).get("tracks") or {}).get("results") or []
        out = []
        for t in res:
            title = t.get("title", "")
            if t.get("version"):
                title += f" ({t['version']})"
            albums = t.get("albums") or [{}]
            al = albums[0]
            date = (al.get("releaseDate") or "")[:10] or (str(al.get("year")) if al.get("year") else "")
            g = al.get("genre") or ""
            cover = t.get("coverUri") or al.get("coverUri") or ""
            pos = al.get("trackPosition") or {}
            out.append(Candidate(
                source=self.key, title=title, artists=[a.get("name", "") for a in t.get("artists") or []],
                album=al.get("title", ""), date=date, genre=YANDEX_GENRES.get(g, g.capitalize() if g else ""),
                track_no=int(pos.get("index") or 0), track_total=int(al.get("trackCount") or 0),
                cover_url=("https://" + cover.replace("%%", "1000x1000")) if cover else "",
                cover_size=1000 if cover else 0, duration=(t.get("durationMs") or 0) / 1000))
        return out


class MusicBrainzSource(Source):
    key = "musicbrainz"
    workers = 1
    interval = 1.1  # правило MusicBrainz: не чаще 1 запроса в секунду

    @staticmethod
    def _esc(s):
        return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", s)

    def _search(self, q):
        if q.structured:
            query = f'recording:"{self._esc(q.title)}" AND artist:"{self._esc(q.artist)}"'
        else:
            query = self._esc(q.free)
        js = self.get_json("https://musicbrainz.org/ws/2/recording",
                           params={"query": query, "fmt": "json", "limit": 10})
        out = []
        for r in js.get("recordings", []):
            artists = [ac.get("name", "") for ac in r.get("artist-credit") or [] if isinstance(ac, dict)]
            rel = self._pick_release(r.get("releases") or [])
            c = Candidate(source=self.key, title=r.get("title", ""), artists=artists,
                          duration=(r.get("length") or 0) / 1000, isrc=(r.get("isrcs") or [""])[0])
            tags = sorted(r.get("tags") or [], key=lambda t: -int(t.get("count") or 0))
            if tags:
                c.genre = tags[0].get("name", "").title()
            if rel:
                c.album = rel.get("title", "")
                c.date = rel.get("date") or ""
                media = (rel.get("media") or [{}])[0]
                tr = (media.get("track") or [{}])[0]
                try:
                    c.track_no = int(tr.get("number") or 0)
                except ValueError:
                    pass
                c.track_total = int(media.get("track-count") or 0)
                c.cover_url = f"https://coverartarchive.org/release/{rel['id']}/front-1200"
                c.cover_size = 1200
            out.append(c)
        return out

    @staticmethod
    def _pick_release(rels):
        def key(r):
            rg = r.get("release-group") or {}
            return (0 if r.get("status") == "Official" else 1,
                    0 if rg.get("primary-type") == "Album" else 1,
                    1 if rg.get("secondary-types") else 0,
                    r.get("date") or "9999")
        return sorted(rels, key=key)[0] if rels else None


class DiscogsSource(Source):
    key = "discogs"
    workers = 1
    interval = 1.1  # Discogs: ~60 req/min для авторизованих

    def available(self):
        return bool((self.settings["discogs_token"] or "").strip())

    def unavailable_reason(self):
        return "потрібен токен"

    def _headers(self):
        return {
            "User-Agent": UA,
            "Authorization": f"Discogs token={(self.settings['discogs_token'] or '').strip()}",
        }

    def _search(self, q):
        params = {"type": "release", "per_page": 8}
        if q.structured and q.artist and q.title:
            params["artist"] = q.artist
            params["track"] = q.title
        else:
            params["q"] = q.text()
        js = self.get_json("https://api.discogs.com/database/search",
                           params=params, headers=self._headers())
        results = js.get("results") or []
        out = []
        seen = set()
        for r in results[:5]:
            rid = r.get("id")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            try:
                rel = self.get_json(f"https://api.discogs.com/releases/{rid}",
                                    headers=self._headers())
            except Exception:
                # fallback to search-result data only
                rel = r
            cand = self._candidate_from_release(rel, q)
            if cand is not None:
                out.append(cand)
        return out

    def _candidate_from_release(self, rel, q):
        title_raw = rel.get("title") or ""
        # search results have "Artist - Album"; release details have just album title
        album = title_raw
        artists = []
        if " - " in title_raw and not rel.get("artists"):
            a, album = title_raw.split(" - ", 1)
            artists = [a.strip()]
        for a in rel.get("artists") or []:
            name = re.sub(r"\s+\(\d+\)$", "", (a.get("name") or "")).strip()
            if name and name.upper() != "VARIOUS":
                artists.append(name)
        if not artists and q.artist:
            artists = [q.artist]

        track_title = q.title or ""
        track_no = 0
        track_total = 0
        duration = 0.0
        tracklist = rel.get("tracklist") or []
        tracks = [t for t in tracklist if (t.get("type_") or "").lower() in ("track", "")]
        if tracks:
            track_total = len(tracks)
            best = None
            best_score = -1.0
            for i, t in enumerate(tracks, 1):
                tt = (t.get("title") or "").strip()
                sc = text_sim(tt, q.title) if q.title else 0.0
                if sc > best_score:
                    best_score = sc
                    best = (i, t)
            if best and (best_score >= 0.45 or not q.title):
                track_no, tr = best
                track_title = (tr.get("title") or track_title).strip() or track_title
                duration = self._parse_duration(tr.get("duration") or "")
                # track-level artists
                tarts = [re.sub(r"\s+\(\d+\)$", "", (a.get("name") or "")).strip()
                         for a in tr.get("artists") or [] if a.get("name")]
                if tarts:
                    artists = [a for a in tarts if a.upper() != "VARIOUS"] or artists

        # Skip obviously irrelevant release when we couldn't match a track
        # Search-result fallback has no tracklist; don't guess track title.
        if q.title and not tracks:
            return None
        if q.title and tracks and text_sim(track_title, q.title) < 0.35:
            return None

        year = rel.get("year") or 0
        date = str(rel.get("released") or year or "")
        if len(date) == 4:
            date = str(year or date)
        styles = rel.get("styles") or rel.get("genre") or []
        genre = ", ".join([s for s in styles if s][:2])
        cover = rel.get("cover_image") or (rel.get("images") or [{}])[0].get("uri") or rel.get("thumb") or ""
        if cover and "spacer.gif" in cover:
            cover = ""
        cover_size = 600 if cover else 0
        # prefer primary image size if present
        for img in rel.get("images") or []:
            if img.get("type") == "primary" and img.get("uri"):
                cover = img["uri"]
                cover_size = int(img.get("width") or cover_size or 600)
                break

        return Candidate(
            source=self.key,
            title=track_title or album,
            artists=artists,
            album=album,
            date=date[:10] if date else "",
            genre=genre,
            track_no=track_no,
            track_total=track_total,
            cover_url=cover,
            cover_size=cover_size,
            duration=duration,
        )

    @staticmethod
    def _parse_duration(s):
        s = (s or "").strip()
        if not s or ":" not in s:
            return 0.0
        parts = s.split(":")
        try:
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        except ValueError:
            return 0.0
        return 0.0


SOURCE_CLASSES = {"yandex": YandexSource, "spotify": SpotifySource, "deezer": DeezerSource,
                  "apple": AppleSource, "musicbrainz": MusicBrainzSource, "discogs": DiscogsSource}


# --------------------------------------------------------------------------- #
#  Трек
# --------------------------------------------------------------------------- #

class Track:
    def __init__(self, idx, path, root):
        self.idx = idx
        self.path = path
        self.root = root
        self.fname = os.path.basename(path)
        self.kind = file_kind(path)
        self.cur = {f: None for f in TEXT_FIELDS}
        self.duration = 0.0
        self.cover_data = None     # front cover bytes (for web/preview)
        self.cover_mime = None
        self.cur_cover_size = (0, 0)
        self.read_error = ""
        self.query = Query()
        self.results = {}          # source -> [Candidate]
        self.errors = {}           # source -> str
        self.running = set()
        self.state = "queued"      # queued / running / done
        self.candidates = []
        self.sel = 0
        self.overrides = {}
        self.cover_on = None       # None = авто
        self.cover_sel = None      # explicit cover URL chosen by the user
        self.review = "pending"    # pending / confirmed / skipped
        self.manual = False

    # ---- загрузка ----
    def load(self, sep):
        try:
            tags = read_tags(self.path, sep)
            self.duration = tags.pop("_duration", 0.0) or 0.0
            self.cur.update(tags)
            pics = read_pictures(self.path)
            if pics:
                data = pics[0]["data"]
                self.cover_data = data
                self.cover_mime = pics[0].get("mime") or "image/jpeg"
                self.cur_cover_size = image_dims(data)
        except Exception as e:
            self.read_error = short_err(e)
        self.query = self._build_query()

    def _build_query(self):
        a = (self.cur.get("artist") or "").strip()
        t = (self.cur.get("title") or "").strip()
        if a and t:
            return Query(artist=a, title=t, duration=self.duration)
        stem = os.path.splitext(self.fname)[0].replace("_", " ")
        stem = re.sub(r"^\s*(?:\d{1,3}|[A-Da-d]\d{1,2})\s*[-.)]?\s+", "", stem)
        stem = " ".join(stem.split())
        if " - " in stem:
            fa, ft = stem.split(" - ", 1)
            return Query(artist=a or fa.strip(), title=t or ft.strip(), duration=self.duration)
        free = " ".join(x for x in (a, t) if x) or stem
        return Query(free=free, duration=self.duration)

    # ---- отображение ----
    @property
    def name(self):
        return self.cur.get("title") or os.path.splitext(self.fname)[0]

    @property
    def artist(self):
        return self.cur.get("artist") or ""

    @property
    def best(self):
        return self.candidates[0].score if self.candidates else 0.0

    @property
    def current(self):
        if not self.candidates:
            return None
        return self.candidates[min(self.sel, len(self.candidates) - 1)]

    @property
    def matched(self):
        return bool(self.candidates) and self.best >= FUZZY_SCORE

    def finalize(self):
        allc = []
        for lst in self.results.values():
            allc.extend(lst)
        allc.sort(key=lambda c: (-c.score, PILL_ORDER.index(c.source) if c.source in PILL_ORDER else 9))
        self.candidates = allc
        self.sel = 0
        self.state = "done"

    def source_state(self, key):
        """-> (текст, вид плашки)"""
        short = SOURCE_SHORT[key]
        if key in self.errors:
            err = self.errors.get(key) or "помилка"
            msg = err if len(err) <= 28 else err[:27] + "…"
            return f"{short}: {msg}", "red"
        if key not in self.results:
            return f"{short}…", "gray"
        lst = self.results[key]
        sc = lst[0].score if lst else 0
        if sc >= OK_SCORE:
            return f"{short} ✓", "green"
        if sc >= FUZZY_SCORE:
            return f"{short}: не точно", "amber"
        return f"{short}: немає", "light"

    # ---- предложение ----
    def proposal(self, sep):
        c = self.current
        if c is None:
            return {}, []
        pool = [x for x in self.candidates if x is not c and x.score >= 0.8]
        same = [x for x in pool if text_sim(x.album, c.album) >= 0.8] if c.album else []
        p = {"title": c.title, "artist": sep.join([a for a in c.artists if a]), "album": c.album}
        date = c.date
        if len(date) < 10:
            for x in same:
                if len(x.date) == 10 and (not date or x.date.startswith(date)):
                    date = x.date
                    break
        p["date"] = date
        genre = c.genre
        if not genre:
            for src in GENRE_PRIORITY:
                g = next((x.genre for x in pool if x.source == src and x.genre), "")
                if g:
                    genre = g
                    break
        p["genre"] = genre
        no, tot = c.track_no, c.track_total
        if not no:
            for x in same:
                if x.track_no:
                    no, tot = x.track_no, x.track_total
                    break
        if no and not tot:
            tot = next((x.track_total for x in same if x.track_total and x.track_no == no), 0)
        p["track"] = f"{no}/{tot}" if no and tot else (str(no) if no else "")
        isrc = c.isrc or next((x.isrc for x in pool if x.isrc and x.score >= 0.85 and
                               (not x.duration or not c.duration or abs(x.duration - c.duration) <= 3)), "")
        p["isrc"] = isrc
        covers = [x for x in [c] + same if x.cover_url]
        covers.sort(key=lambda x: -min(x.cover_size, 3000))
        if c.cover_url and c.cover_size >= 1000 and covers and covers[0] is not c:
            covers.remove(c)
            covers.insert(0, c)  # обложка выбранного варианта, если она не хуже 1000px
        cover_list = [(x.cover_url, x.cover_size, x.source) for x in covers]
        if not cover_list:
            cover_list = [(x.cover_url, x.cover_size, x.source) for x in pool if x.cover_url][:2]
        return p, cover_list

    def new_values(self, settings):
        """-> dict поле -> новое значение (уже с ручными правками) для включённых полей"""
        prop, _ = self.proposal(settings["artist_sep"])
        out = {}
        for f in TEXT_FIELDS:
            if not settings["fields"].get(f, True):
                continue
            v = self.overrides.get(f, prop.get(f, ""))
            out[f] = v or ""
        return out

    def changes(self, settings):
        vals = self.new_values(settings)
        ch = {}
        for f, v in vals.items():
            if v and v != (self.cur.get(f) or ""):
                ch[f] = v
        return ch

    def covers(self, settings):
        _, cl = self.proposal(settings["artist_sep"])
        if not self.cover_sel:
            return cl
        # The user picked a specific cover (possibly from another candidate).
        chosen = next((x for x in cl if x[0] == self.cover_sel), None)
        if chosen is None:
            c = next((x for x in self.candidates if x.cover_url == self.cover_sel), None)
            if c is not None:
                chosen = (c.cover_url, c.cover_size, c.source)
        if chosen is None:
            return cl
        return [chosen] + [x for x in cl if x[0] != self.cover_sel]

    def cover_wanted(self, settings):
        if not settings["fields"].get("cover", True):
            return False
        cl = self.covers(settings)
        if not cl:
            return False
        if self.cover_on is not None:
            return self.cover_on
        cur = max(self.cur_cover_size)
        new = cl[0][1] or 1000
        return cur < 600 or new >= cur * 1.5


# --------------------------------------------------------------------------- #
#  Поиск в фоне
# --------------------------------------------------------------------------- #

class SearchRunner:
    """Qt-free search runner for web/CLI use."""

    def __init__(self, sources, tracks, on_started=None, on_done=None):
        self.sources = sources
        self.tracks = tracks
        self.on_started = on_started or (lambda idx, key: None)
        self.on_done = on_done or (lambda idx, key, res, err: None)
        self.run_ev = threading.Event()
        self.run_ev.set()
        self.cancelled = False
        self.execs = []

    def start(self):
        for src in self.sources:
            ex = ThreadPoolExecutor(max_workers=src.workers, thread_name_prefix=src.key)
            self.execs.append(ex)
            for t in self.tracks:
                ex.submit(self._task, src, t.idx, t.query)

    def _task(self, src, idx, q):
        while not self.run_ev.wait(0.3):
            if self.cancelled:
                return
        if self.cancelled:
            return
        try:
            self.on_started(idx, src.key)
        except Exception:
            pass
        try:
            res, err = src.search(q), ""
        except Exception as e:
            res, err = [], short_err(e)
        if not self.cancelled:
            try:
                self.on_done(idx, src.key, res, err)
            except Exception:
                traceback.print_exc()

    @property
    def paused(self):
        return not self.run_ev.is_set()

    def pause(self):
        self.run_ev.clear()

    def resume(self):
        self.run_ev.set()

    def stop(self):
        self.cancelled = True
        self.run_ev.set()
        for ex in self.execs:
            ex.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------------------------------- #
#  Резервные копии
# --------------------------------------------------------------------------- #

class Backup:
    def __init__(self, path, manifest):
        self.path = path
        self.m = manifest

    @property
    def created(self):
        try:
            return datetime.fromisoformat(self.m["created"])
        except Exception:
            return datetime.fromtimestamp(os.path.getmtime(self.path))

    @property
    def entries(self):
        return [e for e in self.m.get("entries", []) if not e.get("failed")]

    @property
    def folder_name(self):
        return os.path.basename(os.path.normpath(self.m.get("folder", ""))) or self.m.get("folder", "")

    def size(self):
        total = 0
        for dp, _, fns in os.walk(self.path):
            for fn in fns:
                try:
                    total += os.path.getsize(os.path.join(dp, fn))
                except OSError:
                    pass
        return total

    def has_covers(self):
        return any(e.get("pictures") is not None for e in self.entries)

    def all_restored(self):
        ents = self.entries
        return bool(ents) and all(e.get("restored") for e in ents)

    def save(self):
        tmp = os.path.join(self.path, "manifest.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.m, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(self.path, "manifest.json"))

    def add(self, path, old, new, cover_changed, pictures):
        """Сохраняет прежние значения ДО записи в файл. -> entry"""
        n = len(self.m["entries"])
        pics_meta = None
        if pictures is not None:
            pics_meta = []
            for i, p in enumerate(pictures):
                ext = ".png" if p["mime"] == "image/png" else ".jpg"
                fn = f"{n:05d}_{i}{ext}"
                with open(os.path.join(self.path, "covers", fn), "wb") as f:
                    f.write(p["data"])
                pics_meta.append({"file": fn, "mime": p["mime"], "type": p["type"], "desc": p["desc"]})
        e = {"path": path, "old": old, "new": new, "cover_changed": cover_changed,
             "pictures": pics_meta, "restored": False}
        self.m["entries"].append(e)
        self.save()
        return e

    def restore(self, paths=None, sep="; ", id3_version=3):
        ok, errors = 0, []
        for e in self.entries:
            if paths is not None and e["path"] not in paths:
                continue
            try:
                values = {f: e["old"].get(f) for f in e["new"].keys()}
                pics = None
                if e.get("cover_changed") and e.get("pictures") is not None:
                    pics = []
                    for p in e["pictures"]:
                        with open(os.path.join(self.path, "covers", p["file"]), "rb") as f:
                            pics.append({"data": f.read(), "mime": p["mime"], "type": p["type"], "desc": p["desc"]})
                write_tags(e["path"], values, pics, sep, id3_version)
                e["restored"] = True
                ok += 1
            except Exception as ex:
                errors.append(f"{os.path.basename(e['path'])}: {short_err(ex)}")
        self.save()
        return ok, errors


class BackupStore:
    def __init__(self, settings):
        self.settings = settings

    @property
    def root(self):
        return self.settings.backup_root()

    def create(self, folder):
        name = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = os.path.join(self.root, name)
        i = 1
        while os.path.exists(path):
            path = os.path.join(self.root, f"{name}_{i}")
            i += 1
        os.makedirs(os.path.join(path, "covers"))
        b = Backup(path, {"version": 1, "created": datetime.now().isoformat(timespec="seconds"),
                          "folder": folder, "entries": []})
        b.save()
        return b

    def list(self):
        out = []
        try:
            names = os.listdir(self.root)
        except OSError:
            return out
        for n in names:
            p = os.path.join(self.root, n)
            mf = os.path.join(p, "manifest.json")
            if not os.path.isfile(mf):
                continue
            try:
                with open(mf, "r", encoding="utf-8") as f:
                    b = Backup(p, json.load(f))
                if b.entries:
                    out.append(b)
            except Exception:
                pass
        out.sort(key=lambda b: b.created, reverse=True)
        return out

    def days_left(self, b):
        age = (datetime.now() - b.created).total_seconds() / 86400
        return int(self.settings["keep_days"] - age)

    def cleanup(self):
        if not self.settings["auto_clean"]:
            return
        for b in self.list():
            if self.days_left(b) < 0:
                shutil.rmtree(b.path, ignore_errors=True)


