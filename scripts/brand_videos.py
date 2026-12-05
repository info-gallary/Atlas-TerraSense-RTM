"""Add Atlas AI Research branding to the two release videos in dist/.

    python scripts/brand_videos.py            (needs Pillow, and ffmpeg on PATH or in FFMPEG)

Each video gets the same treatment, so the 3D concept film and the QGIS software demo read as one
series: a 3.5 s opening card (the Logo/ banner with a slow push-in), the logo badge in the top-right
corner for the whole programme, a 3 s closing card, and cross-fades between the parts.

The unbranded masters are kept in dist/masters/ and the branded result takes the original file name.
After re-rendering a video with make_video.py or record_gui_demo.py, run this with --adopt and the
video's name so the new render in dist/ replaces its master before branding, for example
    python scripts/brand_videos.py --adopt qgis_demo
Without a name every video is processed, and --adopt would then also take an already branded file
in dist/ as its master.
"""
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST, LOGO = os.path.join(ROOT, "dist"), os.path.join(ROOT, "Logo")
MARK = os.path.join(LOGO, "Minimalist _A_ with glowing peak (1).png")
BANNER = os.path.join(LOGO, "Atlas AI Over the Dawn Valley.png")
VIDEOS = [  # name, x264 crf, extra encoder args
    ("radar_terrain_masking_qgis_demo.mp4", "18", []),
    ("radar_terrain_masking_real_terrain.mp4", "20", ["-tune", "film"]),
]
INTRO, OUTRO, XF, HEAD, TAIL = 3.5, 3.0, 0.6, 0.5, 0.7  # seconds; HEAD/TAIL trim the masters' own fades


def font(size):
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    try:
        f = ImageFont.truetype(os.path.join(fonts, "bahnschrift.ttf"), size)
        f.set_variation_by_name(b"SemiBold")
        return f
    except Exception:  # noqa: BLE001
        return ImageFont.truetype(os.path.join(fonts, "segoeuib.ttf"), size)


def make_badge(path, scale=3):
    """Dark pill with the logo mark on a white tile and the wordmark; drawn large, then reduced."""
    h, tile, pad, gap, track = 60 * scale, 46 * scale, 7 * scale, 13 * scale, 2.6 * scale
    f = font(21 * scale)
    text = "ATLAS AI RESEARCH"
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    tw = sum(probe.textlength(ch, font=f) + track for ch in text) - track
    w = int(pad + tile + gap + tw + 20 * scale)
    m = 10 * scale  # margin for the soft shadow
    img = Image.new("RGBA", (w + 2 * m, h + 2 * m), (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([m, m + 3 * scale, m + w, m + h + 3 * scale], h // 2, fill=(0, 0, 0, 120))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(5 * scale)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([m, m, m + w, m + h], h // 2, fill=(8, 16, 38, 236), outline=(86, 140, 255, 150),
                        width=max(1, scale))
    tx, ty = m + pad, m + (h - tile) // 2
    d.ellipse([tx, ty, tx + tile, ty + tile], fill=(255, 255, 255, 255))
    src = Image.open(MARK).convert("RGBA")  # the mark may have a transparent background
    mark = Image.new("RGBA", src.size, (255, 255, 255, 255))
    mark.alpha_composite(src)
    mark = mark.convert("RGB")
    mark = mark.crop(mark.convert("L").point(lambda v: 255 if v < 244 else 0).getbbox())
    side = int(tile * 0.74)
    mark.thumbnail((side, side), Image.LANCZOS)
    img.paste(mark, (tx + (tile - mark.width) // 2, ty + (tile - mark.height) // 2 - scale))
    x = tx + tile + gap
    y = m + h / 2 - f.size * 0.42
    for ch in text:
        d.text((x, y), ch, font=f, fill=(255, 255, 255, 255))
        x += d.textlength(ch, font=f) + track
    img = img.resize((img.width // scale, img.height // scale), Image.LANCZOS)
    img.save(path)
    return img.size


def duration(ff, path):
    probe = os.path.join(os.path.dirname(ff), "ffprobe" + os.path.splitext(ff)[1])
    if not os.path.exists(probe):
        probe = shutil.which("ffprobe")
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def brand(ff, src, dst, badge, crf, extra, preview=None):
    length = duration(ff, src)
    main = length - HEAD - TAIL
    card = ("scale=3840:2160:flags=lanczos,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            ":d={n}:s=1920x1080:fps=30,{fade},format=yuv420p,settb=AVTB")
    n_in, n_out = int(INTRO * 30), int(OUTRO * 30)
    graph = ";".join([
        "[0:v]" + card.format(z="1+0.06*on/{}".format(n_in), n=n_in, fade="fade=t=in:st=0:d=0.6") + "[intro]",
        "[1:v]trim=start={}:end={},setpts=PTS-STARTPTS,fps=30,scale=1920:1080[m0]".format(HEAD, length - TAIL),
        "[m0][2:v]overlay=W-w-12:4:format=auto,format=yuv420p,settb=AVTB[main]",
        "[3:v]" + card.format(z="1.06-0.06*on/{}".format(n_out), n=n_out,
                              fade="fade=t=out:st={}:d=0.7".format(OUTRO - 0.7)) + "[outro]",
        "[intro][main]xfade=transition=fade:duration={}:offset={}[a]".format(XF, INTRO - XF),
        "[a][outro]xfade=transition=fade:duration={}:offset={}[v]".format(XF, INTRO + main - 2 * XF),
    ])
    cmd = [ff, "-y", "-loglevel", "error", "-i", BANNER, "-i", src, "-i", badge, "-i", BANNER,
           "-filter_complex", graph, "-map", "[v]", "-an"]
    if preview:
        cmd += ["-t", str(preview)]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", crf] + extra + [
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", dst]
    subprocess.run(cmd, check=True)
    return INTRO + main + OUTRO - 2 * XF


def main():
    ff = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ff:
        sys.exit("ffmpeg not found - put it on PATH or set FFMPEG")
    adopt = "--adopt" in sys.argv
    names = [a for a in sys.argv[1:] if not a.startswith("--")]
    videos = [v for v in VIDEOS if not names or any(n in v[0] for n in names)]
    if not videos:
        sys.exit("no video matches {} - choose from {}".format(names, [v[0] for v in VIDEOS]))
    preview = float(os.environ["BRAND_PREVIEW"]) if os.environ.get("BRAND_PREVIEW") else None
    masters = os.path.join(DIST, "masters")
    os.makedirs(masters, exist_ok=True)
    badge = os.path.join(masters, "atlas_badge.png")
    print("badge {}x{} px".format(*make_badge(badge)))
    for name, crf, extra in videos:
        final, master = os.path.join(DIST, name), os.path.join(masters, name)
        if os.path.exists(final) and (adopt or not os.path.exists(master)):
            shutil.move(final, master)
        if not os.path.exists(master):
            print("skipped {} (not rendered yet)".format(name))
            continue
        tmp = os.path.join(masters, ("preview_" if preview else "tmp_") + name)
        secs = brand(ff, master, tmp, badge, crf, extra, preview)
        if preview:
            print("preview {}".format(tmp))
            continue
        os.replace(tmp, final)
        print("wrote {}  ({:.1f} s, {:.1f} MB)".format(final, secs, os.path.getsize(final) / 1e6))


if __name__ == "__main__":
    main()
