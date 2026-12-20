#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import io
import json
import threading
import time
import traceback
import uuid
import sys
import hmac
import hashlib
import secrets
from dataclasses import asdict
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

# Make config dir default for docker
os.environ.setdefault("CONFIG_DIR", os.environ.get("CONFIG_DIR", "/config"))

# Allow running both as `python -m uvicorn webapp.server:app` from repo root
# and from inside Docker where /app contains tagger_core.py.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tagger_core as core

MUSIC_ROOT = os.path.realpath(os.environ.get("MUSIC_ROOT", "/music"))
CONFIG_DIR = os.environ.get("CONFIG_DIR", "/config")
os.makedirs(CONFIG_DIR, exist_ok=True)

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
AUTH_SECRET = os.environ.get("APP_AUTH_SECRET") or secrets.token_hex(32)
AUTH_COOKIE = "mt_auth"
_AUTH_TOKEN = hmac.new(AUTH_SECRET.encode(), b"music-tagger-ok", hashlib.sha256).hexdigest()

app = FastAPI(title="Music Tagger")

settings = core.Settings()
net = core.Net(settings)
# Yandex can be blocked in some countries; keep its own proxy so other sources
# are not slowed down. Empty value falls back to the general proxy in Net.
yandex_net = core.Net(settings, proxy_key="yandex_proxy")
backups = core.BackupStore(settings)

# ---- state ----
lock = threading.RLock()
cover_lock = threading.Lock()
state = {
    "folder": "",
    "tracks": [],          # list[core.Track]
    "active_sources": [],
    "job": None,           # dict
    "events": [],          # list of dicts for SSE
    "event_id": 0,
    "cover_cache": {},     # url -> bytes
    "cover_fetching": set(),
}
# keep reference for do_write compatibility
state["cover_cache_ref"] = state["cover_cache"]


def emit(event, data):
    with lock:
        state["event_id"] += 1
        item = {"id": state["event_id"], "event": event, "data": data}
        state["events"].append(item)
        # keep bounded
        if len(state["events"]) > 5000:
            state["events"] = state["events"][-2000:]
    return item


def reset_events():
    # Keep event_id monotonic: connected SSE clients track the last id they saw.
    # Resetting it to 0 made every event after a re-scan invisible to them.
    with lock:
        state["events"] = []


def safe_music_path(rel: str) -> str:
    # rel is path relative to MUSIC_ROOT or absolute under it
    if not rel:
        return MUSIC_ROOT
    p = rel
    if not os.path.isabs(p):
        p = os.path.join(MUSIC_ROOT, p)
    p = os.path.realpath(p)
    if p != MUSIC_ROOT and not p.startswith(MUSIC_ROOT + os.sep):
        raise HTTPException(400, "Шлях поза бібліотекою музики")
    return p


def rel_music_path(abs_path: str) -> str:
    ap = os.path.realpath(abs_path)
    if ap == MUSIC_ROOT:
        return ""
    if ap.startswith(MUSIC_ROOT + os.sep):
        return ap[len(MUSIC_ROOT) + 1 :]
    return ap


