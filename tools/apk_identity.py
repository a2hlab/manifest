#!/usr/bin/env python3
"""apk_identity.py <apk> <out.png>: print the app's label and write its launcher icon as a 192x192 PNG, for the app's
own name and icon on the OH home screen (make_managed_bundle.py --label/--icon). Uses aapt2 for the manifest and
resources. An adaptive icon (Android 8+) is its background (a colour or a bitmap) with the foreground bitmap on top;
a vector-only layer is skipped (no renderer here). Prints LABEL=<label> and ICON=<path> or ICON=none."""
import io, os, re, shutil, subprocess, sys, zipfile
from PIL import Image

AAPT2 = os.environ.get('AAPT2') or shutil.which('aapt2') or 'aapt2'
DENSITY = ['xxxhdpi', 'xxhdpi', 'xhdpi', 'hdpi', 'mdpi', 'anydpi', '']


def run(*args):
    return subprocess.run([AAPT2, *args], capture_output=True, text=True, errors='replace').stdout


def resource_files(apk, ref):
    """Files of a resource reference (@0x7f...), best density first."""
    rid = ref.lstrip('@').lower()
    out = run('dump', 'resources', apk)
    files, take = [], False
    for line in out.splitlines():
        m = re.match(r'\s*resource (0x[0-9a-f]+) ', line)
        if m:
            take = m.group(1) == rid
            continue
        if take:
            f = re.search(r'\(file\) (\S+)', line)
            c = re.search(r'#([0-9a-f]{6,8})', line) if 'color' in line or '#' in line else None
            if f:
                files.append(f.group(1))
            elif c:
                files.append('#' + c.group(1))
    def rank(p):
        for i, d in enumerate(DENSITY):
            if d and d in p:
                return i
        return len(DENSITY)
    return sorted(files, key=rank)


def bitmap(apk, path):
    with zipfile.ZipFile(apk) as z:
        try:
            return Image.open(io.BytesIO(z.read(path))).convert('RGBA')
        except Exception:
            return None


def layer(apk, ref):
    """An adaptive-icon layer as an image or a colour."""
    for f in resource_files(apk, ref):
        if f.startswith('#'):
            v = f[1:]
            if len(v) == 8:
                v = v[2:]
            return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4)) + (255,)
        if f.endswith(('.png', '.webp', '.jpg')):
            img = bitmap(apk, f)
            if img:
                return img
    return None


def icon(apk):
    badging = run('dump', 'badging', apk)
    label = (re.search(r"application-label:'([^']*)'", badging) or re.search(r"application: label='([^']*)'", badging))
    label = label.group(1) if label else ''
    paths = re.findall(r"application-icon-\d+:'([^']+)'", badging)
    bitmaps = [p for p in paths if p.endswith(('.png', '.webp', '.jpg'))]
    if bitmaps:
        img = bitmap(apk, bitmaps[-1])   # the densest one is listed last
        if img:
            return label, img
    # The same icon resource usually has bitmap versions for Android before 8 (mipmap-*-v4): they show the whole
    # icon, where an adaptive icon's foreground may be a vector this script cannot draw.
    tree = run('dump', 'xmltree', '--file', 'AndroidManifest.xml', apk)
    app = tree[tree.find('E: application'):]
    ref = re.search(r'android:icon\(0x[0-9a-f]+\)=(@0x[0-9a-f]+)', app)
    if ref:
        for f in resource_files(apk, ref.group(1)):
            if f.endswith(('.png', '.webp', '.jpg')):
                img = bitmap(apk, f)
                if img:
                    return label, img
    xmls = [p for p in paths if p.endswith('.xml')]
    if xmls:
        tree = run('dump', 'xmltree', '--file', xmls[-1], apk)
        bg = re.search(r'E: background.*?drawable\(0x[0-9a-f]+\)=(@0x[0-9a-f]+)', tree, re.S)
        fg = re.search(r'E: foreground.*?drawable\(0x[0-9a-f]+\)=(@0x[0-9a-f]+)', tree, re.S)
        size = 432
        canvas = Image.new('RGBA', (size, size), (255, 255, 255, 255))
        if bg:
            b = layer(apk, bg.group(1))
            if isinstance(b, tuple):
                canvas = Image.new('RGBA', (size, size), b)
            elif b is not None:
                canvas = b.resize((size, size))
        drawn = False
        if fg:
            f = layer(apk, fg.group(1))
            if isinstance(f, Image.Image):
                canvas.alpha_composite(f.resize((size, size)))
                drawn = True
            elif f is None and not bg:
                return label, None
        if not drawn and label:
            # A vector foreground: the app's initial on its background, so the icon still tells the apps apart.
            from PIL import ImageDraw, ImageFont
            try:
                font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 220)
            except OSError:
                font = ImageFont.load_default()
            draw = ImageDraw.Draw(canvas)
            letter = label.strip()[:1].upper()
            box = draw.textbbox((0, 0), letter, font=font)
            r, g, b, _ = canvas.getpixel((size // 2, size // 2))
            ink = (0, 0, 0, 255) if (r * 299 + g * 587 + b * 114) / 1000 > 160 else (255, 255, 255, 255)
            draw.text(((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]), letter,
                      font=font, fill=ink)
        return label, canvas
    return label, None


def main():
    apk, out = sys.argv[1], sys.argv[2]
    label, img = icon(apk)
    print('LABEL=' + label)
    if img is None:
        print('ICON=none')
        return
    img = img.resize((192, 192), Image.LANCZOS)
    img.save(out, 'PNG')
    print('ICON=' + out)


if __name__ == '__main__':
    main()
