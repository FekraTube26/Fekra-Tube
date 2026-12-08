#!/usr/bin/env python3
"""Fekra Tube - assemble narration + images into one YouTube-ready MP4 (no music).

Usage (GitHub Actions does this for you):
  python render.py --episode fatiha --folder-url "<public Google Drive folder URL>"
Local test without Drive:
  python render.py --episode fatiha --assets ./assets
"""
import argparse, glob, json, os, subprocess, sys, wave
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1920, 1080, 25
FADE = 1.0      # seconds of cross-fade between scenes
GAP = 0.45      # seconds of silence after every narration file
TITLE_IN, TITLE_LEN = 0.8, 5.0

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/hosny-amiri/Amiri-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def sh(cmd):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True)


def find_font():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    hits = glob.glob("/usr/share/fonts/**/*Amiri*.ttf", recursive=True)
    return hits[0] if hits else None


def ar(text):
    """Shape + reorder Arabic so Pillow draws it correctly."""
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(text))
    except Exception as e:  # keep the pipeline alive, text may look disconnected
        print("WARN: Arabic shaping unavailable:", e)
        return text


def text_png(path, text, size, band=True, alpha=235, anchor="bottom"):
    font_path = find_font()
    font = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    shaped = ar(text)
    bbox = d.textbbox((0, 0), shaped, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if anchor == "bottom":
        y = H - th - 120
        if band:
            d.rectangle([0, y - 40, W, y + th + 60], fill=(0, 0, 0, 140))
        d.text(((W - tw) // 2, y), shaped, font=font, fill=(255, 255, 255, alpha))
    else:  # small watermark bottom-left
        d.text((50, H - th - 50), shaped, font=font, fill=(255, 255, 255, alpha))
    img.save(path)


def cover_crop(src, dst, w=2880, h=1620):
    im = Image.open(src).convert("RGB")
    r = max(w / im.width, h / im.height)
    im = im.resize((int(im.width * r) + 1, int(im.height * r) + 1), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    im.crop((left, top, left + w, top + h)).save(dst, quality=95)


def find_file(folder, stem):
    for ext in ("", ".jpg", ".jpeg", ".png", ".webp", ".JPG", ".PNG"):
        hits = list(Path(folder).rglob(stem + ext))
        if hits:
            return hits[0]
    raise FileNotFoundError(f"{stem} not found under {folder}")


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        return w.getparams(), w.readframes(w.getnframes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--episode", required=True)
    ap.add_argument("--folder-url", default="")
    ap.add_argument("--assets", default="assets")
    ap.add_argument("--out", default="out")
    a = ap.parse_args()

    manifest = json.load(open(f"{a.episode}.json", encoding="utf-8"))
    assets = Path(a.assets)
    if a.folder_url:
        import gdown
        assets.mkdir(exist_ok=True)
        gdown.download_folder(url=a.folder_url, output=str(assets), quiet=False, use_cookies=False)
    work = Path("work"); work.mkdir(exist_ok=True)
    Path(a.out).mkdir(exist_ok=True)

    # ---- 1) master audio (all narration, in manifest order, with gaps) ----
    pcm, params, scene_dur = bytearray(), None, []
    for sc in manifest["scenes"]:
        frames_in_scene = 0
        for name in sc["audio"]:
            p, frames = read_wav(find_file(assets, name))
            if params is None:
                params = p
            elif (p.framerate, p.nchannels, p.sampwidth) != (params.framerate, params.nchannels, params.sampwidth):
                raise SystemExit(f"Audio format mismatch in {name}")
            silence = bytes(int(params.framerate * GAP) * params.nchannels * params.sampwidth)
            pcm += frames + silence
            frames_in_scene += (len(frames) + len(silence)) // (params.nchannels * params.sampwidth)
        scene_dur.append(frames_in_scene / params.framerate)
    master = work / "master.wav"
    with wave.open(str(master), "wb") as w:
        w.setparams(params); w.writeframes(bytes(pcm))
    total = sum(scene_dur)
    print(f"Narration total: {total:.1f}s ({total/60:.1f} min) in {len(scene_dur)} scenes")

    # ---- 2) one cinematic clip per scene (slow zoom, alternating in/out) ----
    clips, n = [], len(manifest["scenes"])
    for i, sc in enumerate(manifest["scenes"]):
        img = work / f"scene_{i}.jpg"
        cover_crop(find_file(assets, sc["image"]), img)
        d = scene_dur[i] + (FADE if i < n - 1 else 0)
        frames = max(int(d * FPS), 2)
        if i % 2 == 0:
            z = f"1+0.12*on/{frames}"
        else:
            z = f"1.12-0.12*on/{frames}"
        vf = (f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},"
              f"format=yuv420p")
        clip = work / f"clip_{i}.mp4"
        sh(["ffmpeg", "-y", "-loop", "1", "-framerate", FPS, "-t", f"{d:.3f}", "-i", img,
            "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-an", clip])
        clips.append(clip)

    # ---- 3) titles + channel watermark PNGs ----
    wm = work / "wm.png"
    text_png(wm, manifest.get("channel", ""), 44, anchor="corner", alpha=170)
    titles, starts = [], []
    t0 = 0.0
    for i, sc in enumerate(manifest["scenes"]):
        if sc.get("title"):
            p = work / f"title_{i}.png"
            text_png(p, sc["title"], 72)
            st = (t0 + scene_dur[i] - TITLE_LEN - 0.5) if sc.get("title_end") else (t0 + TITLE_IN)
            titles.append((p, max(st, 0.0))); starts.append(t0)
        t0 += scene_dur[i]

    # ---- 4) final composition ----
    cmd = ["ffmpeg", "-y"]
    for c in clips:
        cmd += ["-i", c]
    cmd += ["-i", master]
    audio_idx = len(clips)
    cmd += ["-loop", "1", "-framerate", FPS, "-t", f"{total:.3f}", "-i", wm]
    wm_idx = audio_idx + 1
    t_idx = []
    for p, _ in titles:
        cmd += ["-loop", "1", "-framerate", FPS, "-t", f"{total:.3f}", "-i", p]
        t_idx.append(len(t_idx) + wm_idx + 1)

    fc, last = [], "[0:v]"
    offset = 0.0
    for i in range(1, len(clips)):
        offset += scene_dur[i - 1]
        out = f"[x{i}]"
        fc.append(f"{last}[{i}:v]xfade=transition=fade:duration={FADE}:offset={offset:.3f}{out}")
        last = out
    fc.append(f"[{wm_idx}:v]format=rgba[wm]")
    fc.append(f"{last}[wm]overlay=0:0:format=auto[v0]")
    cur = "[v0]"
    for k, ((p, st), idx) in enumerate(zip(titles, t_idx)):
        fc.append(f"[{idx}:v]format=rgba,fade=t=in:st={st:.3f}:d=0.6:alpha=1,"
                  f"fade=t=out:st={st + TITLE_LEN - 0.6:.3f}:d=0.6:alpha=1[t{k}]")
        fc.append(f"{cur}[t{k}]overlay=0:0:format=auto[v{k+1}]")
        cur = f"[v{k+1}]"
    out_mp4 = Path(a.out) / f"{a.episode}.mp4"
    cmd += ["-filter_complex", ";".join(fc), "-map", cur, "-map", f"{audio_idx}:a",
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", out_mp4]
    sh(cmd)
    print("DONE:", out_mp4, f"~{total/60:.1f} min")


if __name__ == "__main__":
    sys.exit(main())
