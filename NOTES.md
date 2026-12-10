# 开发笔记

给维护者看的。使用者只需要读 [README.md](README.md)。

## 上传落盘为什么是这个顺序

```
写 .{uuid}.part  →  边流边算大小（超限立刻 413）  →  校验扩展名
                 →  replace() 成 {uuid}_{原名}   →  才调 repo.create()
```

先落盘、后写库，保证**任何一条库里的行都对应一个真实存在的文件**。反过来先写库再落盘，中途崩掉就会留下一条指向空气的行，之后 `GET /documents` 能列出它，`DELETE` 又删不掉磁盘上不存在的东西。

失败路径统一收尾：重名 409 时把刚写的文件删掉再抛，超限 413 时删掉 `.part`，所以失败不留垃圾文件。

## 磁盘文件名为什么要加 uuid 前缀

NTFS 大小写不敏感，`A.txt` 和 `a.txt` 落盘会互相覆盖；而 PostgreSQL 的 `UNIQUE` 是区分大小写的，同一个库能同时存 `A.txt` 和 `a.txt` 两行。一套文件同时伺候两种语义，必然对不上。

所以磁盘名固定是 `{uuid}_{原始文件名}`，撞名交给 uuid 解决，原始文件名只活在库里。`stored_path` 存的是裸文件名而不是完整路径，这样存储根目录以后能搬家，数据不用改。

## 表名沿用 documents，没改叫 files

16 周计划里写的是「files / chunks 表设计」。真正动手时那张表已经叫 `documents` 并跑了全套测试，改名要牵动 `repo.py` 的 SQL 字符串、`tests/test_pg_repo.py` 的断言、DDL 迁移、README 与 NOTES 里所有引用——换来的只是措辞和计划书一致，功能零变化。

所以保留 `documents`，只新增 `chunks`。计划书里的 `files` 指的就是这张表，术语不一样，实体是同一个。

## chunks 表的三个设计点

```sql
create table chunks (
    id            bigserial primary key,
    document_id   bigint not null references documents(id) on delete cascade,
    chunk_index   int    not null check (chunk_index >= 0),
    content       text   not null,
    char_count    int    not null check (char_count >= 0),
    page_no       int,
    created_at    timestamptz not null default now(),
    constraint chunks_doc_order_uniq unique (document_id, chunk_index)
);
```

1. **`on delete cascade`** —— 删文档时切片跟着走。没有它，`DELETE /documents/{id}` 只删了文件和主表行，切片变成查不到主人的孤儿；有了它，也不用在应用层手写 `delete from chunks`。
2. **`unique (document_id, chunk_index)`** —— 同一份文档切第二遍会撞键，逼着 W3 写「先删后插」而不是无脑追加。重复切片是 RAG 最常见的脏数据来源：库里有两套切片，检索时同一段话被命中两次，答案就开始复读。
3. **`page_no` 可空** —— PDF 有页码，docx/txt 没有。留空比塞 0 好：`where page_no is not null` 就能分辨「没有页码」和「第 0 页」。

W4 接 pgvector 时只加一列，不动结构：

```sql
-- create extension vector;
-- alter table chunks add column if not exists embedding vector(1536);
```

## 报表查询的三个要点（sql/reports.sql）

三条查询：`unsliced_documents`（哪些文档还没切片）、`by_extension`（按扩展名汇总占用）、`daily_uploads`（每天入库量与状态分布）。SQL 全文在 `sql/reports.sql`，`reports.py` 只负责装载、跑、排版——测试守的也是那个文件本身。

**1）`having count(c.id) = 0`，不能写 `count(*)`。** 左连接之后，没有切片的那批文档也各占一行（右表列全是 null），`count(*)` 数的是行数，结果恒为 1，条件永远不成立，Q1 会恒为空表。`count(c.id)` 不数 null，才算得出 0。这是 left join 计数最经典的坑，测试里专门有一条守着它。

**2）`split_part(filename, '.', -1)` 对没有点号的文件名返回整个文件名。** `split_part('README', '.', -1)` 是 `'README'` 而不是空串，直接拿来当扩展名会凭空多出一个叫 `README` 的"扩展名"。得先用 `position('.' in filename) > 0` 判断，没有点号的归到 `(无扩展名)`。`a.tar.gz` 取最后一段 = `gz`，这是刻意的（真实格式在最后）。

