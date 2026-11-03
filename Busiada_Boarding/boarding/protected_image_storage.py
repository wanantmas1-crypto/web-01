import io
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import cloudinary.api
import cloudinary.uploader
import cloudinary.utils
import requests
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.deconstruct import deconstructible
from PIL import Image, ImageDraw, ImageFont, ImageOps


logger = logging.getLogger(__name__)
WATERMARK_TEXT = "Busiada Girls Senior School"
SIGNED_URL_TTL_SECONDS = 15 * 60
REQUEST_TIMEOUT = (15, 120)
PROTECTED_PREFIX = "protected/watermarked/"
ORIGINAL_PREFIX = "protected/originals/"


def _split_protected_name(name):
    public_id, extension = os.path.splitext(name)
    if not public_id.startswith(PROTECTED_PREFIX) or not extension:
        return None, None
    return public_id, extension.lstrip(".").lower()


def _watermark_frame(source):
    image = ImageOps.exif_transpose(source).convert("RGBA")
    width, height = image.size
    font_size = max(14, min(48, int(width * 0.035)))
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", font_size)
    except OSError:
        font = ImageFont.load_default()

    draw = ImageDraw.Draw(image, "RGBA")
    bounds = draw.textbbox((0, 0), WATERMARK_TEXT, font=font, stroke_width=1)
    text_width = bounds[2] - bounds[0]
    text_height = bounds[3] - bounds[1]
    padding_x = max(10, int(font_size * 0.55))
    padding_y = max(6, int(font_size * 0.3))
    margin = max(10, int(min(width, height) * 0.035))
    left = max(0, (width - text_width) // 2 - padding_x)
    top = max(0, height - text_height - margin - padding_y * 2)
    right = min(width, left + text_width + padding_x * 2)
    bottom = min(height, top + text_height + padding_y * 2)

    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=max(4, padding_y),
        fill=(0, 0, 0, 125),
    )
    draw.text(
        (left + padding_x, top + padding_y - bounds[1]),
        WATERMARK_TEXT,
        font=font,
        fill=(255, 255, 255, 225),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 150),
    )
    return image


def watermark_image(image_bytes):
    with Image.open(io.BytesIO(image_bytes)) as source:
        if getattr(source, "n_frames", 1) > 1:
            image_info = source.info.copy()
            frames = []
            durations = []
            for frame_number in range(source.n_frames):
                source.seek(frame_number)
                frames.append(_watermark_frame(source.copy()).convert("RGB"))
                durations.append(source.info.get("duration", 100))

            output = io.BytesIO()
            frames[0].save(
                output,
                format="GIF",
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=image_info.get("loop", 0),
                disposal=2,
                optimize=False,
            )
            return output.getvalue()

        image = _watermark_frame(source)

    output = io.BytesIO()
    image.convert("RGB").save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue()


def signed_private_url(public_id, image_format, ttl=SIGNED_URL_TTL_SECONDS):
    expires_at = int((datetime.now(timezone.utc) + timedelta(seconds=ttl)).timestamp())
    return cloudinary.utils.private_download_url(
        public_id,
        image_format,
        resource_type="image",
        type="authenticated",
        expires_at=expires_at,
    )


@deconstructible
class ProtectedImageStorage(Storage):
    is_protected_image_storage = True

    def __init__(self):
        self._local_storage = FileSystemStorage()

    def _save(self, name, content):
        if settings.IN_TESTS:
            return self._local_storage.save(name, content)

        content.seek(0)
        original_bytes = content.read()
        if not original_bytes:
            raise ValueError("Cannot store an empty image.")

        asset_id = uuid.uuid4().hex
        original_id = f"{ORIGINAL_PREFIX}{asset_id}"
        watermarked_id = f"{PROTECTED_PREFIX}{asset_id}"

        cloudinary.uploader.upload(
            ContentFile(original_bytes),
            public_id=original_id,
            resource_type="image",
            type="authenticated",
            overwrite=False,
            invalidate=True,
        )
        try:
            watermarked_bytes = watermark_image(original_bytes)
            response = cloudinary.uploader.upload(
                ContentFile(watermarked_bytes),
                public_id=watermarked_id,
                resource_type="image",
                type="authenticated",
                overwrite=False,
                invalidate=True,
            )
            image_format = response["format"]
        except Exception:
            for failed_id in (watermarked_id, original_id):
                try:
                    cloudinary.uploader.destroy(
                        failed_id,
                        resource_type="image",
                        type="authenticated",
                        invalidate=True,
                    )
                except Exception:
                    logger.exception("Could not remove private asset %s after failed upload.", failed_id)
            raise

        return f"{watermarked_id}.{image_format}"

    def _open(self, name, mode="rb"):
        if settings.IN_TESTS:
            return self._local_storage.open(name, mode)
        public_id, image_format = _split_protected_name(name)
        if not public_id:
            raise FileNotFoundError("Legacy images must be migrated before opening from protected storage.")
        response = requests.get(
            signed_private_url(public_id, image_format),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return ContentFile(response.content, name=name)

    def _url_for_id(self, public_id, image_format):
        return signed_private_url(public_id, image_format)

    def url(self, name):
        if settings.IN_TESTS:
            if not self._local_storage.exists(name):
                return ""
            return self._local_storage.url(name)
        public_id, image_format = _split_protected_name(name)
        if not public_id:
            return ""
        return self._url_for_id(public_id, image_format)

    def original_url(self, name):
        public_id, _image_format = _split_protected_name(name)
        if not public_id:
            return ""
        original_id = public_id.replace(PROTECTED_PREFIX, ORIGINAL_PREFIX, 1)
        try:
            resource = cloudinary.api.resource(
                original_id,
                resource_type="image",
                type="authenticated",
            )
        except Exception:
            logger.exception("Could not verify protected original asset.")
            return ""
        return signed_private_url(original_id, resource["format"])

    def delete(self, name):
        if settings.IN_TESTS:
            return self._local_storage.delete(name)
        public_id, _image_format = _split_protected_name(name)
        if not public_id:
            return False
        original_id = public_id.replace(PROTECTED_PREFIX, ORIGINAL_PREFIX, 1)
        watermarked = cloudinary.uploader.destroy(
            public_id,
            resource_type="image",
            type="authenticated",
            invalidate=True,
        )
        original = cloudinary.uploader.destroy(
            original_id,
            resource_type="image",
            type="authenticated",
            invalidate=True,
        )
        return watermarked.get("result") == "ok" and original.get("result") == "ok"

    def exists(self, name):
        if settings.IN_TESTS:
            return self._local_storage.exists(name)
        public_id, _image_format = _split_protected_name(name)
        if not public_id:
            return False
        try:
            cloudinary.api.resource(
                public_id,
                resource_type="image",
                type="authenticated",
            )
        except cloudinary.api.NotFound:
            return False
        return True

    def size(self, name):
        if settings.IN_TESTS:
            return self._local_storage.size(name)
        public_id, _image_format = _split_protected_name(name)
        if not public_id:
            return None
        resource = cloudinary.api.resource(
            public_id,
            resource_type="image",
            type="authenticated",
        )
        return resource["bytes"]

    def get_available_name(self, name, max_length=None):
        if settings.IN_TESTS:
            return self._local_storage.get_available_name(name, max_length)
        return name

    def path(self, name):
        if settings.IN_TESTS:
            return self._local_storage.path(name)
        raise NotImplementedError("Protected Cloudinary images do not have a local filesystem path.")