def track_to_dict(t: core.Track):
    cand = t.current
    prop = {}
    covers = []
    try:
        prop, _ = t.proposal(settings["artist_sep"]) if cand else ({}, [])
        covers = t.covers(settings) if cand else []
    except Exception:
        prop, covers = {}, []
    # candidates summary
    cands = []
    for i, c in enumerate(t.candidates[:8]):
        cands.append({
            "i": i,
            "source": c.source,
            "source_name": core.SOURCE_SHORT.get(c.source, c.source),
            "title": c.title,
            "artists": c.artists,
            "album": c.album,
            "album_label": c.album_label(),
            "date": c.date,
            "genre": c.genre,
            "track_no": c.track_no,
            "track_total": c.track_total,
            "isrc": c.isrc,
            "cover_url": c.cover_url,
            "cover_size": c.cover_size,
            "duration": c.duration,
            "score": c.score,
        })
    # per-source status
    src_status = {}
    for k in PILL_ORDER:
        if k in (state.get("active_sources") or []) or k in t.results or k in t.errors or k in t.running:
            text, kind = t.source_state(k)
            src_status[k] = {
                "text": text, "kind": kind, "short": core.SOURCE_SHORT.get(k, k),
                "error": t.errors.get(k, ""),
            }
    return {
        "idx": t.idx,
        "path": t.path,
        "rel": rel_music_path(t.path),
        "fname": t.fname,
        "kind": t.kind,
        "name": t.name,
        "artist": t.artist,
        "cur": t.cur,
        "cur_display": {f: core.display_value(f, t.cur.get(f)) for f in core.TEXT_FIELDS},
        "duration": t.duration,
        "has_cover": bool(t.cover_data),
        "cover_size": list(t.cur_cover_size),
        "read_error": t.read_error,
        "query": {"artist": t.query.artist, "title": t.query.title, "free": t.query.free},
        "state": t.state,
        "running": list(t.running),
        "errors": t.errors,
        "best": t.best,
        "matched": t.matched,
        "review": t.review,
        "manual": t.manual,
        "sel": t.sel,
        "overrides": t.overrides,
        "cover_on": t.cover_on,
        "cover_sel": t.cover_sel,
        "proposal": prop,
        "proposal_display": {f: core.display_value(f, prop.get(f, "")) for f in core.TEXT_FIELDS},
        "covers": [{"url": u, "size": sz, "source": src, "source_name": core.SOURCE_SHORT.get(src, src)} for u, sz, src in covers],
        "candidates": cands,
        "source_status": src_status,
        "changes": t.changes(settings) if cand else {},
        "cover_wanted": t.cover_wanted(settings) if cand else False,
    }


PILL_ORDER = core.PILL_ORDER


def get_track(idx: int) -> core.Track:
    with lock:
        tracks = state["tracks"]
        if idx < 0 or idx >= len(tracks):
            raise HTTPException(404, "Трек не знайдено")
        return tracks[idx]


def job_snapshot():
    j = state.get("job")
    if not j:
        return None
    return {k: v for k, v in j.items() if k not in ("thread", "runner")}


# ---- browse / scan ----
@app.get("/api/health")
def health():
    return {"ok": True, "music_root": MUSIC_ROOT}


@app.get("/api/browse")
def browse(path: str = ""):
    abs_path = safe_music_path(path)
    if not os.path.isdir(abs_path):
        raise HTTPException(400, "Це не папка")
    items = []
    try:
        with os.scandir(abs_path) as it:
            for e in it:
                if e.name.startswith('.'):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        items.append({"name": e.name, "type": "dir", "rel": rel_music_path(e.path)})
                except OSError:
                    pass
    except OSError as e:
        raise HTTPException(400, str(e))
    items.sort(key=lambda x: x["name"].lower())
    parent = None
    if abs_path != MUSIC_ROOT:
        parent = rel_music_path(os.path.dirname(abs_path))
    # also count audio files in this dir (non-recursive) as hint
    audio_here = 0
    try:
        for fn in os.listdir(abs_path):
            if os.path.splitext(fn)[1].lower() in core.AUDIO_EXT:
                audio_here += 1
    except OSError:
        pass
    return {"root": MUSIC_ROOT, "path": rel_music_path(abs_path), "parent": parent, "items": items, "audio_here": audio_here}


@app.post("/api/scan")
def scan(payload: dict):
    folder = safe_music_path(payload.get("path", ""))
    if not os.path.isdir(folder):
        raise HTTPException(400, "Папку не знайдено")
    # stop previous job
    stop_job()
    reset_events()
    tracks = []
    files = []
    for dp, dns, fns in os.walk(folder):
        dns[:] = sorted(d for d in dns if not d.startswith('.'))
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in core.AUDIO_EXT:
                files.append(os.path.join(dp, fn))
    files.sort(key=lambda p: p.lower())
    for i, p in enumerate(files):
        t = core.Track(i, p, folder)
        t.load(settings["artist_sep"])
        tracks.append(t)
    with lock:
        state["folder"] = folder
        state["tracks"] = tracks
        state["active_sources"] = []
        state["job"] = None
        state["cover_cache"].clear()
        state["cover_fetching"].clear()
    settings["last_folder"] = rel_music_path(folder)
    return {"folder": rel_music_path(folder), "count": len(tracks), "tracks": [track_to_dict(t) for t in tracks]}


@app.get("/api/tracks")
def list_tracks():
    with lock:
        return {"folder": rel_music_path(state["folder"]), "tracks": [track_to_dict(t) for t in state["tracks"]], "job": job_snapshot()}


