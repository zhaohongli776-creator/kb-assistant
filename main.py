"""知识库助手 · 知识层（M1 后端 + W3 解析切片）。

跑起来：
    pip install -r requirements.txt
    python db.py                 # 建表（需要 DATABASE_URL）
    uvicorn main:app --reload
    # 打开 http://127.0.0.1:8000/docs

接口：
    GET    /health              健康检查（含数据库连通性）
    POST   /documents           登记一份文档元数据（201；重名 409；参数错 422）
    POST   /documents/upload    上传文件本体（multipart；落盘 + 登记 + 解析切片；超 50MB 413）
    GET    /documents           列出文档（默认 50 条）
    GET    /documents/{id}      取一份（404）
    DELETE /documents/{id}      删除（404；连带删磁盘文件与切片）

上传后的状态：pending（只登记元数据）→ chunked（切片已入库）/ no_text（扫描件等抽不出文本）。
解析失败（文件损坏、扩展名对不上）回滚整次上传：库行与磁盘文件一起删，返回 422 `parse_failed`。
"""
from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path, PurePosixPath
from string import Template
from uuid import uuid4

from fastapi import Depends, FastAPI, File, UploadFile, status
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import chunk
import errors
import parsers
from models import DocumentIn, DocumentOut, HealthOut
from repo import DocRepo, DuplicateFilename, InMemoryRepo, PgRepo

# docs_url=None：接管 /docs 自己渲染（见下方 swagger_ui）。
app = FastAPI(title="KB Assistant · M1", version="0.1.0", docs_url=None, redoc_url=None)
errors.install(app)  # 一种错误体：{"error": <稳定标识>, "detail": <人话>}

# /docs 自托管。FastAPI 默认从 cdn.jsdelivr.net 拉 swagger-ui，这个域名在本地网络上
# 完全不通（TCP 连不上，不是慢）：HTML 壳照常返回，但 swagger-ui-bundle.js 加载失败，
# 页面就只剩一个空 div —— 看起来像"接口没注册"，其实是前端资源一个字节都没下来。
# 三个文件放进 static/swagger/（swagger-ui-dist 5.17.14），/docs 从此不依赖外网。
STATIC_DIR = Path(__file__).parent / "static" / "swagger"
app.mount("/static/swagger", StaticFiles(directory=STATIC_DIR), name="swagger-ui")


# 页面自己拼。FastAPI 的模板只引一个 swagger-ui-bundle.js，脚本里却写
# SwaggerUIBundle.SwaggerUIStandalonePreset —— 那个符号由 swagger-ui-standalone-preset.js
# 单独暴露，5.x 的 bundle 里没有（数过：bundle 命中 0 次，preset 文件命中 2 次）。
# 照官方 index.html 引两个脚本，并对 preset 做存在性判断，缺了也照常渲染。
_SWAGGER_HTML = Template(
    """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="/static/swagger/swagger-ui.css">
<link rel="shortcut icon" href="/static/swagger/favicon-32x32.png">
<title>$title</title>
</head>
<body>
<div id="swagger-ui"></div>
<script src="/static/swagger/swagger-ui-bundle.js"></script>
<script src="/static/swagger/swagger-ui-standalone-preset.js"></script>
<script>
  const preset = window.SwaggerUIStandalonePreset;
  const presets = [SwaggerUIBundle.presets.apis];
  if (typeof preset === "function") { presets.push(preset); }
  SwaggerUIBundle({
    url: "$openapi_url",
    dom_id: "#swagger-ui",
    deepLinking: true,
    showExtensions: true,
    showCommonExtensions: true,
    presets: presets,
  });
</script>
</body>
</html>
"""
)


@app.get("/docs", include_in_schema=False)
def swagger_ui() -> HTMLResponse:
    return HTMLResponse(
        _SWAGGER_HTML.substitute(
            title=f"{app.title} · API",
            openapi_url=app.openapi_url or "/openapi.json",
        )
    )

# 上传约束：与 models.DocumentIn 的校验保持一致，这里是拿文件时再挡一次。
# 白名单从解析层来，能上传的格式 = 解析器支持的格式，不维护第二份。
ALLOWED_EXT = tuple(sorted(parsers.SUPPORTED_SUFFIXES))
MAX_BYTES = 50 * 1024 * 1024
UPLOAD_READ_BYTES = 1 << 20  # 1MB 一片，50MB 也不进内存


