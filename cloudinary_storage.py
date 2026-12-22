"""Cloudinary-backed persistent image uploads for serverless deployments.

Credentials are read only from CLOUDINARY_URL (for example, cloudinary://...).
Never log that value or store it in application state.
"""
from __future__ import annotations

import io
import os
import re
from urllib.parse import unquote, urlsplit


class CloudinaryStorageError(RuntimeError):
    """Safe, user-facing image storage error with no provider details."""


def configured_cloud_name() -> str | None:
    value = os.environ.get("CLOUDINARY_URL", "").strip()
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "cloudinary" or not parsed.hostname:
            return None
        return parsed.hostname.lower()
    except ValueError:
        return None


def is_cloudinary_delivery_url(value: str) -> bool:
    """Only accept HTTPS URLs for this configured Cloudinary account and image path."""
    cloud_name = configured_cloud_name()
    if not cloud_name or not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    prefix = f"/{cloud_name}/image/upload/"
    return (
        parsed.scheme == "https"
        and parsed.hostname == "res.cloudinary.com"
        and parsed.port in (None, 443)
        and not parsed.username
        and not parsed.password
        and parsed.path.startswith(prefix)
        and len(parsed.path) > len(prefix)
        and not parsed.query
        and not parsed.fragment
    )


def upload_image(content: bytes, extension: str, *, public_id: str) -> str:
    """Upload an already-signature-validated image and return its HTTPS delivery URL."""
    cloudinary_url = os.environ.get("CLOUDINARY_URL", "").strip()
    if not cloudinary_url or not configured_cloud_name():
        raise CloudinaryStorageError("CLOUDINARY_URL belum dikonfigurasi.")
    if extension not in {"jpg", "png", "gif", "webp"} or not re.fullmatch(r"[a-f0-9]{32}", public_id):
        raise CloudinaryStorageError("Data gambar tidak valid.")
    try:
        import cloudinary
        from cloudinary.uploader import upload

        parsed = urlsplit(cloudinary_url)
        cloudinary.config(
            cloud_name=parsed.hostname,
            api_key=unquote(parsed.username or ""),
            api_secret=unquote(parsed.password or ""),
            secure=True,
            **({"secure_distribution": parsed.path.lstrip("/")} if parsed.path else {}),
        )
        stream = io.BytesIO(content)
        stream.name = f"{public_id}.{extension}"
        result = upload(
            stream,
            folder="fyyapik/gallery",
            public_id=public_id,
            overwrite=False,
            resource_type="image",
            use_filename=False,
            unique_filename=False,
            allowed_formats=[extension],
            timeout=20,
        )
        secure_url = result.get("secure_url", "") if isinstance(result, dict) else ""
        if not is_cloudinary_delivery_url(secure_url):
            raise CloudinaryStorageError("Cloudinary tidak mengembalikan URL gambar yang valid.")
        return secure_url
    except CloudinaryStorageError:
        raise
    except Exception:
        # Do not expose SDK/HTTP details; they may include account or request data.
        raise CloudinaryStorageError("Unggahan Cloudinary gagal. Periksa konfigurasi environment lalu coba lagi.") from None