@app.get("/api/tracks/{idx}")
def get_track_api(idx: int):
    t = get_track(idx)
    return track_to_dict(t)


@app.get("/api/tracks/{idx}/cover")
def track_cover(idx: int):
    t = get_track(idx)
    if not t.cover_data:
        raise HTTPException(404, "Обложку не знайдено")
    return Response(content=t.cover_data, media_type=t.cover_mime or "image/jpeg",
                    headers={"Cache-Control": "no-store"})


# ---- settings ----
def settings_public():
    # don't expose secrets fully? local network, but still avoid dumping in list; return masked flags
    s = settings.data.copy()
    s["spotify_configured"] = bool(settings["spotify_id"].strip() and settings["spotify_secret"].strip())
    s["yandex_configured"] = bool(settings["yandex_token"].strip())
    s["discogs_configured"] = bool((settings.data.get("discogs_token") or "").strip())
    return s


@app.get("/api/settings")
def get_settings():
    return settings_public()


@app.get("/api/proxy_status")
def proxy_status():
    return {"general": net.proxy_status(), "yandex": yandex_net.proxy_status()}


@app.post("/api/settings")
def update_settings(payload: dict):
    allowed = {"sources", "fields", "spotify_id", "spotify_secret", "yandex_token", "apple_country",
               "discogs_token", "proxy", "yandex_proxy", "cover_max", "artist_sep", "id3_version", "keep_days",
               "auto_clean", "backup_covers", "backup_dir"}
    for k, v in payload.items():
        if k in ("sources", "fields") and isinstance(v, dict):
            settings.data.setdefault(k, {}).update({kk: bool(vv) for kk, vv in v.items()})
        elif k in allowed:
            settings.data[k] = v
    # normalize
    settings.data["apple_country"] = (str(settings.data.get("apple_country") or "US").strip() or "US").upper()
    settings.data["artist_sep"] = str(settings.data.get("artist_sep") or "; ")
    try:
        settings.data["cover_max"] = int(settings.data.get("cover_max") or 0)
    except Exception:
        settings.data["cover_max"] = 1200
    try:
        settings.data["keep_days"] = int(settings.data.get("keep_days") or 30)
    except Exception:
        settings.data["keep_days"] = 30
    settings.data["id3_version"] = 4 if str(settings.data.get("id3_version")) == "4" or settings.data.get("id3_version") == 4 else 3
    settings.save()
    return settings_public()


@app.get("/api/sources")
def get_sources():
    out = []
    for k, name, _ in core.SOURCES:
        src = core.SOURCE_CLASSES[k](source_net(k), settings)
        out.append({"key": k, "name": name, "available": src.available(), "reason": src.unavailable_reason()})
    return {"sources": out, "fields": core.FIELDS}


# ---- search job ----
def stop_job():
    j = state.get("job")
    if not j:
        return
    runner = j.get("runner")
    if runner:
        try:
            runner.stop()
        except Exception:
            pass
    j["status"] = "stopped"


def source_net(key):
    return yandex_net if key == "yandex" else net


def make_runner_sources(keys):
    return [core.SOURCE_CLASSES[k](source_net(k), settings) for k in keys if k in core.SOURCE_CLASSES]


