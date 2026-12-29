from pathlib import Path
from unittest import mock

import pytest
from PIL import Image
from PIL import ImageFilter

from paperless_tesseract.picture_check import picture_has_text

SAMPLES = Path(__file__).parent / "samples"


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_scan_however_it_lies(tmp_path, angle):
    path = tmp_path / "scan.png"
    with Image.open(SAMPLES / "simple.png") as image:
        image.convert("RGB").rotate(angle, expand=True).save(path)
    assert picture_has_text(path, "eng")


def test_text_on_transparent_ground(tmp_path):
    with Image.open(SAMPLES / "simple.png") as image:
        ink = image.convert("L").point(lambda v: 255 - v)
    for color in ((0, 0, 0), (255, 255, 255)):
        picture = Image.new("RGBA", ink.size, (*color, 0))
        picture.putalpha(ink)
        path = tmp_path / "logo.png"
        picture.save(path)
        assert picture_has_text(path, "eng"), color


def test_pictures(tmp_path):
    texture = Image.effect_noise((1200, 800), 90).filter(ImageFilter.GaussianBlur(5))
    for name, image in (
        ("texture.jpg", texture),
        ("gradient.png", Image.linear_gradient("L").resize((1000, 700))),
        ("icon.png", texture.resize((48, 48))),
    ):
        path = tmp_path / name
        image.save(path)
        assert not picture_has_text(path, "eng"), name


def test_in_doubt_there_is_text(tmp_path):
    damaged = tmp_path / "a.jpg"
    damaged.write_bytes(b"\xff\xd8\xff not a picture")
    assert picture_has_text(damaged, "eng")
    with mock.patch("subprocess.run", side_effect=OSError("no tesseract")):
        assert picture_has_text(SAMPLES / "simple.png", "eng")
    # Several pages are a scan, whatever is on the first of them.
    with mock.patch("subprocess.run") as run:
        assert picture_has_text(SAMPLES / "multi-page-images.tiff", "eng")
    run.assert_not_called()
