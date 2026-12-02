import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie

from .accounts import SESSION_TTL, Accounts, SessionChanged, SessionRequired
from .schema import AccountError, LoginRequest, RegisterRequest, User

API_PREFIX = "/api/v1"
SESSION_COOKIE = "parkview_session"
WRITE_HEADER = "X-ParkView-Request"
EXPECTED_USER_HEADER = "X-ParkView-User-Id"
SessionCookie = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]
session_cookie = APIKeyCookie(
    name=SESSION_COOKIE, scheme_name="ParkViewSession", auto_error=False,
    description="Сессионная cookie, которую выдаёт вход или регистрация.",
)
ExpectedUser = Annotated[
    UUID,
    Header(alias=EXPECTED_USER_HEADER, description="ID пользователя, отображаемого клиентом. Сверяется с cookie."),
]

WRITE_HEADER_ERROR = "Обновите страницу и повторите действие."
COOKIE_HEADERS = {
    "Set-Cookie": {
        "description": "Сессионная cookie HttpOnly с SameSite=Lax и Path=/api/v1. Для HTTPS выставляется Secure.",
        "schema": {"type": "string"},
    },
}
ERROR_DESCRIPTIONS = {
    401: "Действующая сессия не найдена.",
    403: f"Требуется заголовок {WRITE_HEADER} со значением 1.",
    404: "Парковка не найдена.",
    409: "Сессия изменилась.",
    422: "Некорректные данные запроса.",
}


def errors(*statuses: int) -> dict:
    return {status: {"model": AccountError, "description": ERROR_DESCRIPTIONS[status]} for status in statuses}


class AccountRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError as exc:
                # Validation errors can include the original request body or password.
                fields = {tuple(str(part).lower() for part in error["loc"]) for error in exc.errors()}
                detail = "Проверьте заполнение полей."
                status = 422
                if ("header", WRITE_HEADER.lower()) in fields:
                    detail = WRITE_HEADER_ERROR
                    status = 403
                elif ("header", EXPECTED_USER_HEADER.lower()) in fields:
                    detail = "Требуется идентификатор текущего аккаунта."
                elif ("body", "email") in fields:
                    detail = "Укажите корректный email."
                elif ("body", "phone") in fields:
                    detail = "Укажите корректный номер телефона."
                elif ("body", "password") in fields and request.url.path.endswith("/register"):
                    detail = "Пароль должен содержать от 6 до 256 символов."
                response = JSONResponse({"detail": detail}, status_code=status)
            except SessionRequired:
                response = JSONResponse(
                    {"detail": "Войдите в аккаунт."}, status_code=401,
                    headers={"WWW-Authenticate": "APIKey"},
                )
            except SessionChanged:
                response = JSONResponse({"detail": "Сессия изменилась. Проверьте текущий аккаунт."}, status_code=409)
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) != sqlite3.SQLITE_BUSY:
                    raise
                response = JSONResponse(
                    {"detail": "Хранилище занято. Повторите попытку."}, status_code=503,
                    headers={"Retry-After": "1"},
                )
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return route


def require_write_header(x_parkview_request: Annotated[Literal["1"], Header(alias=WRITE_HEADER)]) -> None:
    """Require a header that browsers can send cross-origin only after a successful preflight."""


def require_session_cookie(token: Annotated[str | None, Security(session_cookie)]) -> str:
    if not token:
        raise SessionRequired
    return token


ProtectedSession = Annotated[str, Depends(require_session_cookie)]


def set_session_cookie(request: Request, response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path=API_PREFIX, httponly=True,
        samesite="lax", secure=request.url.scheme == "https",
    )


def account_router(accounts: Accounts, parking_ids: set[str]) -> APIRouter:
    router = APIRouter(
        prefix=API_PREFIX, route_class=AccountRoute,
        responses={
            503: {
                "model": AccountError,
                "description": "Хранилище временно занято.",
                "headers": {"Retry-After": {"schema": {"type": "integer"}}},
            },
        },
    )
    write = [Depends(require_write_header)]

    @router.post(
        "/auth/register", status_code=201, tags=["auth"], dependencies=write,
        responses={
            201: {"headers": COOKIE_HEADERS}, **errors(403, 422),
            409: {"model": AccountError, "description": "Дубликат email, дубликат телефона или смена сессии."},
        },
    )
    def register(
        data: RegisterRequest, request: Request, response: Response, session: SessionCookie = None,
    ) -> User:
        result = accounts.register(data, session)
        if result is None:
            raise HTTPException(409, "Пользователь с таким email или телефоном уже зарегистрирован.")
        user, token = result
        set_session_cookie(request, response, token, SESSION_TTL)
        return user

    @router.post(
        "/auth/login", tags=["auth"], dependencies=write,
        responses={
            200: {"headers": COOKIE_HEADERS}, **errors(403, 409, 422),
            401: {"model": AccountError, "description": "Неверный логин или пароль."},
        },
    )
    def login(
        data: LoginRequest, request: Request, response: Response, session: SessionCookie = None,
    ) -> User:
        result = accounts.login(data, session)
        if result is None:
            raise HTTPException(401, "Неверный логин или пароль.", {"WWW-Authenticate": "APIKey"})
        user, token = result
        set_session_cookie(request, response, token, SESSION_TTL)
        return user

    @router.get("/auth/me", tags=["auth"], responses=errors(401))
    def me(session: ProtectedSession) -> User:
        user = accounts.user_for_session(session)
        if user is None:
            raise SessionRequired
        return user

    @router.delete(
        "/auth/session", status_code=204, tags=["auth"], dependencies=write,
        responses={204: {"headers": COOKIE_HEADERS}, **errors(403, 409, 422)},
    )
    def logout(
        request: Request,
        response: Response,
        session: SessionCookie = None,
        expected_user: Annotated[UUID | None, Header(alias=EXPECTED_USER_HEADER)] = None,
    ) -> None:
        if accounts.logout(session, str(expected_user) if expected_user else None):
            set_session_cookie(request, response, "", 0)

    @router.get("/favorites", tags=["favorites"], responses=errors(401, 409, 422))
    def favorites(session: ProtectedSession, expected_user: ExpectedUser) -> list[str]:
        with accounts.favorite_access(session, str(expected_user)) as (db, user_id):
            return accounts.favorites(db, user_id)

    @router.put(
        "/favorites/{parking_id}", status_code=204, tags=["favorites"], dependencies=write,
        responses=errors(401, 403, 404, 409, 422),
    )
    def add_favorite(parking_id: str, session: ProtectedSession, expected_user: ExpectedUser) -> None:
        with accounts.favorite_access(session, str(expected_user), write=True) as (db, user_id):
            if parking_id not in parking_ids:
                raise HTTPException(404, "Парковка не найдена.")
            accounts.add_favorite(db, user_id, parking_id)

    @router.delete(
        "/favorites/{parking_id}", status_code=204, tags=["favorites"], dependencies=write,
        responses=errors(401, 403, 409, 422),
    )
    def remove_favorite(parking_id: str, session: ProtectedSession, expected_user: ExpectedUser) -> None:
        with accounts.favorite_access(session, str(expected_user), write=True) as (db, user_id):
            accounts.remove_favorite(db, user_id, parking_id)

    return router