@app.post("/api/search/start")
def start_search(payload: dict):
    with lock:
        tracks = state["tracks"]
        if not tracks:
            raise HTTPException(400, "Треки не завантажено")
        # reset per-track search state
        selected = payload.get("sources") or [k for k, _, _ in core.SOURCES]
        selected = [k for k in selected if k in core.SOURCE_CLASSES]
        # filter unavailable
        available = []
        for k in selected:
            src = core.SOURCE_CLASSES[k](source_net(k), settings)
            if src.available():
                available.append(k)
        if not available:
            raise HTTPException(400, "Немає доступних джерел")
        for t in tracks:
            t.results, t.errors, t.running = {}, {}, set()
            t.state = "done" if t.read_error else "queued"
            t.candidates, t.sel, t.overrides, t.cover_on, t.review, t.manual = [], 0, {}, None, "pending", False
        state["active_sources"] = available
        stop_job()
        reset_events()
        job = {
            "id": uuid.uuid4().hex,
            "type": "search",
            "status": "running",
            "total": len([t for t in tracks if not t.read_error]),
            "done": 0,
        }
        state["job"] = job

    def on_started(idx, key):
        t = get_track(idx)
        if t.state == "queued":
            t.state = "running"
        t.running.add(key)
        emit("track", {"idx": idx, "track": track_to_dict(t)})

    def on_done(idx, key, res, err):
        t = get_track(idx)
        t.running.discard(key)
        t.results[key] = res
        if err:
            t.errors[key] = err
        if t.state == "queued":
            t.state = "running"
        if all(k in t.results for k in state["active_sources"]):
            t.finalize()
        # update counts
        with lock:
            done = sum(1 for x in state["tracks"] if x.state == "done")
            job["done"] = done
            if done >= job["total"]:
                job["status"] = "done"
        emit("track", {"idx": idx, "track": track_to_dict(t)})
        emit("job", job_snapshot())

    runner = core.SearchRunner(make_runner_sources(available), [t for t in tracks if not t.read_error], on_started=on_started, on_done=on_done)
    job["runner"] = runner
    emit("job", job_snapshot())
    threading.Thread(target=runner.start, daemon=True).start()
    return {"ok": True, "job": job_snapshot(), "active_sources": available}


@app.post("/api/search/pause")
def pause_search():
    j = state.get("job")
    if not j or not j.get("runner"):
        raise HTTPException(400, "Немає активного завдання")
    j["runner"].pause()
    j["status"] = "paused"
    emit("job", job_snapshot())
    return {"ok": True, "job": job_snapshot()}


@app.post("/api/search/resume")
def resume_search():
    j = state.get("job")
    if not j or not j.get("runner"):
        raise HTTPException(400, "Немає активного завдання")
    j["runner"].resume()
    j["status"] = "running"
    emit("job", job_snapshot())
    return {"ok": True, "job": job_snapshot()}


@app.post("/api/search/stop")
def stop_search():
    stop_job()
    emit("job", job_snapshot())
    return {"ok": True, "job": job_snapshot()}


@app.get("/api/events")
def events(after: int = 0):
    def gen():
        last = after
        # initial ping
        yield f"event: ping\ndata: {json.dumps({'ok': True})}\n\n"
        while True:
            items = []
            with lock:
                for e in state["events"]:
                    if e["id"] > last:
                        items.append(e)
                # also send job snapshot heartbeat? no
            for e in items:
                last = e["id"]
                yield f"id: {e['id']}\nevent: {e['event']}\ndata: {json.dumps(e['data'], ensure_ascii=False)}\n\n"
            time.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


# ---- track actions ----
@app.post("/api/tracks/{idx}/select")
def select_variant(idx: int, payload: dict):
    t = get_track(idx)
    i = int(payload.get("candidate", 0))
    if i < 0 or i >= len(t.candidates):
        raise HTTPException(400, "Невірний варіант")
    t.sel = i
    t.overrides.clear()
    # Picking a candidate with a cover means the user wants that cover applied.
    t.cover_on = bool(getattr(t.candidates[i], "cover_url", ""))
    t.cover_sel = None
    return track_to_dict(t)


@app.post("/api/tracks/{idx}/review")
def review_track(idx: int, payload: dict):
    t = get_track(idx)
    action = payload.get("action")
    if action == "confirm":
        # Allow confirming even when there are no candidates: the user may want
        # to accept the track as-is (no changes) and move on.
        t.review = "confirmed"
    elif action == "skip":
        t.review = "skipped"
    elif action == "reset":
        t.review = "pending"
    else:
        raise HTTPException(400, "Невідома дія")
    return track_to_dict(t)


@app.post("/api/tracks/bulk_confirm")
def bulk_confirm(payload: dict):
    min_score = float(payload.get("min_score", 0.95))
    n = 0
    for t in state["tracks"]:
        if t.review == "pending" and t.best >= min_score and t.sel == 0 and t.current is not None:
            t.review = "confirmed"
            n += 1
    return {"ok": True, "confirmed": n}


@app.post("/api/tracks/{idx}/override")
def override_field(idx: int, payload: dict):
    t = get_track(idx)
    field = payload.get("field")
    if field not in core.TEXT_FIELDS:
        raise HTTPException(400, "Невірне поле")
    value = core.parse_value(field, payload.get("value") or "")
    t.overrides[field] = value
    return track_to_dict(t)


