"""统一错误模型：状态码、错误码、响应体形状只在这里定义一次。

为什么要有这一层：路由里散着 `raise HTTPException(409, "文件名已存在: ...")` 时，
客户端拿到的是 `{"detail": "..."}`，422 拿到的是 `{"detail": [ {...}, ... ]}`（Pydantic 的
形状），404 又可能是 `{"detail": "Not Found"}`。同一个 API 三种错误体，前端只能写三种判断，
写文档的人也只能逐个抄。改成一种：

    {"error": "conflict", "detail": "文件名已存在: policy.pdf"}

`error` 是稳定标识（给代码判断），`detail` 是人话（给日志和人看）。
Pydantic 的 422 保留明细列表，只是外层包成同一个形状。

用法：`errors.install(app)`，路由里 `raise errors.NotFound(...)` 即可，不再自己拼状态码。
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("kb.errors")


class AppError(Exception):
    """业务错误的基类。子类只改两个类属性，路由侧不用记 HTTP 名。"""

    status = 500
    code = "internal_error"

    def __init__(self, detail: str, *, code: str | None = None, status: int | None = None):
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code
        if status:
            self.status = status


class BadRequest(AppError):
    status = 400
    code = "bad_request"


class NotFound(AppError):
    status = 404
    code = "not_found"


class Conflict(AppError):
    status = 409
    code = "conflict"


class PayloadTooLarge(AppError):
    status = 413
    code = "payload_too_large"


class UnprocessableEntity(AppError):
    """业务侧的 422（扩展名、空文件）。Pydantic 的 422 走 validation_error，两者可分。"""

    status = 422
    code = "invalid_request"


def _body(error: str, detail) -> dict:
    return {"error": error, "detail": detail}


def install(app: FastAPI) -> None:
    """把四个处理器挂到 app 上。幂等：重复调用只是覆盖同名处理器。"""

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        # 4xx 不记 error 级日志：客户端发错不是服务出事，刷日志会淹掉真问题。
        if exc.status >= 500:
            log.error("%s %s -> %s: %s", request.method, request.url.path, exc.code, exc.detail)
        return JSONResponse(status_code=exc.status, content=_body(exc.code, exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # jsonable_encoder 不能省：errors() 里可能带 ValueError 实例，直接塞 JSONResponse 会炸。
        return JSONResponse(
            status_code=422,
            content=jsonable_encoder(_body("validation_error", exc.errors())),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # 兜住框架自己的 404/405，以及任何还没改干净的老式 HTTPException。
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(f"http_{exc.status_code}", exc.detail),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # 兜底：堆栈进日志，响应里只给一句人话。把 traceback 回给客户端等于免费送内部结构。
        log.exception("未捕获异常 %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content=_body("internal_error", "服务器内部错误，详情见服务日志"),
        )
