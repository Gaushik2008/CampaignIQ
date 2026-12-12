import base64
from io import BytesIO
from math import ceil

import av
from evidence import media
from PIL import Image, ImageDraw, ImageOps


def frames(path, windows):
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        origin = stream.start_time or 0
        duration = (
            float(stream.duration * stream.time_base) * 1000
            if stream.duration
            else video.duration / 1000
        )
        windows = windows or [(0, min(duration, 8000)), (max(0, duration - 2000), duration)]
        targets = sorted({a + (b - a) * fraction for a, b in windows for fraction in (0.12, 0.5, 0.87)})
        for frame in video.decode(stream):
            ms = float((frame.pts - origin) * stream.time_base) * 1000
            if ms >= targets[0]:
                while targets and targets[0] <= ms:
                    targets.pop(0)
                if any(a <= ms < b for a, b in windows):
                    yield f"{ms / 1000:.3f}s", frame.to_image()
                if not targets:
                    break


def sheet(path, windows):
    if path.suffix == ".mp4":
        samples = list(frames(path, windows))
        if not samples:
            raise ValueError("No frames inside playback window")
        image = Image.new("RGB", (3 * 448, ceil(len(samples) / 3) * 472), "white")
        draw = ImageDraw.Draw(image)
        for i, (label, frame) in enumerate(samples):
            frame.thumbnail((448, 448))
            x, y = (i % 3) * 448, (i // 3) * 472
            image.paste(frame, (x, y + 22))
            draw.text((x + 5, y + 4), label, fill="black")
        labels = [s[0] for s in samples]
    else:
        with Image.open(path) as src:
            image = ImageOps.exif_transpose(src).convert("RGB")
        image.thumbnail((1280, 1280))
        labels = ["still"]
    buf = BytesIO()
    image.save(buf, "JPEG", quality=90)
    return labels, base64.b64encode(buf.getvalue()).decode()


def inspect(e, ids, client):
    observations = []
    for ad in dict.fromkeys(ids):
        for name in (e["ads"][ad]["media_path"] or "").splitlines():
            for d in e["deliveries"]:
                if d["ad_id"] != ad:
                    continue
                windows = sorted(
                    (s["segment_start_ms"], s["segment_end_ms"])
                    for s in e["video_segment_metrics"]
                    if s["delivery_id"] == d["delivery_id"]
                )
                labels, data = sheet(media(name), windows)
                prompt = (
                    "Inspect only visible content. Give concise, literal details of products, scene, "
                    "framing, actions, logos, and exact readable text per timestamp or still. "
                    "Flag uncertainty. Never infer audio, performance or unseen content. "
                    "Use JSON {observation:string}. Labels: " + str(labels)
                )
                answer = client.ask(prompt, image=data, fields={"observation": str})
                observations.append(
                    dict(
                        ad_id=ad,
                        delivery_id=d["delivery_id"],
                        asset=name,
                        windows_ms=windows,
                        timestamps=labels,
                        **answer,
                    )
                )
    return observations