def upload_dir() -> Path:
    """落盘目录。KB_UPLOAD_DIR 可覆盖（测试用 tmp_path），默认 ./uploads。"""
    d = Path(os.environ.get("KB_UPLOAD_DIR", "uploads"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_filename(raw: str | None) -> str:
    """客户端给的 filename 是任意字符串：`../../etc/passwd`、`a\\b.txt` 都见过。

    只取最后一段，再按白名单卡扩展名，别让请求决定磁盘路径。
    """
    if not raw:
        raise errors.UnprocessableEntity("缺少文件名")
    name = PurePosixPath(raw.replace("\\", "/")).name.strip()
    if not name or name in {".", ".."} or len(name) > 255:
        raise errors.UnprocessableEntity(f"文件名非法: {raw!r}", code="invalid_filename")
    if PurePosixPath(name).suffix.lower() not in ALLOWED_EXT:
        raise errors.UnprocessableEntity(
            f"扩展名只支持 {'/'.join(ALLOWED_EXT)}", code="unsupported_extension"
        )
    return name


def _remove_stored(stored: str | None) -> None:
    """按库里记的文件名删盘上文件。再挡一次路径穿越：只认最后一段。"""
    if not stored:
        return
    name = PurePosixPath(stored.replace("\\", "/")).name
    if name and name not in {".", ".."}:
        (upload_dir() / name).unlink(missing_ok=True)

_repo_singleton: DocRepo | None = None
if os.environ.get("KB_REPO", "pg") == "memory":  # 无数据库时可用 KB_REPO=memory 起服务
    _repo_singleton = InMemoryRepo()


def get_repo() -> DocRepo:
    """依赖注入点：测试里用 app.dependency_overrides[get_repo] 换成内存实现。"""
    global _repo_singleton
    if _repo_singleton is None:
        _repo_singleton = PgRepo()
    return _repo_singleton


@app.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    db_state = "ok"
    try:
        from db import connect  # noqa: PLC0415

        # closing()：psycopg 的 with conn 不关连接，健康检查最容易被高频调用，必须显式关。
        with closing(connect()) as conn:
            with conn.cursor() as cur:
                cur.execute("select 1")
                cur.fetchone()
    except Exception as exc:  # 数据库没起来也不该让健康检查 500
        db_state = f"down: {type(exc).__name__}"
    return HealthOut(status="ok", db=db_state)


@app.post("/documents", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
def create_document(payload: DocumentIn, repo: DocRepo = Depends(get_repo)) -> DocumentOut:
    try:
        row = repo.create(payload.filename, payload.size_bytes)
    except DuplicateFilename as exc:
        raise errors.Conflict(f"文件名已存在: {exc}") from exc
    return DocumentOut(**row)


@app.post("/documents/upload", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...), repo: DocRepo = Depends(get_repo)
) -> DocumentOut:
    """收文件本体：落盘临时名 → 改正式名 → 写库 → 解析切片。

    顺序是刻意的——库里一旦有记录，盘上文件必然已在；反过来（先写库后落盘）
    会出现指向空文件的记录，那是脏数据。解析放在最后，失败时把库行与文件一起回滚。
    """
    root = upload_dir()
    name = _safe_filename(file.filename)

    token = uuid4().hex
    tmp = root / f".{token}.part"
    final_name = f"{token}_{name}"     # uuid 前缀：绕开 Windows 大小写不敏感的同名冲突
    final = root / final_name

    size = 0
    try:
        with tmp.open("wb") as fh:
            while data := await file.read(UPLOAD_READ_BYTES):
                size += len(data)
                if size > MAX_BYTES:
                    raise errors.PayloadTooLarge("文件超过 50MB 上限")
                fh.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)     # 超限/中断都不留半截文件
        raise
    finally:
        await file.close()

    if size == 0:
        tmp.unlink(missing_ok=True)
        raise errors.UnprocessableEntity("空文件", code="empty_file")

    tmp.replace(final)                  # 同盘改名，原子
    try:
        row = repo.create(name, size, final_name)
    except DuplicateFilename as exc:
        final.unlink(missing_ok=True)   # 库拒绝 → 磁盘也回收，别留孤儿
        raise errors.Conflict(f"文件名已存在: {exc}") from exc
    except BaseException:
        final.unlink(missing_ok=True)
        raise

    # 解析 + 切片。放在 create 之后：库一有行，磁盘上就必有文件。
    # 解析失败则把这一行和文件一起回滚，不留"库里有、文件坏了"的半截状态。
    # 解析是 CPU 活（大 PDF 能到秒级），扔进线程池，别堵事件循环。
    try:
        blocks = await run_in_threadpool(parsers.parse_blocks, final)
        chunks = chunk.chunk_blocks(blocks)
    except BaseException as exc:
        repo.delete(row["id"])
        final.unlink(missing_ok=True)
        if isinstance(exc, parsers.ParseError):
            raise errors.UnprocessableEntity(
                f"文件解析失败: {exc}", code="parse_failed"
            ) from exc
        raise

    rows = [c.as_dict() for c in chunks]
    doc_status = "chunked" if rows else "no_text"
    repo.replace_chunks(row["id"], doc_status, rows)
    row["status"] = doc_status
    return DocumentOut(**row)


@app.get("/documents", response_model=list[DocumentOut])
def list_documents(limit: int = 50, repo: DocRepo = Depends(get_repo)) -> list[DocumentOut]:
    if not 1 <= limit <= 200:
        raise errors.BadRequest("limit 必须在 1..200", code="invalid_limit")
    return [DocumentOut(**r) for r in repo.list(limit)]


@app.get("/documents/{doc_id}", response_model=DocumentOut)
def get_document(doc_id: int, repo: DocRepo = Depends(get_repo)) -> DocumentOut:
    row = repo.get(doc_id)
    if row is None:
        raise errors.NotFound(f"文档不存在: {doc_id}")
    return DocumentOut(**row)


@app.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(doc_id: int, repo: DocRepo = Depends(get_repo)) -> None:
    row = repo.get(doc_id)
    if row is None:
        raise errors.NotFound(f"文档不存在: {doc_id}")
    repo.delete(doc_id)
    _remove_stored(row.get("stored_path"))
