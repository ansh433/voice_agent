"""HTTP route for customer password login."""

from typing import NoReturn

from fastapi import APIRouter, HTTPException, status

from ..dependencies import AppSettingsDependency, CustomerAuthRepositoryDependency
from .schemas import LoginRequest, LoginResponse
from .service import authenticate_customer

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post("/login", response_model=LoginResponse, status_code=status.HTTP_200_OK)
async def login(
    request: LoginRequest,
    repository: CustomerAuthRepositoryDependency,
    settings: AppSettingsDependency,
) -> LoginResponse:
    """Exchange a customer phone and password for a JWT."""
    access_token = await authenticate_customer(
        request.phone,
        request.password,
        repository,
        settings=settings,
    )
    if access_token is None:
        _raise_invalid_credentials()
    return LoginResponse(access_token=access_token)


def _raise_invalid_credentials() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
