# kb-assistant

企业知识库问答系统的后端。当前做到「知识层」：上传文档，文件落盘、元数据与切片写进 PostgreSQL，随后能列、能查、能删，也能看到每份文档切成了几片。

支持 PDF 文本层、Word 正文（含表格）、Excel 单元格、纯文本与 markdown。上传时同步解析并切片；扫描件这类抽不出文本的文件照常入库，标 `status: no_text`。

## 前置

- Python 3.10+
- PostgreSQL 12+，连接串通过 `DATABASE_URL` 提供

## 快速开始

```bash
pip install -r requirements.txt

# 把 .env.example 复制成 .env，再把里面的 CHANGE_ME 换成你的数据库口令
python db.py                                    # 建表，幂等，可反复执行
python -m uvicorn main:app --reload --port 8000
```

Windows 上更省事：双击 `D:\kb-assistant\serve.cmd`（或从任何目录调用它的绝对路径）。它自己 `cd` 到仓库根、先查 8000 是否被占、再用前台窗口跑 uvicorn，关窗口即停。**别用后台隐藏进程起服务**——父会话一结束它就跟着没了，浏览器只会回 `ERR_CONNECTION_REFUSED`，看着像端口写错。

打开 <http://127.0.0.1:8000/docs>，Swagger 里可以直接选文件试上传，不用写客户端。

> `/docs` 的 Swagger UI 是**自托管**的：4 个静态文件在 `static/swagger/`（swagger-ui-dist 5.17.14），页面不引用任何外网资源。FastAPI 默认从 `cdn.jsdelivr.net` 拉，那个域名在部分网络下完全不通，症状是 `/docs` 返回 200 但页面空白、看不到任何端点——不是路由没注册。离线或内网环境也能直接开。换版本就是替换这 4 个文件。

跑测试：

```bash
D:\kb-assistant\test.cmd                         # 最稳：从任何目录、任何 shell 都行
python scripts/check.py                          # 同上，另外先报数据库状态
cd D:\kb-assistant && python -m pytest -q        # 95 passed
```

数据库连不上时，依赖真库的 18 条会自动 skip 成 `77 passed, 18 skipped`——看到 skip 先去把数据库起起来。

`pytest` 的 rootdir 是**当前目录**。在 `D:\` 之类的上级目录直接敲 `python -m pytest -q`，pytest 会从盘根递归收集别的项目，撞上无关脚本就抛 `INTERNALERROR`，看起来像本项目坏了。要么在仓库根跑，要么用 `scripts/check.py`。

> Windows 上如果 PostgreSQL 是解压版、没注册成 Windows 服务，可以用 `scripts/pg.ps1 start|stop|status` 代管。已经在正常监听 5432 的环境（Windows 服务 / systemd / Docker / 云托管）跳过这一步。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 探活，顺带 ping 一次数据库 |
| POST | `/documents` | 只登记元数据，不上传文件本体 |
| POST | `/documents/upload` | 上传文件：落盘 + 登记 + 解析切片 |
| GET | `/documents` | 列表，默认 50 条，按上传时间倒序 |
| GET | `/documents/{id}` | 取单个文档，含 `status` |
| DELETE | `/documents/{id}` | 删除，连带删掉磁盘文件与切片 |

上传后 `status` 的三种值：`pending`（只登记了元数据）、`chunked`（切片已入库）、`no_text`（抽不出文本，例如扫描件）。

约束：扩展名限 `.pdf` `.docx` `.xlsx` `.txt` `.md`，单文件 ≤ 50MB，文件名全库唯一。列表的 `?limit=` 取值 1..200。

### 错误响应

所有失败都是同一个形状，客户端只判断 `error`，`detail` 给人看：

```json
{"error": "conflict", "detail": "文件名已存在: a.pdf"}
```

| status | error | 什么时候 |
|---|---|---|
| 400 | `invalid_limit` | `?limit=` 不在 1..200 |
| 404 | `not_found` | 文档 id 不存在 |
| 404 | `http_404` | 路由本身不存在 |
| 409 | `conflict` | 文件名重复 |
| 413 | `payload_too_large` | 单文件超 50MB |
| 422 | `validation_error` | 请求体字段不合法（`detail` 是逐字段列表） |
| 422 | `unsupported_extension` | 扩展名不在白名单 |
| 422 | `empty_file` | 上传了 0 字节文件 |
| 422 | `parse_failed` | 文件内容解析失败（名字是 `.pdf`、内容不是 PDF），整次上传已回滚 |
| 500 | `internal_error` | 未捕获异常；堆栈只进服务日志 |

## 配置

只有一个环境变量。

| 名称 | 说明 |
|---|---|
| `DATABASE_URL` | PostgreSQL 连接串，必填，例如 `postgresql://user:pass@host:5432/kb` |

`db.py` 自己读同目录的 `.env`（标准库实现，不需要 python-dotenv），格式是 `KEY=VALUE`；已经存在的环境变量优先于 `.env`。