@app.post("/api/tracks/{idx}/cover_toggle")
def cover_toggle(idx: int, payload: dict):
    t = get_track(idx)
    if "on" in payload:
        t.cover_on = bool(payload.get("on"))
    else:
        t.cover_on = None
    return track_to_dict(t)


@app.post("/api/tracks/{idx}/manual_search")
def manual_search(idx: int, payload: dict):
    t = get_track(idx)
    artist = (payload.get("artist") or "").strip()
    title = (payload.get("title") or "").strip()
    if not title and not artist:
        raise HTTPException(400, "Порожній запит")
    q = core.Query(artist=artist, title=title, duration=t.duration)
    if not q.title:
        q = core.Query(free=artist, duration=t.duration)
    if not q.artist and q.title:
        # keep structured if possible; else free
        pass
    if not q.artist and q.title and " - " not in q.title:
        # treat as free only when no artist
        q = core.Query(free=q.title, duration=t.duration)
    # but better: if only title provided use free
    if not artist and title:
        q = core.Query(free=title, duration=t.duration)
    elif artist and title:
        q = core.Query(artist=artist, title=title, duration=t.duration)
    src_keys = [k for k in state.get("active_sources") or [s[0] for s in core.SOURCES]
                if core.SOURCE_CLASSES[k](source_net(k), settings).available()]
    out = []
    errs = []
    for k in src_keys:
        src = core.SOURCE_CLASSES[k](source_net(k), settings)
        try:
            out.extend(src.search(q))
        except Exception as e:
            errs.append(f"{core.SOURCE_SHORT[k]}: {core.short_err(e)}")
    out.sort(key=lambda c: -c.score)
    # return without mutating track unless apply
    return {
        "ok": True,
        "errors": errs,
        "candidates": [{
            "source": c.source, "source_name": core.SOURCE_SHORT.get(c.source, c.source),
            "title": c.title, "artists": c.artists, "album": c.album, "album_label": c.album_label(),
            "date": c.date, "genre": c.genre, "track_no": c.track_no, "track_total": c.track_total,
            "isrc": c.isrc, "cover_url": c.cover_url, "cover_size": c.cover_size, "duration": c.duration, "score": c.score,
        } for c in out[:20]]
    }


@app.post("/api/tracks/{idx}/apply_candidate")
def apply_candidate(idx: int, payload: dict):
    t = get_track(idx)
    c = payload.get("candidate")
    if not isinstance(c, dict):
        raise HTTPException(400, "Потрібен варіант")
    cand = core.Candidate(
        source=c.get("source", "manual"),
        title=c.get("title", ""),
        artists=c.get("artists") or [],
        album=c.get("album", ""),
        date=c.get("date", ""),
        genre=c.get("genre", ""),
        track_no=int(c.get("track_no") or 0),
        track_total=int(c.get("track_total") or 0),
        isrc=c.get("isrc", ""),
        cover_url=c.get("cover_url", ""),
        cover_size=int(c.get("cover_size") or 0),
        duration=float(c.get("duration") or 0),
        score=float(c.get("score") or 1.0),
    )
    t.candidates = [cand] + [x for x in t.candidates if not (x.source == cand.source and x.title == cand.title and x.album == cand.album and x.artists == cand.artists)]
    t.sel = 0
    t.manual = True
    t.overrides.clear()
    t.cover_on = bool(cand.cover_url)
    t.cover_sel = None
    if t.review == "skipped":
        t.review = "pending"
    if t.state != "done":
        t.state = "done"
    return track_to_dict(t)


# ---- cover proxy (for preview of candidate covers) ----
def cover_net(url):
    """Yandex cover CDN is blocked in the same regions as its API."""
    host = url.split("//", 1)[-1].split("/", 1)[0].lower()
    return yandex_net if ("yandex." in host or "yastatic." in host) else net


def cover_data(url):
    """Download and cache a cover once. Reused by preview and by the writer."""
    data = state["cover_cache"].get(url)
    if data:
        return data
    with cover_lock:
        data = state["cover_cache"].get(url)
        if not data:
            data = cover_net(url).content(url)
            w, h = core.image_dims(data)
            if w <= 0:
                raise ValueError("not image")
            state["cover_cache"][url] = data
    return data