**3）聚合再窗口，分两层写。** 一层的 `sum(count(*)) over (order by date_trunc('day', uploaded_at))` 也能跑（窗口在分组之后求值），但窗口里的 `order by` 表达式必须与外层 `group by` 的表达式逐字一致——差一个 `::date` cast 就报 `must appear in the GROUP BY clause`。写成 `with daily as (按天聚合) select …, sum(uploads) over (order by day)` 两层既好读也踩不到。状态分桶用 `count(*) filter (where status = …)`，比 `sum(case when … then 1 else 0 end)` 清楚，也不会漏写 `else 0` 让 null 传染。

**自证（2026-12-03 实测）**：灌 20 条 `seed-*` 文档 → Q1 返回 20 条 seed 行；给其中 3 条各插 2 片 → Q1 返回 17 条。这一步比"看着像对"值钱：它证明 `having` 真在按文档计数，而不是恰好把整表吐了出来。

演示数据：`python scripts/seed_demo.py` 灌 20 条、`--slice 3` 顺手给前 3 条切片、`--clear` 清空。文件名全部以 `seed-` 开头，随时一把清掉，不碰自己的演示记录（`0-demo.txt`）。

## 应用层查询：同一批聚合的第二个入口（repo.py）

`sql/reports.sql` 那三条是**运维视角**：脱离 Python、psql 打开就能跑，看的是"库整体什么样"。切片层还有一组查询长在 `repo.py` 里，因为接口要用它们，而接口需要参数（`limit`、某个 `document_id`），SQL 文件里没法参数化：

| 方法 | 回答什么 | 与 reports.sql 的关系 |
|---|---|---|
| `document_stats(limit)` | 每份文档几片、共多少字 | `unsliced_documents` 是它的子集（筛 `chunk_count = 0`），但它也给出已切片文档的量 |
| `first_chunk_previews(limit)` | 每份文档的首片 80 字预览 | 报表里没有；列表页"这篇讲什么"要用 |
| `chunk_size_histogram(document_id=None)` | 切片长度四档分布 | 报表里没有；W3 切片策略的体检指标 |

两点值得记：

1. **`document_stats` 必须 left join。** `inner join` 会把还没切片的文档整行吞掉，恰好把"漏切"这个最该被看见的问题藏起来。这和 `unsliced_documents` 的坑是同一个，两处都用 `count(c.id)` 而不是 `count(*)`。
2. **长度看分布，不看平均。** 平均 600 字既可能是"每片 600"，也可能是"一半 100 一半 1100"；后者检索召回会明显走样，而这个差别只有分档能看出来。分档边界（200 / 500 / 1000）写死在 `chunk_size_histogram` 的 case 里，测试按 199 / 200 两点钉住边界。

口径一致性由两组测试各守一边：`tests/test_reports.py` 守 `unsliced_documents` 返回 0 片的文档，`tests/test_chunks_query.py` 守 `document_stats` 里同一份文档的 `chunk_count = 0`。两边算的必须是同一件事，否则报表说"还差 17 份"，接口说"还差 20 份"。

看数据不用起服务：

```bash
python scripts/peek.py            # 三个查询直接打成中文表
python scripts/peek.py --seed     # 造一份三片的 demo-chunks.txt（可反复跑，先删旧）
python scripts/peek.py --clean    # 删掉它
```

## 错误体只留一种形状（errors.py）

改造前同一个 API 吐三种错误体，客户端要写三套判断：

| 来源 | 原来返回 |
|---|---|
| 路由里 `raise HTTPException(409, "文件名已存在")` | `{"detail": "文件名已存在"}` |
| Pydantic 校验失败 | `{"detail": [{"loc": [...], "msg": ...}]}` |
| 框架自己的 404（路由不存在） | `{"detail": "Not Found"}` |

现在统一成 `{"error": <稳定标识>, "detail": <人话>}`：

