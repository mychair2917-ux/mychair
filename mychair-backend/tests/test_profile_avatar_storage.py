import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.datastructures import Headers, UploadFile

from app.core.config import settings
from app.core.exceptions import PermissionDeniedException
from app.services.avatar_storage import AvatarStorageService
from app.services.profile_service import MAX_AVATAR_SIZE_BYTES, ProfileService


PNG_HEADER = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _make_upload(content: bytes, filename: str = "avatar.png", content_type: str = "image/png") -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


def _make_user(role: str, user_id: str = "507f1f77bcf86cd799439011", avatar: str | None = None):
    user = MagicMock()
    user.id = user_id
    user.tenant_id = None if role == "super_admin" else "tenant_1"
    user.first_name = "Test"
    user.last_name = "User"
    user.email = f"{role}@example.com"
    user.phone = "9876543210"
    user.alternate_phone = None
    user.gender = None
    user.dob = None
    user.avatar = avatar
    user.address = None
    user.city = None
    user.state = None
    user.country = None
    user.pincode = None
    user.role = role
    user.department = None
    user.designation = None
    user.shift = None
    user.branch_id = None
    user.branch_name = None
    user.salon_name = "MyChair Salon"
    user.joining_date = None
    user.employee_id = None
    user.employee_code = None
    user.last_login = None
    user.status = "ACTIVE"
    user.is_active = True
    user.updated_by = None
    user.created_at = "2026-01-01T00:00:00Z"
    user.updated_at = "2026-01-01T00:00:00Z"
    user.save = AsyncMock()
    return user


class TestAvatarStorageService(unittest.IsolatedAsyncioTestCase):
    def test_sanitize_file_name_blocks_traversal(self):
        self.assertIsNone(AvatarStorageService.sanitize_file_name("../secret.png"))
        self.assertIsNone(AvatarStorageService.sanitize_file_name("sub/file.png"))
        self.assertIsNone(AvatarStorageService.sanitize_file_name("sub\\file.png"))
        self.assertEqual(
            AvatarStorageService.sanitize_file_name("user1-abc.png"),
            "user1-abc.png",
        )

    def test_provider_resolution_auto(self):
        svc = AvatarStorageService()
        with patch.object(settings, "AVATAR_STORAGE_PROVIDER", "auto"), patch.object(
            settings, "S3_BUCKET", ""
        ), patch.object(settings, "S3_ACCESS_KEY_ID", ""), patch.object(
            settings, "S3_SECRET_ACCESS_KEY", ""
        ):
            self.assertEqual(svc.resolved_provider(), "gridfs")

        with patch.object(settings, "AVATAR_STORAGE_PROVIDER", "auto"), patch.object(
            settings, "S3_BUCKET", "my-bucket"
        ), patch.object(settings, "S3_ACCESS_KEY_ID", "ak"), patch.object(
            settings, "S3_SECRET_ACCESS_KEY", "sk"
        ):
            self.assertEqual(svc.resolved_provider(), "s3")

    async def test_gridfs_save_read_delete_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = Path(tmp)
            legacy_file = legacy_dir / "legacy-1.png"
            legacy_file.write_bytes(PNG_HEADER)

            svc = AvatarStorageService(legacy_dir=legacy_dir)
            stored_files: dict[str, tuple[bytes, dict]] = {}

            class FakeGridFSBucket:
                async def upload_from_stream(self, filename, content, metadata=None):
                    stored_files[filename] = (bytes(content), metadata or {})

                async def open_download_stream_by_name(self, filename):
                    if filename not in stored_files:
                        from gridfs.errors import NoFile

                        raise NoFile()
                    data, meta = stored_files[filename]
                    stream = MagicMock()
                    stream.read = AsyncMock(return_value=data)
                    stream.metadata = meta
                    return stream

                async def delete(self, file_id):
                    stored_files.pop(file_id, None)

            fake_files_coll = MagicMock()
            fake_files_coll.find.return_value.to_list = AsyncMock(
                side_effect=lambda length=50: [{"_id": k} for k in list(stored_files.keys())]
            )
            fake_db = {"avatars.files": fake_files_coll}

            with patch.object(settings, "AVATAR_STORAGE_PROVIDER", "gridfs"), patch(
                "app.services.avatar_storage.get_database", return_value=fake_db
            ), patch(
                "app.services.avatar_storage.AsyncIOMotorGridFSBucket",
                return_value=FakeGridFSBucket(),
            ):
                rel_path = await svc.save_avatar("u1-test.png", PNG_HEADER, "image/png")
                self.assertEqual(rel_path, "/api/v1/profile/avatar-files/u1-test.png")

                loaded = await svc.read_avatar("u1-test.png")
                self.assertEqual(loaded, (PNG_HEADER, "image/png"))

                # Legacy local file remains readable for backward compatibility
                legacy_loaded = await svc.read_avatar("legacy-1.png")
                self.assertEqual(legacy_loaded, (PNG_HEADER, "image/png"))

                await svc.delete_avatar(
                    "http://localhost:8000/api/v1/profile/avatar-files/u1-test.png"
                )
                self.assertNotIn("u1-test.png", stored_files)

    async def test_s3_save_and_read(self):
        svc = AvatarStorageService()
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.put.return_value = SimpleNamespace(
            status_code=200, raise_for_status=lambda: None
        )
        mock_client.get.return_value = SimpleNamespace(
            status_code=200,
            content=PNG_HEADER,
            headers={"content-type": "image/png"},
            raise_for_status=lambda: None,
        )

        with patch.object(settings, "AVATAR_STORAGE_PROVIDER", "s3"), patch.object(
            settings, "S3_BUCKET", "mychair-media"
        ), patch.object(settings, "S3_REGION", "auto"), patch.object(
            settings, "S3_ENDPOINT_URL", "https://r2.example.com"
        ), patch.object(settings, "S3_ACCESS_KEY_ID", "test-ak"), patch.object(
            settings, "S3_SECRET_ACCESS_KEY", "test-sk"
        ), patch.object(
            settings, "S3_PUBLIC_BASE_URL", "https://cdn.mychair.co.in"
        ), patch("app.services.avatar_storage.httpx.AsyncClient", return_value=mock_client):
            url = await svc.save_avatar("u1-s3.png", PNG_HEADER, "image/png")
            self.assertEqual(url, "https://cdn.mychair.co.in/avatars/u1-s3.png")
            self.assertTrue(mock_client.put.called)
            put_headers = mock_client.put.call_args.kwargs["headers"]
            self.assertIn("AWS4-HMAC-SHA256", put_headers["Authorization"])

            loaded = await svc.read_avatar("u1-s3.png")
            self.assertEqual(loaded, (PNG_HEADER, "image/png"))


