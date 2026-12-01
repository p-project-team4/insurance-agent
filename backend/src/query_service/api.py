"""FastAPI 앱. 실행: uvicorn query_service.api:app --reload (backend/ 에서)."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from query_service import __version__
from query_service.contracts import QueryRequest, QueryResponse, Status
from query_service.logging_config import configure_logging
from query_service.service import QueryService

logger = logging.getLogger("query_service.api")


def create_app(service: QueryService | None = None) -> FastAPI:
    configure_logging()
    app = FastAPI(title="insurance-agent query API", version=__version__)
    app.state.service = service or QueryService()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/query", response_model=QueryResponse, response_model_exclude_none=False)
    def query(req: QueryRequest, request: Request) -> QueryResponse:
        return request.app.state.service.ask(req)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        # 내부 예외 내용(스택, SQL 등)은 로그에만 남기고 응답에는 넣지 않는다.
        logger.exception("unhandled error on %s", request.url.path)
        body = QueryResponse(status=Status.ERROR, message="서버 내부 오류가 발생했습니다.")
        return JSONResponse(status_code=500, content=body.model_dump(mode="json"))

    return app


app = create_app()