def track_cover_url(t):
    try:
        covers = t.covers(settings)
    except Exception:
        return ""
    return covers[0][0] if covers else ""


@app.get("/api/cover_proxy")
def cover_proxy(url: str = Query(...)):
    # basic safety: only http/https
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(400, "Невірне посилання")
    try:
        data = cover_data(url)
    except Exception as e:
        raise HTTPException(404, str(e))
    # detect mime
    mime = "image/jpeg"
    if data[:8].startswith(b"\x89PNG"):
        mime = "image/png"
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})


@app.post("/api/tracks/{idx}/cover_fetch")
def fetch_track_cover(idx: int):
    """Warm the cover cache when the user picks/expects a cover."""
    t = get_track(idx)
    url = track_cover_url(t)
    if not url:
        raise HTTPException(404, "Обложку не знайдено")
    try:
        cover_data(url)
    except Exception as e:
        raise HTTPException(502, f"Не вдалося завантажити обложку: {core.short_err(e)}")
    return {"ok": True, "url": url}


@app.post("/api/tracks/{idx}/cover_select")
def select_track_cover(idx: int, payload: dict):
    """Pin one of the found covers so the writer uses exactly that image."""
    t = get_track(idx)
    url = (payload.get("url") or "").strip()
    allowed = {c.cover_url for c in t.candidates if getattr(c, "cover_url", "")}
    allowed.update(x[0] for x in t.covers(settings))
    if not url or url not in allowed:
        raise HTTPException(400, "Таку обложку не знайдено")
    t.cover_sel = url
    t.cover_on = True
    return track_to_dict(t)


# ---- write / apply ----
class _DummyWorker:
    def __init__(self, on_progress=None):
        self.on_progress = on_progress or (lambda i, n: None)
    def progress_emit(self, i, n):
        self.on_progress(i, n)
    # mimic Qt signal .emit style
    class _Sig:
        def __init__(self, fn): self.fn = fn
        def emit(self, *a): self.fn(*a)
    @property
    def progress(self):
        return self._Sig(self.on_progress)


def do_write_web(tracks, folder, on_progress=None):
    # Adapted from core.do_write but without Qt worker
    s = settings
    sep, id3v = s["artist_sep"], s["id3_version"]
    todo = [t for t in tracks if t.review == "confirmed"]
    results = []
    backup = None
    for t in tracks:
        if t.review != "confirmed":
            detail = "Немає збігів" if not t.matched and not t.manual else "Пропущено"
            if t.review == "pending" and t.matched:
                detail = "Не перевірено"
            results.append({"idx": t.idx, "path": t.path, "fname": t.fname, "name": t.name, "status": "skipped", "detail": detail})
    for i, t in enumerate(todo):
        res = {"idx": t.idx, "path": t.path, "fname": t.fname, "status": "updated", "detail": "", "name": ""}
        try:
            changes = t.changes(s)
            cover_new = None
            cover_error = ""
            if t.cover_wanted(s):
                for url, _size, _src in t.covers(s):
                    try:
                        data = cover_data(url)
                        cd, mime, w, h = core.prepare_cover(data, s["cover_max"])
                        cover_new = {"data": cd, "mime": mime, "type": 3, "desc": "Cover"}
                        cover_error = ""
                        break
                    except Exception as e:
                        cover_error = core.short_err(e)
                        continue
            if not changes and cover_new is None:
                res["status"] = "same"
                res["detail"] = (f"Обложку не вдалося завантажити: {cover_error}"
                                 if cover_error else "Теги вже збігаються")
                res["name"] = t.name
                results.append(res)
                if on_progress: on_progress(i + 1, len(todo))
                continue
            now = core.read_tags(t.path, sep)
            old = {f: now.get(f) for f in changes}
            old_pics = None
            if cover_new is not None and s["backup_covers"]:
                old_pics = core.read_pictures(t.path)
            if backup is None:
                backup = backups.create(folder)
            entry = backup.add(t.path, old, changes, cover_new is not None, old_pics)
            try:
                core.write_tags(t.path, changes, [cover_new] if cover_new else None, sep, id3v)
            except Exception:
                entry["failed"] = True
                backup.save()
                raise
            names = []
            if cover_new is not None:
                names.append(core.FIELD_WORD["cover"])
            names += [core.FIELD_WORD[f] for f in core.TEXT_FIELDS if f in changes]
            d = ", ".join(names)
            detail = d[:1].upper() + d[1:] if d else "Оновлено"
            if cover_error and cover_new is None:
                detail += f" · Обложку не вдалося завантажити: {cover_error}"
            res["detail"] = detail
            res["name"] = changes.get("title") or t.name
            # update in-memory
            t.cur.update(changes)
            if cover_new is not None:
                t.cover_data = cover_new["data"]
                t.cover_mime = cover_new["mime"]
                t.cur_cover_size = core.image_dims(cover_new["data"])
        except Exception as e:
            traceback.print_exc()
            res["status"] = "error"
            res["error"] = core.short_err(e)
            res["detail"] = f"Помилка: {core.short_err(e)}"
            res["name"] = t.name
        results.append(res)
        if on_progress: on_progress(i + 1, len(todo))
    return results, backup


