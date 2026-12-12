# 60 秒演示分镜（每周交付门禁用）

录制目的：交付门禁要求"本周有一个能打开的东西"。这条 60 秒录屏证明 W3 的交付：上传的 Word 被解析、切成 17 片写进 PostgreSQL、接口状态是 `chunked`。

时间轴按 60 秒排，允许 ±5 秒。录之前先跑一遍「录制前」，状态不对就不要按开始。状态：分镜已写、演练跑通，录屏未拍。

## 录制前（约 3 分钟）

1. 起数据库。解压版没有 Windows 服务，任选一条：

   ```powershell
   powershell -ExecutionPolicy RemoteSigned -File .\scripts\pg.ps1 start
   # 或者：schtasks /run /tn "PostgreSQL18-kb"
   ```

   确认：`python scripts/peek.py` 不报 `ConnectionTimeout`。

2. 起服务：双击 `serve.cmd`（前台窗口，别用后台隐藏进程）。确认 <http://127.0.0.1:8000/docs> 能打开、`/health` 返回 `db: ok`。

3. 清场。三条都要跑，否则库里的 seed 数据和上一拍的残留会让统计变花：

   ```powershell
   python scripts/seed_demo.py --clear      # 清 seed-* 报表演示数据
   python scripts/peek.py --clean           # 清 demo-chunks.txt
   python scripts/demo_prep.py w3-demo.docx # 清上一次录的同一份文档
   ```

   预期最后一条：`已重置 w3-demo.docx：删库行 0 条、磁盘文件 0 个`。清理后库里应该只剩 `0-demo.txt` 一条历史记录。

4. 演示文件：`D:\kb-assistant-demos\w3-demo.docx`（1MB 的真实 Word，带标题层级和表格）。没有就从知识库复制一份：

   ```powershell
   Copy-Item "D:\The Second Brain\raw\notes\2026-11-16-fde-learning-framework.docx" "D:\kb-assistant-demos\w3-demo.docx"
   ```

   文件名必须叫 `w3-demo.docx`：后面 `peek.py` 按文件名找它。

5. 桌面收拾：浏览器只留一个 `/docs` 标签，终端只留一个窗口。终端字号 14pt 起，窗口拉满 1920×1200（W1、W2 都是这个尺寸）。

6. 文件选择器的目录先停在 `D:\kb-assistant-demos`，确认 `w3-demo.docx` 排序靠前。W1 的教训：录制中途翻目录，时间全花在找文件上。

7. 录屏工具：分辨率 1920×1080 起、30 帧，先空录 3 秒再开口，开头剪掉。

## 分镜

| 时间 | 画面 | 操作 | 口播（直接念） |
|---|---|---|---|
| 0:00–0:05 | 终端 | 停在仓库根，先 `cls` 清屏 | 这是 W3 的交付：上传文档，解析成块，切片入库。 |
| 0:05–0:19 | 浏览器 `/docs` | 展开 `POST /documents/upload` → Try it out → Choose File 选 `w3-demo.docx` → Execute | 传一份 1MB 的 Word。 |
| 0:19–0:25 | 同上 | 滚到 Response，停在 201 与 `"status": "chunked"` | 201，状态是 chunked，说明解析和切片都过了。 |
| 0:25–0:28 | 终端 | `Get-ChildItem uploads\*_w3-demo.docx` | 磁盘上是这个文件，和响应里的 `stored_path` 是同一个名字。 |
| 0:28–0:38 | 终端 | `python scripts/peek.py w3-demo.docx` | 库里有 17 片、12132 字，长度落在 500 到 900 之间。 |
| 0:38–0:48 | 同屏 | 滚到 `[4]`，指出 `#8` `#9` `#10` 的开头是同一行表头 | Word 没有页码，page 为空；表格片每片都重复表头，翻到第 200 行也知道这三列是什么。 |
| 0:48–0:57 | 终端 | `python -m pytest -q`（约 7 秒） | 95 条测试全绿。 |
| 0:57–1:00 | 终端 | 停在 pytest 的绿行 | 下周做 embedding 和 pgvector 检索。 |

时间不够时先砍 0:25–0:28 那一拍：`stored_path` 已经出现在 201 响应里，磁盘确认是加分项。`pytest` 那 7 秒不要砍，绿字是门禁最硬的那一眼。

## 预期输出（对照用，id 每次不同）

201 响应：

```json
{"id":1282,"filename":"w3-demo.docx","size_bytes":1027982,"status":"chunked","uploaded_at":"2026-12-12T18:09:32.734175+08:00","stored_path":"5b2fac0472c347e0a8c79fdf0b8b9d0e_w3-demo.docx"}
```

`peek.py` 的关键三行：

```
[1] 每份文档的切片数与字符量
 1282      17     12132  w3-demo.docx
[3] 切片长度分布（全库）
     200-500:    1 片 /      309 字
    500-1000:   16 片 /    11823 字
[4] w3-demo.docx：17 片（状态 chunked）
```

`[4]` 里 `#8` `#9` `#10` 都以 `周次 | 本周目标 | 动手任务（做完这些就算做到） | 本周交付物` 开头，这是同一张表被切成三片后重复表头。口播就指这一行。

## 重录

文件名全库唯一，不清理第二遍必撞 409。每次重录前：

```powershell
python scripts/demo_prep.py w3-demo.docx
```

然后从 0:05 开始重录，剪掉前面那段接着用，或者整条重来。整条重来时把「录制前」第 3 步再跑一遍，别让上一拍的 17 片残留在库里。

## 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| 上传返回 409 `conflict` | 上一次录的 `w3-demo.docx` 还在库里 | `python scripts/demo_prep.py w3-demo.docx` |
| `/docs` 空白或转圈 | 服务没起，或静态资源没加载 | 重启 `serve.cmd`，先看 `/health` 是不是 `db: ok` |
| `/health` 返回 `db: down` | PostgreSQL 没起 | `scripts/pg.ps1 start` 或计划任务 |
| 终端统计里混进 seed 数据 | 没跑清场 | 重跑「录制前」第 3 步 |
| 录完 62 秒 | 文件选择器那拍最费时间 | 砍磁盘确认那一拍，或把 `pytest` 挪到片尾只留绿行 |
| 口播念了具体 id | id 每拍都变 | 只念 201、chunked、17 片，不念数字 id |

## 录完

- 文件存 `D:\kb-assistant-demos\YYYY-MM-DD-W3-60s.mp4`，命名跟着 W1、W2 的惯例。
- 拿它去周日 weekly 复盘记一条，本周交付物写"17 片入库 + 切片策略说明 + 95 passed + 60 秒录屏"。
- 这条录屏同时覆盖了上传落盘：W1 欠的 60 秒录屏如果想一起勾掉，复盘时写明"内容与 W1 的 D6 要求一致"再勾。
