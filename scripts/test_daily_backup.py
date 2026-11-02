from datetime import datetime, timezone
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from daily_backup import (
    cloudinary_media_path,
    database_connection,
    download_cloudinary_media,
    make_archive,
    sha256_file,
)


class DatabaseConnectionTests(unittest.TestCase):
    def test_builds_pg_dump_environment_without_exposing_password_in_arguments(self):
        args, env = database_connection(
            "postgresql://backup%40user:secret%40pass@example.supabase.co:5432/school"
            "?sslmode=require"
        )

        self.assertIn("--format=custom", args)
        self.assertIn("--no-owner", args)
        self.assertNotIn("secret", " ".join(args))
        self.assertEqual(env["PGUSER"], "backup@user")
        self.assertEqual(env["PGPASSWORD"], "secret@pass")
        self.assertEqual(env["PGHOST"], "example.supabase.co")
        self.assertEqual(env["PGDATABASE"], "school")
        self.assertEqual(env["PGSSLMODE"], "require")

    def test_rejects_non_postgres_database_url(self):
        with self.assertRaises(ValueError):
            database_connection("sqlite:///school.sqlite3")


class CloudinaryMediaPathTests(unittest.TestCase):
    def test_preserves_asset_folders_and_resource_types(self):
        path = cloudinary_media_path(
            {"resource_type": "image", "public_id": "school/hero", "format": "jpg"},
            Path("C:/tmp/media"),
        )

        self.assertEqual(path.as_posix(), "C:/tmp/media/image/school/hero.jpg")

    def test_rejects_path_traversal_from_asset_ids(self):
        with self.assertRaises(ValueError):
            cloudinary_media_path(
                {"resource_type": "raw", "public_id": "../outside", "format": "pdf"},
                Path("C:/tmp/media"),
            )

    def test_rejects_invalid_asset_format(self):
        with self.assertRaises(ValueError):
            cloudinary_media_path(
                {"resource_type": "image", "public_id": "school/photo", "format": "../jpg"},
                Path("C:/tmp/media"),
            )


class CloudinaryDownloadTests(unittest.TestCase):
    def test_downloads_all_delivery_types_using_signed_urls(self):
        class FakeResponse:
            def __init__(self, status_code, payload=None, chunks=()):
                self.status_code = status_code
                self.payload = payload or {"resources": []}
                self.chunks = chunks

            def json(self):
                return self.payload

            def iter_content(self, chunk_size):
                return iter(self.chunks)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeSession:
            def __init__(self):
                self.listed_types = []
                self.download_urls = []

            def get(self, url, **kwargs):
                if "/resources/" in url:
                    delivery_type = url.rsplit("/", 1)[-1]
                    self.listed_types.append(delivery_type)
                    resources = []
                    if url.endswith("/image/authenticated"):
                        resources = [
                            {
                                "resource_type": "image",
                                "type": "authenticated",
                                "public_id": "school/private-photo",
                                "format": "jpg",
                            }
                        ]
                    return FakeResponse(200, {"resources": resources})
                self.download_urls.append(url)
                return FakeResponse(200, chunks=(b"photo",))

        fake_session = FakeSession()
        with tempfile.TemporaryDirectory() as temp_dir:
            media_root = Path(temp_dir) / "media"
            media_root.mkdir()
            with patch(
                "daily_backup.cloudinary.utils.private_download_url",
                return_value="https://api.cloudinary.com/signed-download",
            ) as signed_url:
                manifest = download_cloudinary_media(
                    fake_session,
                    "test-cloud",
                    "test-key",
                    "test-secret",
                    media_root,
                )

        self.assertEqual(
            fake_session.listed_types,
            ["upload", "private", "authenticated"] * 3,
        )
        self.assertEqual(
            fake_session.download_urls,
            ["https://api.cloudinary.com/signed-download"],
        )
        self.assertEqual(len(manifest), 1)
        self.assertEqual(manifest[0]["public_id"], "school/private-photo")
        self.assertEqual(manifest[0]["bytes"], 5)
        signed_url.assert_called_once()
        self.assertEqual(signed_url.call_args.args, ("school/private-photo", "jpg"))
        self.assertEqual(signed_url.call_args.kwargs["type"], "authenticated")
        self.assertEqual(signed_url.call_args.kwargs["resource_type"], "image")


class ArchiveTests(unittest.TestCase):
    def test_archive_contains_database_media_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "database.dump"
            database.write_bytes(b"database")
            media_root = root / "media"
            media_root.mkdir()
            image = media_root / "image.jpg"
            image.write_bytes(b"photo")
            archive = root / "backup.tar.gz"

            make_archive(
                archive,
                database,
                media_root,
                [{"public_id": "image", "path": "media/image.jpg"}],
                datetime(2026, 10, 30, tzinfo=timezone.utc),
            )

            with tarfile.open(archive, "r:gz") as backup:
                self.assertEqual(
                    set(backup.getnames()),
                    {"database.dump", "media", "media/image.jpg", "manifest.json"},
                )
            self.assertEqual(len(sha256_file(archive)), 64)


if __name__ == "__main__":
    unittest.main()