@app.post("/api/write")
def write_tags_api(payload: dict):
    with lock:
        tracks = state["tracks"]
        folder = state["folder"]
        if not tracks:
            raise HTTPException(400, "Треки не завантажено")
        conf = [t for t in tracks if t.review == "confirmed"]
        if not conf:
            raise HTTPException(400, "Немає підтверджених треків")
        job = {"id": uuid.uuid4().hex, "type": "write", "status": "running", "total": len(conf), "done": 0, "results": None}
        state["job"] = job
    emit("job", job_snapshot())

    def run():
        def on_prog(i, n):
            job["done"] = i
            job["total"] = n
            emit("job", job_snapshot())
        try:
            results, backup = do_write_web(tracks, folder, on_progress=on_prog)
            job["status"] = "done"
            job["results"] = results
            job["backup"] = backup_path_info(backup) if backup else None
            emit("write_done", {"results": results, "backup": job["backup"]})
        except Exception as e:
            traceback.print_exc()
            job["status"] = "error"
            job["error"] = str(e)
            emit("job", job_snapshot())
        emit("job", job_snapshot())

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "job": job_snapshot()}


def backup_path_info(b):
    if not b:
        return None
    return {
        "path": b.path,
        "created": b.m.get("created"),
        "folder": b.m.get("folder"),
        "entries": len(b.entries),
        "has_covers": b.has_covers(),
        "all_restored": b.all_restored(),
        "size": b.size(),
    }


# ---- backups ----
@app.get("/api/backups")
def list_backups():
    items = []
    for b in backups.list():
        items.append({
            **backup_path_info(b),
            "folder_name": b.folder_name,
            "days_left": backups.days_left(b),
        })
    return {"items": items, "root": backups.root, "keep_days": settings["keep_days"], "auto_clean": settings["auto_clean"]}


@app.post("/api/backups/cleanup")
def cleanup_backups():
    backups.cleanup()
    return {"ok": True}


@app.get("/api/backups/{name}")
def backup_detail(name: str):
    b = find_backup(name)
    entries = []
    root = b.m.get("folder") or ""
    for e in b.entries:
        fname = os.path.relpath(e["path"], root) if root else os.path.basename(e["path"])
        rows = [{"field": core.FIELD_TABLE.get(f,f), "key": f, "old": core.display_value(f, e["old"].get(f)) or "—", "new": core.display_value(f, v)} for f, v in e["new"].items()]
        if e.get("cover_changed"):
            rows.insert(0, {"field": "Обложка", "key": "cover", "old": "збережена в копії" if e.get("pictures") is not None else "не копіювалась", "new": "новая"})
        entries.append({"path": e["path"], "fname": fname, "restored": e.get("restored", False), "cover_changed": e.get("cover_changed", False), "rows": rows})
    return {**backup_path_info(b), "folder_name": b.folder_name, "entries_detail": entries}


def find_backup(name: str):
    # name is folder basename under backup root
    safe = os.path.basename(name)
    path = os.path.join(backups.root, safe)
    mf = os.path.join(path, "manifest.json")
    if not os.path.isfile(mf):
        raise HTTPException(404, "Резервну копію не знайдено")
    with open(mf, "r", encoding="utf-8") as f:
        return core.Backup(path, json.load(f))


