import hashlib, re, subprocess, tempfile, uuid
from pathlib import Path
import httpx
import imageio_ffmpeg
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

app = FastAPI()
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
CLIPS = Path(tempfile.gettempdir()) / "clips"
CLIPS.mkdir(exist_ok=True)
MAX_BYTES = 200 * 1024 * 1024
PAD = 2.0
AUDIO = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aiff", ".aif"}
_model = None

def whisper():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel("base", compute_type="int8")
    return _model

def license_ok(url, mode):
    u = (url or "").lower()
    if "publicdomain" in u or "/zero/" in u:
        return True
    return mode == "cc" and "creativecommons.org" in u

def find_src(id):
    for p in CLIPS.iterdir():
        if p.stem == id:
            return p
    return None

def cut(src, name, start, length):
    subprocess.run([FFMPEG, "-y", "-ss", str(start), "-t", str(length),
                    "-i", str(src), "-q:a", "2", str(CLIPS / name)],
                   check=True, capture_output=True)

def find_clips(src, key, q):
    words = q.lower().split()
    segs, _ = whisper().transcribe(str(src), word_timestamps=True)
    hits = [w for seg in segs for w in seg.words
            if re.sub(r"\W", "", w.word.lower()) in words]
    results = []
    for i, w in enumerate(hits[:15]):
        name = f"{key}_{i}.mp3"
        cut(src, name, max(0, w.start - PAD), w.end - w.start + 2 * PAD)
        results.append({"word": w.word.strip(), "time": round(w.start, 1), "url": f"/clips/{name}"})
    return results

@app.get("/api/search")
async def search(q: str, license: str = "pd"):
    params = {"q": f"({q}) AND mediatype:audio", "rows": 50, "output": "json",
              "fl[]": ["identifier", "title", "licenseurl"]}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get("https://archive.org/advancedsearch.php", params=params)
    docs = r.json()["response"]["docs"]
    return [d for d in docs if license_ok(d.get("licenseurl"), license)][:20]

@app.post("/api/upload")
async def upload(file: UploadFile):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in AUDIO:
        raise HTTPException(400, "Use an mp3, wav, flac, m4a, ogg or aiff file")
    uid = "up_" + uuid.uuid4().hex[:10]
    with open(CLIPS / f"{uid}{suffix}", "wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
    return {"id": uid, "name": file.filename}

@app.get("/api/clips")
async def clips(id: str, q: str):
    if not re.fullmatch(r"[\w.\-]+", id):
        raise HTTPException(400, "Bad item id")
    src = find_src(id)
    if src is None:
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
            meta = (await c.get(f"https://archive.org/metadata/{id}")).json()
            files = [f for f in meta.get("files", [])
                     if f.get("name", "").lower().endswith(".mp3")
                     and int(f.get("size", 0) or 0) <= MAX_BYTES]
            if not files:
                raise HTTPException(404, "No MP3 under the size limit in this item")
            src = CLIPS / f"{id}.mp3"
            async with c.stream("GET", f"https://archive.org/download/{id}/{files[0]['name']}") as s:
                with open(src, "wb") as out:
                    async for chunk in s.aiter_bytes():
                        out.write(chunk)
    key = hashlib.md5(f"{id}|{q.lower()}".encode()).hexdigest()[:12]
    return await run_in_threadpool(find_clips, src, key, q)

@app.get("/api/cut")
def cut_range(id: str, start: float, end: float):
    src = find_src(id)
    if src is None or not 0 < end - start <= 120:
        raise HTTPException(400, "Choose a range up to 120 seconds in a loaded file")
    name = f"{id}_{int(start * 1000)}_{int(end * 1000)}.mp3"
    cut(src, name, start, end - start)
    return {"url": f"/clips/{name}"}

app.mount("/clips", StaticFiles(directory=CLIPS), name="clips")
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