| 场景 | status | error |
|---|---|---|
| 文档不存在 / 未知路径 | 404 | `not_found` / `http_404` |
| 文件名已存在 | 409 | `conflict` |
| `limit` 越界 | 400 | `invalid_limit` |
| 请求体字段不合法 | 422 | `validation_error`（detail 仍是逐字段列表） |
| 扩展名不在白名单 | 422 | `unsupported_extension` |
| 空文件 | 422 | `empty_file` |
| 超过 50MB | 413 | `payload_too_large` |
| 未捕获异常 | 500 | `internal_error` |

四个设计点：

1. **业务 422 与校验 422 分开取码。** `validation_error` 的 detail 是列表（前端能定位字段），`unsupported_extension` 的 detail 是句子（人话）。都叫 422，但形状不同，前端靠 `error` 分流，不靠猜 detail 类型。
2. **4xx 不写 error 级日志。** 客户端发错请求不是服务出事；给客户端错误都打 error 日志，真故障会被刷掉。只有 `status >= 500` 才进 `log.error`。
3. **兜底 500 不回堆栈。** 堆栈进日志，响应只给"服务器内部错误，详情见服务日志"。把 traceback 回给客户端等于免费公开内部结构（路径、表名、连接串片段）。测试里专门断言响应文本不含 `postgresql`/`secret`。
4. **`jsonable_encoder` 包围着 `RequestValidationError.errors()`。** 现在没有自定义 validator，`errors()` 本来就可序列化；但哪天加一个抛 `ValueError` 的 validator，`ctx` 里会塞进异常对象，直接进 `JSONResponse` 会在序列化阶段炸——那时炸的是错误处理器本身，现象是"报错的时候报错"，最难查。现在就包上。

改造成本比想象低：`main.py` 里把 8 处 `HTTPException(...)` 换成 `errors.NotFound/Conflict/...`，一行 `errors.install(app)`，全部测试只断言状态码，所以一条都没改。

## 解析层：为什么"抽不出文本"是正常返回（parsers.py）

W3 的第一层。上传来的文件得先变成纯文本，才有切片可言。这一层只有两个责任：拿到文本，或者把"拿不到"分成可区分的两种。

| 情形 | 处理 | 理由 |
|---|---|---|
| 不是 PDF / 文件损坏 | `ParseError` → 422，回滚已落盘的文件 | 重试一万次也不会好 |
| 扫描件（没有文本层） | 返回 `""`，调用方标 `status: no_text` | 不是故障，是这类文件的性质 |
| 加密但空口令能开 | 先 `decrypt("")` 再抽 | 大量 PDF 只设了权限口令，打开口令为空 |

把扫描件也当异常抛，批量导入 100 份里那 30 份扫描件会全部失败重试，而它们永远不会成功——队列被永远不会成功的任务堵死。"返回空字符串"是诚实的答案，让上层能统计"这批素材里有多少要 OCR"。

三个实现细节：

1. **页间用 `\n\n` 而不是 `\n`。** `chunks.page_no` 就靠这个边界还原：切块时数到第几个空行，就知道这块在第几页。用单换行会把这个信息烧掉，之后只能靠猜。
2. **异常一律包成 `ParseError` 并带文件名。** pypdf 对坏文件抛的类型不固定（`PdfStreamError`、`EmptyFileError`……），调用方不该认识这些名字；批处理日志里也得能指认是哪个文件。
3. **测试样本是现场搓的 PDF。** `tests/test_parsers.py` 里的 `_build_pdf` 拼最小合法 PDF、xref 偏移量当场算。不往 git 塞二进制，还能精确造出"两页""空文本层""坏字节"这些形态。

真实文件另验一次，因为手搓 PDF 覆盖不到 ToUnicode CMap 和中文子集字体：

```powershell
python scripts\parse.py "某个中文 PDF.pdf" --stat
文件：结构设计原理考点知识讲义.pdf
字符：21131   块（页）：26   平均每块：812 字
```

26 页抽出 26 块、中文无乱码，页边界和编码两条都过。

### Word：表格才是正文（parse_docx）

docx 和 PDF 的难点不同。PDF 难在"文本能不能出来"，docx 难在"出来的顺序对不对"。