class TestProfileServiceAvatar(unittest.IsolatedAsyncioTestCase):
    async def test_upload_avatar_validates_and_saves_canonical_relative_path(self):
        for role in ("super_admin", "salon_owner", "salon_admin", "salon_manager", "employee"):
            with self.subTest(role=role):
                svc = ProfileService()
                svc.storage = MagicMock()
                svc.storage.save_avatar = AsyncMock(
                    return_value="/api/v1/profile/avatar-files/uid-123.png"
                )
                svc.storage.delete_avatar = AsyncMock()

                user = _make_user(
                    role=role,
                    avatar="http://localhost:8000/api/v1/profile/avatar-files/old.png",
                )
                with patch.object(
                    svc, "_resolve_salon_name", AsyncMock(return_value="MyChair")
                ), patch.object(
                    svc, "_resolve_branch_name", AsyncMock(return_value="Main")
                ), patch(
                    "app.services.profile_service.PermissionService.get_merged_permissions",
                    AsyncMock(return_value={"profile": True}),
                ), patch.object(settings, "BACKEND_PUBLIC_URL", "https://api.mychair.co.in"):
                    resp = await svc.upload_avatar(user, _make_upload(PNG_HEADER))

                self.assertEqual(user.avatar, "/api/v1/profile/avatar-files/uid-123.png")
                self.assertEqual(
                    resp.avatar,
                    "https://api.mychair.co.in/api/v1/profile/avatar-files/uid-123.png",
                )
                user.save.assert_awaited_once()
                svc.storage.delete_avatar.assert_awaited_once_with(
                    "http://localhost:8000/api/v1/profile/avatar-files/old.png"
                )

    async def test_upload_avatar_rejects_invalid_type_and_oversized_file(self):
        svc = ProfileService()
        svc.storage = MagicMock()
        user = _make_user("salon_admin")

        with self.assertRaises(PermissionDeniedException):
            await svc.upload_avatar(
                user, _make_upload(b"not-an-image", filename="bad.txt", content_type="text/plain")
            )

        with self.assertRaises(PermissionDeniedException):
            await svc.upload_avatar(
                user,
                _make_upload(b"%PDF-1.4 fake", filename="doc.png", content_type="image/png"),
            )

        oversized = PNG_HEADER + b"a" * (MAX_AVATAR_SIZE_BYTES + 1)
        with self.assertRaises(PermissionDeniedException):
            await svc.upload_avatar(user, _make_upload(oversized))
