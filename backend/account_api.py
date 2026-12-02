from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .accounts import SESSION_TTL, Accounts
from .schema import AccountError, LoginRequest, RegisterRequest, User

API_PREFIX = "/api/v1"
SESSION_COOKIE = "parkview_session"
SessionCookie = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


class AccountRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError as exc:
                # Validation errors can include the original request body or password.
                fields = {tuple(error["loc"]) for error in exc.errors()}
                detail = "Проверьте заполнение полей."
                if ("body", "email") in fields:
                    detail = "Укажите корректный email."
                elif ("body", "phone") in fields:
                    detail = "Укажите корректный номер телефона."
                elif ("body", "password") in fields and request.url.path.endswith("/register"):
                    detail = "Пароль должен содержать от 6 до 256 символов."
                response = JSONResponse({"detail": detail}, status_code=422)
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return route


def require_write_header(x_parkview_request: Annotated[str | None, Header()] = None) -> None:
    # A browser cannot send this header cross-origin without a successful preflight.
    if x_parkview_request != "1":
        raise HTTPException(403, "Обновите страницу и повторите действие.")


def set_session_cookie(request: Request, response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path=API_PREFIX, httponly=True,
        samesite="lax", secure=request.url.scheme == "https",
    )


def account_router(accounts: Accounts, parking_ids: set[str]) -> APIRouter:
    router = APIRouter(
        prefix=API_PREFIX, route_class=AccountRoute, responses={422: {"model": AccountError}},
    )
    write = [Depends(require_write_header)]

    def current_user(session: SessionCookie = None) -> User:
        user = accounts.user_for_session(session)
        if user is None:
            raise HTTPException(401, "Войдите в аккаунт.")
        return user

    @router.post("/auth/register", status_code=201, tags=["auth"], dependencies=write)
    def register(
        data: RegisterRequest, request: Request, response: Response, session: SessionCookie = None,
    ) -> User:
        result = accounts.register(data, session)
        if result is None:
            raise HTTPException(409, "Пользователь с таким email или телефоном уже зарегистрирован.")
        user, token = result
        set_session_cookie(request, response, token, SESSION_TTL)
        return user

    @router.post("/auth/login", tags=["auth"], dependencies=write)
    def login(
        data: LoginRequest, request: Request, response: Response, session: SessionCookie = None,
    ) -> User:
        result = accounts.login(data, session)
        if result is None:
            raise HTTPException(401, "Неверный логин или пароль.")
        user, token = result
        set_session_cookie(request, response, token, SESSION_TTL)
        return user

    @router.get("/auth/me", tags=["auth"])
    def me(user: User = Depends(current_user)) -> User:
        return user

    @router.delete("/auth/session", status_code=204, tags=["auth"], dependencies=write)
    def logout(request: Request, response: Response, session: SessionCookie = None) -> None:
        accounts.logout(session)
        set_session_cookie(request, response, "", 0)

    @router.get("/favorites", tags=["favorites"])
    def favorites(user: User = Depends(current_user)) -> list[str]:
        return accounts.favorites(user.id)

    @router.put("/favorites/{parking_id}", status_code=204, tags=["favorites"], dependencies=write)
    def add_favorite(parking_id: str, user: User = Depends(current_user)) -> None:
        if parking_id not in parking_ids:
            raise HTTPException(404, "Парковка не найдена.")
        accounts.add_favorite(user.id, parking_id)

    @router.delete("/favorites/{parking_id}", status_code=204, tags=["favorites"], dependencies=write)
    def remove_favorite(parking_id: str, user: User = Depends(current_user)) -> None:
        accounts.remove_favorite(user.id, parking_id)

    return router
