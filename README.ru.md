# verselect

Маршрутизация по версии API в заголовке для FastAPI.

`verselect` выбирает маршрут на основе даты в заголовке (например, `X-API-VERSION: 2022-02-02`).
Если клиент указал версию, которой нет, запрос будет направлен на ближайшую меньшую версию.
Неверсионированные роуты поддерживаются вместе с версионированными.

## Возможности

- Выбор версии по заголовку с откатом на ближайшую меньшую
- Отдельные OpenAPI-схемы по версиям и страница со списком версий
- Совместимость со стандартными роутерами FastAPI

## Установка

```bash
pip install verselect
```

## Быстрый старт

```python
from contextvars import ContextVar
from datetime import date

from fastapi import APIRouter
from starlette.responses import Response

from verselect import HeaderRoutingFastAPI

api_version_var: ContextVar[date] = ContextVar("api_version")
router = APIRouter(prefix="/v1")
webhook_router = APIRouter(prefix="/v1")


@router.get("/users")
def users():
    return Response(f"Hello from {api_version_var.get()}", media_type="text/plain")


@webhook_router.post("/webhooks")
def webhooks():
    return {"saved": True}


app = HeaderRoutingFastAPI(
    api_version_header_name="X-API-VERSION",
    api_version_var=api_version_var,
)

app.add_header_versioned_routers(router, header_value="2022-01-10")
app.add_header_versioned_routers(router, header_value="2022-02-11")
app.add_unversioned_routers(webhook_router)
```

Пример запроса с заголовком версии:

```bash
curl -H "X-API-VERSION: 2022-02-11" http://localhost:8000/v1/users
```

## Правила выбора версии

- Формат версии: дата ISO 8601 (`YYYY-MM-DD`).
- Точное совпадение всегда в приоритете.
- При отсутствии совпадения выбирается ближайшая меньшая версия.
- Если версия клиента старше самой ранней, возвращается `404`.

## OpenAPI и документация

- `/openapi.json?version=YYYY-MM-DD` возвращает схему для указанной версии.
- `/docs` показывает список всех доступных версий и ссылки на их документацию.

## Разработка (uv)

```bash
uv sync --dev
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest
```

Больше примеров — в `tests/_resources`.