python-docx 有个顺手的属性 `document.paragraphs`，但它只收集 `<w:p>`——**表格整张消失**。企业文档里表格常常才是要点（指标、参数、报价），先用 `paragraphs` 再补表格也救不回来，因为两者的先后顺序已经丢了。所以这里直接走 `document.element.body` 的 XML 子节点，`<w:p>` 和 `<w:tbl>` 谁在前谁先出（`_iter_body_blocks`）。

| 决定 | 做法 | 理由 |
|---|---|---|
| 表格怎么进文本 | 一行表格 = 一行文本，单元格间 ` \| ` | 制表符在日志和切片预览里看不见；竖线是纯文本分隔的通行写法 |
| 尾随空单元格 | 切到最后一个非空单元格为止 | `甲 \| ` 那个尾巴没有内容对应，是噪音；用 `rstrip` 硬切会把内容里自带的竖线一起吃掉 |
| 空段落 | 丢掉 | Word 里常拿空行当间距，留着只会制造空块 |
| 页码 | 一律没有 | 分页是渲染时按纸张宽度算的，文件里不存这个信息。`chunks.page_no` 为空不是缺陷 |

**"块"是这条路线的统一口径。** PDF 一块 = 一页，Word 一块 = 一段或一张表，两者都用 `\n\n` 分隔。下游切片器只认这一个分隔符，就不用为来源分支。

交叉验证同一份讲义的两种格式（同一份内容，两个解析器）：

```
结构设计原理考点知识讲义.pdf    字符：21131   块（页）：26   平均每块：812 字
结构设计原理考点知识讲义.docx   字符：21022   块：401    平均每块：52 字
```

字数差 109（0.5%），差的量级正是 PDF 页眉页脚和 Word 段落切分的差，说明两个解析器抽的是同一份内容、没有大面积丢字。

**401 块、平均 52 字是个警告，不是成果。** Word 天然自带段落边界，比 PDF 的"只能按页"更细，但一块一段会切出大量几十字的碎片，检索时既不够上下文、又会撞 top-k。所以块在这里的角色是**边界提示**而不是最终切片单位——D4 定切片策略时，要把相邻小块合到目标长度、同时不跨标题级别。这是 W3 后半段的核心问题。

### Excel：二维矩阵摊平（parse_xlsx）

Excel 和前两种文件的根本不同：PDF 是线性文本流，Word 是块序列，Excel 是**二维矩阵**。摊平成一维必须做选择，这里的选择是"一行源表 = 一行文本，单元格间 ` | `"——和 Word 表格完全相同，下游看到 `a | b | c` 就知道是表格行，不用问文件类型。

| 决定 | 做法 | 理由 |
|---|---|---|
| 值还是公式 | 算出过的值优先，值缺失的那格退到公式原文 | 检索要"钢筋单价 4800"，不要 `=VLOOKUP(...)`；但公式列全消失比给公式更糟 |
| 纵向合并（跨行） | 铺平，值下延到每一行 | 不铺平看不出"这两行同属一个分类" |
| 整行横向合并 | 只保留一份 | 真实文件里同一个大标题重复了 5 遍，纯噪音，白占字数预算 |
| sheet 名 | 块首写 `[sheet: 名称]` | 多页工作簿不知道出处，就没法回答"这个数在哪张表里" |
| 整数 | `4800` 不带 `.0` | openpyxl 把整数读成 float，直接 `str()` 变 `"4800.0"`，检索"4800"命中不了 |
| 空 sheet | 整个跳过，不产块 | 空块会污染切片 |

**为什么开两遍文件。** openpyxl 的 `data_only` 是打开时决定的，一个 workbook 里看不到"公式"和"缓存值"两样。只读值的话，程序生成、从没在 Excel 里打开过的工作簿读出来是空的——而且不是整本空：有标题行，公式列全消失，最难看的那种。这里按**格**兜底而不是按书兜底，第一版写的"整本为空才回退"被真实文件当场证伪。

真实文件验证（同一份数据的两个工作簿，只读）：

```
A股短线作战卡_1万本金.xlsx          字符：17610   块：4    平均每块：4402 字
A股四维筛选_谷神模式_20261108.xlsx   字符：49990   块：5    平均每块：9998 字
```

第一份在去掉重复标题前后是 26459 → 17610 字，省 33%，内容一字没少。

