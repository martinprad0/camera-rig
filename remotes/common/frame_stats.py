"""What is in a liveview frame, computed here from the JPEG (the camera does not report any of it over Wi-Fi).

    stats = analyse(jpeg_bytes)       # None if the JPEG cannot be decoded

The frame is decoded at ~96 px wide (libjpeg scales while it decodes, so this is cheap) and every pixel is visited
in plain Python: no numpy on the host. At 96 x 64 that is ~6000 pixels, a few ms per frame.

    luma, red, green, blue   HIST_BINS-bin histograms, each summing to 1 (Rec. 709 luma of the sRGB values)
    hue                      HUE_BINS bins of 360 / HUE_BINS degrees; each pixel adds its saturation x value, so
                             greys, blacks and whites add nothing; NOT normalised (its total says how colourful)
    ev                       log2(mean linear luminance / 0.18): 0 = the frame averages middle grey, like the
                             camera's metered-manual scale with average metering; clamped to +-6. `linear` (256
                             floats, e.g. common/lut.py's decode of S-Log3) replaces the sRGB decode, so a log
                             picture meters as the scene it shows rather than as the flat picture
    clip_hi, clip_lo         fraction of pixels with any channel >= 250 / all channels <= 5
"""
import math

import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib     # noqa: E402

HIST_BINS = 64
HUE_BINS = 36
WIDTH = 96
MIDDLE_GREY = 0.18

_LINEAR = [((c / 255) / 12.92) if c <= 10 else (((c / 255) + 0.055) / 1.055) ** 2.4 for c in range(256)]
_BIN = [c * HIST_BINS // 256 for c in range(256)]


class Stats:
    __slots__ = ("luma", "red", "green", "blue", "hue", "ev", "clip_hi", "clip_lo", "size")


def decode_small(jpeg, width=WIDTH):
    """JPEG -> a small GdkPixbuf, or None."""
    loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")

    def on_size(ld, w, h):
        if w > width:
            ld.set_size(width, max(1, round(h * width / w)))

    loader.connect("size-prepared", on_size)
    try:
        loader.write(jpeg)
        loader.close()
    except GLib.Error:
        return None
    return loader.get_pixbuf()


def analyse(jpeg, linear=None):
    pb = decode_small(jpeg)
    if pb is None:
        return None
    w, h, n, stride = pb.get_width(), pb.get_height(), pb.get_n_channels(), pb.get_rowstride()
    px = pb.get_pixels()
    luma, red, green, blue = [0] * HIST_BINS, [0] * HIST_BINS, [0] * HIST_BINS, [0] * HIST_BINS
    hue = [0.0] * HUE_BINS
    lin_sum, hi, lo = 0.0, 0, 0
    lin, bins = linear or _LINEAR, _BIN
    for y in range(h):
        row = y * stride
        for i in range(row, row + w * n, n):
            r, g, b = px[i], px[i + 1], px[i + 2]
            red[bins[r]] += 1
            green[bins[g]] += 1
            blue[bins[b]] += 1
            luma[bins[(54 * r + 183 * g + 19 * b) >> 8]] += 1
            lin_sum += 0.2126 * lin[r] + 0.7152 * lin[g] + 0.0722 * lin[b]
            mx, mn = max(r, g, b), min(r, g, b)
            if mx >= 250:
                hi += 1
            elif mx <= 5:
                lo += 1
            d = mx - mn
            if d > 12:                                   # enough colour for the hue to mean anything
                if mx == r:
                    hh = ((g - b) / d) % 6
                elif mx == g:
                    hh = (b - r) / d + 2
                else:
                    hh = (r - g) / d + 4
                hue[int(hh * HUE_BINS / 6) % HUE_BINS] += (d / mx) * (mx / 255)
    total = w * h
    s = Stats()
    s.luma, s.red, s.green, s.blue = ([v / total for v in hist] for hist in (luma, red, green, blue))
    s.hue = [v / total for v in hue]
    mean = lin_sum / total
    s.ev = max(-6.0, min(6.0, math.log2(mean / MIDDLE_GREY))) if mean > 0 else -6.0
    s.clip_hi, s.clip_lo = hi / total, lo / total
    s.size = (w, h)
    return s
