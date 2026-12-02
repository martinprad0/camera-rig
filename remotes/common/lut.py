"""Viewing LUTs for the liveview: a flat picture profile (S-Log2, S-Log3, HLG, Cine1-4) shown as a normal Rec.709
picture, computed here for this screen only. The camera records exactly what it would without it.

    lut = resolve(choice, picture_profile)     # a Lut, or None for "no LUT needed"
    texture = apply(jpeg, lut)                 # Gdk.Texture of the graded frame (None if the JPEG will not decode)

A Lut is a 1-D curve (the same 256-entry table for R, G and B, applied with bytes.translate, so a 1024 x 680 frame
costs ~5 ms to decode and ~4 ms to grade) plus a saturation boost for the wide-gamut profiles (GdkPixbuf's
saturate_and_pixelate, also in C): there is no 3x3 gamut matrix, so hues are close but not exact, which is fine for
framing and exposure and not for judging colour.

Each curve decodes the profile's signal to scene reflectance (0.18 = middle grey, Sony's published formulas; the
liveview's 8-bit value is taken as the 10-bit code value / 1023), then encodes that as Rec.709 with a soft shoulder
above 0.6 so highlights roll off instead of clipping. Middle grey lands at 41 % like a normal camera profile.

`linear` (256 floats) is the same decode without the display step: the exposure meter uses it, so it still reads
0 EV on a correctly exposed log picture.
"""
import math

import gi
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib     # noqa: E402


def _slog3(x):
    cv = x * 1023
    if cv >= 171.2102946929:
        return 10 ** ((cv - 420) / 261.5) * 0.19 - 0.01
    return (cv - 95) * 0.01125 / (171.2102946929 - 95)


def _slog2(x):
    y = (x * 1023 - 64) / 876                                  # legal-range code value
    s = 10 ** ((y - 0.646596) / 0.432699) - 0.037584 if y >= 0.030001222851889303 else (y - 0.030001222851889303) / 5.0
    return s * 219 / 155 * 0.9                                  # to reflectance


HLG_A, HLG_B, HLG_C = 0.17883277, 0.28466892, 0.55991073
HLG_GAIN = 0.9 / ((math.exp((0.75 - HLG_C) / HLG_A) + HLG_B) / 12)   # HLG reference white (75 %) = 90 % reflectance


def _hlg(x):
    e = x * x / 3 if x <= 0.5 else (math.exp((x - HLG_C) / HLG_A) + HLG_B) / 12
    return e * HLG_GAIN


def _cine(lmax, clip, grey):
    """Sony's hypergammas, as a power law through their published points: `lmax` = the dynamic range (4.6 = 460 %),
    `clip` = the top output level, `grey` = where 18 % grey sits. Close enough to undo their flatness for viewing."""
    g = math.log(grey / clip) / math.log(0.18 / lmax)
    return lambda x: lmax * (min(x, clip) / clip) ** (1 / g)


def _display(lin):
    """Scene reflectance -> Rec.709 signal 0..1, with a shoulder from 0.6 so values up to ~3 still show some detail."""
    if lin <= 0:
        return 0.0
    if lin > 0.6:
        lin = 0.6 + 0.4 * (1 - math.exp(-(lin - 0.6) / 0.4))
    return 4.5 * lin if lin < 0.018 else 1.099 * lin ** 0.45 - 0.099


class Lut:
    def __init__(self, key, label, decode, saturation):
        self.key, self.label, self.saturation = key, label, saturation
        self.linear = [max(0.0, decode(v / 255)) for v in range(256)]
        self.table = bytes(max(0, min(255, round(_display(lin) * 255))) for lin in self.linear)


LUTS = {lut.key: lut for lut in (
    Lut("slog3cine", "S-Log3 · S-Gamut3.Cine", _slog3, 1.3),
    Lut("slog3", "S-Log3 · S-Gamut3", _slog3, 1.4),
    Lut("slog2", "S-Log2 · S-Gamut", _slog2, 1.4),
    Lut("hlg", "HLG / HLG1-3 · BT.2020", _hlg, 1.2),
    Lut("cine1", "Cine1", _cine(4.6, 1.09, 0.33), 1.0),
    Lut("cine2", "Cine2", _cine(4.6, 1.00, 0.30), 1.0),
    Lut("cine3", "Cine3", _cine(3.25, 1.09, 0.40), 1.0),
    Lut("cine4", "Cine4", _cine(3.25, 1.00, 0.36), 1.0),
)}

# The ZV-E10's picture profiles as they ship; PP1-PP4 (Movie, Still, ITU709) already look normal and need no LUT.
# A profile whose gamma was changed in the camera is not visible over PTP: pick that gamma by hand instead of Auto.
PROFILE_LUT = {1: None, 2: None, 3: None, 4: None, 5: "cine1", 6: "cine2", 7: "slog2", 8: "slog3cine", 9: "slog3",
               10: "hlg"}
PROFILE_GAMMA = {1: "Movie", 2: "Still", 3: "ITU709", 4: "ITU709", 5: "Cine1", 6: "Cine2", 7: "S-Log2", 8: "S-Log3",
                 9: "S-Log3", 10: "HLG2"}

# The feed's LUT menu: (setting value, menu label)
CHOICES = (("off", "LUT off"), ("auto", "LUT auto (camera's PP)"),
           ("slog3cine", "PP8 · S-Log3 (S-Gamut3.Cine)"), ("slog3", "PP9 · S-Log3 (S-Gamut3)"),
           ("slog2", "PP7 · S-Log2"), ("hlg", "PP10 · HLG (HLG1-3)"),
           ("cine1", "PP5 · Cine1"), ("cine2", "PP6 · Cine2"), ("cine3", "Cine3"), ("cine4", "Cine4"))


def resolve(choice, profile):
    """The Lut for a menu choice; "auto" follows the camera's picture profile (0 = off, 1-10 = PP1-PP10)."""
    if choice == "auto":
        choice = PROFILE_LUT.get(profile)
    return LUTS.get(choice)


def apply(jpeg, lut):
    """JPEG -> Gdk.Texture, graded through `lut` (None = as it is)."""
    if lut is None:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(jpeg))
    loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
    try:
        loader.write(jpeg)
        loader.close()
    except GLib.Error:
        return None
    pb = loader.get_pixbuf()
    w, h, stride, alpha = pb.get_width(), pb.get_height(), pb.get_rowstride(), pb.get_has_alpha()
    graded = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pb.get_pixels().translate(lut.table)),
                                             GdkPixbuf.Colorspace.RGB, alpha, 8, w, h, stride)
    if lut.saturation != 1.0:
        out = graded.copy()
        graded.saturate_and_pixelate(out, lut.saturation, False)
        graded = out
    fmt = Gdk.MemoryFormat.R8G8B8A8 if alpha else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(w, h, fmt, GLib.Bytes.new(graded.get_pixels()), graded.get_rowstride())