**每块 4000–10000 字，比 Word 的 52 字和 PDF 的 812 字都大得多。** 一个 sheet 一块太粗，切片器必须能把 Excel 的块按行二次切到目标长度，而且每切一段都要**重复表头**——否则第 200 行那一段读出来是 `钢筋 | 8 | 4100`，谁也不知道这三列是什么。这是 D4 切片策略里 Excel 特有的那条约束，PDF 和 Word 都没有。

## 切片层：600 字、80 字重叠、标题跟着表走（chunk.py）

W3 的第二层。解析层给的是"块"，切片层把块拼成检索单元。三个数先定下来：

| 决定 | 取值 | 理由 |
|---|---|---|
| 目标长度 | 600 字 | 中文一段话能独立讲清一件事的量级，也给后面 512 token 的上下文窗口留余量 |
| 上限 | 900 字 | 段落、表格行、一页文字都当成不可切的单元，宁可片长不均，也不切出半句话 |
| 重叠 | 80 字 | 跨切点那句话两片都读得到，命中了不是半句 |

**页是硬边界。** PDF 一页的文字再短也不和下一页拼：`chunks.page_no` 一片只能记一个页码，拼了就只能指错其中一页。一页自己超上限时才切，切出来的每一片都记同一页。

**表头必须跟着切点走。** Word 表格与 Excel 都按行切成"表头 + 若干行"，每片重复表头；Excel 片首再带 `[sheet: 名]`。第 200 行单独读出来是 `钢筋 | 8 | 4100`，没有表头就是天书。表头识别规则是"从首行数到第一条带竖线的行"：首行是列名算一行；首行是跨列大标题、下一行才是列名算两行。整表没有表头、标题占两行以上、单列表，这三种会认错，目前没有更好的信号，记在 README 的已知限制里。

**标题跟着表走。** 真实文档的结构是"小标题 → 一张表 → 小标题 → 一张表"，这份 FDE 讲义就是。第一版按"遇到表就先把攒着的段落切出去"实现，真文件跑出来 60 片、最短 13 字，全是 `附录　一页速查（打印贴墙）` 这种孤儿标题。改成先把所有块拆成不可切的"单元"，再按顺序装进目标长度，标题自然和它下面那张表进同一片：同一份文件变成 17 片，309–894 字，平均 713。这是真文件证伪纸面设计的一例，测试样本搓不出这种结构。

**切片只决定单元怎么装，不决定单元怎么切。** 单元有三种来源：段落（可自由合并）、页（页内切出的片不可再拆）、表格（一片不可再拆）。切点因此永远落在段落、表格行、页内句子边界上。

**重叠只在同一组连续段落被拆开时补。** 页内与表内的重叠由拆分函数自己带；装片阶段的段落之间补尾巴，用段落组号判断是不是同一组，避免把表格尾巴粘到下一张表上。

写入是整份替换：`repo.replace_chunks()` 在一个事务里删旧片、插新片、改 `documents.status`。只插会撞 `unique (document_id, chunk_index)`，只在没有切片时插则策略改了不生效。

上传链的状态：`pending`（只登记元数据）→ `chunked`（有切片）/ `no_text`（空文本，扫描件）。解析失败回滚整次上传：删库行、删磁盘文件、回 422 `parse_failed`，"库里有行必有文件"这条不变量不破。

真文件验证（`python scripts/parse.py <file> --chunks`）：

```
2026-11-16-fde-learning-framework.docx
字符：11797   块：80   平均每块：147 字
切片：17 片
每片字数：最短 309  最长 894  平均 713
```

## 测试

