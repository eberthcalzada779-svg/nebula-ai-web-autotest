"""FastAPI 应用总入口：全局异常拦截、启动建表与自恢复、挂载 API、演示商城、Allure 报告与单进程前端产物。"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import (
    ALLURE_REPORTS_DIR,
    DEMO_MALL_DIR,
    FRONTEND_DIST_DIR,
    ensure_directories,
)
from .database import Base, engine, SessionLocal, ensure_schema_migrations
from .core_utils import AppError, err_response, ok_response
from .seed import init_seed_data
from .routers import (
    auth_projects,
    mall_api,
    locators,
    cases_ai,
    runs_reports,
    storage_settings,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_directories()
    from .core_utils import sync_network_bj_offset
    sync_network_bj_offset()
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations()
    db = SessionLocal()
    try:
        init_seed_data(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="基于AI辅助生成的Web端自动化测试平台",
    version="3.4.0",
    description="毕业设计全栈系统：AI DOM精简生成 + 自定义定位融合 + 失败自愈 + Allure双版本 + 强一致清理",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_allure_cache(request: Request, call_next):
    """防止浏览器缓存已清理的 Allure 报告页面，确保强一致清理体验。"""
    response = await call_next(request)
    if request.url.path.startswith("/static-allure"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(status_code=exc.http_status, content=err_response(exc.message, code=exc.code, data=exc.data))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content=err_response(f"请求参数校验失败：{exc.errors()}", code=422))


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content=err_response(f"服务器内部错误：{exc}", code=500))


@app.get("/api/health")
def health_check():
    return ok_response({"status": "healthy", "version": "3.4.0"})


# 挂载全套业务路由
app.include_router(auth_projects.router)
app.include_router(mall_api.router)
app.include_router(locators.router)
app.include_router(cases_ai.router)
app.include_router(runs_reports.router)
app.include_router(storage_settings.router)

# 确保静态目录存在后挂载
ensure_directories()
app.mount("/static-allure", StaticFiles(directory=str(ALLURE_REPORTS_DIR), html=True), name="static-allure")
if DEMO_MALL_DIR.exists():
    @app.get("/mall", include_in_schema=False)
    async def redirect_mall_trailing_slash():
        """兼容无尾斜杠 /mall 访问，防止被单进程 SPA 兜底路由误拦截为 404。"""
        return RedirectResponse(url="/mall/", status_code=307)

    app.mount("/mall", StaticFiles(directory=str(DEMO_MALL_DIR), html=True), name="demo-mall")

# 答辩单进程模式：若已执行 npm run build 生成 frontend/dist，则直接由 FastAPI 同进程托管前端 SPA
if FRONTEND_DIST_DIR.exists() and (FRONTEND_DIST_DIR / "index.html").exists():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        if full_path.startswith(("api/", "mall", "static-allure")):
            return JSONResponse(status_code=404, content=err_response("接口或资源不存在", code=404))
        candidate = FRONTEND_DIST_DIR / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_DIST_DIR / "index.html"))
