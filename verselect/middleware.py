import inspect
from contextvars import ContextVar
from datetime import date
from typing import Annotated, Any

from fastapi import Header
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_dependant
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from verselect.exceptions import InvalidApiVersionHeader
from verselect.utils import fast_parse_date


def _get_api_version_dependant(header_name: str, version_example: str) -> Dependant:
    def api_version_dependency(**kwargs: Any) -> Any:
        return next(iter(kwargs.values()))

    api_version_dependency.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        parameters=[
            inspect.Parameter(
                header_name.replace("-", "_"),
                inspect.Parameter.KEYWORD_ONLY,
                annotation=Annotated[date, Header(examples=[version_example])],
                default=version_example,
            ),
        ],
    )

    return get_dependant(
        path="",
        call=api_version_dependency,
    )


class HeaderVersioningMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        api_version_header_name: str,
        api_version_var: ContextVar[date | None],
    ) -> None:
        self.app = app
        self.api_version_header_name = api_version_header_name
        self.api_version_var = api_version_var
        self._api_version_header_name_bytes = self.api_version_header_name.encode()
        self.version_dependant = _get_api_version_dependant(api_version_header_name, "2000-08-23")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        api_version_header = ""
        header_name_bytes = self._api_version_header_name_bytes
        for key, value in scope["headers"]:
            if key == header_name_bytes:
                api_version_header = value.decode()
                break

        if api_version_header:
            try:
                api_version_from_request_as_date = fast_parse_date(api_version_header)
            except InvalidApiVersionHeader:
                api_version_from_request_as_date = None
        else:
            api_version_from_request_as_date = None

        self.api_version_var.set(api_version_from_request_as_date)

        if not api_version_header:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.append(self.api_version_header_name, api_version_header)
            await send(message)

        await self.app(scope, receive, send_wrapper)
