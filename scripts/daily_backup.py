#!/usr/bin/env python3
"""Create an encrypted Supabase and Cloudinary backup, store it privately, and email it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import smtplib
import subprocess
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, quote, unquote, urlsplit

import cloudinary.utils
import requests


BACKUP_PREFIX = "busiada-backup-"
MAX_EMAIL_ATTACHMENT_BYTES = 15 * 1024 * 1024
DOWNLOAD_URL_TTL_SECONDS = 7 * 24 * 60 * 60
CLOUDINARY_DOWNLOAD_URL_TTL_SECONDS = 15 * 60
REQUEST_TIMEOUT = (15, 300)


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is missing.")
    return value


def database_connection(database_url: str) -> tuple[list[str], dict[str, str]]:
    parsed = urlsplit(database_url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("DATABASE_URL must use postgres:// or postgresql://.")
    if not parsed.hostname or not parsed.username or not parsed.path.strip("/"):
        raise ValueError("DATABASE_URL is missing its host, username, or database name.")

    query = parse_qs(parsed.query)
    pg_env = os.environ.copy()
    pg_env.update(
        {
            "PGHOST": parsed.hostname,
            "PGPORT": str(parsed.port or 5432),
            "PGUSER": unquote(parsed.username),
            "PGDATABASE": unquote(parsed.path.lstrip("/")),
            "PGPASSWORD": unquote(parsed.password or ""),
            "PGSSLMODE": query.get("sslmode", ["require"])[0],
        }
    )
    args = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-acl",
        "--file",
        "{output}",
    ]
    return args, pg_env


def dump_database(database_url: str, output: Path) -> None:
    args, pg_env = database_connection(database_url)
    args[-1] = str(output)
    subprocess.run(args, env=pg_env, check=True)
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("pg_dump completed without creating a non-empty backup.")


def cloudinary_media_path(resource: dict, media_root: Path) -> Path:
    resource_type = resource.get("resource_type")
    public_id = resource.get("public_id")
    if resource_type not in {"image", "video", "raw"} or not public_id:
        raise ValueError("Cloudinary returned an asset with an invalid resource type or ID.")

    relative = PurePosixPath(public_id)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Cloudinary returned an unsafe asset path.")

    extension = resource.get("format", "")
    if extension and not re.fullmatch(r"[A-Za-z0-9]{1,12}", extension):
        raise ValueError("Cloudinary returned an invalid asset format.")
    filename = relative.name + (f".{extension}" if extension else "")
    return media_root / resource_type / relative.parent / filename


def download_cloudinary_media(
    session: requests.Session,
    cloud_name: str,
    api_key: str,
    api_secret: str,
    media_root: Path,
) -> list[dict[str, str | int]]:
    manifest: list[dict[str, str | int]] = []
    api_root = f"https://api.cloudinary.com/v1_1/{quote(cloud_name, safe='')}"

    for resource_type in ("image", "video", "raw"):
        for delivery_type in ("upload", "private", "authenticated"):
            cursor = None
            while True:
                params: dict[str, str | int] = {"max_results": 500}
                if cursor:
                    params["next_cursor"] = cursor
                response = session.get(
                    f"{api_root}/resources/{resource_type}/{delivery_type}",
                    params=params,
                    auth=(api_key, api_secret),
                    timeout=REQUEST_TIMEOUT,
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Cloudinary asset listing failed with HTTP {response.status_code}."
                    )
                payload = response.json()
                resources = payload.get("resources")
                if not isinstance(resources, list):
                    raise RuntimeError("Cloudinary returned an invalid asset listing.")

                for resource in resources:
                    if resource.get("type", delivery_type) != delivery_type:
                        raise RuntimeError("Cloudinary returned an asset with an unexpected delivery type.")
                    public_id = resource.get("public_id")
                    if not public_id:
                        raise RuntimeError("Cloudinary returned an asset without a public ID.")
                    url = cloudinary.utils.private_download_url(
                        public_id,
                        resource.get("format"),
                        resource_type=resource_type,
                        type=delivery_type,
                        cloud_name=cloud_name,
                        api_key=api_key,
                        api_secret=api_secret,
                        expires_at=int(datetime.now(timezone.utc).timestamp())
                        + CLOUDINARY_DOWNLOAD_URL_TTL_SECONDS,
                    )
                    destination = cloudinary_media_path(resource, media_root)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        with session.get(url, stream=True, timeout=REQUEST_TIMEOUT) as download:
                            if download.status_code != 200:
                                raise RuntimeError(
                                    f"Cloudinary media download failed with HTTP {download.status_code}."
                                )
                            with destination.open("wb") as target:
                                for chunk in download.iter_content(chunk_size=1024 * 1024):
                                    if chunk:
                                        target.write(chunk)
                    except requests.RequestException:
                        raise RuntimeError("Cloudinary media download failed.") from None

                    size = destination.stat().st_size
                    if size == 0:
                        raise RuntimeError("Cloudinary returned an empty media file.")
                    manifest.append(
                        {
                            "resource_type": resource_type,
                            "public_id": public_id,
                            "format": resource.get("format", ""),
                            "bytes": size,
                            "path": destination.relative_to(media_root.parent).as_posix(),
                        }
                    )

                next_cursor = payload.get("next_cursor")
                if next_cursor and next_cursor == cursor:
                    raise RuntimeError("Cloudinary repeated a pagination cursor.")
                cursor = next_cursor
                if not cursor:
                    break

    return manifest


def make_archive(
    archive_path: Path,
    database_path: Path,
    media_root: Path,
    manifest: list[dict[str, str | int]],
    created_at: datetime,
) -> None:
    metadata = {
        "created_at": created_at.isoformat(),
        "database_dump": "database.dump",
        "media_count": len(manifest),
        "media": manifest,
    }
    manifest_path = media_root.parent / "manifest.json"
    manifest_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(database_path, arcname="database.dump")
        archive.add(media_root, arcname="media")
        archive.add(manifest_path, arcname="manifest.json")


def supabase_headers(service_key: str) -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
    }


def sha256_file(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload_backup(
    session: requests.Session,
    supabase_url: str,
    service_key: str,
    bucket: str,
    object_name: str,
    archive_path: Path,
) -> None:
    url = (
        f"{supabase_url.rstrip('/')}/storage/v1/object/"
        f"{quote(bucket, safe='')}/{quote(object_name, safe='')}"
    )
    headers = {
        **supabase_headers(service_key),
        "Content-Type": "application/octet-stream",
        "x-upsert": "true",
    }
    with archive_path.open("rb") as archive:
        response = session.post(url, headers=headers, data=archive, timeout=REQUEST_TIMEOUT)
    if response.status_code not in {200, 201}:
        raise RuntimeError(f"Supabase backup upload failed with HTTP {response.status_code}.")


def create_signed_download_url(
    session: requests.Session,
    supabase_url: str,
    service_key: str,
    bucket: str,
    object_name: str,
) -> str:
    url = (
        f"{supabase_url.rstrip('/')}/storage/v1/object/sign/"
        f"{quote(bucket, safe='')}/{quote(object_name, safe='')}"
    )
    response = session.post(
        url,
        headers={**supabase_headers(service_key), "Content-Type": "application/json"},
        json={"expiresIn": DOWNLOAD_URL_TTL_SECONDS},
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"Supabase signed download URL creation failed with HTTP {response.status_code}."
        )
    signed_url = response.json().get("signedURL")
    if not signed_url:
        raise RuntimeError("Supabase did not return a signed download URL.")
    if signed_url.startswith("http://") or signed_url.startswith("https://"):
        return signed_url
    if signed_url.startswith("/storage/v1/"):
        return f"{supabase_url.rstrip('/')}{signed_url}"
    return f"{supabase_url.rstrip('/')}/storage/v1{signed_url}"


def prune_old_backups(
    session: requests.Session,
    supabase_url: str,
    service_key: str,
    bucket: str,
    retention_days: int,
    now: datetime,
) -> int:
    list_url = (
        f"{supabase_url.rstrip('/')}/storage/v1/object/list/"
        f"{quote(bucket, safe='')}"
    )
    headers = {
        **supabase_headers(service_key),
        "Content-Type": "application/json",
    }
    cutoff = now - timedelta(days=retention_days)
    stale_names: list[str] = []
    offset = 0

    while True:
        response = session.post(
            list_url,
            headers=headers,
            json={"prefix": "", "limit": 1000, "offset": offset},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"Supabase backup listing failed with HTTP {response.status_code}."
            )
        objects = response.json()
        if not isinstance(objects, list):
            raise RuntimeError("Supabase returned an invalid object listing.")
        for item in objects:
            name = item.get("name", "")
            match = re.fullmatch(r"busiada-backup-(\d{8}T\d{6}Z)\.tar\.gz\.age", name)
            if match:
                created_at = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(
                    tzinfo=timezone.utc
                )
                if created_at < cutoff:
                    stale_names.append(name)
        if len(objects) < 1000:
            break
        offset += len(objects)

    if not stale_names:
        return 0

    delete_url = f"{supabase_url.rstrip('/')}/storage/v1/object/{quote(bucket, safe='')}"
    response = session.delete(
        delete_url,
        headers={**headers, "Content-Type": "application/json"},
        json={"prefixes": stale_names},
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code not in {200, 204}:
        raise RuntimeError(
            f"Supabase old backup cleanup failed with HTTP {response.status_code}."
        )
    return len(stale_names)


def send_notification(
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    recipient: str,
    backup_path: Path,
    download_url: str | None,
    sha256: str,
    created_at: datetime,
) -> None:
    message = EmailMessage()
    message["Subject"] = f"Busiada encrypted daily backup — {created_at:%Y-%m-%d}"
    message["From"] = smtp_user
    message["To"] = recipient
    message.set_content(
        "\n".join(
            [
                "The daily encrypted backup completed and was stored in private Supabase Storage.",
                f"Created (UTC): {created_at.isoformat()}",
                f"Encrypted archive size: {backup_path.stat().st_size} bytes",
                f"SHA-256: {sha256}",
                "",
                (
                    f"The encrypted archive is too large for a safe email attachment. "
                    f"Download it within 7 days: {download_url}"
                    if download_url
                    else "The encrypted archive is attached."
                ),
                "",
                "Keep your age private key separate. Never share it by email.",
            ]
        )
    )
    if download_url is None:
        message.add_attachment(
            backup_path.read_bytes(),
            maintype="application",
            subtype="octet-stream",
            filename=backup_path.name,
        )

    with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(smtp_user, smtp_password)
        smtp.send_message(message)


def main() -> None:
    database_url = required_env("DATABASE_URL")
    cloudinary_cloud_name = required_env("CLOUDINARY_CLOUD_NAME")
    cloudinary_api_key = required_env("CLOUDINARY_API_KEY")
    cloudinary_api_secret = required_env("CLOUDINARY_API_SECRET")
    supabase_url = required_env("SUPABASE_URL")
    supabase_service_key = required_env("SUPABASE_SERVICE_ROLE_KEY")
    age_recipient = required_env("BACKUP_AGE_RECIPIENT")
    smtp_user = required_env("SMTP_USER")
    smtp_password = required_env("SMTP_APP_PASSWORD")
    email_recipient = required_env("BACKUP_EMAIL_TO")
    bucket = os.environ.get("BACKUP_BUCKET", "school-backups").strip()
    retention_days = int(os.environ.get("BACKUP_RETENTION_DAYS", "30"))
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))

    if retention_days < 1:
        raise ValueError("BACKUP_RETENTION_DAYS must be at least one.")
    if not age_recipient.startswith("age1"):
        raise ValueError("BACKUP_AGE_RECIPIENT must be an age X25519 public recipient.")

    created_at = datetime.now(timezone.utc).replace(microsecond=0)
    stamp = created_at.strftime("%Y%m%dT%H%M%SZ")
    object_name = f"{BACKUP_PREFIX}{stamp}.tar.gz.age"
    session = requests.Session()

    with tempfile.TemporaryDirectory(prefix="busiada-backup-") as temp_dir:
        work_dir = Path(temp_dir)
        database_path = work_dir / "database.dump"
        media_root = work_dir / "media"
        media_root.mkdir()
        archive_path = work_dir / f"{BACKUP_PREFIX}{stamp}.tar.gz"
        encrypted_path = work_dir / object_name

        dump_database(database_url, database_path)
        media_manifest = download_cloudinary_media(
            session,
            cloudinary_cloud_name,
            cloudinary_api_key,
            cloudinary_api_secret,
            media_root,
        )
        make_archive(archive_path, database_path, media_root, media_manifest, created_at)
        subprocess.run(
            ["age", "--recipient", age_recipient, "--output", str(encrypted_path), str(archive_path)],
            check=True,
        )
        if not encrypted_path.is_file() or encrypted_path.stat().st_size == 0:
            raise RuntimeError("age completed without creating an encrypted backup.")

        digest = sha256_file(encrypted_path)
        upload_backup(
            session,
            supabase_url,
            supabase_service_key,
            bucket,
            object_name,
            encrypted_path,
        )
        download_url = None
        if encrypted_path.stat().st_size > MAX_EMAIL_ATTACHMENT_BYTES:
            download_url = create_signed_download_url(
                session,
                supabase_url,
                supabase_service_key,
                bucket,
                object_name,
            )

        send_notification(
            smtp_host,
            smtp_port,
            smtp_user,
            smtp_password,
            email_recipient,
            encrypted_path,
            download_url,
            digest,
            created_at,
        )
        deleted = prune_old_backups(
            session,
            supabase_url,
            supabase_service_key,
            bucket,
            retention_days,
            created_at,
        )

    print(
        f"Encrypted backup stored and notification sent. "
        f"Media assets: {len(media_manifest)}. Old backups removed: {deleted}."
    )


if __name__ == "__main__":
    main()
