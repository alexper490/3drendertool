import numpy as np
import pymupdf
import pytest
import tifffile
from PIL import Image

from sole2cad.config import Config
from sole2cad.ingest import ingest, is_confidential, sniff
from sole2cad.ingest.raster import estimate_skew, load_raster, rotate_white


def _drawing(h=120, w=200) -> np.ndarray:
    img = np.full((h, w, 3), 255, np.uint8)
    img[20:100, 30:32] = 0  # a black vertical line
    img[50:52, 30:170] = (220, 30, 30)  # a red horizontal line
    return img


def test_sniff_magic_bytes(tmp_path):
    rgb = _drawing()
    Image.fromarray(rgb).save(tmp_path / "a.png")
    Image.fromarray(rgb).save(tmp_path / "a.jpg")
    tifffile.imwrite(tmp_path / "a.tif", rgb)
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "a.pdf")
    # wrong extensions must not matter
    (tmp_path / "a.png").rename(tmp_path / "png_named.dat")
    assert sniff(tmp_path / "png_named.dat") == "png"
    assert sniff(tmp_path / "a.jpg") == "jpg"
    assert sniff(tmp_path / "a.tif") == "tiff"
    assert sniff(tmp_path / "a.pdf") == "pdf"
    (tmp_path / "x.bin").write_bytes(b"hello world")
    assert sniff(tmp_path / "x.bin") == "unknown"


@pytest.mark.parametrize(
    "variant",
    [
        "rgb8_lzw",
        "gray16",
        "rgba_assoc",
        "rgba_unassoc",
        "cmyk",
        "multipage",
        "bilevel_minwhite",
        "palette",
    ],
)
def test_tiff_variants(tmp_path, variant):
    rgb = _drawing()
    fp = tmp_path / f"{variant}.tif"
    if variant == "rgb8_lzw":
        tifffile.imwrite(fp, rgb, compression="lzw")
    elif variant == "gray16":
        g = (rgb.mean(axis=2) * 257).astype(np.uint16)
        tifffile.imwrite(fp, g, compression="zlib")
    elif variant in ("rgba_assoc", "rgba_unassoc"):
        a = np.full(rgb.shape[:2], 255, np.uint8)
        a[:, :20] = 0  # transparent strip must become white
        rgba = np.dstack([rgb, a])
        if variant == "rgba_assoc":
            rgba[..., :3] = (rgba[..., :3].astype(np.uint16) * a[..., None] // 255).astype(np.uint8)
        tifffile.imwrite(
            fp,
            rgba,
            photometric="rgb",
            extrasamples=[1 if variant == "rgba_assoc" else 2],
            compression="lzw",
        )
    elif variant == "cmyk":
        k = 255 - rgb.min(axis=2)
        cmyk = np.zeros(rgb.shape[:2] + (4,), np.uint8)
        cmyk[..., 3] = k
        tifffile.imwrite(fp, cmyk, photometric="separated")
    elif variant == "multipage":
        tifffile.imwrite(fp, np.stack([rgb, rgb[::-1]]), photometric="rgb")
    elif variant == "bilevel_minwhite":
        bw = rgb.mean(axis=2) < 128  # True = ink; bool -> 1-bit TIFF
        tifffile.imwrite(fp, bw, photometric="miniswhite")
    elif variant == "palette":
        im = Image.fromarray(rgb).convert("P", palette=Image.Palette.ADAPTIVE, colors=8)
        im.save(fp, compression="tiff_lzw")
    pages = load_raster(fp, "tiff")
    assert len(pages) == (2 if variant == "multipage" else 1)
    out = pages[0].rgb
    assert out.dtype == np.uint8 and out.ndim == 3 and out.shape[2] == 3
    assert out.shape[:2] == rgb.shape[:2]
    # black line stays dark, background stays light
    assert out[60, 30].mean() < 80, variant
    assert out[10, 100].mean() > 200, variant
    if variant.startswith("rgba"):
        assert out[60, 5].mean() > 245  # transparent -> white


def test_png_with_alpha_and_jpg(tmp_path):
    rgb = _drawing()
    a = np.full(rgb.shape[:2], 255, np.uint8)
    a[:, :20] = 0
    Image.fromarray(np.dstack([rgb, a]), "RGBA").save(tmp_path / "a.png")
    out = load_raster(tmp_path / "a.png", "png")[0].rgb
    assert out[60, 5].mean() > 245 and out[60, 30].mean() < 80
    Image.fromarray(rgb).save(tmp_path / "a.jpg", quality=95)
    out = load_raster(tmp_path / "a.jpg", "jpg")[0].rgb
    assert out[60, 30].mean() < 90


def test_deskew_estimate():
    img = np.full((600, 800, 3), 255, np.uint8)
    img[100:103, 50:750] = 0
    img[300:303, 50:750] = 0
    img[500:503, 50:750] = 0
    img[50:550, 400:403] = 0
    rot = rotate_white(img, -3.0)  # rotate content by +3 deg CCW
    ang, n = estimate_skew(rot)
    assert n >= 3
    assert abs(ang - 3.0) < 0.5


def test_confidential_patterns(tmp_path):
    assert is_confidential("samples/ProjectX2.0_OutsoleTechPack.pdf", ["ProjectX*"])
    assert is_confidential("projectx_v3.pdf", ["ProjectX*"])  # case-insensitive
    assert not is_confidential("trail_sketch.tif", ["ProjectX*"])
    assert is_confidential("renamed.pdf", ["ProjectX*"], {"title": "ProjectX 2.0 outsole"})
    assert is_confidential("Outsole_CONFIDENTIAL.pdf", ["*confidential*"])  # the default


def test_ingest_pdf_classifies_and_renders(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    shape = page.new_shape()
    for i in range(30):
        shape.draw_line((10 + i * 5, 10), (10 + i * 5, 150))
    shape.finish(color=(0, 0, 0), width=0.5)
    shape.commit()
    doc.new_page(width=300, height=200)  # empty page
    fp = tmp_path / "v.pdf"
    doc.save(fp)
    res = ingest(fp, Config(), tmp_path / "out")
    assert res.source.kind == "pdf"
    assert res.source.page_classes == ["vector", "empty"]
    assert res.pages[0].rgb.shape[1] == pytest.approx(300 / 72 * 300, abs=2)
    assert (tmp_path / "out" / "pages" / "page_000.png").is_file()
    assert not res.source.confidential
