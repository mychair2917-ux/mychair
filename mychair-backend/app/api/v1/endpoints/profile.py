from pathlib import Path

from fastapi import APIRouter, Body, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.feature_lock import FEATURE_LOCK_TOKEN_HEADER
from app.core.exceptions import ResourceNotFoundException
from app.core.rate_limit import get_client_ip
from app.models.user import User
from app.schemas.feature_lock import (
    ChangeFeatureLockPinRequest,
    RevokeFeatureLockRequest,
    SetFeatureLockPinRequest,
    UpdateFeatureLockSettingsRequest,
    VerifyFeatureLockPinRequest,
)
from app.schemas.profile import (
    AvatarRemoveRequest,
    ChangePasswordRequest,
    ProfileUpdateRequest,
)
from app.services.feature_lock_service import feature_lock_service
from app.services.profile_service import ProfileService
from app.utils.api_response import success_response

router = APIRouter()
profile_service = ProfileService()


@router.get("")
async def get_profile(
    current_user: User = Depends(get_current_user),
):
    profile = await profile_service.get_profile(current_user)
    return success_response(
        "Profile fetched successfully",
        data=profile.model_dump(mode="json"),
    )


@router.put("")
async def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
):
    profile = await profile_service.update_profile(current_user, payload)
    return success_response(
        "Profile updated successfully",
        data=profile.model_dump(mode="json"),
    )


@router.put("/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
):
    await profile_service.change_password(current_user, payload)
    return success_response("Password changed successfully", data={"updated": True})


@router.post("/avatar")
async def upload_avatar(
    avatar: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    profile = await profile_service.upload_avatar(current_user, avatar)
    return success_response(
        "Avatar updated successfully",
        data=profile.model_dump(mode="json"),
    )


@router.put("/avatar/remove")
async def remove_avatar(
    payload: AvatarRemoveRequest,
    current_user: User = Depends(get_current_user),
):
    if not payload.remove:
        return success_response("Avatar kept unchanged", data={"updated": False})
    profile = await profile_service.remove_avatar(current_user)
    return success_response(
        "Avatar removed successfully",
        data=profile.model_dump(mode="json"),
    )


@router.get("/avatar-files/{file_name}")
async def get_avatar_file(file_name: str):
    avatar_dir = profile_service.avatar_dir
    file_path = avatar_dir / file_name
    if not file_path.exists() or not file_path.is_file():
        raise ResourceNotFoundException(detail="Avatar file not found")
    suffix = file_path.suffix.lower()
    if suffix == ".png":
        media_type = "image/png"
    elif suffix == ".webp":
        media_type = "image/webp"
    else:
        media_type = "image/jpeg"
    return FileResponse(Path(file_path), media_type=media_type)


@router.get("/feature-lock")
async def get_feature_lock_status(
    current_user: User = Depends(get_current_user),
):
    status_data = await feature_lock_service.get_status(current_user)
    return success_response(
        "Feature lock settings retrieved successfully",
        data=status_data.model_dump(mode="json"),
    )


@router.post("/feature-lock/pin")
async def set_feature_lock_pin(
    payload: SetFeatureLockPinRequest,
    current_user: User = Depends(get_current_user),
):
    status_data = await feature_lock_service.set_initial_pin(current_user, payload)
    return success_response(
        "4-digit PIN configured successfully",
        data=status_data.model_dump(mode="json"),
    )


@router.put("/feature-lock/pin")
async def change_feature_lock_pin(
    payload: ChangeFeatureLockPinRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    client_ip = get_client_ip(request)
    status_data = await feature_lock_service.change_pin(
        current_user, payload, client_ip=client_ip
    )
    return success_response(
        "4-digit PIN updated successfully",
        data=status_data.model_dump(mode="json"),
    )


@router.put("/feature-lock/settings")
async def update_feature_lock_settings(
    payload: UpdateFeatureLockSettingsRequest,
    current_user: User = Depends(get_current_user),
):
    status_data = await feature_lock_service.update_settings(current_user, payload)
    return success_response(
        "Feature lock settings updated successfully",
        data=status_data.model_dump(mode="json"),
    )


@router.post("/feature-lock/verify")
async def verify_feature_lock_pin(
    payload: VerifyFeatureLockPinRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    client_ip = get_client_ip(request)
    data, token = await feature_lock_service.verify_pin_and_issue_token(
        current_user, payload, client_ip=client_ip
    )
    response = success_response("PIN verified successfully", data=data)
    response.headers[FEATURE_LOCK_TOKEN_HEADER] = token
    return response


@router.post("/feature-lock/revoke")
async def revoke_feature_lock_token(
    request: Request,
    payload: RevokeFeatureLockRequest = Body(default=RevokeFeatureLockRequest()),
    current_user: User = Depends(get_current_user),
):
    token = request.headers.get(FEATURE_LOCK_TOKEN_HEADER)
    await feature_lock_service.revoke_from_request(
        current_user,
        raw_token=token,
        revoke_all=payload.revoke_all,
    )
    return success_response("Feature lock session revoked", data={"revoked": True})


