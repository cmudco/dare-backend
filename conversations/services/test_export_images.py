import base64
from io import BytesIO
from types import SimpleNamespace

from django.test import SimpleTestCase
from PIL import Image

from conversations.services.export_images import image_data_urls


class _Stored:
    def __init__(self, data=None):
        self.data = data

    def open(self, mode):
        if self.data is None:
            raise FileNotFoundError("gone")
        return BytesIO(self.data)


def _file(file_type, data=None, file_id=1):
    return SimpleNamespace(id=file_id, file_type=file_type, file=_Stored(data))


def _png():
    out = BytesIO()
    Image.new("RGB", (4, 3), "red").save(out, "PNG")
    return out.getvalue()


class ImageDataUrlsTests(SimpleTestCase):
    def test_inlines_images_and_skips_other_and_missing_files(self):
        png = _png()
        urls = image_data_urls(
            [
                _file("image/png", png),
                _file("application/vnd.ms-excel", b"PK"),
                _file(None, b"x"),
                _file("image/png", None, file_id=9),
            ]
        )
        self.assertEqual(
            urls, ["data:image/png;base64," + base64.b64encode(png).decode("ascii")]
        )

    def test_converts_formats_a_pdf_cannot_show(self):
        out = BytesIO()
        Image.new("RGB", (4, 3), "blue").save(out, "BMP")
        [url] = image_data_urls([_file("image/bmp", out.getvalue())])
        self.assertTrue(url.startswith("data:image/png;base64,"))