@app.post("/api/backups/{name}/restore")
def restore_backup(name: str, payload: dict = None):
    b = find_backup(name)
    paths = None
    if payload and payload.get("paths"):
        paths = set(payload["paths"])
    ok, errors = b.restore(paths, settings["artist_sep"], settings["id3_version"])
    # if current tracks affected, reload their tags
    affected = set(paths) if paths is not None else {e["path"] for e in b.entries}
    for t in state["tracks"]:
        if t.path in affected:
            try:
                tags = core.read_tags(t.path, settings["artist_sep"])
                t.duration = tags.pop("_duration", t.duration) or t.duration
                t.cur.update(tags)
                pics = core.read_pictures(t.path)
                if pics:
                    t.cover_data = pics[0]["data"]
                    t.cover_mime = pics[0].get("mime") or "image/jpeg"
                    t.cur_cover_size = core.image_dims(t.cover_data)
                else:
                    t.cover_data = None
                    t.cur_cover_size = (0, 0)
            except Exception:
                pass
    return {"ok": True, "restored": ok, "errors": errors, "all_restored": b.all_restored()}


# ---- static / SPA ----
WEB_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def _auth_ok(request: Request) -> bool:
    if not APP_PASSWORD:
        return True
    token = request.cookies.get(AUTH_COOKIE, "")
    return hmac.compare_digest(token, _AUTH_TOKEN)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if not APP_PASSWORD:
        return await call_next(request)
    path = request.url.path
    if path in ("/api/login", "/api/logout", "/api/health", "/api/auth/status", "/login") or path.startswith("/static/"):
        return await call_next(request)
    if _auth_ok(request):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return HTMLResponse(LOGIN_HTML, status_code=401)


@app.get("/api/auth/status")
def auth_status(request: Request):
    return {"auth_enabled": bool(APP_PASSWORD), "authenticated": _auth_ok(request)}


@app.post("/api/login")
async def login(payload: dict):
    if not APP_PASSWORD:
        return {"ok": True, "auth_enabled": False}
    password = str(payload.get("password") or "")
    if not hmac.compare_digest(password, APP_PASSWORD):
        raise HTTPException(401, "Невірний пароль")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        AUTH_COOKIE, _AUTH_TOKEN,
        httponly=True, samesite="lax", secure=False, path="/", max_age=60 * 60 * 24 * 30
    )
    return resp


@app.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(AUTH_COOKIE, path="/")
    return resp


LOGIN_HTML = """<!doctype html><html lang='ru'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Music Tagger - Login</title>
<style>body{font-family:Inter,Segoe UI,Arial,sans-serif;background:#f3f4f8;color:#1f2330;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}
.card{background:#fff;border:1px solid #e3e5eb;border-radius:12px;padding:24px;max-width:420px;width:92%}
h1{margin:0 0 8px 0;font-size:22px}p{margin:0 0 16px 0;color:#5b6070}
input{width:100%;padding:10px 12px;border:1px solid #cdd1db;border-radius:8px;font:inherit;box-sizing:border-box}
button{margin-top:12px;width:100%;padding:10px 12px;border:0;border-radius:8px;background:#4f46e5;color:#fff;font:inherit;font-weight:600;cursor:pointer}
.err{color:#a1262b;margin-top:10px;min-height:20px;font-size:13px}</style></head>
<body><div class='card'><h1>Music Tagger</h1><p>Введіть пароль для доступу до веб-інтерфейсу.</p>
<input id='p' type='password' placeholder='Пароль' autofocus>
<button id='b'>Увійти</button><div id='e' class='err'></div></div>
<script>
async function login(){ const p=document.getElementById('p').value; const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:p})}); if(r.ok){location.href='/'; return;} const d=await r.json().catch(()=>({})); document.getElementById('e').textContent=d.detail||'Помилка входу'; }
document.getElementById('b').onclick=login; document.getElementById('p').addEventListener('keydown',e=>{if(e.key==='Enter')login();});
</script></body></html>"""


@app.get("/login")
def login_page():
    return HTMLResponse(LOGIN_HTML)


@app.get("/")
def index(request: Request):
    if APP_PASSWORD and not _auth_ok(request):
        return HTMLResponse(LOGIN_HTML, status_code=401)
    return FileResponse(os.path.join(WEB_DIR, "index.html"))
