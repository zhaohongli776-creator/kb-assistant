-- sql/reports.sql —— W2 报表查询（2026-12-03）
--
-- 为什么把 SQL 单独放一个文件、而不是塞进 Python 字符串：
--   1) 能直接用 psql / DBeaver / 任何客户端打开就跑，评审不用读代码拼字符串；
--   2) reports.py 和 tests/test_reports.py 读的是**同一份文件**——
--      测试守的是这个文件本身，不是它的第二份拷贝（拷贝一漂移就全白搭）；
--   3) 改查询不需要碰 Python，改动面小。
--
-- 约定：每个查询以 `-- @@ report: <名字>` 开头，名字是稳定标识（等于接口名，别乱改），
-- 一个查询一条语句，结尾分号可留可去。装载逻辑见 reports.py 的 load()。
--
-- 三条查询各自回答一个真问题：
--   unsliced_documents ── 哪些文档还没切片？（检索覆盖率的缺口清单）
--   by_extension       ── 各类文件占多少空间？（容量与解析器优先级）
--   daily_uploads      ── 每天的入库量与状态分布？（运营侧看板）


-- @@ report: unsliced_documents
-- 问题：documents 里有、chunks 里一条都没有的文档。
--
-- 为什么是 left join + having count(c.id) = 0，而不是 inner join：
--   inner join 只保留"两边都有"的行，正好把我们想找的那批**筛掉**了；
--   left join 把没匹配上的文档的 c.* 填成 null，再用 having 把有切片的剔掉，剩下的就是缺口。
--   count(c.id) 用 c.id 而不是 count(*)：count(*) 数的是行数（左连接后每行至少 1），
--   没有切片的文档也会被数成 1，永远等于 0 不成立。这是 left join 计数最经典的坑。
--   写成 count(c.id) 时 null 不被计数，没有切片的文档才算 0。
--
-- 为什么 group by d.id 之后还能 select d.filename：
--   id 是主键，其余列函数依赖于它，PostgreSQL 允许这种写法（不用把 5 个列全塞进 group by）。
--
-- 等价写法 `where not exists (select 1 from chunks c where c.document_id = d.id)` 通常更快
-- （不用聚合），但 left join 版本顺手能扩展出"每个文档有几片"，需要计数时选它。
select
    d.id,
    d.filename,
    d.size_bytes,
    d.status,
    d.uploaded_at
from documents d
left join chunks c on c.document_id = d.id
group by d.id
having count(c.id) = 0
order by d.uploaded_at desc, d.id desc;


-- @@ report: by_extension
-- 问题：按扩展名看文档数与占用空间。
--
-- case 那一圈是为了处理没有点号的文件名：
--   split_part('README', '.', -1) 返回的是整个 'README'，不是空串——
--   直接拿它当扩展名，会凭空多出一个叫 README 的"扩展名"。
--   position('.') 先判断有没有点，没有的归到 (无扩展名)。
--   'a.tar.gz' 取最后一个点 → gz，这是刻意的（真实格式在最后一段）。
--
-- count(*) 和 count(distinct ...) 在这里一样，因为 documents.filename 本身有唯一约束；
-- 换成"一人多条"的表就必须用 count(distinct)。
select
    case
        when position('.' in d.filename) > 0
            then lower(split_part(d.filename, '.', -1))
        else '(无扩展名)'
    end                                    as ext,
    count(*)                               as docs,
    pg_size_pretty(sum(d.size_bytes))       as total_size,
    pg_size_pretty(round(avg(d.size_bytes))::bigint) as avg_size,
    max(d.uploaded_at)                      as latest_upload
from documents d
group by 1
order by sum(d.size_bytes) desc, ext;


-- @@ report: daily_uploads
-- 问题：每天入库多少、状态怎么分布、累计到这天一共多少。
--
-- 两步走：先按天聚合（daily），再对聚合结果开窗口（外层）。
-- 为什么不写成一层的 sum(count(*)) over (order by ...)：
--   那样也能跑——窗口函数在分组之后才求值，所以 sum(count(*)) 是合法的，
--   但对读者来说"聚合再窗口"分成两层更好读，也不容易踩 group by 表达式的坑
--   （date_trunc(...)::date 必须和外层 order by 里的表达式逐字一致，差一个 cast 就报错）。
--
-- count(*) filter (where ...) 比 sum(case when ... then 1 else 0 end) 清楚得多，
-- 而且不会把"状态未知"的行算进任何一个桶（case 版本容易写漏 else 0 → null 传染）。
-- running_total 用 sum(...) over (order by day)，pct_of_all 用 sum(...) over ()：
-- 带 order by 是累计（跑到这一行为止），不带 order by 是全量合计。
with daily as (
    select
        date_trunc('day', d.uploaded_at)::date            as day,
        count(*)                                          as uploads,
        count(*) filter (where d.status = 'pending')      as pending,
        count(*) filter (where d.status = 'ready')        as ready,
        count(*) filter (where d.status = 'failed')       as failed
    from documents d
    group by 1
)
select
    day,
    uploads,
    pending,
    ready,
    failed,
    sum(uploads) over (order by day)                     as running_total,
    round(100.0 * uploads / nullif(sum(uploads) over (), 0), 1) as pct_of_all
from daily
order by day;