仓库里不存任何凭据。`.env.example` 里的 `CHANGE_ME` 是占位符，照抄跑不通；真实口令只写在本地 `.env` 里，那个文件被 `.gitignore` 排除。忘了配就直接连库，会拿到一句明确的报错，而不是默默用某个默认口令连上去。

## 报表

三条查询，回答三个真问题：

| 名字 | 回答什么 |
|---|---|
| `unsliced_documents` | 哪些文档还没切片——检索覆盖率的缺口清单 |
| `by_extension` | 各类文件占多少空间——容量与解析器优先级 |
| `daily_uploads` | 每天入库多少、状态怎么分布、累计到这天多少 |

```bash
python scripts/seed_demo.py           # 灌 20 条 seed-* 演示文档（可反复执行，先清旧数据）
python reports.py                     # 跑全部三条
python reports.py unsliced_documents   # 只跑一条
python scripts/seed_demo.py --clear    # 清掉演示数据，不留痕
```

切片层还有一组带参数的查询（`document_stats`、`first_chunk_previews`、`chunk_size_histogram`）长在 `repo.py` 里供接口调用，终端里看结果用 `python scripts/peek.py`。W3 起切片在上传时自动写入，这几个查询看到的是真数据；`--seed` 造的演示片还留着，方便随时复现空库状态。

SQL 全文在 [sql/reports.sql](sql/reports.sql)，用 psql / DBeaver 打开就能跑；`reports.py` 只负责读文件、跑、打印成表。改查询改那个文件，别在 Python 里拼字符串——测试守的也是那个文件。

## 演示

每周交付门禁要一段 60 秒录屏。分镜、录制前清场、预期输出、重录与常见故障写在 [DEMO.md](DEMO.md)；`scripts/demo_prep.py` 负责重录前删同名的库行与磁盘文件（文件名全库唯一，不清必撞 409）。

## 项目结构

```
db.py                  数据库连接、建表 DDL、.env 读取
repo.py                仓库层接口 + 两个实现：PgRepo（生产）/ InMemoryRepo（测试）
models.py              Pydantic 请求与响应模型，422 就长在这里
errors.py              统一错误体：AppError 家族 + 四个异常处理器
parsers.py             解析层：文件 → 纯文本与结构块（PDF 文本层 / Word 正文+表格 / Excel 单元格），抽不出文本时返回空字符串而不是异常
chunk.py               切片层：块 → 检索单元（600 字目标、80 字重叠、页边界、表格重复表头）
main.py                全部 HTTP 路由、上传落盘与解析切片
reports.py             报表查询的装载与终端排版（SQL 不在代码里）
sql/reports.sql        三条报表查询正文，任何 SQL 客户端都能直接打开跑
scripts/pg.ps1         Windows 解压版 PostgreSQL 启停
scripts/seed_demo.py   给报表造 20 条演示数据，随时可清
scripts/peek.py        切片层三个带参数查询的终端视图；给文件名再看该文档的切片明细，附 demo 数据开关
scripts/demo_prep.py   录制前重置演示文档：删同名库行与磁盘文件，支持反复重录
scripts/parse.py       拿真文件手工验解析与切片：字数、块数、前 N 字，`--chunks` 看片数与长度分布
static/swagger/        Swagger UI 静态资源，/docs 自托管用，不依赖外网
tests/                 接口、上传落盘与解析切片、仓库层、真库约束、报表查询、切片聚合、解析、切片
```

## 已知限制

- 解析覆盖 PDF 文本层、Word 正文+表格、Excel 单元格：扫描件与纯图 docx 不 OCR，返回空文本由上层标 `status: no_text`；`.doc`/`.xls` 老格式直接拒（提示另存为新格式）
- Word 和 Excel 都没有页码——分页是渲染时算的，文件里不存，所以这几类的 `chunks.page_no` 一律为空
- 切片目标 600 字、上限 900、相邻片重叠 80 字。片长会在目标与上限之间浮动，因为一个段落、一张表的行、一页的文字都当成不可切的单元
- PDF 一页是硬边界：页再短也不和下一页拼，`page_no` 才指得准
- 表格按行切，每片重复表头；Excel 每片带 `[sheet: 名]`。表头识别规则是"首行到第一条竖线行"，没有表头、标题占两行以上、或整表只有一列的表会认错
- 表格片之间不做行级重叠，衔接靠重复表头
- 重切是整份替换（先删后插），不做增量
- 解析和切片在上传请求里同步跑，大文件会占住线程池的一个槽；没有任务队列
- `.txt`/`.md` 按 UTF-8 读，读不动再试 GB18030，两种都解不开才报 422
- 报表查询是写死的三条，不吃参数：要按日期区间或租户过滤，得改 `sql/reports.sql`
- 没有鉴权、没有分页游标、没有软删除
- 每请求开一条连接、用完就关，没有连接池
- 单机单目录存储，没有对象存储；进程被强杀会留下 `.part` 临时文件

## 开发笔记

踩坑记录、设计取舍、调试备忘在 [NOTES.md](NOTES.md)。