唯一入口是 `python -m pytest`。别用 `python tests/test_repo.py` 直接跑测试文件——那完全不经过 pytest，`sys.path[0]` 变成 `tests\`，`from repo import ...` 必然 `ModuleNotFoundError`。

仓库根的 `conftest.py` 与 `pyproject.toml` 里的 `pythonpath = ["."]` 负责把仓库根塞进 `sys.path`，两者互补（老版本 pytest 不认 `pythonpath`，靠 conftest 兜底）。从任何工作目录跑都该全绿。

```
95 passed                       数据库在跑
77 passed, 18 skipped          数据库不可达，真库那 18 条自动 skip（test_pg_repo 4 + test_chunks 5 + test_reports 3 + test_chunks_query 6）
```

看到 skip 不是通过，先把数据库起起来。这条踩过两次：PostgreSQL 挂了几天没人发现，`pytest` 一直报绿，实际真库约束一条都没验。

## Windows 环境的两个坑

本机没装 PowerShell 7，只有 `powershell.exe`（5.1）。所有命令按 5.1 写。

想用 `.\scripts\pg.ps1 start` 这种简写，得先开一次执行策略：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

已经开着的终端会缓存旧策略，改完要重开。不然会报 `PSSecurityException` / `在此系统上禁止运行脚本`。

## 踩过的坑

1. **psycopg 的 `with conn:` 只提交事务，不关闭连接。** 用它当连接管理会每请求漏一条连接，100 次后打满 `max_connections`，服务整体挂死。必须 `contextlib.closing()` 显式关。

2. **`return` 不能写在 `with conn:` 块里。** 提前返回会跳过 `conn.commit()`，psycopg 在关闭时回滚整条事务——`create()` 明明返回了 id，库里却查不到。正确顺序是：取结果 → commit → 关闭；异常路径 rollback。

3. **`pg_ctl -l` 的日志不能放 `data\` 目录。** postmaster 自己也在 data 里写日志，撞上会报 `could not open file: sharing violation` 并空转 30 秒。日志放 `%TEMP%`。

4. **写给 `powershell.exe`（5.1）执行的 `.ps1` 必须存成 UTF-8 with BOM。** 没有 BOM 时它按 GBK 读，中文注释会被撕成乱码并报语法错（`Unexpected token 'data'`）。注意用编辑器改完这个文件要确认 BOM 还在。

5. **`Start-Process -Wait` 会连子孙进程一起等。** postmaster 不会退出，于是命令永远挂住。要启动数据库用 `-PassThru` 不等待，或交给计划任务。

5b. **别在会被取消的后台任务里启数据库。** `pg_ctl start` 拉起的 postmaster 是那个 shell 的子进程，任务的进程树一被回收（取消、超时、终端关闭），数据库跟着一起被杀——表还在，5432 却没人监听，报错看着像"密码错了"或 `ConnectionTimeout`。2026-12-02 亲手试过一次：库起好之后取消启动用的后台任务，两个补丁测试立刻变成超时。**启库要么走计划任务，要么用一个不会被取消的独立进程，起完不要再去碰它的父进程。**

6. **解压版 PostgreSQL 不注册 Windows 服务。** 重启电脑后 5432 没人监听，`/health` 报 `db: down`。本机用计划任务（登录时触发）+ 启动文件夹里的一个 `.cmd` 兜底；具体名字因人而异，不写进仓库。

7. **连接串会进终端和截图，打印前先打码。** `db.mask()` 把密码换成 `***`，`python db.py` 输出的 `schema 就绪：postgresql://postgres:***@localhost:5432/kb` 才是该出现在录屏和日志里的形状。原样 `print(DSN)` 等于把口令贴到墙上。

8. **默认连接串里不要放真实口令。** `db.DSN` 的兜底值是带 `CHANGE_ME` 的占位符，`connect()` 撞上它会直接抛 `RuntimeError` 指路 `.env`。这样忘了配置是显式失败，而不是悄悄用某个默认口令连上去——后者意味着口令迟早会跟着代码进仓库。

9. **`/docs` 里那个 `Execute` 在卡片最底部，`Cancel` 在最顶部。** 演示和录屏时两次都死在这儿——展开接口卡片后眼睛往上看容易点到 `Cancel`/`Reset`，真正的蓝色提交条在最下面。

