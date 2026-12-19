#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Music Tagger — поиск метаданных для треков и запись их в MP3 / FLAC / M4A.

Источники: Яндекс Музыка, Spotify, Deezer, Apple Music (iTunes Search), MusicBrainz.
Перед записью сохраняется резервная копия прежних тегов и обложек, всё можно откатить.

Запуск:  python music_tagger.py   (недостающие библиотеки поставятся сами)
"""

import sys
import os
import subprocess
import importlib

REQUIRED = {"PyQt6": "PyQt6", "mutagen": "mutagen", "requests": "requests", "PIL": "Pillow"}


def _ensure_deps():
    missing = []
    for mod, pkg in REQUIRED.items():
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(pkg)
    if not missing or getattr(sys, "frozen", False):
        return
    print("Устанавливаю библиотеки:", ", ".join(missing))
    cmd = [sys.executable, "-m", "pip", "install", *missing]
    if sys.prefix == sys.base_prefix:  # не venv
        cmd.insert(4, "--user")
    subprocess.check_call(cmd)
    # перезапуск, чтобы подхватить только что установленные пакеты
    sys.exit(subprocess.call([sys.executable] + sys.argv))


_ensure_deps()

import io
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

from PyQt6.QtCore import Qt, QThread, QObject, pyqtSignal, QUrl, QRectF, QSize
from PyQt6.QtGui import (QPixmap, QImage, QPainter, QColor, QFont, QPainterPath,
                         QDesktopServices, QPen)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QCheckBox,
    QHBoxLayout, QVBoxLayout, QGridLayout, QFormLayout, QStackedWidget, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QFileDialog, QMessageBox, QDialog,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QSpinBox,
    QComboBox, QDialogButtonBox, QScrollArea, QSizePolicy, QToolButton,
)

APP_NAME = "Music Tagger"
APP_VERSION = "1.0"
UA = f"MusicTagger/{APP_VERSION} ( desktop tag editor )"

# --------------------------------------------------------------------------- #
#  Константы
# --------------------------------------------------------------------------- #

# ключ, подпись в чекбоксах, короткое имя для плашек
SOURCES = [
    ("yandex", "Яндекс Музыка", "Яндекс"),
    ("spotify", "Spotify", "Spotify"),
    ("deezer", "Deezer", "Deezer"),
    ("apple", "Apple Music", "Apple"),
    ("musicbrainz", "MusicBrainz", "MusicBrainz"),
]
SOURCE_SHORT = {k: s for k, _, s in SOURCES}
PILL_ORDER = ["spotify", "deezer", "yandex", "apple", "musicbrainz"]
GENRE_PRIORITY = ["apple", "deezer", "yandex", "spotify", "musicbrainz"]

# ключ, подпись в «Что обновлять», подпись в таблице, слово в списке изменений
FIELDS = [
    ("cover", "Обложка", "Обложка", "обложка"),
    ("title", "Название", "Название", "название"),
    ("artist", "Исполнители", "Исполнитель", "исполнитель"),
    ("album", "Альбом", "Альбом", "альбом"),
    ("date", "Дата выхода", "Дата выхода", "дата"),
    ("genre", "Жанр", "Жанр", "жанр"),
    ("track", "Номер трека", "Трек №", "номер трека"),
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
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(base, "MusicTagger")
    os.makedirs(d, exist_ok=True)
    return d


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
        return "нет соединения"
    if isinstance(e, requests.exceptions.Timeout):
        return "таймаут"
    return s[:160]


def open_path(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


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
        "proxy": "",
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
    def __init__(self, settings):
        self.settings = settings
        self.local = threading.local()

    def session(self):
        s = getattr(self.local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers["User-Agent"] = UA
            self.local.s = s
        px = (self.settings["proxy"] or "").strip()
        s.proxies = {"http": px, "https": px} if px else {}
        return s

    def get(self, url, params=None, headers=None, timeout=20, retries=2, retry_status=(429, 500, 502, 503, 504)):
        r = None
        for attempt in range(retries + 1):
            r = self.session().get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code in retry_status and attempt < retries:
                try:
                    wait = float(r.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                time.sleep(min(wait or (3 + attempt * 5), 30))
                continue
            return r
        return r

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
            raise NetError(js["error"].get("message", "ошибка Deezer"))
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
        return "нужны ключи"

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


SOURCE_CLASSES = {"yandex": YandexSource, "spotify": SpotifySource, "deezer": DeezerSource,
                  "apple": AppleSource, "musicbrainz": MusicBrainzSource}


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
        self.thumb = None          # QImage
        self.cur_cover = None      # QImage побольше для экрана подтверждения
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
                self.cur_cover_size = image_dims(data)
                img = QImage.fromData(data)
                if not img.isNull():
                    self.cur_cover = img.scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                Qt.TransformationMode.SmoothTransformation)
                    self.thumb = img.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                            Qt.TransformationMode.SmoothTransformation)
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
            return f"{short}: ошибка", "red"
        if key not in self.results:
            return f"{short}…", "gray"
        lst = self.results[key]
        sc = lst[0].score if lst else 0
        if sc >= OK_SCORE:
            return f"{short} ✓", "green"
        if sc >= FUZZY_SCORE:
            return f"{short}: неточно", "amber"
        return f"{short}: нет", "light"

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
        return cl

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

class SearchEngine(QObject):
    started_sig = pyqtSignal(int, str)
    done_sig = pyqtSignal(int, str, object, str)

    def __init__(self, sources, tracks):
        super().__init__()
        self.sources = sources
        self.tracks = tracks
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
        self.started_sig.emit(idx, src.key)
        try:
            res, err = src.search(q), ""
        except Exception as e:
            res, err = [], short_err(e)
        if not self.cancelled:
            self.done_sig.emit(idx, src.key, res, err)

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


class Worker(QThread):
    result = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(int, int)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn = fn
        self.args = args

    def run(self):
        try:
            self.result.emit(self.fn(self, *self.args))
        except Exception as e:
            traceback.print_exc()
            self.failed.emit(short_err(e))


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


# --------------------------------------------------------------------------- #
#  Стили и базовые виджеты
# --------------------------------------------------------------------------- #

INDIGO = "#4f46e5"
GREEN = "#17784a"

QSS = """
QWidget { color: #1f2330; font-size: 10pt; }
QMainWindow, #root { background: #f3f4f8; }
#header { background: #ffffff; border-bottom: 1px solid #e3e5eb; }
#footer { background: #ffffff; border-top: 1px solid #e3e5eb; }
QFrame#card { background: #ffffff; border: 1px solid #e3e5eb; border-radius: 12px; }
QFrame#accentCard { background: #ffffff; border: 1px solid #8b85ee; border-radius: 12px; }
QFrame#drop { background: #ffffff; border: 2px dashed #b4b8c5; border-radius: 12px; }
QFrame#drop[hover="true"] { background: #f3f2fe; border-color: #4f46e5; }
QLabel { background: transparent; }
QPushButton { background: #ffffff; border: 1px solid #cdd1db; border-radius: 7px; padding: 8px 16px; color: #1f2330; }
QPushButton:hover { background: #f5f6f9; }
QPushButton:disabled { color: #a3a7b3; }
QPushButton#primary { background: #4f46e5; color: #ffffff; border: none; font-weight: 600; padding: 9px 18px; }
QPushButton#primary:hover { background: #4338ca; }
QPushButton#primary:disabled { background: #b3b0f2; color: #ffffff; }
QPushButton#link { border: none; background: transparent; color: #4f46e5; padding: 4px 6px; }
QPushButton#link:hover { text-decoration: underline; }
QToolButton#icon { border: none; background: transparent; font-size: 14pt; color: #5b6070; padding: 4px; }
QToolButton#icon:hover { color: #4f46e5; }
QCheckBox { spacing: 10px; }
QCheckBox::indicator { width: 18px; height: 18px; border-radius: 4px; border: 1.5px solid #b4b8c5; background: #ffffff; }
QCheckBox::indicator:checked { background: #4f46e5; border-color: #4f46e5; image: url(%CHECK%); }
QCheckBox::indicator:disabled { background: #eef0f4; border-color: #d4d7df; }
QCheckBox:disabled { color: #9aa0ad; }
QLineEdit, QSpinBox, QComboBox { border: 1px solid #cdd1db; border-radius: 7px; padding: 7px 9px; background: #fafbfc; }
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #4f46e5; }
QProgressBar { background: #e8e9ef; border: none; border-radius: 5px; max-height: 10px; min-height: 10px; }
QProgressBar::chunk { background: #4f46e5; border-radius: 5px; }
QListWidget { border: none; background: transparent; outline: 0; }
QListWidget::item { border-bottom: 1px solid #eceef2; }
QListWidget::item:selected { background: #f4f3fe; }
QListWidget::item:hover { background: #f8f8fc; }
QTableWidget { border: none; background: transparent; gridline-color: transparent; outline: 0; }
QTableWidget::item { border-bottom: 1px solid #eceef2; padding: 6px 4px; }
QTableWidget::item:selected { background: #f4f3fe; color: #1f2330; }
QHeaderView { background: transparent; }
QHeaderView::section { background: #ffffff; border: none; border-bottom: 1px solid #e3e5eb; color: #5b6070; font-size: 9pt; font-weight: 600; padding: 6px 4px; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #cfd2da; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QDialog { background: #f3f4f8; }
"""

PILL = {
    "green": ("#dcf4e5", "#17693c"),
    "amber": ("#fdecc8", "#8a5800"),
    "gray": ("#e8e9ef", "#454a57"),
    "light": ("#f1f2f5", "#8a8f9c"),
    "red": ("#fde1e1", "#a1262b"),
    "indigo": ("#4f46e5", "#ffffff"),
}


def make_check_icon():
    path = os.path.join(app_dir(), "check.png")
    for scale, p in ((1, path), (2, path.replace(".png", "@2x.png"))):
        img = QImage(18 * scale, 18 * scale, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        pt = QPainter(img)
        pt.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("white"), 2.2 * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pt.setPen(pen)
        path_ = QPainterPath()
        path_.moveTo(4.2 * scale, 9.4 * scale)
        path_.lineTo(7.4 * scale, 12.6 * scale)
        path_.lineTo(13.8 * scale, 5.6 * scale)
        pt.drawPath(path_)
        pt.end()
        img.save(p)
    return path.replace("\\", "/")


def label(text="", size=None, bold=False, color=None, wrap=False, weight=None):
    l = QLabel(text)
    st = []
    if size:
        st.append(f"font-size: {size}pt;")
    if bold:
        st.append(f"font-weight: {weight or 600};")
    if color:
        st.append(f"color: {color};")
    if st:
        l.setStyleSheet(" ".join(st))
    l.setWordWrap(wrap)
    return l


class Pill(QLabel):
    def __init__(self, text="", kind="gray"):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set(text, kind)

    def set(self, text, kind="gray"):
        bg, fg = PILL.get(kind, PILL["gray"])
        self.setText(text)
        self.setStyleSheet(f"background: {bg}; color: {fg}; border-radius: 10px; padding: 3px 9px;"
                           f" font-size: 9pt; font-weight: 600;")


class Card(QFrame):
    def __init__(self, name="card", margins=(20, 18, 20, 18), spacing=10):
        super().__init__()
        self.setObjectName(name)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(*margins)
        self.lay.setSpacing(spacing)


def rounded_pixmap(img, size, color="#c9ccd6", radius=6, dpr=1.0):
    w, h = (size, size) if isinstance(size, int) else size
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(path)
    if img is not None and not img.isNull():
        sc = img.scaled(int(w * dpr), int(h * dpr), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation)
        sx = (sc.width() - w * dpr) / 2
        sy = (sc.height() - h * dpr) / 2
        p.drawImage(QRectF(0, 0, w, h), sc, QRectF(sx, sy, w * dpr, h * dpr))
    else:
        p.fillRect(QRectF(0, 0, w, h), QColor(color))
    p.end()
    return pm


class CoverBox(QLabel):
    def __init__(self, size, radius=6):
        super().__init__()
        self.sz = size
        self.radius = radius
        self.setFixedSize(size, size)
        self.set(None)

    def set(self, img, color="#c9ccd6"):
        dpr = self.devicePixelRatioF() if self.window() else 1.0
        self.setPixmap(rounded_pixmap(img, self.sz, color, self.radius, max(dpr, 1.0)))


def track_cover(t, size, radius=6):
    box = CoverBox(size, radius)
    box.set(t.thumb, color_for(t.path))
    return box


def hline():
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet("background: #eceef2;")
    return f


class Footer(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("footer")
        self.setFixedHeight(70)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(32, 0, 32, 0)
        self.lay.setSpacing(10)


# --------------------------------------------------------------------------- #
#  Шапка со шагами
# --------------------------------------------------------------------------- #

class StepBar(QFrame):
    clicked = pyqtSignal(int)
    STEPS = ["Папка", "Поиск метаданных", "Подтверждение", "Запись в файлы"]

    def __init__(self):
        super().__init__()
        self.setObjectName("header")
        self.setFixedHeight(58)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(32, 0, 16, 0)
        lay.setSpacing(0)
        self.items = []
        for i, name in enumerate(self.STEPS):
            w = QWidget()
            w.setCursor(Qt.CursorShape.PointingHandCursor)
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(10)
            circ = QLabel(str(i + 1))
            circ.setFixedSize(26, 26)
            circ.setAlignment(Qt.AlignmentFlag.AlignCenter)
            txt = QLabel(name)
            h.addWidget(circ)
            h.addWidget(txt)
            h.addStretch(1)
            w.mousePressEvent = lambda e, i=i: self.clicked.emit(i)
            lay.addWidget(w, 1)
            self.items.append((circ, txt))
        self.extra = QHBoxLayout()
        self.extra.setSpacing(4)
        lay.addLayout(self.extra)
        self.set_states(["active", "todo", "todo", "todo"])

    def set_states(self, states):
        for (circ, txt), st in zip(self.items, states):
            if st == "active":
                circ.setStyleSheet(f"background: {INDIGO}; color: white; border-radius: 13px; font-weight: 600; font-size: 9pt;")
                txt.setStyleSheet("color: #1f2330; font-size: 10.5pt;")
            elif st == "done":
                circ.setStyleSheet(f"background: {GREEN}; color: white; border-radius: 13px; font-weight: 600; font-size: 9pt;")
                txt.setStyleSheet("color: #3d4250; font-size: 10.5pt;")
            else:
                circ.setStyleSheet("background: #e6e7ec; color: #4a4f5c; border-radius: 13px; font-weight: 600; font-size: 9pt;")
                txt.setStyleSheet("color: #4a4f5c; font-size: 10.5pt;")


# --------------------------------------------------------------------------- #
#  Шаг 1 — папка
# --------------------------------------------------------------------------- #

class DropZone(QFrame):
    dropped = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("drop")
        self.setAcceptDrops(True)

    def _set_hover(self, on):
        self.setProperty("hover", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._set_hover(True)

    def dragLeaveEvent(self, e):
        self._set_hover(False)

    def dropEvent(self, e):
        self._set_hover(False)
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p:
                self.dropped.emit(p if os.path.isdir(p) else os.path.dirname(p))
                return


class FolderPage(QWidget):
    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        self.tracks = []
        self.folder = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(32, 24, 32, 24)
        body.setSpacing(24)
        root.addLayout(body, 1)

        left = QVBoxLayout()
        left.setSpacing(18)
        body.addLayout(left, 53)

        self.drop = DropZone()
        dl = QVBoxLayout(self.drop)
        dl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dl.setSpacing(8)
        t = label("Выберите папку с музыкой", 15, True)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d = label("Перетащите папку сюда или выберите в проводнике.\nПодпапки сканируются автоматически.", 9.5, color="#5b6070")
        d.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b = QPushButton("Выбрать папку…")
        b.setObjectName("primary")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(self.choose)
        dl.addWidget(t)
        dl.addWidget(d)
        dl.addSpacing(10)
        dl.addWidget(b, 0, Qt.AlignmentFlag.AlignCenter)
        self.drop.dropped.connect(self.set_folder)
        left.addWidget(self.drop, 1)

        sel = Card()
        sel.lay.addWidget(label("Выбрано", 10.5, True))
        row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("Папка не выбрана")
        ch = QPushButton("Изменить")
        ch.clicked.connect(self.choose)
        row.addWidget(self.path_edit, 1)
        row.addWidget(ch)
        sel.lay.addLayout(row)
        self.stats = label("", 9.5, color="#5b6070")
        sel.lay.addWidget(self.stats)
        left.addWidget(sel)

        right = QVBoxLayout()
        right.setSpacing(18)
        body.addLayout(right, 47)

        src = Card(spacing=12)
        src.lay.addWidget(label("Где искать", 10.5, True))
        self.src_checks = {}
        for k, name, _ in SOURCES:
            cb = QCheckBox(name)
            cb.toggled.connect(self.save_checks)
            src.lay.addWidget(cb)
            self.src_checks[k] = cb
        self.keys_btn = QPushButton("Ключи и настройки источников…")
        self.keys_btn.setObjectName("link")
        self.keys_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.keys_btn.clicked.connect(mw.open_settings)
        src.lay.addWidget(self.keys_btn, 0, Qt.AlignmentFlag.AlignLeft)
        right.addWidget(src)

        fl = Card(spacing=12)
        fl.lay.addWidget(label("Что обновлять", 10.5, True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(30)
        grid.setVerticalSpacing(12)
        self.field_checks = {}
        order = ["cover", "artist", "date", "track", "title", "album", "genre", "isrc"]
        for i, k in enumerate(order):
            cb = QCheckBox(dict((a, b) for a, b, *_ in FIELDS)[k])
            cb.toggled.connect(self.save_checks)
            grid.addWidget(cb, i % 4, i // 4)
            self.field_checks[k] = cb
        fl.lay.addLayout(grid)
        right.addWidget(fl)
        right.addStretch(1)

        foot = Footer()
        foot.lay.addWidget(label("Перед записью создаётся резервная копия тегов и обложек, изменения можно отменить",
                                 9.5, color="#5b6070"))
        foot.lay.addStretch(1)
        self.start_btn = QPushButton("Начать поиск →")
        self.start_btn.setObjectName("primary")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.start)
        foot.lay.addWidget(self.start_btn)
        root.addWidget(foot)

        self.load_checks()
        self.update_state()

    def load_checks(self):
        s = self.mw.settings
        for k, cb in self.src_checks.items():
            cb.blockSignals(True)
            cb.setChecked(s["sources"].get(k, True))
            cb.blockSignals(False)
        for k, cb in self.field_checks.items():
            cb.blockSignals(True)
            cb.setChecked(s["fields"].get(k, True))
            cb.blockSignals(False)
        self.refresh_sources()

    def refresh_sources(self):
        for k, name, _ in SOURCES:
            src = self.mw.make_source(k)
            cb = self.src_checks[k]
            if src.available():
                cb.setEnabled(True)
                cb.setText(name)
                cb.setToolTip("")
            else:
                cb.setEnabled(False)
                cb.setText(f"{name} — {src.unavailable_reason()}")
                cb.setToolTip("Укажите ключи в настройках (⚙ справа вверху)")
        self.update_state()

    def save_checks(self):
        s = self.mw.settings
        s.data["sources"] = {k: cb.isChecked() for k, cb in self.src_checks.items()}
        s.data["fields"] = {k: cb.isChecked() for k, cb in self.field_checks.items()}
        s.save()
        self.update_state()

    def enabled_sources(self):
        return [k for k, cb in self.src_checks.items() if cb.isChecked() and cb.isEnabled()]

    def update_state(self):
        ok = bool(self.tracks) and bool(self.enabled_sources()) and any(cb.isChecked() for cb in self.field_checks.values())
        self.start_btn.setEnabled(ok)

    def choose(self):
        start = self.folder or self.mw.settings["last_folder"] or os.path.expanduser("~")
        d = QFileDialog.getExistingDirectory(self, "Папка с музыкой", start)
        if d:
            self.set_folder(d)

    def set_folder(self, path):
        path = os.path.normpath(path)
        self.folder = path
        self.path_edit.setText(path)
        self.mw.settings["last_folder"] = path
        self.tracks = []
        self.stats.setText("Сканирую…")
        self.update_state()
        w = Worker(self._scan, path, self.mw.settings["artist_sep"])
        w.progress.connect(lambda i, n: self.stats.setText(f"Читаю теги… {i} из {n}"))
        w.result.connect(lambda res, p=path: self.on_scanned(p, res))
        w.failed.connect(lambda e: self.stats.setText(f"Ошибка: {e}"))
        self.mw.run_worker(w)

    @staticmethod
    def _scan(worker, root, sep):
        files = []
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if not d.startswith("."))
            for fn in fns:
                if os.path.splitext(fn)[1].lower() in AUDIO_EXT:
                    files.append(os.path.join(dp, fn))
        files.sort(key=lambda p: p.lower())
        tracks = []
        for i, p in enumerate(files):
            t = Track(i, p, root)
            t.load(sep)
            tracks.append(t)
            if i % 5 == 0 or i == len(files) - 1:
                worker.progress.emit(i + 1, len(files))
        return tracks

    def on_scanned(self, path, tracks):
        if path != self.folder:
            return
        self.tracks = tracks
        if not tracks:
            self.stats.setText("Аудиофайлов не найдено (ищу MP3, FLAC, M4A)")
        else:
            cnt = {}
            for t in tracks:
                cnt[t.kind] = cnt.get(t.kind, 0) + 1
            parts = [f"{k} — {cnt[k]}" for k in ("MP3", "FLAC", "M4A") if k in cnt]
            bad = sum(1 for t in tracks if t.read_error)
            txt = f"Найдено {tracks_word(len(tracks))}: " + ", ".join(parts)
            if bad:
                txt += f" · не читаются: {bad}"
            self.stats.setText(txt)
        self.update_state()

    def start(self):
        if self.tracks:
            self.mw.start_search(self.folder, self.tracks, self.enabled_sources())


# --------------------------------------------------------------------------- #
#  Шаг 2 — поиск
# --------------------------------------------------------------------------- #

class SearchRow(QWidget):
    def __init__(self, t, sources):
        super().__init__()
        self.t = t
        self.sources = [k for k in PILL_ORDER if k in sources]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 10)
        lay.setSpacing(12)
        lay.addWidget(track_cover(t, 40))
        tl = QVBoxLayout()
        tl.setSpacing(1)
        tl.addWidget(label(t.name, 10.5, True, weight=500))
        sub = " · ".join(x for x in (t.artist, t.fname) if x)
        tl.addWidget(label(sub, 9.5, color="#5b6070"))
        lay.addLayout(tl, 1)
        self.pills_box = QHBoxLayout()
        self.pills_box.setSpacing(8)
        lay.addLayout(self.pills_box)
        self.update_view()

    def _clear(self):
        while self.pills_box.count():
            it = self.pills_box.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def update_view(self):
        self._clear()
        t = self.t
        if t.read_error:
            p = Pill("Файл не читается", "red")
            p.setToolTip(t.read_error)
            self.pills_box.addWidget(p)
            return
        if t.state == "queued":
            self.pills_box.addWidget(Pill("В очереди", "light"))
            return
        if t.state == "done" and not t.matched:
            self.pills_box.addWidget(Pill("Нет совпадений", "amber"))
            return
        if t.state == "running" and not t.results and not t.errors:
            self.pills_box.addWidget(Pill("Поиск…", "gray"))
            return
        for k in self.sources:
            text, kind = t.source_state(k)
            if t.state == "done" and kind == "light":
                continue  # у готовых треков показываем только найденное
            p = Pill(text, kind)
            if k in t.errors:
                p.setToolTip(t.errors[k])
            self.pills_box.addWidget(p)


class SearchPage(QWidget):
    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        self.rows = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QVBoxLayout()
        body.setContentsMargins(32, 24, 32, 24)
        root.addLayout(body, 1)

        card = Card(spacing=8)
        head = QHBoxLayout()
        hl = QVBoxLayout()
        hl.setSpacing(2)
        self.title = label("Ищем метаданные…", 14, True)
        self.sub = label("", 9.5, color="#5b6070")
        hl.addWidget(self.title)
        hl.addWidget(self.sub)
        head.addLayout(hl, 1)
        self.pause_btn = QPushButton("Пауза")
        self.pause_btn.clicked.connect(self.toggle_pause)
        head.addWidget(self.pause_btn, 0, Qt.AlignmentFlag.AlignTop)
        card.lay.addLayout(head)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        card.lay.addSpacing(4)
        card.lay.addWidget(self.bar)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        card.lay.addWidget(self.list, 1)
        self.counts = label("", 9.5, color="#5b6070")
        card.lay.addWidget(self.counts)
        body.addWidget(card)

        foot = Footer()
        foot.lay.addWidget(label("Можно уже перейти к проверке найденных треков", 9.5, color="#5b6070"))
        foot.lay.addStretch(1)
        self.go_btn = QPushButton("Проверить найденное →")
        self.go_btn.setObjectName("primary")
        self.go_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.go_btn.clicked.connect(lambda: self.mw.goto(2))
        foot.lay.addWidget(self.go_btn)
        root.addWidget(foot)

    def setup(self, tracks, sources):
        self.list.clear()
        self.rows = {}
        for t in tracks:
            it = QListWidgetItem()
            row = SearchRow(t, sources)
            it.setSizeHint(QSize(0, 62))
            self.list.addItem(it)
            self.list.setItemWidget(it, row)
            self.rows[t.idx] = row
        self.pause_btn.setText("Пауза")
        self.pause_btn.setEnabled(True)
        self.refresh()

    def update_track(self, idx):
        r = self.rows.get(idx)
        if r:
            r.update_view()

    def toggle_pause(self):
        e = self.mw.engine
        if not e:
            return
        if e.paused:
            e.resume()
            self.pause_btn.setText("Пауза")
        else:
            e.pause()
            self.pause_btn.setText("Продолжить")
        self.refresh()

    def refresh(self):
        tracks = self.mw.tracks
        n = len(tracks)
        done = [t for t in tracks if t.state == "done"]
        ready = sum(1 for t in done if t.best >= OK_SCORE)
        attn = len(done) - ready
        queue = n - len(done)
        finished = queue == 0
        e = self.mw.engine
        if finished:
            self.title.setText("Поиск завершён")
            self.pause_btn.setEnabled(False)
        elif e and e.paused:
            self.title.setText("Пауза")
        else:
            self.title.setText("Ищем метаданные…")
        self.sub.setText(f"Обработано {len(done)} из {tracks_word(n)}")
        self.bar.setMaximum(max(n, 1))
        self.bar.setValue(len(done))
        self.counts.setText(f"Готово: {ready} · Требуют внимания: {attn} · В очереди: {queue}")
        self.go_btn.setText(f"Проверить найденное ({len(done)}) →")
        self.go_btn.setEnabled(bool(done))


# --------------------------------------------------------------------------- #
#  Шаг 3 — подтверждение
# --------------------------------------------------------------------------- #

class ReviewRow(QWidget):
    def __init__(self, t):
        super().__init__()
        self.t = t
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(12)
        lay.addWidget(track_cover(t, 42))
        tl = QVBoxLayout()
        tl.setSpacing(1)
        nm = label(t.name, 10.5, True)
        nm.setWordWrap(True)
        tl.addWidget(nm)
        tl.addWidget(label(t.artist, 9.5, color="#5b6070"))
        lay.addLayout(tl, 1)
        self.pill = Pill()
        lay.addWidget(self.pill)
        self.set_current(False)

    def set_current(self, cur):
        t = self.t
        if cur:
            self.pill.set("сейчас", "indigo")
        elif t.review == "confirmed":
            self.pill.set("✓", "green")
        elif t.review == "skipped":
            self.pill.set("пропущен", "light")
        elif not t.matched:
            self.pill.set("нет", "amber")
        else:
            self.pill.set("ждёт", "gray")


class ManualSearchDialog(QDialog):
    def __init__(self, mw, t):
        super().__init__(mw)
        self.mw = mw
        self.t = t
        self.chosen = None
        self.cands = []
        self.setWindowTitle("Поиск вручную")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)
        lay.addWidget(label(f"Файл: {t.fname}", 9.5, color="#5b6070"))
        row = QHBoxLayout()
        self.artist = QLineEdit(t.query.artist or t.artist)
        self.artist.setPlaceholderText("Исполнитель")
        self.title = QLineEdit(t.query.title or t.query.free or t.name)
        self.title.setPlaceholderText("Название")
        self.btn = QPushButton("Найти")
        self.btn.setObjectName("primary")
        self.btn.clicked.connect(self.search)
        self.title.returnPressed.connect(self.search)
        self.artist.returnPressed.connect(self.search)
        row.addWidget(self.artist, 2)
        row.addWidget(self.title, 3)
        row.addWidget(self.btn)
        lay.addLayout(row)
        self.status = label("", 9.5, color="#5b6070")
        lay.addWidget(self.status)
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget { background: white; border: 1px solid #e3e5eb; border-radius: 10px; }"
                                "QListWidget::item { padding: 8px; }")
        self.list.itemDoubleClicked.connect(lambda *_: self.accept_sel())
        lay.addWidget(self.list, 1)
        bb = QDialogButtonBox()
        ok = bb.addButton("Выбрать", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        bb.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept_sel)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def search(self):
        q = Query(artist=self.artist.text().strip(), title=self.title.text().strip(), duration=self.t.duration)
        if not q.title:
            return
        if not q.artist:
            q = Query(free=q.title, duration=self.t.duration)
        self.btn.setEnabled(False)
        self.list.clear()
        srcs = [self.mw.make_source(k) for k in self.mw.active_sources]
        self.status.setText("Ищу… (Apple Music отвечает медленнее остальных)")
        w = Worker(self._run, srcs, q)
        w.progress.connect(lambda i, n: self.status.setText(f"Ищу… {i} из {n} источников"))
        w.result.connect(self.on_result)
        w.failed.connect(lambda e: (self.status.setText(f"Ошибка: {e}"), self.btn.setEnabled(True)))
        self.mw.run_worker(w)

    @staticmethod
    def _run(worker, srcs, q):
        out, errs = [], []
        for i, s in enumerate(srcs):
            try:
                out.extend(s.search(q))
            except Exception as e:
                errs.append(f"{SOURCE_SHORT[s.key]}: {short_err(e)}")
            worker.progress.emit(i + 1, len(srcs))
        out.sort(key=lambda c: -c.score)
        return out, errs

    def on_result(self, res):
        if not self.isVisible():
            return
        self.cands, errs = res
        self.btn.setEnabled(True)
        self.list.clear()
        for c in self.cands:
            it = QListWidgetItem(f"{SOURCE_SHORT[c.source]} · {round(c.score * 100)}%   "
                                 f"{', '.join(c.artists)} — {c.title}   ·   {c.album_label()}")
            self.list.addItem(it)
        txt = f"Найдено вариантов: {len(self.cands)}" if self.cands else "Ничего не найдено — попробуйте изменить запрос"
        if errs:
            txt += " · " + "; ".join(errs)
        self.status.setText(txt)
        if self.cands:
            self.list.setCurrentRow(0)

    def accept_sel(self):
        r = self.list.currentRow()
        if 0 <= r < len(self.cands):
            self.chosen = self.cands[r]
            self.accept()


class ReviewPage(QWidget):
    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        self.order = []          # idx треков в списке
        self.rows = {}
        self.cur_idx = None
        self._filling = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(32, 24, 32, 24)
        body.setSpacing(22)
        root.addLayout(body, 1)

        # левый список
        lc = Card(margins=(18, 18, 18, 12), spacing=8)
        lc.setFixedWidth(320)
        self.count_lbl = label("Треки", 10.5, True)
        lc.lay.addWidget(self.count_lbl)
        self.list = QListWidget()
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.currentRowChanged.connect(self.on_row)
        lc.lay.addWidget(self.list, 1)
        body.addWidget(lc)

        right = QVBoxLayout()
        right.setSpacing(18)
        body.addLayout(right, 1)

        # обложки и варианты
        top = Card(margins=(22, 18, 22, 18))
        tl = QHBoxLayout()
        tl.setSpacing(18)
        top.lay.addLayout(tl)

        def cover_col(title):
            v = QVBoxLayout()
            v.setSpacing(6)
            h = label(title, 9.5, color="#5b6070")
            h.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box = CoverBox(138, 6)
            cap = label("", 9, color="#5b6070")
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            v.addWidget(h)
            v.addWidget(box, 0, Qt.AlignmentFlag.AlignCenter)
            v.addWidget(cap)
            return v, box, cap

        v1, self.old_box, self.old_cap = cover_col("Было")
        v2, self.new_box, self.new_cap = cover_col("Станет")
        self.cover_chk = QCheckBox("Заменить обложку")
        self.cover_chk.setStyleSheet("font-size: 9pt;")
        self.cover_chk.toggled.connect(self.on_cover_toggle)
        v2.addWidget(self.cover_chk, 0, Qt.AlignmentFlag.AlignCenter)
        v1.addStretch(1)
        v2.addStretch(1)
        tl.addLayout(v1)
        arrow = label("→", 16, color="#5b6070")
        tl.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        tl.addLayout(v2)
        info = QVBoxLayout()
        info.setSpacing(4)
        self.t_title = label("", 15, True)
        self.t_title.setWordWrap(True)
        self.t_sub = label("", 9.5, color="#5b6070")
        self.t_sub.setWordWrap(True)
        info.addWidget(self.t_title)
        info.addWidget(self.t_sub)
        info.addSpacing(8)
        self.var_head = label("Другие варианты", 10.5, True)
        info.addWidget(self.var_head)
        self.var_box = QVBoxLayout()
        self.var_box.setSpacing(6)
        info.addLayout(self.var_box)
        info.addStretch(1)
        tl.addLayout(info, 1)
        right.addWidget(top)

        # таблица полей
        bot = Card(margins=(22, 14, 22, 14))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Поле", "Сейчас в файле", "Новое значение"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 150)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                   QAbstractItemView.EditTrigger.SelectedClicked |
                                   QAbstractItemView.EditTrigger.EditKeyPressed)
        self.table.setToolTip("Двойной щелчок по новому значению — исправить вручную")
        self.table.itemChanged.connect(self.on_edit)
        bot.lay.addWidget(self.table)
        right.addWidget(bot, 1)

        foot = Footer()
        self.skip_btn = QPushButton("Пропустить")
        self.skip_btn.clicked.connect(self.skip)
        self.manual_btn = QPushButton("Искать вручную")
        self.manual_btn.clicked.connect(self.manual)
        foot.lay.addWidget(self.skip_btn)
        foot.lay.addWidget(self.manual_btn)
        foot.lay.addStretch(1)
        self.conf_lbl = label("", 9.5, color="#5b6070")
        foot.lay.addWidget(self.conf_lbl)
        foot.lay.addSpacing(6)
        self.bulk_btn = QPushButton("Подтвердить все с 95%+")
        self.bulk_btn.clicked.connect(self.bulk)
        foot.lay.addWidget(self.bulk_btn)
        self.main_btn = QPushButton("Подтвердить и дальше →")
        self.main_btn.setObjectName("primary")
        self.main_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.main_btn.clicked.connect(self.main_action)
        foot.lay.addWidget(self.main_btn)
        root.addWidget(foot)

    # ---- список ----
    def reset(self):
        self.order = []
        self.rows = {}
        self.cur_idx = None
        self.list.clear()

    def sync(self):
        for t in self.mw.tracks:
            if t.state == "done" and not t.read_error and t.idx not in self.rows:
                it = QListWidgetItem()
                row = ReviewRow(t)
                it.setSizeHint(QSize(0, max(64, row.sizeHint().height())))
                self.list.addItem(it)
                self.list.setItemWidget(it, row)
                self.rows[t.idx] = row
                self.order.append(t.idx)
        if self.cur_idx is None and self.order:
            nxt = self.next_pending(-1)
            self.show_track(nxt if nxt is not None else self.order[0])
        self.update_counts()

    def refresh_rows(self):
        for idx, r in self.rows.items():
            r.set_current(idx == self.cur_idx)

    def next_pending(self, after_idx):
        pos = self.order.index(after_idx) if after_idx in self.order else -1
        seq = self.order[pos + 1:] + self.order[:pos + 1]
        for idx in seq:
            if self.mw.tracks[idx].review == "pending":
                return idx
        return None

    def on_row(self, r):
        if self._filling or r < 0 or r >= len(self.order):
            return
        self.show_track(self.order[r])

    def update_counts(self):
        tr = self.mw.tracks
        n = len(self.order)
        pos = self.order.index(self.cur_idx) + 1 if self.cur_idx in self.order else 0
        self.count_lbl.setText(f"Треки · {pos} из {n}")
        conf = sum(1 for i in self.order if tr[i].review == "confirmed")
        self.conf_lbl.setText(f"Подтверждено {conf} из {n}")
        pending = [i for i in self.order if tr[i].review == "pending"]
        bulk_n = sum(1 for i in pending if tr[i].best >= 0.95)
        self.bulk_btn.setEnabled(bulk_n > 0)
        self.bulk_btn.setText(f"Подтвердить все с 95%+ ({bulk_n})" if bulk_n else "Подтвердить все с 95%+")
        cur = tr[self.cur_idx] if self.cur_idx is not None else None
        actionable = [i for i in pending if tr[i].current is not None]
        if cur is not None and cur.review == "pending" and cur.current is not None:
            self.main_btn.setText("Подтвердить и дальше →")
            self.main_btn.setEnabled(True)
        elif actionable and any(i != self.cur_idx for i in actionable):
            self.main_btn.setText("Дальше →")
            self.main_btn.setEnabled(True)
        else:
            self.main_btn.setText(f"Записать в файлы ({conf}) →")
            self.main_btn.setEnabled(conf > 0)

    # ---- показ трека ----
    def show_track(self, idx):
        self.cur_idx = idx
        t = self.mw.tracks[idx]
        s = self.mw.settings
        self._filling = True
        if idx in self.order:
            self.list.setCurrentRow(self.order.index(idx))
        self._filling = False
        self.refresh_rows()

        self.old_box.set(t.cur_cover, "#c9ccd6")
        w, h = t.cur_cover_size
        self.old_cap.setText(f"{w}×{h}" if w else "нет обложки")

        c = t.current
        self.t_title.setText(c.title if c else t.name)
        if c:
            pct = round(c.score * 100)
            extra = " · выбрано вручную" if t.manual and t.sel == 0 else ""
            self.t_sub.setText(f"{t.fname} · совпадение {pct}%{extra}")
        else:
            self.t_sub.setText(f"{t.fname} · совпадений не найдено — попробуйте «Искать вручную»")

        # варианты
        while self.var_box.count():
            it = self.var_box.takeAt(0)
            lay = it.layout()
            if lay:
                while lay.count():
                    w_ = lay.takeAt(0).widget()
                    if w_:
                        w_.deleteLater()
            elif it.widget():
                it.widget().deleteLater()
        self.var_head.setVisible(bool(t.candidates))
        for i, cand in enumerate(t.candidates[:6]):
            row = QHBoxLayout()
            row.setSpacing(10)
            b = QPushButton(f"{SOURCE_SHORT[cand.source]} {round(cand.score * 100)}%")
            bg, fg = PILL["green"] if i == t.sel else PILL["gray"]
            b.setStyleSheet(f"QPushButton {{ background: {bg}; color: {fg}; border: none; border-radius: 10px;"
                            f" padding: 3px 10px; font-size: 9pt; font-weight: 600; }}"
                            f"QPushButton:hover {{ border: 1px solid #9ea3b0; }}")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"{', '.join(cand.artists)} — {cand.title}")
            b.clicked.connect(lambda _, i=i: self.select_variant(i))
            row.addWidget(b)
            row.addWidget(label(cand.album_label(), 10))
            row.addStretch(1)
            self.var_box.addLayout(row)

        self.fill_table(t)
        self.update_cover(t)
        self.skip_btn.setEnabled(True)
        self.update_counts()

    def fill_table(self, t):
        s = self.mw.settings
        self._filling = True
        self.table.setRowCount(0)
        vals = t.new_values(s) if t.current else {}
        for f in TEXT_FIELDS:
            if not s["fields"].get(f, True):
                continue
            r = self.table.rowCount()
            self.table.insertRow(r)
            a = QTableWidgetItem(FIELD_TABLE[f])
            a.setFlags(Qt.ItemFlag.ItemIsEnabled)
            a.setData(Qt.ItemDataRole.UserRole, f)
            cur = display_value(f, t.cur.get(f))
            b = QTableWidgetItem(cur or "—")
            b.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if not cur:
                b.setForeground(QColor("#8a8f9c"))
            new = vals.get(f, "")
            c = QTableWidgetItem(display_value(f, new) if new else "")
            if t.current:
                c.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsSelectable)
            else:
                c.setFlags(Qt.ItemFlag.ItemIsEnabled)
            changed = bool(new) and new != (t.cur.get(f) or "")
            if changed:
                fnt = c.font()
                fnt.setBold(True)
                c.setFont(fnt)
            elif not new:
                c.setText("—" if not t.current else "")
                c.setForeground(QColor("#8a8f9c"))
            if f in t.overrides:
                c.setToolTip("Исправлено вручную")
                c.setForeground(QColor(INDIGO))
            self.table.setItem(r, 0, a)
            self.table.setItem(r, 1, b)
            self.table.setItem(r, 2, c)
        self._filling = False

    def update_cover(self, t):
        s = self.mw.settings
        covers = t.covers(s)
        on_field = s["fields"].get("cover", True)
        self.cover_chk.blockSignals(True)
        self.cover_chk.setVisible(on_field and bool(covers))
        self.cover_chk.setChecked(t.cover_wanted(s))
        self.cover_chk.blockSignals(False)
        if not on_field:
            self.new_box.set(t.cur_cover)
            self.new_cap.setText("обложка не обновляется")
            return
        if not covers:
            self.new_box.set(t.cur_cover)
            self.new_cap.setText("обложка не найдена")
            return
        if not t.cover_wanted(s):
            self.new_box.set(t.cur_cover)
            self.new_cap.setText("без изменений")
            return
        url, size, src = covers[0]
        data = self.mw.cover_cache.get(url)
        if data:
            self._show_cover(data, src)
        else:
            self.new_box.set(None, "#e3e5eb")
            self.new_cap.setText("загружаю…")
            self.mw.fetch_cover(t.idx, covers)

    def _show_cover(self, data, src):
        img = QImage.fromData(data)
        self.new_box.set(img)
        self.new_cap.setText(f"{img.width()}×{img.height()} · {SOURCE_SHORT.get(src, src)}")

    def on_cover_loaded(self, idx, url, src, data):
        if idx != self.cur_idx:
            return
        t = self.mw.tracks[idx]
        if not t.cover_wanted(self.mw.settings):
            return
        if data:
            self._show_cover(data, src)
        else:
            self.new_box.set(None, "#e3e5eb")
            self.new_cap.setText("обложку не скачать")

    def on_cover_toggle(self, on):
        if self.cur_idx is None:
            return
        t = self.mw.tracks[self.cur_idx]
        t.cover_on = on
        self.update_cover(t)

    def on_edit(self, item):
        if self._filling or item.column() != 2 or self.cur_idx is None:
            return
        t = self.mw.tracks[self.cur_idx]
        f = self.table.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        t.overrides[f] = parse_value(f, item.text())
        self.fill_table(t)

    def select_variant(self, i):
        t = self.mw.tracks[self.cur_idx]
        t.sel = i
        t.overrides.clear()
        t.cover_on = None
        self.show_track(t.idx)

    # ---- действия ----
    def go_next(self):
        nxt = self.next_pending(self.cur_idx)
        if nxt is not None:
            self.show_track(nxt)
        else:
            self.refresh_rows()
            self.update_counts()

    def skip(self):
        if self.cur_idx is None:
            return
        self.mw.tracks[self.cur_idx].review = "skipped"
        self.go_next()

    def main_action(self):
        tr = self.mw.tracks
        cur = tr[self.cur_idx] if self.cur_idx is not None else None
        if cur is not None and cur.review == "pending" and cur.current is not None:
            cur.review = "confirmed"
            self.go_next()
            return
        actionable = [i for i in self.order if tr[i].review == "pending" and tr[i].current is not None
                      and i != self.cur_idx]
        if actionable:
            self.show_track(self.next_actionable())
        else:
            self.mw.start_write()

    def next_actionable(self):
        pos = self.order.index(self.cur_idx) if self.cur_idx in self.order else -1
        for idx in self.order[pos + 1:] + self.order[:pos + 1]:
            t = self.mw.tracks[idx]
            if t.review == "pending" and t.current is not None:
                return idx
        return None

    def bulk(self):
        tr = self.mw.tracks
        n = 0
        for i in self.order:
            t = tr[i]
            if t.review == "pending" and t.best >= 0.95 and t.sel == 0:
                t.review = "confirmed"
                n += 1
        if self.cur_idx is not None and tr[self.cur_idx].review != "pending":
            self.go_next()
        else:
            self.refresh_rows()
            self.update_counts()

    def manual(self):
        if self.cur_idx is None:
            return
        t = self.mw.tracks[self.cur_idx]
        dlg = ManualSearchDialog(self.mw, t)
        if dlg.exec() and dlg.chosen:
            c = dlg.chosen
            t.candidates = [c] + [x for x in t.candidates if x is not c]
            t.sel = 0
            t.manual = True
            t.overrides.clear()
            t.cover_on = None
            if t.review == "skipped":
                t.review = "pending"
            self.show_track(t.idx)


# --------------------------------------------------------------------------- #
#  Шаг 4 — запись
# --------------------------------------------------------------------------- #

class PickTracksDialog(QDialog):
    def __init__(self, parent, items):
        super().__init__(parent)
        self.setWindowTitle("Отменить для треков")
        self.resize(520, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.addWidget(label("Отметьте треки, для которых вернуть прежние теги и обложки:", 10))
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget { background: white; border: 1px solid #e3e5eb; border-radius: 10px; }"
                                "QListWidget::item { padding: 6px; }")
        for path, text in items:
            it = QListWidgetItem(text)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, path)
            self.list.addItem(it)
        lay.addWidget(self.list, 1)
        bb = QDialogButtonBox()
        ok = bb.addButton("Вернуть теги", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        bb.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def selected(self):
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out


class ResultRow(QWidget):
    def __init__(self, res):
        super().__init__()
        t = res["track"]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(12)
        box = CoverBox(40)
        img = None
        if res.get("cover"):
            img = QImage.fromData(res["cover"])
        box.set(img or t.thumb, color_for(t.path))
        lay.addWidget(box)
        tl = QVBoxLayout()
        tl.setSpacing(1)
        tl.addWidget(label(res.get("name") or t.name, 10.5, True))
        tl.addWidget(label(res.get("detail", ""), 9.5, color="#5b6070"))
        lay.addLayout(tl, 1)
        self.pill = Pill()
        lay.addWidget(self.pill)
        self.set_status(res["status"], res.get("error", ""))

    def set_status(self, st, err=""):
        m = {"updated": ("обновлён", "green"), "skipped": ("пропущен", "gray"), "same": ("без изменений", "light"),
             "error": ("ошибка", "red"), "restored": ("возвращён", "gray")}
        text, kind = m.get(st, (st, "gray"))
        self.pill.set(text, kind)
        self.pill.setToolTip(err)


class WritePage(QWidget):
    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        self.results = []
        self.rows = {}
        self.backup = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # прогресс
        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.setContentsMargins(32, 24, 32, 24)
        pc = Card(spacing=10)
        self.p_title = label("Записываем теги…", 14, True)
        self.p_sub = label("", 9.5, color="#5b6070")
        self.p_bar = QProgressBar()
        self.p_bar.setTextVisible(False)
        pc.lay.addWidget(self.p_title)
        pc.lay.addWidget(self.p_sub)
        pc.lay.addWidget(self.p_bar)
        pl.addWidget(pc)
        pl.addStretch(1)
        self.stack.addWidget(pw)

        # результат
        rw = QWidget()
        rl = QHBoxLayout(rw)
        rl.setContentsMargins(32, 24, 32, 24)
        rl.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(18)
        rl.addLayout(left, 53)
        sc = Card(margins=(20, 18, 20, 18))
        sh = QHBoxLayout()
        sh.setSpacing(16)
        self.ok_icon = QLabel("✓")
        self.ok_icon.setFixedSize(52, 52)
        self.ok_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sh.addWidget(self.ok_icon)
        sv = QVBoxLayout()
        sv.setSpacing(2)
        self.r_title = label("Метаданные записаны", 14, True)
        self.r_sub = label("", 9.5, color="#5b6070")
        sv.addWidget(self.r_title)
        sv.addWidget(self.r_sub)
        sh.addLayout(sv, 1)
        sc.lay.addLayout(sh)
        left.addWidget(sc)
        lc = Card(margins=(20, 18, 20, 10))
        lc.lay.addWidget(label("Что изменилось", 10.5, True))
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        lc.lay.addWidget(self.list, 1)
        left.addWidget(lc, 1)

        right = QVBoxLayout()
        right.setSpacing(18)
        rl.addLayout(right, 47)
        bc = Card(spacing=4)
        bc.lay.addWidget(label("Резервная копия", 10.5, True))
        bh = QHBoxLayout()
        bv = QVBoxLayout()
        bv.setSpacing(2)
        self.b_title = label("", 10.5, True)
        self.b_info = label("", 9.5, color="#5b6070")
        self.b_path = label("", 9.5, color="#5b6070")
        self.b_path.setWordWrap(True)
        self.b_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bv.addWidget(self.b_title)
        bv.addWidget(self.b_info)
        bv.addWidget(self.b_path)
        bh.addLayout(bv, 1)
        self.b_pill = Pill("создана", "green")
        bh.addWidget(self.b_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        bc.lay.addSpacing(6)
        bc.lay.addLayout(bh)
        right.addWidget(bc)

        self.undo_card = Card("accentCard", spacing=8)
        self.undo_card.lay.addWidget(label("Не понравился результат?", 10.5, True))
        self.undo_card.lay.addWidget(label("Вернём прежние теги и обложки. Аудио в файлах не затрагивается.", 9.5, color="#5b6070", wrap=True))
        uh = QHBoxLayout()
        self.undo_all = QPushButton("Отменить все изменения")
        self.undo_all.setObjectName("primary")
        self.undo_all.clicked.connect(self.restore_all)
        self.undo_some = QPushButton("Отменить для треков…")
        self.undo_some.clicked.connect(self.restore_some)
        uh.addWidget(self.undo_all)
        uh.addWidget(self.undo_some)
        uh.addStretch(1)
        self.undo_card.lay.addSpacing(4)
        self.undo_card.lay.addLayout(uh)
        right.addWidget(self.undo_card)

        cc = Card(spacing=12)
        cc.lay.addWidget(label("Автоматическая очистка", 10.5, True))
        self.keep_chk = QCheckBox()
        self.keep_chk.toggled.connect(lambda v: self.mw.settings.__setitem__("auto_clean", v))
        self.cov_chk = QCheckBox("Копировать также обложки")
        self.cov_chk.toggled.connect(lambda v: self.mw.settings.__setitem__("backup_covers", v))
        cc.lay.addWidget(self.keep_chk)
        cc.lay.addWidget(self.cov_chk)
        right.addWidget(cc)
        right.addStretch(1)
        self.stack.addWidget(rw)

        foot = Footer()
        self.all_btn = QPushButton("Все резервные копии")
        self.all_btn.clicked.connect(self.mw.show_backups)
        foot.lay.addWidget(self.all_btn)
        foot.lay.addStretch(1)
        self.done_btn = QPushButton("Готово")
        self.done_btn.setObjectName("primary")
        self.done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_btn.clicked.connect(self.mw.reset_to_start)
        foot.lay.addWidget(self.done_btn)
        root.addWidget(foot)

    def sync_settings(self):
        s = self.mw.settings
        for cb, v in ((self.keep_chk, s["auto_clean"]), (self.cov_chk, s["backup_covers"])):
            cb.blockSignals(True)
            cb.setChecked(v)
            cb.blockSignals(False)
        self.keep_chk.setText(f"Хранить копии {s['keep_days']} {plural(s['keep_days'], 'день', 'дня', 'дней')}")

    def begin(self, n):
        self.stack.setCurrentIndex(0)
        self.done_btn.setEnabled(False)
        self.all_btn.setEnabled(False)
        self.p_title.setText("Записываем теги…")
        self.p_bar.setMaximum(max(n, 1))
        self.p_bar.setValue(0)
        self.p_sub.setText(f"0 из {n}")

    def progress(self, i, n):
        self.p_bar.setValue(i)
        self.p_sub.setText(f"{i} из {n}")

    def show_result(self, data):
        self.results, self.backup = data
        self.done_btn.setEnabled(True)
        self.all_btn.setEnabled(True)
        self.sync_settings()
        upd = sum(1 for r in self.results if r["status"] == "updated")
        err = sum(1 for r in self.results if r["status"] == "error")
        same = sum(1 for r in self.results if r["status"] == "same")
        skipped = len(self.results) - upd - err - same
        total = len(self.results)
        if err and not upd:
            self.r_title.setText("Не удалось записать")
        elif upd:
            self.r_title.setText("Метаданные записаны")
        else:
            self.r_title.setText("Изменений нет")
        sub = f"Обновлено {upd} из {total} · пропущено {skipped} · ошибок {err}"
        if same:
            sub += f" · без изменений {same}"
        self.r_sub.setText(sub)
        okc = (PILL["green"] if not err else PILL["amber"])
        self.ok_icon.setText("✓" if not err else "!")
        self.ok_icon.setStyleSheet(f"background: {okc[0]}; color: {okc[1]}; border-radius: 26px; font-size: 20pt; font-weight: 600;")

        self.list.clear()
        self.rows = {}
        order = {"updated": 0, "error": 1, "same": 2, "skipped": 3}
        for r in sorted(self.results, key=lambda r: order.get(r["status"], 9)):
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 62))
            row = ResultRow(r)
            self.list.addItem(it)
            self.list.setItemWidget(it, row)
            self.rows[r["track"].path] = row

        b = self.backup
        if b:
            d = b.created
            self.b_title.setText(f"Копия от {d.strftime('%d.%m.%Y, %H:%M')}")
            what = "Теги и обложки" if b.has_covers() else "Теги"
            n = len(b.entries)
            self.b_info.setText(f"{what} {n} {plural(n, 'файла', 'файлов', 'файлов')} · {fmt_size(b.size())}")
            self.b_path.setText(b.path)
            self.b_pill.set("создана", "green")
            self.undo_card.setVisible(True)
            self.undo_all.setEnabled(True)
            self.undo_some.setEnabled(True)
        else:
            self.b_title.setText("Не понадобилась")
            self.b_info.setText("Файлы не изменялись")
            self.b_path.setText("")
            self.b_pill.set("—", "light")
            self.undo_card.setVisible(False)
        self.stack.setCurrentIndex(1)

    def restore_all(self):
        if not self.backup:
            return
        if QMessageBox.question(self, "Отменить изменения",
                                "Вернуть прежние теги и обложки во всех изменённых файлах?") != QMessageBox.StandardButton.Yes:
            return
        self._restore(None)

    def restore_some(self):
        if not self.backup:
            return
        items = []
        for e in self.backup.entries:
            if e.get("restored"):
                continue
            items.append((e["path"], os.path.relpath(e["path"], self.backup.m.get("folder") or os.path.dirname(e["path"]))))
        if not items:
            QMessageBox.information(self, "Отмена", "Все изменения уже отменены.")
            return
        dlg = PickTracksDialog(self, items)
        if dlg.exec():
            sel = dlg.selected()
            if sel:
                self._restore(set(sel))

    def _restore(self, paths):
        s = self.mw.settings
        self.undo_all.setEnabled(False)
        self.undo_some.setEnabled(False)
        w = Worker(lambda wk: self.backup.restore(paths, s["artist_sep"], s["id3_version"]))
        w.result.connect(lambda res: self.on_restored(res, paths))
        w.failed.connect(lambda e: QMessageBox.warning(self, "Ошибка", e))
        self.mw.run_worker(w)

    def on_restored(self, res, paths):
        ok, errors = res
        for e in self.backup.entries:
            if e.get("restored") and e["path"] in self.rows:
                self.rows[e["path"]].set_status("restored")
        if self.backup.all_restored():
            self.b_pill.set("восстановлена", "gray")
        else:
            self.undo_all.setEnabled(True)
            self.undo_some.setEnabled(True)
        if errors:
            QMessageBox.warning(self, "Не всё удалось вернуть", "\n".join(errors[:20]))


def do_write(worker, mw, tracks, folder):
    s = mw.settings
    sep, id3v = s["artist_sep"], s["id3_version"]
    todo = [t for t in tracks if t.review == "confirmed"]
    results = []
    backup = None
    for t in tracks:
        if t.review != "confirmed":
            detail = "Нет совпадений" if not t.matched and not t.manual else "Пропущен"
            if t.review == "pending" and t.matched:
                detail = "Не проверен"
            results.append({"track": t, "status": "skipped", "detail": detail})
    for i, t in enumerate(todo):
        res = {"track": t, "status": "updated", "detail": "", "name": ""}
        try:
            changes = t.changes(s)
            cover_new = None
            if t.cover_wanted(s):
                for url, _size, _src in t.covers(s):
                    data = mw.cover_cache.get(url)
                    if not data:
                        try:
                            data = mw.net.content(url)
                            mw.cover_cache[url] = data
                        except Exception:
                            data = None
                    if data:
                        try:
                            cd, mime, w, h = prepare_cover(data, s["cover_max"])
                            cover_new = {"data": cd, "mime": mime, "type": 3, "desc": "Cover"}
                            break
                        except Exception:
                            continue
            if not changes and cover_new is None:
                res["status"] = "same"
                res["detail"] = "Теги уже совпадают"
                results.append(res)
                worker.progress.emit(i + 1, len(todo))
                continue
            # прежние значения — прямо из файла, в момент записи
            now = read_tags(t.path, sep)
            old = {f: now.get(f) for f in changes}
            old_pics = None
            if cover_new is not None and s["backup_covers"]:
                old_pics = read_pictures(t.path)
            if backup is None:
                backup = mw.backups.create(folder)
            entry = backup.add(t.path, old, changes, cover_new is not None, old_pics)
            try:
                write_tags(t.path, changes, [cover_new] if cover_new else None, sep, id3v)
            except Exception:
                entry["failed"] = True
                backup.save()
                raise
            names = []
            if cover_new is not None:
                names.append(FIELD_WORD["cover"])
                res["cover"] = cover_new["data"]
            names += [FIELD_WORD[f] for f in TEXT_FIELDS if f in changes]
            d = ", ".join(names)
            res["detail"] = d[:1].upper() + d[1:]
            res["name"] = changes.get("title") or t.name
            t.cur.update(changes)
        except Exception as e:
            traceback.print_exc()
            res["status"] = "error"
            res["error"] = short_err(e)
            res["detail"] = f"Ошибка: {short_err(e)}"
        results.append(res)
        worker.progress.emit(i + 1, len(todo))
    return results, backup


# --------------------------------------------------------------------------- #
#  Резервные копии — экран
# --------------------------------------------------------------------------- #

class ChangesDialog(QDialog):
    def __init__(self, parent, b):
        super().__init__(parent)
        self.setWindowTitle(f"Что изменилось — {b.created.strftime('%d.%m.%Y, %H:%M')}")
        self.resize(900, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.addWidget(label(f"Папка: {b.m.get('folder', '')}", 9.5, color="#5b6070"))
        tbl = QTableWidget(0, 4)
        tbl.setHorizontalHeaderLabels(["Файл", "Поле", "Было", "Стало"])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setStyleSheet("QTableWidget { background: white; border: 1px solid #e3e5eb; border-radius: 10px; }")
        hh = tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        root = b.m.get("folder") or ""
        for e in b.entries:
            fname = os.path.relpath(e["path"], root) if root else os.path.basename(e["path"])
            if e.get("restored"):
                fname += "  (возвращён)"
            rows = [(FIELD_TABLE[f], display_value(f, e["old"].get(f)) or "—", display_value(f, v)) for f, v in e["new"].items()]
            if e.get("cover_changed"):
                rows.insert(0, ("Обложка", "сохранена в копии" if e.get("pictures") is not None else "не копировалась", "новая"))
            for i, (fl, old, new) in enumerate(rows):
                r = tbl.rowCount()
                tbl.insertRow(r)
                tbl.setItem(r, 0, QTableWidgetItem(fname if i == 0 else ""))
                tbl.setItem(r, 1, QTableWidgetItem(fl))
                tbl.setItem(r, 2, QTableWidgetItem(old))
                tbl.setItem(r, 3, QTableWidgetItem(new))
        lay.addWidget(tbl, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        lay.addWidget(bb)


class StorageDialog(QDialog):
    def __init__(self, mw):
        super().__init__(mw)
        self.mw = mw
        s = mw.settings
        self.setWindowTitle("Настройки хранения")
        self.resize(560, 260)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.auto = QCheckBox("Удалять старые копии автоматически")
        self.auto.setChecked(s["auto_clean"])
        self.days = QSpinBox()
        self.days.setRange(1, 3650)
        self.days.setSuffix(" дн.")
        self.days.setValue(int(s["keep_days"]))
        self.covers = QCheckBox("Копировать также обложки")
        self.covers.setChecked(s["backup_covers"])
        prow = QHBoxLayout()
        self.path = QLineEdit(s.backup_root())
        pb = QPushButton("Изменить…")
        pb.clicked.connect(self.pick)
        prow.addWidget(self.path, 1)
        prow.addWidget(pb)
        form.addRow("", self.auto)
        form.addRow("Хранить копии", self.days)
        form.addRow("", self.covers)
        form.addRow("Папка копий", prow)
        lay.addLayout(form)
        lay.addStretch(1)
        bb = QDialogButtonBox()
        ok = bb.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        bb.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def pick(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для резервных копий", self.path.text())
        if d:
            self.path.setText(os.path.normpath(d))

    def save(self):
        s = self.mw.settings
        s.data["auto_clean"] = self.auto.isChecked()
        s.data["keep_days"] = self.days.value()
        s.data["backup_covers"] = self.covers.isChecked()
        p = self.path.text().strip()
        default = os.path.join(app_dir(), "backups")
        s.data["backup_dir"] = "" if os.path.normcase(os.path.normpath(p)) == os.path.normcase(default) else p
        s.save()
        self.accept()


class BackupsPage(QWidget):
    def __init__(self, mw):
        super().__init__()
        self.mw = mw
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QVBoxLayout()
        body.setContentsMargins(32, 22, 32, 24)
        body.setSpacing(16)
        root.addLayout(body, 1)
        head = QHBoxLayout()
        back = QPushButton("←")
        back.setFixedWidth(44)
        back.setToolTip("Назад")
        back.clicked.connect(self.mw.back_from_backups)
        head.addWidget(back, 0, Qt.AlignmentFlag.AlignTop)
        head.addSpacing(6)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        hv.addWidget(label("Резервные копии", 14, True))
        hv.addWidget(label("Каждая запись создаёт копию прежних тегов и обложек", 9.5, color="#5b6070"))
        head.addLayout(hv, 1)
        ob = QPushButton("Открыть папку копий")
        ob.clicked.connect(lambda: open_path(self.mw.settings.backup_root()))
        head.addWidget(ob, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(head)
        self.card = Card(margins=(22, 8, 22, 8), spacing=0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.inner = QWidget()
        self.vl = QVBoxLayout(self.inner)
        self.vl.setContentsMargins(0, 0, 0, 0)
        self.vl.setSpacing(0)
        self.scroll.setWidget(self.inner)
        self.inner.setStyleSheet("background: transparent;")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.card.lay.addWidget(self.scroll)
        body.addWidget(self.card, 1)
        foot = Footer()
        self.foot_lbl = label("", 9.5, color="#5b6070")
        foot.lay.addWidget(self.foot_lbl)
        foot.lay.addStretch(1)
        sb = QPushButton("Настройки хранения")
        sb.clicked.connect(self.storage)
        foot.lay.addWidget(sb)
        root.addWidget(foot)

    def storage(self):
        if StorageDialog(self.mw).exec():
            self.mw.backups.cleanup()
            self.reload()
            self.mw.write_page.sync_settings()

    def reload(self):
        while self.vl.count():
            it = self.vl.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        s = self.mw.settings
        days = s["keep_days"]
        if s["auto_clean"]:
            self.foot_lbl.setText(f"Копии старше {days} {plural(days, 'дня', 'дней', 'дней')} удаляются автоматически")
        else:
            self.foot_lbl.setText("Автоудаление выключено — копии хранятся, пока вы их не удалите")
        lst = self.mw.backups.list()
        if not lst:
            e = label("Резервных копий пока нет. Они появятся после первой записи тегов.", 10, color="#5b6070")
            e.setContentsMargins(0, 18, 0, 18)
            self.vl.addWidget(e)
        for i, b in enumerate(lst):
            self.vl.addWidget(self._row(b, i == 0))
        self.vl.addStretch(1)

    def _row(self, b, latest):
        w = QWidget()
        w.setObjectName("brow")
        w.setStyleSheet("#brow { border-bottom: 1px solid #eceef2; }")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 14, 0, 14)
        h.setSpacing(12)
        v = QVBoxLayout()
        v.setSpacing(2)
        v.addWidget(label(b.created.strftime("%d.%m.%Y, %H:%M"), 10.5, True))
        n = len(b.entries)
        v.addWidget(label(f"{b.folder_name} · {tracks_word(n)} · {fmt_size(b.size())}", 9.5, color="#5b6070"))
        h.addLayout(v, 1)
        left = self.mw.backups.days_left(b)
        if b.all_restored():
            p = Pill("возвращена", "light")
        elif self.mw.settings["auto_clean"] and left <= 3:
            p = Pill("истекает сегодня" if left <= 0 else
                     f"истекает через {left} {plural(left, 'день', 'дня', 'дней')}", "amber")
        elif latest:
            p = Pill("актуальная", "green")
        else:
            p = Pill("можно вернуть", "gray")
        h.addWidget(p)
        h.addSpacing(4)
        c = QPushButton("Что изменилось")
        c.clicked.connect(lambda: ChangesDialog(self, b).exec())
        r = QPushButton("Вернуть теги")
        r.clicked.connect(lambda: self.restore(b))
        h.addWidget(c)
        h.addWidget(r)
        return w

    def restore(self, b):
        n = len(b.entries)
        if QMessageBox.question(self, "Вернуть теги",
                                f"Вернуть теги и обложки, какими они были до записи "
                                f"{b.created.strftime('%d.%m.%Y, %H:%M')}?\n\nФайлов: {n}. Аудио не затрагивается."
                                ) != QMessageBox.StandardButton.Yes:
            return
        s = self.mw.settings
        w = Worker(lambda wk: b.restore(None, s["artist_sep"], s["id3_version"]))

        def done(res):
            ok, errors = res
            msg = f"Возвращено файлов: {ok}"
            if errors:
                msg += "\n\nНе удалось:\n" + "\n".join(errors[:20])
            QMessageBox.information(self, "Готово", msg)
            self.reload()

        w.result.connect(done)
        w.failed.connect(lambda e: QMessageBox.warning(self, "Ошибка", e))
        self.mw.run_worker(w)


# --------------------------------------------------------------------------- #
#  Настройки
# --------------------------------------------------------------------------- #

class SettingsDialog(QDialog):
    def __init__(self, mw):
        super().__init__(mw)
        self.mw = mw
        s = mw.settings
        self.setWindowTitle("Настройки")
        self.resize(620, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)

        def section(t):
            l = label(t, 10.5, True)
            l.setContentsMargins(0, 8, 0, 0)
            lay.addWidget(l)

        section("Spotify")
        hint = label('Client ID и Secret бесплатного приложения: <a href="https://developer.spotify.com/dashboard">'
                     'developer.spotify.com/dashboard</a> → Create app.', 9, color="#5b6070", wrap=True)
        hint.setOpenExternalLinks(True)
        lay.addWidget(hint)
        f1 = QFormLayout()
        self.sp_id = QLineEdit(s["spotify_id"])
        self.sp_secret = QLineEdit(s["spotify_secret"])
        self.sp_secret.setEchoMode(QLineEdit.EchoMode.Password)
        f1.addRow("Client ID", self.sp_id)
        f1.addRow("Client Secret", self.sp_secret)
        lay.addLayout(f1)

        section("Яндекс Музыка")
        lay.addWidget(label("Поиск обычно работает и без токена. Если Яндекс отвечает ошибкой — вставьте OAuth-токен.",
                            9, color="#5b6070", wrap=True))
        f2 = QFormLayout()
        self.ya = QLineEdit(s["yandex_token"])
        self.ya.setEchoMode(QLineEdit.EchoMode.Password)
        f2.addRow("Токен", self.ya)
        lay.addLayout(f2)

        section("Прочее")
        f3 = QFormLayout()
        f3.setVerticalSpacing(10)
        self.country = QLineEdit(s["apple_country"])
        self.country.setMaxLength(2)
        self.country.setFixedWidth(70)
        self.proxy = QLineEdit(s["proxy"])
        self.proxy.setPlaceholderText("http://127.0.0.1:8080 или socks5://127.0.0.1:1080")
        self.cover = QSpinBox()
        self.cover.setRange(0, 5000)
        self.cover.setSingleStep(100)
        self.cover.setSuffix(" px")
        self.cover.setSpecialValueText("без ограничения")
        self.cover.setValue(int(s["cover_max"]))
        self.sep = QComboBox()
        self.sep.setEditable(True)
        for v in ["; ", ", ", " / ", " & "]:
            self.sep.addItem(v)
        self.sep.setCurrentText(s["artist_sep"])
        self.id3 = QComboBox()
        self.id3.addItem("ID3v2.3 — лучше видно в проводнике Windows", 3)
        self.id3.addItem("ID3v2.4", 4)
        self.id3.setCurrentIndex(0 if s["id3_version"] == 3 else 1)
        f3.addRow("Страна Apple Music", self.country)
        f3.addRow("Прокси", self.proxy)
        f3.addRow("Обложка не больше", self.cover)
        f3.addRow("Разделитель исполнителей", self.sep)
        f3.addRow("Версия тегов MP3", self.id3)
        lay.addLayout(f3)
        lay.addStretch(1)
        bb = QDialogButtonBox()
        ok = bb.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        bb.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def save(self):
        s = self.mw.settings
        s.data.update({
            "spotify_id": self.sp_id.text().strip(),
            "spotify_secret": self.sp_secret.text().strip(),
            "yandex_token": self.ya.text().strip(),
            "apple_country": (self.country.text().strip() or "US").upper(),
            "proxy": self.proxy.text().strip(),
            "cover_max": self.cover.value(),
            "artist_sep": self.sep.currentText() or "; ",
            "id3_version": self.id3.currentData(),
        })
        s.save()
        self.accept()


# --------------------------------------------------------------------------- #
#  Главное окно
# --------------------------------------------------------------------------- #

class MainWindow(QMainWindow):
    cover_sig = pyqtSignal(int, str, str, object)

    def __init__(self):
        super().__init__()
        self.settings = Settings()
        self.net = Net(self.settings)
        self.backups = BackupStore(self.settings)
        self.cover_cache = {}
        self._cover_busy = set()
        self._workers = set()
        self.tracks = []
        self.folder = ""
        self.engine = None
        self.active_sources = []
        self.step = 0
        self.written = False
        self.prev_step = 0

        self.setWindowTitle(APP_NAME)
        self.resize(1200, 780)
        self.setMinimumSize(1000, 640)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.stepbar = StepBar()
        self.stepbar.clicked.connect(self.on_step_click)
        bk = QPushButton("Резервные копии")
        bk.setObjectName("link")
        bk.setCursor(Qt.CursorShape.PointingHandCursor)
        bk.clicked.connect(self.show_backups)
        gear = QToolButton()
        gear.setObjectName("icon")
        gear.setText("⚙")
        gear.setToolTip("Настройки")
        gear.setCursor(Qt.CursorShape.PointingHandCursor)
        gear.clicked.connect(self.open_settings)
        self.stepbar.extra.addWidget(bk)
        self.stepbar.extra.addWidget(gear)
        lay.addWidget(self.stepbar)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.folder_page = FolderPage(self)
        self.search_page = SearchPage(self)
        self.review_page = ReviewPage(self)
        self.write_page = WritePage(self)
        self.backups_page = BackupsPage(self)
        for p in (self.folder_page, self.search_page, self.review_page, self.write_page, self.backups_page):
            self.stack.addWidget(p)

        self.cover_sig.connect(self.on_cover)
        self.backups.cleanup()
        last = self.settings["last_folder"]
        if last and os.path.isdir(last):
            self.folder_page.set_folder(last)
        self.goto(0)

    # ---- служебное ----
    def make_source(self, key):
        return SOURCE_CLASSES[key](self.net, self.settings)

    def run_worker(self, w):
        self._workers.add(w)
        w.finished.connect(lambda: self._workers.discard(w))
        w.start()

    def open_settings(self):
        if SettingsDialog(self).exec():
            self.folder_page.refresh_sources()

    # ---- навигация ----
    def goto(self, step):
        self.step = step
        self.stepbar.setVisible(True)
        if step == 0:
            self.stack.setCurrentWidget(self.folder_page)
        elif step == 1:
            self.search_page.refresh()
            self.stack.setCurrentWidget(self.search_page)
        elif step == 2:
            self.review_page.sync()
            self.stack.setCurrentWidget(self.review_page)
        elif step == 3:
            self.stack.setCurrentWidget(self.write_page)
        states = []
        for i in range(4):
            if self.written:
                states.append("done")
            elif i == step:
                states.append("active")
            elif i < step:
                states.append("done")
            else:
                states.append("todo")
        self.stepbar.set_states(states)

    def on_step_click(self, i):
        if i == self.step:
            return
        if i == 0:
            if self.written:
                self.reset_to_start()
                return
            if self.engine and any(t.review == "confirmed" for t in self.tracks):
                if QMessageBox.question(self, "Начать заново",
                                        "Подтверждённые треки ещё не записаны. Вернуться к выбору папки и сбросить их?"
                                        ) != QMessageBox.StandardButton.Yes:
                    return
            self.stop_search()
            self.goto(0)
        elif i == 1 and self.engine and not self.written:
            self.goto(1)
        elif i == 2 and not self.written and any(t.state == "done" for t in self.tracks):
            self.goto(2)
        elif i == 3:
            if self.written:
                self.goto(3)
            elif any(t.review == "confirmed" for t in self.tracks):
                self.start_write()

    def show_backups(self):
        self.prev_step = self.step
        self.backups_page.reload()
        self.stepbar.setVisible(False)
        self.stack.setCurrentWidget(self.backups_page)

    def back_from_backups(self):
        self.goto(self.prev_step)

    def reset_to_start(self):
        self.stop_search()
        self.written = False
        self.tracks = []
        self.review_page.reset()
        if self.folder_page.folder:
            self.folder_page.set_folder(self.folder_page.folder)  # перечитать теги
        self.goto(0)

    # ---- поиск ----
    def start_search(self, folder, tracks, sources):
        self.stop_search()
        self.folder = folder
        self.tracks = tracks
        self.written = False
        for t in tracks:
            t.results, t.errors, t.running = {}, {}, set()
            t.state = "done" if t.read_error else "queued"
            t.candidates, t.sel, t.overrides, t.cover_on, t.review, t.manual = [], 0, {}, None, "pending", False
        self.active_sources = sources
        self.review_page.reset()
        work = [t for t in tracks if not t.read_error]
        self.engine = SearchEngine([self.make_source(k) for k in sources], work)
        self.engine.started_sig.connect(self.on_src_started)
        self.engine.done_sig.connect(self.on_src_done)
        self.search_page.setup(tracks, sources)
        self.goto(1)
        self.engine.start()

    def stop_search(self):
        if self.engine:
            self.engine.stop()
            try:
                self.engine.started_sig.disconnect()
                self.engine.done_sig.disconnect()
            except TypeError:
                pass
        self.engine = None

    def on_src_started(self, idx, key):
        t = self.tracks[idx]
        if t.state == "queued":
            t.state = "running"
        t.running.add(key)
        self.search_page.update_track(idx)

    def on_src_done(self, idx, key, res, err):
        t = self.tracks[idx]
        t.running.discard(key)
        t.results[key] = res
        if err:
            t.errors[key] = err
        if t.state == "queued":
            t.state = "running"
        if all(k in t.results for k in self.active_sources):
            t.finalize()
            if self.step == 2:
                self.review_page.sync()
        self.search_page.update_track(idx)
        self.search_page.refresh()

    # ---- обложки ----
    def fetch_cover(self, idx, covers):
        key = (idx, covers[0][0])
        if key in self._cover_busy:
            return
        self._cover_busy.add(key)

        def run():
            got = (covers[0][0], covers[0][2], None)
            for url, _sz, src in covers:
                data = self.cover_cache.get(url)
                if not data:
                    try:
                        data = self.net.content(url)
                        if image_dims(data) == (0, 0):
                            data = None
                    except Exception:
                        data = None
                if data:
                    self.cover_cache[url] = data
                    got = (url, src, data)
                    break
            self._cover_busy.discard(key)
            self.cover_sig.emit(idx, got[0], got[1], got[2])

        threading.Thread(target=run, daemon=True).start()

    def on_cover(self, idx, url, src, data):
        self.review_page.on_cover_loaded(idx, url, src, data)

    # ---- запись ----
    def start_write(self):
        conf = [t for t in self.tracks if t.review == "confirmed"]
        if not conf:
            QMessageBox.information(self, APP_NAME, "Нет подтверждённых треков.")
            return
        left = sum(1 for t in self.tracks if t.state != "done")
        if left:
            if QMessageBox.question(self, "Поиск ещё идёт",
                                    f"Поиск не закончен: осталось {tracks_word(left)}.\n"
                                    f"Записать подтверждённые ({len(conf)}) сейчас? Остальные будут пропущены."
                                    ) != QMessageBox.StandardButton.Yes:
                return
        else:
            if QMessageBox.question(self, "Запись в файлы",
                                    f"Записать теги в {len(conf)} {plural(len(conf), 'файл', 'файла', 'файлов')}?\n"
                                    "Перед записью будет создана резервная копия."
                                    ) != QMessageBox.StandardButton.Yes:
                return
        self.stop_search()
        done_tracks = [t for t in self.tracks if t.state == "done" and not t.read_error]
        self.write_page.begin(len(conf))
        self.goto(3)
        w = Worker(do_write, self, done_tracks, self.folder)
        w.progress.connect(self.write_page.progress)
        w.result.connect(self.on_written)
        w.failed.connect(lambda e: QMessageBox.critical(self, "Ошибка записи", e))
        self.run_worker(w)

    def on_written(self, data):
        self.written = True
        self.write_page.show_result(data)
        self.goto(3)

    def closeEvent(self, e):
        self.stop_search()
        self.settings.save()
        super().closeEvent(e)


def setup_app(app):
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    f = QFont()
    f.setFamilies(["Inter", "Segoe UI", "Segoe UI Variable", "Arial"])
    f.setPointSizeF(10)
    app.setFont(f)
    app.setStyleSheet(QSS.replace("%CHECK%", make_check_icon()))


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MusicTagger.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    setup_app(app)
    w = MainWindow()
    w.show()
    code = app.exec()
    os._exit(code)  # не ждём сетевые потоки, которые ещё досыпают таймауты


if __name__ == "__main__":
    main()
