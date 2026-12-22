"""Persistent shared object storage for user profile avatars.

Supports two production-compatible backends using existing runtime dependencies:
1. S3-compatible object storage (AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces)
   via `httpx` + AWS Signature V4 (no extra SDK dependency).
2. MongoDB GridFS (`motor.motor_asyncio.AsyncIOMotorGridFSBucket`) as zero-config
   shared persistent storage across restarts, redeploys, and multiple API replicas.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import re
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import quote, urlparse

import httpx
from gridfs.errors import NoFile
from motor.motor_asyncio import AsyncIOMotorGridFSBucket

from app.core.config import settings
from app.db.connection import get_database

logger = logging.getLogger(__name__)

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_EMPTY_PAYLOAD_SHA256 = hashlib.sha256(b"").hexdigest()


def _media_type_for_filename(file_name: str, metadata: Optional[dict] = None) -> str:
    if metadata and isinstance(metadata.get("content_type"), str) and metadata["content_type"]:
        return metadata["content_type"]
    suffix = Path(file_name).suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    return "image/jpeg"


def _aws_sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _aws_signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _aws_sign(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _aws_sign(k_date, region)
    k_service = _aws_sign(k_region, service)
    return _aws_sign(k_service, "aws4_request")


class AvatarStorageService:
    """Shared persistent avatar object store with legacy local-file fallback."""

    def __init__(self, legacy_dir: Optional[Path] = None) -> None:
        self.legacy_dir = legacy_dir or (
            Path(__file__).resolve().parents[2] / "uploads" / "avatars"
        )

    @staticmethod
    def sanitize_file_name(file_name: str) -> Optional[str]:
        cleaned = (file_name or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
            return None
        if not _SAFE_FILENAME_RE.match(cleaned):
            return None
        return cleaned

    @staticmethod
    def extract_file_name(avatar_ref: Optional[str]) -> Optional[str]:
        if not avatar_ref:
            return None
        raw = avatar_ref.strip().split("?", 1)[0].split("#", 1)[0]
        if not raw or raw.startswith("data:") or raw.startswith("blob:"):
            return None
        candidate = raw.rsplit("/", 1)[-1]
        return AvatarStorageService.sanitize_file_name(candidate)

    @staticmethod
    def has_s3_config() -> bool:
        return bool(
            (settings.S3_BUCKET or "").strip()
            and (settings.S3_ACCESS_KEY_ID or "").strip()
            and (settings.S3_SECRET_ACCESS_KEY or "").strip()
        )

    def resolved_provider(self) -> str:
        configured = (settings.AVATAR_STORAGE_PROVIDER or "auto").strip().lower()
        if configured == "s3":
            return "s3"
        if configured == "gridfs":
            return "gridfs"
        return "s3" if self.has_s3_config() else "gridfs"

    def _canonical_api_path(self, file_name: str) -> str:
        api_prefix = settings.API_V1_STR.rstrip("/")
        return f"{api_prefix}/profile/avatar-files/{file_name}"

    def _s3_object_key(self, file_name: str) -> str:
        prefix = (settings.S3_KEY_PREFIX or "avatars").strip().strip("/")
        return f"{prefix}/{file_name}" if prefix else file_name

    def _s3_target(self, object_key: str) -> Tuple[str, str]:
        """Return (request_url, host_header) for virtual-hosted or custom S3 endpoint."""
        bucket = settings.S3_BUCKET.strip()
        region = (settings.S3_REGION or "us-east-1").strip() or "us-east-1"
        encoded_key = quote(object_key, safe="/-_.~")
        endpoint = (settings.S3_ENDPOINT_URL or "").strip().rstrip("/")
        if endpoint:
            parsed = urlparse(endpoint)
            return f"{endpoint}/{bucket}/{encoded_key}", parsed.netloc
        host = f"{bucket}.s3.{region}.amazonaws.com"
        return f"https://{host}/{encoded_key}", host

    def _s3_signed_headers(
        self,
        method: str,
        object_key: str,
        payload_hash: str,
        content_type: Optional[str] = None,
    ) -> Tuple[str, dict]:
        url, host = self._s3_target(object_key)
        parsed = urlparse(url)
        now = dt.datetime.now(dt.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        region = (settings.S3_REGION or "auto").strip() or "auto"

        headers_to_sign = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            headers_to_sign["content-type"] = content_type

        sorted_keys = sorted(headers_to_sign.keys())
        canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted_keys)
        signed_headers = ";".join(sorted_keys)
        canonical_request = "\n".join(
            [
                method,
                parsed.path or "/",
                parsed.query or "",
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )

        scope = f"{date_stamp}/{region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _aws_signing_key(settings.S3_SECRET_ACCESS_KEY.strip(), date_stamp, region)
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={settings.S3_ACCESS_KEY_ID.strip()}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        req_headers = {
            "Authorization": authorization,
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
        }
        if content_type:
            req_headers["Content-Type"] = content_type
        return url, req_headers

    async def _s3_put(self, file_name: str, content: bytes, content_type: str) -> None:
        key = self._s3_object_key(file_name)
        payload_hash = hashlib.sha256(content).hexdigest()
        url, headers = self._s3_signed_headers("PUT", key, payload_hash, content_type=content_type)
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.put(url, content=content, headers=headers)
            resp.raise_for_status()

    async def _s3_get(self, file_name: str) -> Optional[Tuple[bytes, str]]:
        key = self._s3_object_key(file_name)
        url, headers = self._s3_signed_headers("GET", key, _EMPTY_PAYLOAD_SHA256)
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 404:
                    return None
                resp.raise_for_status()
                media_type = resp.headers.get("content-type") or _media_type_for_filename(file_name)
                return resp.content, media_type.split(";", 1)[0].strip()
        except httpx.HTTPError as exc:
            logger.warning("S3 avatar fetch failed for %s: %s", file_name, exc)
            return None

    async def _s3_delete(self, file_name: str) -> None:
        key = self._s3_object_key(file_name)
        url, headers = self._s3_signed_headers("DELETE", key, _EMPTY_PAYLOAD_SHA256)
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.delete(url, headers=headers)
                if resp.status_code not in (200, 202, 204, 404):
                    resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("S3 avatar delete failed for %s: %s", file_name, exc)

    def _gridfs_bucket(self) -> AsyncIOMotorGridFSBucket:
        return AsyncIOMotorGridFSBucket(
            get_database(),
            bucket_name=(settings.AVATAR_GRIDFS_BUCKET or "avatars").strip() or "avatars",
        )

    async def _gridfs_put(self, file_name: str, content: bytes, content_type: str) -> None:
        await self._gridfs_delete(file_name)
        bucket = self._gridfs_bucket()
        await bucket.upload_from_stream(
            file_name,
            content,
            metadata={"content_type": content_type},
        )

    async def _gridfs_get(self, file_name: str) -> Optional[Tuple[bytes, str]]:
        try:
            bucket = self._gridfs_bucket()
            stream = await bucket.open_download_stream_by_name(file_name)
            data = await stream.read()
            media_type = _media_type_for_filename(file_name, getattr(stream, "metadata", None))
            return data, media_type
        except NoFile:
            return None
        except Exception as exc:
            logger.warning("GridFS avatar fetch failed for %s: %s", file_name, exc)
            return None

    async def _gridfs_delete(self, file_name: str) -> None:
        try:
            db = get_database()
            bucket_name = (settings.AVATAR_GRIDFS_BUCKET or "avatars").strip() or "avatars"
            files_coll = db[f"{bucket_name}.files"]
            bucket = self._gridfs_bucket()
            docs = await files_coll.find({"filename": file_name}, {"_id": 1}).to_list(length=50)
            for doc in docs:
                await bucket.delete(doc["_id"])
        except Exception as exc:
            logger.warning("GridFS avatar delete failed for %s: %s", file_name, exc)

    def _legacy_local_get(self, file_name: str) -> Optional[Tuple[bytes, str]]:
        try:
            base = self.legacy_dir.resolve()
            candidate = (base / file_name).resolve()
            if not candidate.is_relative_to(base):
                return None
            if not candidate.exists() or not candidate.is_file():
                return None
            return candidate.read_bytes(), _media_type_for_filename(file_name)
        except OSError:
            return None

    def _legacy_local_delete(self, file_name: str) -> None:
        try:
            base = self.legacy_dir.resolve()
            candidate = (base / file_name).resolve()
            if candidate.is_relative_to(base) and candidate.exists() and candidate.is_file():
                candidate.unlink()
        except OSError:
            pass

    async def save_avatar(self, file_name: str, content: bytes, content_type: str) -> str:
        safe_name = self.sanitize_file_name(file_name)
        if not safe_name:
            raise ValueError("Invalid avatar file name")

        provider = self.resolved_provider()
        if provider == "s3":
            await self._s3_put(safe_name, content, content_type)
            public_base = (settings.S3_PUBLIC_BASE_URL or "").strip().rstrip("/")
            if public_base:
                return f"{public_base}/{self._s3_object_key(safe_name)}"
            return self._canonical_api_path(safe_name)

        await self._gridfs_put(safe_name, content, content_type)
        return self._canonical_api_path(safe_name)

    async def read_avatar(self, file_name: str) -> Optional[Tuple[bytes, str]]:
        safe_name = self.sanitize_file_name(file_name)
        if not safe_name:
            return None

        provider = self.resolved_provider()
        if provider == "s3":
            found = await self._s3_get(safe_name)
            if found is not None:
                return found

        found = await self._gridfs_get(safe_name)
        if found is not None:
            return found

        return self._legacy_local_get(safe_name)

    async def delete_avatar(self, avatar_ref: Optional[str]) -> None:
        safe_name = self.extract_file_name(avatar_ref)
        if not safe_name:
            return
        if self.has_s3_config():
            await self._s3_delete(safe_name)
        await self._gridfs_delete(safe_name)
        self._legacy_local_delete(safe_name)
