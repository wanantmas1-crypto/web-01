import os

import cloudinary.uploader
import cloudinary.utils
import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

from boarding.models import Announcement, HistoryImage, Leadership, PageImage, SitePage, SiteSettings
from boarding.protected_image_storage import ProtectedImageStorage, _split_protected_name


IMAGE_FIELDS = (
    (SiteSettings, ("principal_image",)),
    (SitePage, ("featured_image", "background_image")),
    (HistoryImage, ("image",)),
    (PageImage, ("image",)),
    (Announcement, ("image",)),
    (Leadership, ("portrait",)),
)


class Command(BaseCommand):
    help = "Inventory or migrate legacy public school photos to protected, watermarked Cloudinary assets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Perform the migration. Without this flag, only report what would change.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        counts = {"legacy": 0, "protected": 0, "empty": 0, "external": 0}
        storage = ProtectedImageStorage()

        for model, field_names in IMAGE_FIELDS:
            for instance in model.objects.all().iterator():
                for field_name in field_names:
                    image = getattr(instance, field_name)
                    name = image.name
                    if not name:
                        counts["empty"] += 1
                        continue
                    protected_id, _image_format = _split_protected_name(name)
                    if protected_id:
                        counts["protected"] += 1
                        continue

                    counts["legacy"] += 1
                    label = f"{model.__name__}({instance.pk}).{field_name}"
                    if not apply_changes:
                        self.stdout.write(f"Would migrate {label}: {name}")
                        continue

                    try:
                        self._migrate_image(storage, instance, field_name, name)
                    except Exception as exc:
                        raise CommandError(f"Failed to migrate {label}: {exc}") from exc
                    self.stdout.write(self.style.SUCCESS(f"Migrated {label}"))

        external_count = PageImage.objects.exclude(external_url__isnull=True).exclude(
            external_url=""
        ).count()
        counts["external"] = external_count
        self.stdout.write(
            "Image inventory: "
            f"{counts['legacy']} legacy, {counts['protected']} protected, "
            f"{counts['empty']} empty; {counts['external']} external gallery URLs."
        )
        if external_count:
            self.stdout.write(
                self.style.WARNING(
                    "External gallery URLs are not migrated or displayed publicly; replace them "
                    "with uploaded images to apply the watermark."
                )
            )
        if not apply_changes:
            self.stdout.write("Dry run only. Add --apply to migrate legacy images.")

    @staticmethod
    def _migrate_image(storage, instance, field_name, old_name):
        asset_id = os.path.splitext(old_name.replace("\\", "/"))[0]
        image_format = os.path.splitext(old_name)[1].lstrip(".")
        source_url = cloudinary.utils.cloudinary_url(
            asset_id,
            format=image_format or None,
            resource_type="image",
            type="upload",
            secure=True,
        )[0]
        response = requests.get(source_url, timeout=(15, 120))
        response.raise_for_status()

        new_name = storage.save(
            f"migration/{os.path.basename(old_name)}",
            ContentFile(response.content),
        )
        setattr(instance, field_name, new_name)
        try:
            instance.save(update_fields=[field_name])
        except Exception:
            storage.delete(new_name)
            raise

        try:
            deletion = cloudinary.uploader.destroy(
                asset_id,
                resource_type="image",
                type="upload",
                invalidate=True,
            )
            if deletion.get("result") not in {"ok", "not found"}:
                raise RuntimeError(f"Cloudinary did not confirm deletion: {deletion!r}")
        except Exception:
            setattr(instance, field_name, old_name)
            instance.save(update_fields=[field_name])
            storage.delete(new_name)
            raise
