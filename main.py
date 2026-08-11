"""
JARVIS Müzik Köprüsü — FastAPI + yt-dlp
=======================================
ESP32-S3'ün YouTube sesini çalabilmesi için ince bir aracı sunucu.

TASARIM: SUNUCUDA DÖNÜŞTÜRME YOK
--------------------------------
Sunucu yalnızca ses akışının adresini çözer ve ESP32'yi oraya yönlendirir
(HTTP 302). ffmpeg ile yeniden kodlama yapılmaz:
  • Render/Railway CPU'suna yük binmez, ses takılmaz,
  • ESP32-S3 (8MB PSRAM) AAC/M4A akışını ESP32-audioI2S ile kendi çözer,
  • Yönlendirme sayesinde akışı ESP32 KENDİ IP'siyle çeker; YouTube'un
    IP'ye bağlı link üretmesi sorun olmaz.

Format seçimi bilinçli olarak **m4a/AAC** önceliklidir: ESP32-audioI2S
Opus/WebM çözemez, bu yüzden opus formatları elenir.

UÇ NOKTALAR
-----------
  GET /stream?q=Rahman+Suresi  → 302 ile ham ses akışına yönlendirir (ESP32 bunu kullanır)
  GET /search?q=Daft+Punk      → JSON: başlık, süre, doğrudan URL
  GET /health                  → {"status":"ok"}  (uyanık tutma / izleme)
  GET /proxy?q=...             → yedek yol: sunucu akışı kendi aktarır
                                 (yönlendirme çalışmazsa; CPU'ya yük bindirmez,
                                  yalnızca baytları geçirir, dönüştürme yok)
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse, StreamingResponse, JSONResponse

import httpx
import yt_dlp

app = FastAPI(title="JARVIS Muzik Koprusu")

# ESP32-audioI2S: MP3 ve AAC/M4A çözebilir, Opus/WebM ÇÖZEMEZ.
# Bu yüzden m4a öncelikli, opus açıkça dışlanmış bir format zinciri:
FORMAT = "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio[ext=mp3]/bestaudio[acodec!=opus]"

YDL_OPTS = {
    "format": FORMAT,
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "default_search": "ytsearch1",
    "skip_download": True,
}

# ESP32'nin User-Agent'ı bazı CDN'lerde reddedilebiliyor; proxy yolunda
# tarayıcı benzeri bir başlık kullanıyoruz.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def _kaynak_bul(sorgu: str) -> dict:
    """Arama metnini alır, çalınabilir ses akışının bilgisini döndürür."""
    try:
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            bilgi = ydl.extract_info(sorgu, download=False)
    except Exception as exc:
        raise HTTPException(502, f"Kaynak bulunamadi: {exc}") from exc

    if not bilgi:
        raise HTTPException(404, "Sonuc yok")
    if "entries" in bilgi:
        girisler = [e for e in bilgi["entries"] if e]
        if not girisler:
            raise HTTPException(404, "Sonuc yok")
        bilgi = girisler[0]

    url = bilgi.get("url")
    if not url:
        formatlar = bilgi.get("formats") or []
        # opus olmayan, sesli formatlardan sonuncusu (genelde en kaliteli)
        uygun = [f for f in formatlar
                 if f.get("acodec") not in (None, "none") and f.get("acodec") != "opus"]
        if not uygun:
            raise HTTPException(404, "Uyumlu ses akisi bulunamadi")
        url = uygun[-1]["url"]

    return {
        "url": url,
        "title": bilgi.get("title") or "",
        "duration": bilgi.get("duration") or 0,
        "ext": bilgi.get("ext") or "",
        "acodec": bilgi.get("acodec") or "",
    }


@app.get("/health")
def health():
    """ESP32 bunu periyodik çağırarak sunucuyu uyanık tutar."""
    return {"status": "ok"}


@app.get("/search")
def search(q: str = Query(..., min_length=1)):
    return JSONResponse(_kaynak_bul(q))


@app.get("/stream")
def stream(q: str = Query(..., min_length=1)):
    """
    Ham ses akışına 302 ile yönlendirir — sunucuda dönüştürme yok.
    ESP32 tarafında:  audio.connecttohost("http://SUNUCU/stream?q=...")
    """
    kaynak = _kaynak_bul(q)
    return RedirectResponse(kaynak["url"], status_code=302)


@app.get("/proxy")
def proxy(q: str = Query(..., min_length=1)):
    """
    Yedek yol: yönlendirme çalışmazsa (CDN başlık/IP kontrolü) sunucu
    baytları olduğu gibi aktarır. Dönüştürme YAPILMAZ, CPU yükü minimum.
    """
    kaynak = _kaynak_bul(q)

    def uret():
        with httpx.stream("GET", kaynak["url"],
                          headers={"User-Agent": UA},
                          timeout=httpx.Timeout(30.0, read=None),
                          follow_redirects=True) as r:
            for parca in r.iter_bytes(8192):
                yield parca

    tur = "audio/mp4" if kaynak["ext"] in ("m4a", "mp4") else "audio/mpeg"
    return StreamingResponse(uret(), media_type=tur,
                             headers={"Cache-Control": "no-cache"})
