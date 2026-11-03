import io
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from PIL import Image, ImageChops

from .protected_image_storage import ProtectedImageStorage, watermark_image


def make_test_image():
    image = Image.new("RGB", (480, 320), color=(60, 120, 180))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class ProtectedImageStorageTests(SimpleTestCase):
    def test_watermark_adds_visible_content_and_outputs_jpeg(self):
        source = make_test_image()
        watermarked = watermark_image(source)

        with Image.open(io.BytesIO(source)) as original:
            original_pixels = original.convert("RGB")
        with Image.open(io.BytesIO(watermarked)) as result:
            self.assertEqual(result.format, "JPEG")
            self.assertEqual(result.size, original_pixels.size)
            self.assertIsNotNone(ImageChops.difference(original_pixels, result).getbbox())

    def test_upload_stores_original_and_watermarked_copy_as_authenticated_assets(self):
        with override_settings(IN_TESTS=False), patch(
            "boarding.protected_image_storage.cloudinary.uploader.upload",
            side_effect=[{"format": "png"}, {"format": "jpg"}],
        ) as upload:
            name = ProtectedImageStorage()._save(
                "uploads/photo.png",
                ContentFile(make_test_image()),
            )

        self.assertRegex(name, r"^protected/watermarked/[0-9a-f]{32}\.jpg$")
        self.assertEqual(upload.call_count, 2)
        for call in upload.call_args_list:
            self.assertEqual(call.kwargs["type"], "authenticated")
            self.assertEqual(call.kwargs["resource_type"], "image")

    def test_legacy_image_urls_are_not_exposed_publicly(self):
        with override_settings(IN_TESTS=False):
            self.assertEqual(ProtectedImageStorage().url("site_pages/legacy.jpg"), "")
