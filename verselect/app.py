from collections.abc import Callable, Sequence
from contextvars import ContextVar
from datetime import date
from logging import getLogger
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.applications import AppType
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.params import Depends as DependsType
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter
from fastapi.templating import Jinja2Templates
from starlette.routing import BaseRoute, Route
from starlette.types import Lifespan

from verselect.exceptions import InvalidApiVersionHeader
from verselect.middleware import HeaderVersioningMiddleware
from verselect.routing import RootHeaderAPIRouter
from verselect.utils import fast_parse_date

CURR_DIR = Path(__file__).resolve()
logger = getLogger(__name__)


def make_api_version_dependency(
    *,
    header_name: str,
    default_date: date,
) -> Callable[..., date | None]:
    def dependency(
        x_api_version: Annotated[str | None, Header(alias=header_name, examples=[default_date.isoformat()])] = None,
    ) -> date | None:
        if x_api_version:
            return fast_parse_date(x_api_version)
        return None

    return dependency


class HeaderRoutingFastAPI(FastAPI):
    templates = Jinja2Templates(directory=CURR_DIR.parent / "docs")

    def __init__(
        self,
        *args: Any,
        api_version_header_name: str = "X-API-VERSION",
        api_version_var: ContextVar[date] | ContextVar[date | None] | None = None,
        routes: list[BaseRoute] | None = None,
        docs_url: str | None = "/docs",
        redoc_url: None = None,
        openapi_url: str | None = "/openapi.json",
        default_response_class: type[Response] = JSONResponse,
        responses: dict[int | str, dict[str, Any]] | None = None,
        deprecated: bool | None = None,
        dependencies: Sequence[DependsType] | None = None,
        on_startup: Sequence[Callable[[], Any]] | None = None,
        on_shutdown: Sequence[Callable[[], Any]] | None = None,
        callbacks: list[BaseRoute] | None = None,
        lifespan: Lifespan[AppType] | None = None,
        **kwargs: Any,
    ) -> None:
        if api_version_var is None:
            api_version_var = ContextVar("api_header_version")
        self.api_version_var = cast("ContextVar[date | None]", api_version_var)
        self.api_version_header_name = api_version_header_name
        self._swagger_dirty = True
        super().__init__(*args, **kwargs, openapi_url=None, docs_url=None, redoc_url=None)
        self.router: RootHeaderAPIRouter = RootHeaderAPIRouter(
            routes=self.routes,
            on_startup=on_startup,
            on_shutdown=on_shutdown,
            default_response_class=default_response_class,
            dependencies=dependencies,
            callbacks=callbacks,
            deprecated=deprecated,
            responses=responses,
            api_version_header_name=api_version_header_name,
            lifespan=lifespan,
        )
        self.swaggers: dict[str, dict[str, Any]] = {}
        router = APIRouter(routes=routes)
        self.docs_url = docs_url
        self.openapi_url = openapi_url

        if self.openapi_url is not None:
            router.add_route(
                path=self.openapi_url,
                endpoint=self.openapi_jsons,
                include_in_schema=False,
            )
            if self.docs_url is not None:
                router.add_route(
                    path=self.docs_url,
                    endpoint=self.swagger_dashboard,
                    include_in_schema=False,
                )
        self.add_unversioned_routers(router)
        self.add_middleware(
            HeaderVersioningMiddleware,
            api_version_header_name=self.router.api_version_header_name,
            api_version_var=self.api_version_var,
        )

    def enrich_swagger(self) -> None:
        """
        This method goes through all header-based apps and collect a dict[openapi_version, openapi_json]

        For each route a `X-API-VERSION` header with value is added

        """
        unversioned_routes_openapi = get_openapi(
            title=self.title,
            version=self.version,
            openapi_version=self.openapi_version,
            description=self.description,
            terms_of_service=self.terms_of_service,
            contact=self.contact,
            license_info=self.license_info,
            routes=self.router.unversioned_routes,
            tags=self.openapi_tags,
            servers=self.servers,
        )
        if unversioned_routes_openapi["paths"]:
            self.swaggers["unversioned"] = unversioned_routes_openapi

        for header_value, routes in self.router.versioned_routes.items():
            header_value_str = header_value.isoformat()
            openapi = get_openapi(
                title=self.title,
                version=self.version,
                openapi_version=self.openapi_version,
                description=self.description,
                terms_of_service=self.terms_of_service,
                contact=self.contact,
                license_info=self.license_info,
                routes=routes,
                tags=self.openapi_tags,
                servers=self.servers,
            )
            # in current implementation we expect header_value to be a date
            self.swaggers[header_value_str] = openapi

    def _ensure_swagger(self) -> None:
        if self._swagger_dirty:
            self.swaggers = {}
            self.enrich_swagger()
            self._swagger_dirty = False

    async def openapi_jsons(self, req: Request) -> JSONResponse:
        self._ensure_swagger()
        version = req.query_params.get("version")
        if version is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="OpenApi version is required",
            )
        openapi_of_a_version = self.swaggers.get(version)
        if not openapi_of_a_version:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"OpenApi file of with version `{version}` not found",
            )

        return JSONResponse(openapi_of_a_version)

    async def swagger_dashboard(self, req: Request) -> Response:
        self._ensure_swagger()
        base_url = str(req.base_url).rstrip("/")
        version = req.query_params.get("version")
        if version:
            return get_swagger_ui_html(
                openapi_url=f"{self.openapi_url}?version={version}",
                title="Swagger UI",
            )

        return self.templates.TemplateResponse(
            "docs.html",
            {
                "request": req,
                "table": {version: f"{base_url}{self.docs_url}?version={version}" for version in sorted(self.swaggers)},
            },
        )

    def add_header_versioned_routers(
        self,
        *routers: APIRouter,
        header_value: str,
    ) -> list[BaseRoute]:
        """Add all routes from routers to be routed using header_value and return the added routes"""
        try:
            header_value_as_date = fast_parse_date(header_value)
        except InvalidApiVersionHeader as exc:
            raise ValueError("header_value should be in ISO 8601 format") from exc
        added_routes: list[BaseRoute] = []
        for router in routers:
            added_route_count = len(router.routes)
            self.include_router(
                router,
                dependencies=[
                    Depends(
                        make_api_version_dependency(
                            header_name=self.api_version_header_name, default_date=header_value_as_date
                        )
                    )
                ],
            )
            added_routes.extend(self.routes[len(self.routes) - added_route_count :])

        for route in added_routes:
            self.router.versioned_routes.setdefault(header_value_as_date, []).append(route)
        self.router.mark_versions_dirty()

        self._swagger_dirty = True
        return added_routes

    def add_unversioned_routers(self, *routers: APIRouter) -> None:
        for router in routers:
            self.include_router(router)
            self.router.unversioned_routes.extend(router.routes)
        self._swagger_dirty = True

    def add_unversioned_routes(self, *routes: Route) -> None:
        self.router.unversioned_routes.extend(routes)
        self._swagger_dirty = True
