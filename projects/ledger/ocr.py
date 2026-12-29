import os
from pathlib import Path

import numpy as np
from PIL import Image

os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime  # noqa: E402

MODELS = Path(__file__).resolve().parent / "models"
DETECT_SIDE = 1280
STRIP_AREA = 100_000
OVERLAP = 64
LINE_HEIGHT = 48


def load(name):
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = min(2, os.process_cpu_count() or 1)
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    options.log_severity_level = 3
    return onnxruntime.InferenceSession(str(MODELS / name), options, providers=["CPUExecutionProvider"])


def tensor(image):
    pixels = np.asarray(image, dtype=np.float32)[:, :, ::-1] / 127.5 - 1
    return pixels.transpose(2, 0, 1)[None]


def heat_map(session, image):
    scale = min(1, DETECT_SIDE / max(image.size))
    width, height = (max(32, round(side * scale / 32) * 32) for side in image.size)
    small = image.resize((width, height), Image.Resampling.BILINEAR)
    step = max(32, STRIP_AREA // width // 32 * 32)
    heat = np.zeros((height, width), dtype=np.float32)
    for top in range(0, height, step):
        start, end = max(0, top - OVERLAP), min(height, top + step + OVERLAP)
        strip = session.run(None, {"x": tensor(small.crop((0, start, width, end)))})[0][0, 0]
        heat[top:top + step] = strip[top - start:top - start + step]
    return heat


def runs(mask):
    edges = np.diff(np.pad(mask, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    rows, starts = np.nonzero(edges == 1)
    return rows, starts, np.nonzero(edges == -1)[1]


def blobs(mask):
    rows, starts, ends = runs(mask)
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(rows, np.arange(mask.shape[0] + 1))
    for y in range(1, mask.shape[0]):
        above, here = first[y - 1], first[y]
        while above < first[y] and here < first[y + 1]:
            if starts[above] <= ends[here] and starts[here] <= ends[above]:
                parent[root(here)] = root(above)
            if ends[above] < ends[here]:
                above += 1
            else:
                here += 1
    groups = {}
    for i in range(len(rows)):
        groups.setdefault(root(i), []).append(i)
    return [(rows[g], starts[g], ends[g]) for g in map(np.array, groups.values())]


def shape(blob):
    rows, starts, ends = blob
    points = np.concatenate([np.stack([starts, rows], 1), np.stack([ends, rows], 1), np.stack([starts, rows + 1], 1), np.stack([ends, rows + 1], 1)])
    weight = (ends - starts).astype(float)
    x, y = (starts + ends) / 2, rows + 0.5
    cx, cy = np.average(x, weights=weight), np.average(y, weights=weight)
    xx = np.average((x - cx) ** 2 + weight**2 / 12, weights=weight)
    yy = np.average((y - cy) ** 2, weights=weight) + 1 / 12
    xy = np.average((x - cx) * (y - cy), weights=weight)
    return points, np.arctan2(2 * xy, xx - yy) / 2, np.sqrt(max(xx, yy) / max(min(xx, yy), 1e-6))


def find_lines(heat):
    found = []
    for blob in blobs(heat > 0.3):
        rows, starts, ends = blob
        area = (ends - starts).sum()
        if area >= 12 and sum(heat[r, a:b].sum() for r, a, b in zip(rows, starts, ends)) / area >= 0.5:
            found.append(shape(blob))
    if not found:
        return []
    middle = heat.shape[1] / 2
    long = [abs(angle) for _, angle, stretch in found if stretch > 4]
    if long and np.median(long) > np.pi / 4:
        found = [(points, angle % np.pi, stretch) for points, angle, stretch in found]
    slope = tilt([(points.mean(0), angle) for points, angle, stretch in found if stretch > 4])
    lines = []
    for points, angle, stretch in found:
        center = points.mean(0)
        usual = slope(center)
        if stretch <= 4 or abs(angle - usual) > 0.35:
            angle = usual
        across = np.array([np.cos(angle), np.sin(angle)])
        down = np.array([-across[1], across[0]])
        a, b = points @ across, points @ down
        width, height = np.ptp(a), np.ptp(b)
        grow = width * height * 1.6 / (2 * (width + height))
        level = center[1] - np.tan(usual) * (center[0] - middle)
        lines.append((a.min() - grow, a.max() + grow, b.min() - grow, b.max() + grow, across, down, level))
    return lines


def tilt(seen):
    if len(seen) < 10:
        usual = float(np.median([angle for _, angle in seen])) if seen else 0.0
        return lambda _: usual
    spots, angles = np.array([[1, *center] for center, _ in seen]), np.array([angle for _, angle in seen])
    near = np.abs(angles - np.median(angles)) < 0.1
    plane = np.linalg.lstsq(spots[near] / [1, 1000, 1000], angles[near], rcond=0.05)[0]
    return lambda center: float(plane @ [1, center[0] / 1000, center[1] / 1000])


def cut(image, line, ratio):
    left, right, top, bottom, across, down, _ = line
    corners = [(across * a + down * b) * ratio for a, b in ((left, top), (left, bottom), (right, bottom), (right, top))]
    width = max(LINE_HEIGHT // 2, round((right - left) / (bottom - top) * LINE_HEIGHT * ratio[0] / ratio[1]))
    return image.transform((min(width, 2400), LINE_HEIGHT), Image.Transform.QUAD, [float(v) for c in corners for v in c], Image.Resampling.BICUBIC)


def spell(session, letters, crop):
    pixels = tensor(crop)
    if pixels.shape[3] < 320:
        pixels = np.pad(pixels, ((0, 0), (0, 0), (0, 0), (0, 320 - pixels.shape[3])))
    odds = session.run(None, {"x": pixels})[0][0]
    best = odds.argmax(1)
    keep = (best > 0) & (best != np.concatenate([[0], best[:-1]]))
    if not keep.any():
        return "", 0.0
    return "".join(letters[i] for i in best[keep]).strip(), float(odds.max(1)[keep].mean())


def read_lines(image):
    detector = load("PP-OCRv6_det_small.onnx")
    heat = heat_map(detector, image)
    lines = find_lines(heat)
    if sum(abs(across[0]) < 0.7 for *_, across, _, _ in lines) > len(lines) / 2:
        image = image.transpose(Image.Transpose.ROTATE_90)
        heat = heat_map(detector, image)
        lines = find_lines(heat)
    del detector
    reader = load("PP-OCRv6_rec_small.onnx")
    letters = ["", *reader.get_modelmeta().custom_metadata_map["character"].splitlines(), " "]
    ratio = np.array(image.size) / np.array(heat.shape[::-1])
    turned = False
    sample = sorted(lines, key=lambda line: line[0] - line[1])[:6]
    crops = [cut(image, line, ratio) for line in sample]
    if crops:
        up = np.mean([spell(reader, letters, c)[1] for c in crops])
        if up < 0.8:
            turned = np.mean([spell(reader, letters, c.transpose(Image.Transpose.ROTATE_180))[1] for c in crops]) > up
    words = []
    for line in lines:
        crop = cut(image, line, ratio)
        text, sure = spell(reader, letters, crop.transpose(Image.Transpose.ROTATE_180) if turned else crop)
        if text and sure >= 0.5:
            left, right, top, bottom, _, _, level = line
            way = -1 if turned else 1
            words.append({"text": text, "sure": sure, "x": float(way * (left + right) / 2), "y": float(way * level), "height": float(bottom - top), "wide": float(right - left)})
    return words


def drop_background(words):
    groups, edge = [], None
    for word in sorted(words, key=lambda w: w["x"] - w["wide"] / 2):
        if groups and word["x"] - word["wide"] / 2 <= edge:
            groups[-1].append(word)
            edge = max(edge, word["x"] + word["wide"] / 2)
        else:
            groups.append([word])
            edge = word["x"] + word["wide"] / 2

    def letters(group):
        return sum(c.isalpha() for w in group for c in w["text"])

    main = max(groups, key=letters, default=[])
    return [w for g in groups if g is main or letters(g) < 0.5 * sum(len(w["text"]) for w in g) for w in g]


def join_rows(words):
    rows = []
    for word in sorted(words, key=lambda w: w["y"]):
        last = rows[-1] if rows else []
        if last and word["y"] - np.mean([w["y"] for w in last]) < 0.45 * min(word["height"], last[0]["height"]):
            last.append(word)
        else:
            rows.append([word])
    return [sorted(row, key=lambda w: w["x"]) for row in rows]
