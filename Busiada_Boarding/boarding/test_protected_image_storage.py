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


def make_animated_test_image():
    frames = [
        Image.new("RGB", (480, 320), color=color)
        for color in ((60, 120, 180), (180, 120, 60))
    ]
    output = io.BytesIO()
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=[100, 200],
        loop=0,
    )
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

    def test_animated_images_keep_all_watermarked_frames(self):
        source = make_animated_test_image()
        watermarked = watermark_image(source)

        with Image.open(io.BytesIO(source)) as original, Image.open(
            io.BytesIO(watermarked)
        ) as result:
            self.assertEqual(result.format, "GIF")
            self.assertEqual(result.n_frames, original.n_frames)
            for frame_number in range(result.n_frames):
                original.seek(frame_number)
                result.seek(frame_number)
                original_crop = original.convert("RGB").crop((0, 250, 480, 320))
                result_crop = result.convert("RGB").crop((0, 250, 480, 320))
                self.assertIsNotNone(
                    ImageChops.difference(original_crop, result_crop).getbbox()
                )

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

    def test_public_url_is_a_signed_private_original_not_watermarked_copy(self):
        storage = ProtectedImageStorage()
        with override_settings(IN_TESTS=False), patch(
            "boarding.protected_image_storage.cloudinary.api.resource",
            return_value={"format": "png"},
        ) as resource, patch(
            "boarding.protected_image_storage.signed_private_url",
            return_value="https://example.test/clean-original.png",
        ) as signed_url:
            url = storage.url("protected/watermarked/abc123.jpg")

        self.assertEqual(url, "https://example.test/clean-original.png")
        resource.assert_called_once_with(
            "protected/originals/abc123",
            resource_type="image",
            type="authenticated",
        )
        signed_url.assert_called_once_with("protected/originals/abc123", "png")
