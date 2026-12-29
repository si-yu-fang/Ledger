import io
import json
import random
import resource
import subprocess
import sys
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def photo(seed):
    rng = random.Random(seed)
    paper = Image.new("RGB", (900, 2100), (238, 234, 228))
    draw, font = ImageDraw.Draw(paper), ImageFont.load_default(30)
    prices = [rng.randint(500, 9900) for _ in range(38)]
    money = lambda cents: f"{cents // 100},{cents % 100:02}"
    total = sum(prices)
    lines = [("Corner Market", ""), ("Main street 12", ""), ("2026-12-20 14:05", "")]
    lines += [(f"Item number {i}", money(p)) for i, p in enumerate(prices, 1)]
    lines += [("TOTAL DKK", money(total)), ("CARD", money(total)), ("Thank you", "")]
    for i, (left, right) in enumerate(lines):
        draw.text((60, 40 + i * 45), left, (50, 50, 55), font)
        draw.text((840, 40 + i * 45), right, (50, 50, 55), font, anchor="ra")
    table = Image.new("RGB", (1650, 2200), (120, 112, 104))
    paper = paper.rotate(rng.uniform(-4, 4), Image.Resampling.BICUBIC, expand=True, fillcolor=(120, 112, 104))
    table.paste(paper, (350, 20))
    out = io.BytesIO()
    table.filter(ImageFilter.GaussianBlur(0.8)).save(out, "JPEG", quality=80)
    return out.getvalue(), total / 100


count = int(sys.argv[1]) if len(sys.argv) > 1 else 10
right, times = 0, []
for seed in range(count):
    data, total = photo(seed)
    start = time.time()
    done = subprocess.run([sys.executable, "-m", "projects.ledger.receipt"], input=data, capture_output=True)
    times.append(time.time() - start)
    found = json.loads(done.stdout) if done.returncode == 0 else {}
    right += found.get("amount") == total
    print(f"photo {seed + 1}: {times[-1]:.1f} s, {'right' if found.get('amount') == total else f'WRONG, exit code {done.returncode}'}", flush=True)
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
print(f"RESULT {right}/{count} right, average {sum(times) / count:.1f} s, slowest {max(times):.1f} s, memory {peak} MB")
sys.exit(right != count)
