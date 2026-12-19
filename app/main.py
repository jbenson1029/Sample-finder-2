import hashlib, re, subprocess, tempfile
from pathlib import Path
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

app = FastAPI()
CLIPS = Path(tempfile.gettempdir()) / "clips"
CLIPS.mkdir(exist_ok=True)
MAX_BYTES = 80 * 1024 * 1024   # skip files larger than 80 MB
PAD = 2.0                      # seconds of audio either side of the keyword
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

@app.get("/api/search")
async def search(q: str, license: str = "pd"):
    params = {"q": f"({q}) AND mediatype:audio", "rows": 50, "output": "json",
              "fl[]": ["identifier", "title", "licenseurl"]}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get("https://archive.org/advancedsearch.php", params=params)
    docs = r.json()["response"]["docs"]
    return [d for d in docs if license_ok(d.get("licenseurl"), license)][:20]

@app.get("/api/clips")
async def clips(id: str, q: str):
    if not re.fullmatch(r"[\w.\-]+", id):
        raise HTTPException(400, "Bad item id")
    key = hashlib.md5(f"{id}|{q.lower()}".encode()).hexdigest()[:12]
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
        meta = (await c.get(f"https://archive.org/metadata/{id}")).json()
        files = [f for f in meta.get("files", []) if f.get("format", "").startswith("VBR MP3")
                 or f.get("name", "").lower().endswith(".mp3")]
        files = [f for f in files if int(f.get("size", 0) or 0) <= MAX_BYTES]
        if not files:
            raise HTTPException(404, "No MP3 under the size limit in this item")
        f = files[0]
        src = CLIPS / f"{id}.mp3"
        if not src.exists():
            async with c.stream("GET", f"https://archive.org/download/{id}/{f['name']}") as s:
                with open(src, "wb") as out:
                    async for chunk in s.aiter_bytes():
                        out.write(chunk)
    words = q.lower().split()
    segs, _ = whisper().transcribe(str(src), word_timestamps=True)
    hits = []
    for seg in segs:
        for w in seg.words:
            if re.sub(r"\W", "", w.word.lower()) in words:
                hits.append(w)
    results = []
    for i, w in enumerate(hits[:15]):
        name = f"{key}_{i}.mp3"
        start = max(0, w.start - PAD)
        subprocess.run(["ffmpeg", "-y", "-ss", str(start), "-t", str(w.end - w.start + 2 * PAD),
                        "-i", str(src), "-q:a", "2", str(CLIPS / name)],
                       check=True, capture_output=True)
        results.append({"word": w.word.strip(), "time": round(w.start, 1), "url": f"/clips/{name}"})
    return results

app.mount("/clips", StaticFiles(directory=CLIPS), name="clips")
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
