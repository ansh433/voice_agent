"""HTTP routes for issuing browser LiveKit tokens."""

from fastapi import APIRouter, status

from ..dependencies import BrowserTokenServiceDependency, CustomerIdDependency
from .schemas import BrowserTokenRequest, BrowserTokenResponse

router = APIRouter(prefix="/api", tags=["browser-session"])


@router.post(
    "/token",
    response_model=BrowserTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_browser_token(
    request: BrowserTokenRequest,
    service: BrowserTokenServiceDependency,
    customer_id: CustomerIdDependency,
) -> BrowserTokenResponse:
    """Issue credentials for one new browser voice session."""

    return service.create_browser_token(request, customer_id)
