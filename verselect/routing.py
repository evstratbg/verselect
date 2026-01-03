import bisect
from collections import OrderedDict
from collections.abc import MutableMapping, Sequence
from datetime import date
from logging import getLogger
from typing import Any

from fastapi.routing import APIRouter
from starlette.datastructures import URL
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import BaseRoute, Match
from starlette.types import Receive, Scope, Send

from verselect.exceptions import InvalidApiVersionHeader
from verselect.utils import fast_parse_date

logger = getLogger(__name__)


class RootHeaderAPIRouter(APIRouter):
    """
    this class should be a root router of the FastAPI app when using header based
    versioning. It will be used to route the requests to the correct versioned route
    based on the headers. It also supports waterflowing the requests to the latest
    version of the API if the request header doesn't match any of the versions.

    If the app has two versions: 2022-01-02 and 2022-01-05, and the request header
    is 2022-01-03, then the request will be routed to 2022-01-02 version as it the closest
    version, but lower than the request header.

    Exact match is always preferred over partial match and a request will never be
    matched to the higher versioned route
    """

    def __init__(self, *args: Any, api_version_header_name: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.versioned_routes: dict[date, list[BaseRoute]] = {}
        self.unversioned_routes: list[BaseRoute] = []
        self.api_version_header_name = api_version_header_name.lower()
        self._api_version_header_name_bytes = self.api_version_header_name.encode()
        self._sorted_versioned_routes: OrderedDict[date, list[BaseRoute]] = OrderedDict()
        self._sorted_versions: list[date] = []
        self._min_routes_version: date | None = None
        self._sorted_routes_dirty = True

    def mark_versions_dirty(self) -> None:
        self._sorted_routes_dirty = True

    def _ensure_sorted_routes(self) -> None:
        if not self._sorted_routes_dirty:
            return
        if not self.versioned_routes:
            self._sorted_versioned_routes = OrderedDict()
            self._sorted_versions = []
            self._min_routes_version = None
            self._sorted_routes_dirty = False
            return
        sorted_routes = sorted(self.versioned_routes.items())
        self._sorted_versioned_routes = OrderedDict(sorted_routes)
        self._sorted_versions = list(self._sorted_versioned_routes.keys())
        self._min_routes_version = self._sorted_versions[0]
        self._sorted_routes_dirty = False

    @property
    def sorted_versioned_routes(self) -> OrderedDict[date, list[BaseRoute]]:
        self._ensure_sorted_routes()
        return self._sorted_versioned_routes

    @property
    def min_routes_version(self) -> date:
        self._ensure_sorted_routes()
        if self._min_routes_version is None:
            raise ValueError("No versioned routes are configured")
        return self._min_routes_version

    def find_closest_date_but_not_new(self, request_version: date) -> date:
        self._ensure_sorted_routes()
        index = bisect.bisect_left(self._sorted_versions, request_version)
        # as bisect_left returns the index where to insert item x in list a, assuming a is sorted
        # we need to get the previous item and that will be a match
        return self._sorted_versions[index - 1]

    def pick_version(
        self,
        request_header_value: date,
    ) -> list[BaseRoute]:
        if not self.versioned_routes:
            return []
        routes: list[BaseRoute] = []
        request_version = request_header_value.isoformat()

        if self.min_routes_version > request_header_value:
            # then the request version is older that the oldest route we have
            logger.info(
                "Request version %s is older than the oldest version %s ",
                request_version,
                self.min_routes_version.isoformat(),
            )
            return routes
        version_chosen = self.find_closest_date_but_not_new(request_header_value)
        logger.info(
            "Partial match. The endpoint with %s version was selected for API call version %s",
            version_chosen,
            request_version,
        )
        return self.versioned_routes[version_chosen]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        The main entry point to the Router class.
        """
        if "router" not in scope:  # pragma: no cover
            scope["router"] = self

        if scope["type"] == "lifespan":
            await self.lifespan(scope, receive, send)
            return

        header_value: date | None = None
        for key, value in scope["headers"]:
            if key == self._api_version_header_name_bytes:
                try:
                    header_value = fast_parse_date(value.decode())
                except InvalidApiVersionHeader:
                    response = JSONResponse(
                        [
                            {
                                "loc": ["header", self.api_version_header_name],
                                "msg": "Invalid API version header format",
                                "type": "value_error",
                            }
                        ],
                        status_code=422,
                    )
                    await response(scope, receive, send)
                    return
                break

        # if header_value is None, then it's an unversioned request and we need to use the unversioned routes
        # if there will be a value, we search for the most suitable version
        if not header_value:
            routes = self.unversioned_routes
        elif header_value in self.versioned_routes:
            routes = self.versioned_routes[header_value]
        else:
            routes = self.pick_version(request_header_value=header_value)
        await self.process_request(scope=scope, receive=receive, send=send, routes=routes)

    async def process_request(self, scope: Scope, receive: Receive, send: Send, routes: Sequence[BaseRoute]) -> None:
        """
        its a copy-paste from starlette.routing.Router
        but in this version self.routes were replaced with routes from the function arguments
        """

        partial = None
        partial_scope: MutableMapping[str, Any] = {}
        for route in routes:
            # Determine if any route matches the incoming scope,
            # and hand over to the matching route if found.
            match, child_scope = route.matches(scope)
            if match == Match.FULL:
                scope.update(child_scope)
                await route.handle(scope, receive, send)
                return None
            if match == Match.PARTIAL and partial is None:
                partial = route
                partial_scope = child_scope

        if partial is not None:
            #  Handle partial matches. These are cases where an endpoint is
            # able to handle the request, but is not a preferred option.
            # We use this in particular to deal with "405 Method Not Allowed".
            scope.update(partial_scope)
            return await partial.handle(scope, receive, send)

        if scope["type"] == "http" and self.redirect_slashes and scope["path"] != "/":
            redirect_scope = dict(scope)
            if scope["path"].endswith("/"):
                redirect_scope["path"] = redirect_scope["path"].rstrip("/")
            else:
                redirect_scope["path"] = redirect_scope["path"] + "/"

            for route in routes:
                match, child_scope = route.matches(redirect_scope)
                if match != Match.NONE:
                    redirect_url = URL(scope=redirect_scope)
                    response = RedirectResponse(url=str(redirect_url))
                    await response(scope, receive, send)
                    return None

        return await self.default(scope, receive, send)