10. **`python -m pytest -q` 的 rootdir 取当前目录，不是仓库根。** 2026-12-05 在 `D:\` 里跑了一次：pytest 从盘根开始递归收集，`D:\ppt-master\...\ppt_to_md.py` 被 import；那个脚本自己把 pgAdmin 附带的 Python 库塞进 `sys.path`，于是 `PIL` 解析到 `D:\postgresql\pgsql\1\pgAdmin 4\python\Lib\site-packages\PIL`——那份缺 `_imaging` 扩展，`ImportError` 在 collection 阶段把 `SystemExit` 抛穿，收场是 `INTERNALERROR` + `22 errors`，看着像本项目崩了，其实本项目一行代码都没跑到。
    `pyproject.toml` 里的 `testpaths = ["tests"]` 只对 rootdir 生效，cwd 一变它就管不着；补 `-c pyproject.toml --rootdir ...` 但**不给目标路径**同样没用，收集起点仍然是 cwd（实测仍炸）。两条可靠跑法：cwd 必须是 `D:\kb-assistant`；或在任何目录跑 `python scripts/check.py`，它自己切到仓库根并先报数据库状态。

    同一个坑的第三个版本：在 `C:\Users\<用户>` 里跑 `python -m pytest -q` 会直接把解释器打崩（`Current thread's C stack trace` + `SystemExit`），因为主目录下 pytest 会去翻 `AppData`、缓存目录和一堆无关文件。所以"谁都能跑"的那条路不能是 `python -m pytest`，只能是包一层：仓库根的 `test.cmd`（`cd /d "%~dp0"` 后跑 pytest），双击或从任何目录用绝对路径调用都行。

11. **`/docs` 白屏不等于"接口没注册"，FastAPI 默认把 Swagger UI 放在 jsdelivr CDN 上。** 2026-12-05 演示前发现 `/docs` 只有一个空页面，第一反应是路由写错了。真相：`GET /docs` 返回 200、HTML 壳完整，但页面里唯一的 `<script src>` 指向 `https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js`，而这个域名在本机网络上**一个字节都下不来**——DNS 能解析（`104.16.180.112`，Cloudflare），TCP/TLS 直接失败：css、bundle、standalone-preset 三个资源实测全是 `000` + `0B`，0.3–0.7 秒就放弃。bundle 没加载 → `#swagger-ui` 永远是空的 → 看着像没有端点。

    判据一行就够：`curl.exe -s -o NUL -m 12 -w "%{http_code}" https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js`，回 `000` 就是它。

    修法（已落地）：把 swagger-ui 搬进仓库自托管。`registry.npmmirror.com` 可达（2.96 MB，4.8 秒），下 `swagger-ui-dist-5.17.14.tgz`，抽出 `swagger-ui-bundle.js` / `swagger-ui.css` / `swagger-ui-standalone-preset.js` / `favicon-32x32.png` 放进 `static/swagger/`（合计 1.75 MB，进仓库，换来 clone 即离线可用），然后 `FastAPI(docs_url=None)` + `app.mount("/static/swagger", StaticFiles(...))` + 自己渲染 `/docs`。

    顺手挖出第二个坑：FastAPI 的 `get_swagger_ui_html` 模板**只引一个 bundle.js**，脚本里却写 `SwaggerUIBundle.SwaggerUIStandalonePreset`。那个符号由 `swagger-ui-standalone-preset.js` 单独暴露——数过，5.17.14 的 bundle 里命中 **0** 次，preset 文件里 **2** 次。所以自托管时不能照抄模板，要照官方 `index.html` 引两个 `<script>`，并且对 preset 做存在性判断（`typeof preset === "function"` 才 push 进 presets），缺了也照常渲染。

    验收到位才算修完：`msedge.exe --headless=new --window-size=1500,1700 --virtual-time-budget=9000 --screenshot=...` 截图，画面里能看到 `default` 分组下 6 个端点、`POST /documents` 就在第二行。截图留在 `D:\kb-assistant-demos\2026-12-05-docs-selfhosted.png`。

## M1 收工验证记录

一次性验收，留着备查：

- [x] `/health` 返回 `{"status":"ok","db":"ok"}`
- [x] `/docs` 上走通增删查（POST 201 → GET 200 → 重名 409 → DELETE 204）
- [x] 上传 `POST /documents/upload` → 磁盘有文件、库里有行、`stored_path` 三处一致
- [x] `pytest -q` → 30 passed
- [x] 重启 uvicorn 后文档还在；重启 PostgreSQL 后也在
- [x] 连打 150 次 `/health` 后 `pg_stat_activity` 里只有 1 条连接（无连接泄漏）
- [x] 上传失败（409 / 413 / 422）不在磁盘留垃圾文件
- [ ] 换台电脑按 README 能跑起来
