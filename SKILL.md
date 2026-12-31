---
name: smart3w
description: 智能网页抓取路由 + SearXNG 搜索 + 学术检索，支持 OpenAlex/Crossref/arXiv/Europe PMC 多源论文搜索（主题路由、加权 RRF 合并、进程内缓存与源级冷却）、作品、引用、参考文献与开放获取全文（JATS XML 清洗），支持 PDF/Office 文档解析（DOCX 超链接/列表/代码/批注脚注/合并单元格/修订删除/嵌套表格保真；PDF 低文字页可选 tesseract OCR，按 TSV 重建段落/多栏/表格布局，失败安全）、搜索即读、站点地图发现、递归抓取、CSS/XPath 结构化抽取与真实浏览器交互（点击/登录/翻页）；抓取支持 ETag/Last-Modified 条件刷新、304 复用、同 URL 单飞、可选跨进程共享持久缓存（文件锁/持久指标）、抖动退避与 Retry-After；提供离线搜索排序（nDCG/MRR/Hit）、正文抽取与页面质量基准及显式 --live 匿名真实评测；HTTP 模式提供 `/ui`（或 `/ui/`）搜索 API 控制台（WebUI），可配置 SearXNG 主实例地址、调用优先级与免费清单、默认搜索采用单源或显式多源融合、运行期数量/缓存/超时参数，管理密钥并真实测试 API 连通性，还将各来源官方剩余额度、不可查说明与腾讯元宝、豆包、AnySearch 免费额度的本地测算合并为统一的“搜索剩余额度”面板并逐卡标注实际/测算（本地账本非官方余额），并只读展示抓取缓存/回源指标。支持匿名免 Key 档（Tavily/Exa/Firecrawl/AnySearch，与认证档隔离冷却）、时间范围能力矩阵、多源融合（multi/balanced/deep，共识置信度、共享预算贯穿来源请求、保留全部候选后再筛选）与 MCP 输出不可信网页内容边界，运行期设置扩展为 14 项；支持 4 种明确语义的抓取方式：get 使用 Python HTTP（逐跳 SSRF/robots，失败回退 curl），fetch 使用内置 scrapling 包装器（DynamicFetcher + --real-chrome），stealthy 使用内置 scrapling 包装器（StealthyFetcher + --real-chrome），抓取后都会复检最终 URL，smart 按 Python HTTP → curl → fetch → stealthy 自动降级，启用压缩时对疑似挑战页/JS 外壳的 HTTP 成功页做质量门控并按需升级浏览器；隐藏脚本泄漏检测先剥离 JS 字符串字面量与注释再扫描可执行标识符，命中时回退仅可见 DOM，合法内联 JSON 数据页不误拒（v2.24.0）。结果在页面显式声明发布时间时附带 `published_at` / `published_at_source`；支持并发批量抓取、URL 去重缓存、robots.txt 检查与按域名限速；搜索支持 SearXNG / DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch 九个搜索来源、查询操作符（site/lang/after/before/短语/排除词）、确定性查询相关性/质量因子/去重来源共识的统一重排、去重与来源多样性、多实例故障转移与语言/时间/分类/安全搜索/引擎参数。默认输出尽量为 Markdown：普通网页提取正文并尽量保留图片为 Markdown 图片链接（保留 alt/title、按 URL 去重），微信文章按正文段落输出并保留插图。v2.26.0 起 MCP smart3w_fetch 默认由进程内 smart3w_fetch_pipeline.py 编排 HTTP/robots/质量门控/文档解析与压缩（浏览器阶段独立子进程组并支持取消终止），MCP 工具按 control（job/doctor，4 线程）与 data（16 线程）执行器隔离；crawl 支持并发有界 BFS；搜索冷缓存同键单飞、外部 provider 复用有界 HTTP 连接池；provider 健康与抓取指标采用快照 + 追加日志组提交；支持已抓取持久缓存正文的只读 BM25 全文检索（smart3w_cache_search），WebUI 与 doctor 只读展示脱敏搜索活动轨迹，provider 展示/能力/密钥变量元数据由单一来源派生。
version: 2.29.0
license: MIT
---

# Smart3W - 智能抓取路由 + 搜索

集 SearXNG 搜索与网页抓取于一体的智能工具。

## 工作流程

```
用户请求
    ├── 搜索模式：SearXNG 搜索 → 返回标题/URL/摘要
    └── 抓取模式：
            get      → Python HTTP（逐跳 SSRF/robots，失败回退 curl）
            fetch    → 仅内置 scrapling 包装器（DynamicFetcher + --real-chrome，抓后复检最终 URL）
            stealthy → 仅内置 scrapling 包装器（StealthyFetcher + --real-chrome，抓后复检最终 URL）
            smart    → Python HTTP → curl → scrapling fetch → scrapling stealthy
                       启用压缩时对疑似挑战页/JS 外壳的 HTTP 成功页做质量门控，按需升级浏览器

补充说明：
- 抓取成功后默认执行正文提取
- 默认输出尽量为 Markdown
- 普通网页会尽量保留正文图片为 Markdown 图片链接：`![alt](URL "title")`（保留 alt/title 并转义，按图片 URL 去重）
- 微信文章会优先按正文段落输出，并保留正文插图
- 抓取成功但压缩失败时，回退为原始 HTML
- 所有抓取策略失败时，命令直接失败
```

## Token 压缩（默认启用）

默认执行正文提取，输出尽量为 Markdown：
- 普通网页使用 `readability-lxml` 提取正文
- 微信文章使用 BeautifulSoup 提取 `js_content` / `rich_media_content`
- 普通网页会尽量保留正文图片为 Markdown 图片链接：`![alt](URL "title")`（保留 alt/title 并转义，按图片 URL 去重）
- 微信文章会按正文段落输出，并保留正文插图

自动去除：
- 导航栏、侧边栏、页脚
- 广告、追踪脚本、CSS
- 非正文噪音内容

**压缩效果示例**：原始 HTML 512B → 提取后 126B（保留 24%）

如需获取原始 HTML，使用 `--no-compress` 参数。

## Rust 加速后端（可选）

HTML→Markdown 抽取（普通网页 / 微信）、PDF 文本抽取、XLSX/CSV 表格渲染由独立 sidecar 二进制 `smart3w-rs` 加速；其余网络抓取仍由 Python 完成。二进制缺失、超时或返回 `ok:false` 时，`smart3w_rust.py` 自动回退纯 Python，功能不退化、不报错。

### 调用入口

- Python（`smart3w_rust.py`）：
  - `binary_path()` / `available()`：解析二进制路径 / 是否可用
  - `html_to_markdown(html)` / `wechat_to_markdown(html)` → `str | None`
  - `pdf_to_markdown(pdf_bytes)` → `(markdown, pages) | None`
  - `xlsx_to_markdown(xlsx_bytes)` → `(markdown, sheets) | None`
  - `csv_to_markdown(csv_bytes)` → `(markdown, rows) | None`
  - `doctor()` → `{available, path, mode, info?}`
- 集成路径（正常使用无需直接调用二进制）：
  - `smart3w_core.compress_html()` / `compress_wechat()` 先试 Rust，失败回退 readability-lxml / BeautifulSoup；
  - `smart3w_document.extract_document_file()` 对 `.pdf` / `.xlsx` / `.csv` 先试 Rust，失败回退 Python；旧版 `.xls` 不再尝试解析（明确报错），请先另存为 `.xlsx`；
  - `smart3w_fetch`、`smart3w_search(read_top)`、`smart3w_crawl` 的正文压缩与文档解析自动受益。
- 二进制 CLI（调试用，stdin 读原始字节，stdout 输出 JSON 信封）：

```bash
smart3w-rs version              # 或 --version
smart3w-rs doctor               # {"ok":true,"version":"0.1.0","capabilities":["html2md",...]}
smart3w-rs html2md   < page.html
smart3w-rs wechat2md < article.html
smart3w-rs pdf2md    < file.pdf
smart3w-rs xlsx2md   < book.xlsx
smart3w-rs csv2md    < data.csv
```

### 参数与环境变量

开关与路径见下文「环境变量」表的 `SMART3W_RUST` / `SMART3W_RS_BIN`。自动探测顺序：`SMART3W_RS_BIN` → `<包目录>/smart3w_rs/` → `<包目录>/bin/` → `<包目录>/rust/target/release|debug/` → `PATH` 中的 `smart3w-rs`（Windows 为 `smart3w-rs.exe`）。

### 输入输出示例

```bash
$ printf '<h1>Hi</h1><p>Hello <b>world</b></p>' | smart3w-rs html2md
{"markdown":"Hi\n==========\n\nHello **world**","meta":{"chars":30,"title":""},"ok":true}
```

失败示例（调用方据此回退）：

```json
{"ok":false,"error":"no extractable text (scanned/image PDF?)"}
```

```python
from smart3w_rust import pdf_to_markdown

result = pdf_to_markdown(open("a.pdf", "rb").read())
if result:  # None 表示应回退纯 Python
    markdown, pages = result
```

### 构建与运行前提

- 本机源码运行（需 Rust 工具链）：

```bash
cd rust
cargo build --release --locked
# 产物：rust/target/release/smart3w-rs（Windows 为 smart3w-rs.exe），smart3w_rust.py 会自动发现
```

- Docker：`Dockerfile` 多阶段构建（`rust:1-slim-bookworm` 编译 → `python:3.12-slim-bookworm` 运行），镜像自带 `/usr/local/bin/smart3w-rs`，无需额外卷或 env。
- `--locked` 依赖 `rust/Cargo.lock` 随源码一并提交；缺失时 Docker 构建会失败。
- DOCX / PPTX 不在本二进制范围，仍由 Python 解析。
- 关闭加速：设 `SMART3W_RUST=off`。

### 常见失败与排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| doctor 显示 Rust 未启用 / `rust.available=false` | 二进制不在候选路径或 `SMART3W_RUST=off` | 设 `SMART3W_RS_BIN`，或构建到 `rust/target/release/` |
| Docker 构建 `cargo build --release --locked` 失败 | 未提交 `rust/Cargo.lock`，或拉取 crate 失败 | 提交 lock 文件；检查构建网络/代理 |
| PDF 返回 `no extractable text (scanned/image PDF?)` | 扫描件无文本层且无可用 OCR 引擎或识别失败 | 安装 tesseract 及语言包（或用 `SMART3W_TESSERACT_CMD` 指定），确认 `SMART3W_OCR_ENABLED` 未关闭；失败安全只跳过失败页，纯扫描件仍返回明确错误 |
| 大文件超时 | 子进程超时 90s | 拆分/压缩输入；失败会自动回退纯 Python |
| 懒加载图片丢失 | Rust 产物不含 `![](` 且 HTML 有 data-src | 已自动回退纯 Python，无需处理 |
| doctor 的 `rust` 字段报错 | `smart3w_rust` 导入异常 | 查看 `rust.error`，确认文件随包安装 |

## 使用方法

### 最小抓取 smoke test

```bash
./scripts/fetch.sh smoke
```

用于验证最基本的抓取、落盘和输出非空是否正常。

### 网页搜索

```bash
# SearXNG 搜索，返回 JSON
./scripts/fetch.sh search "关键词" 10

# 进阶参数：语言 / 时间范围 / 分类 / 安全搜索 / 指定引擎
./scripts/fetch.sh search "关键词" 10 --language zh-CN --time-range week --categories news --safesearch 1 --engines google,bing
```

**输出格式**：
```json
{
  "success": true,
  "query": "关键词",
  "instance": "https://searxng.example.com",
  "results": [
    { "title": "标题", "url": "https://...", "snippet": "摘要...", "score": 0.9, "engines": ["google"], "positions": [1] }
  ],
  "result_count": 10
}
```

主实例（调用方显式地址 > WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认地址）不可用时，自动按 `SEARXNG_INSTANCES`（逗号分隔，WebUI 暂不管理备用实例）中的备用实例依次兜底。

当 `count` 超过单页结果数时，会自动请求 `pageno` 后续页（最多 10 页）。

### 学术检索

```bash
# 论文搜索：auto 按主题路由多源并合并去重；stdout 为 JSON
./scripts/fetch.sh scholar search "quantum computing" --count 5 --year-from 2020
./scripts/fetch.sh scholar search "retrieval augmented generation" --source arxiv --count 5
# 作品详情 / 引用 / 参考文献 / 开放获取全文（DOI、OpenAlex Work ID、arXiv ID、PMID 或 PMCID）
./scripts/fetch.sh scholar work "10.1371/journal.pone.0090087"
./scripts/fetch.sh scholar citations "10.1371/journal.pone.0090087" --count 5
./scripts/fetch.sh scholar fulltext "10.1371/journal.pone.0090087" --max-chars 8000
```

支持 `--source auto|openalex|crossref|arxiv|europepmc`、`--page`、`--year-from`、`--year-to`、`--open-access-only`、`--sort relevance|cited|newest`、`--no-abstract`、`--fetch-mode smart|get|fetch|stealthy`、`--timeout`、`--max-chars`、`--content-query`、`--max-tokens`；也可直接调用 `scripts/smart3w_scholar.py`。

### MCP 工具

| 工具 | 说明 |
| --- | --- |
| `smart3w_search` | 多 provider 搜索（SearXNG / DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch，匿名免 Key 档、多 key 轮换与冷却、时间过滤能力标注）、`provider=multi/balanced/deep` 多源融合、查询操作符、统一重排、去重与来源多样性、TTL 缓存；`read_top` 可直接复用正文或按单条预算并行抓取前 N 条 |
| `smart3w_scholar` | 学术检索（OpenAlex / Crossref / arXiv / Europe PMC）：多源论文搜索与 RRF 合并、作品详情、引用、参考文献与开放获取全文（含 JATS 清洗）；独立于通用搜索 provider 链，全文抓取复用 `smart3w_fetch` 安全策略 |
| `smart3w_fetch` | 单 URL 抓取（MCP 默认进程内管线，smart/get/fetch/stealthy，缓存 + robots + 限速；smart+压缩对 HTTP 成功但疑似挑战页/JS 外壳的页面做质量门控并尝试浏览器升级；自动解析 PDF/Office（DOCX 保真、可选 PDF OCR）；ETag/Last-Modified 条件验证、304 复用、同 URL 单飞、抖动退避/Retry-After；可选 `query` 相关段落筛选与 `max_age_seconds` 缓存新鲜度；可选跨进程共享持久缓存；缓存/回源指标） |
| `smart3w_crawl` | 批量抓取显式 URL，或用 `seed_url` + `max_depth`/`max_pages` 递归 BFS 抓取；`concurrency`（1-8，默认 3）控制并行度，递归按层并行且保持结果顺序；`run_async=true` 提交后台任务 |
| `smart3w_map` | 站点 URL 发现（sitemap + 首页链接 + 可选搜索） |
| `smart3w_extract` | 按 CSS / XPath schema 结构化抽取字段 |
| `smart3w_job` | 查询或取消后台 crawl 任务 |
| `smart3w_interact` | 真实浏览器交互：点击 / 填写 / 登录 / 翻页，支持 Cookie 与持久化 profile |
| `smart3w_sitemap` | Sitemap / Sitemap Index 解析（可选 `recursive` 递归展开）；返回 `urls`（含 `url`/`type`/`lastmod`）、`count`、`truncated`、`errors` 与兼容的 `output` 文本 |
| `smart3w_doctor` | 运行依赖与环境自检（含 Rust 加速后端状态）；`providers` 返回各外部 provider 的 key 数量与只读健康快照；`cache` 返回进程内命中/回源比率及持久缓存累计统计（只读诊断，不含 URL/正文）；`activity` 返回最近搜索调用/引擎尝试的脱敏摘要（最多 5 条）；`format="text"` 返回脱敏文本诊断，`check_search=true` 才真实检查搜索连通性 |
| `smart3w_cache_search` | 只读全文检索已持久化的抓取缓存正文（BM25，中英文分词）；`query` 非空且 ≤500 字符，`limit` 1-20（默认 5），`max_snippet_chars` 80-2000（默认 300）；仅检索启用 `SMART3W_FETCH_CACHE_FILE` 后缓存中成功、未过期、非原始 HTML 的正文，返回 URL/标题/片段/分数/匹配词/年龄/正文长度/存储时间，不返回完整正文；不联网、不写缓存 |

> `smart3w_search` / `smart3w_sitemap` 直接调用 `smart3w_core.py`；
> `smart3w_map` / `smart3w_extract` 与递归 crawl 的链接发现复用 `smart3w_discovery.py`；
> `smart3w_fetch` 默认由进程内 `smart3w_fetch_pipeline.py` 编排 Python HTTP（`scripts/smart3w_http.py`）/robots/curl 回退/质量门控/文档解析/压缩，仅 curl 回退与浏览器阶段启动外部进程（浏览器阶段 `scrapling_extract.py` 独立进程组，取消/超时终止进程树并复检最终 URL）；`scripts/page_quality.py` 做质量门控，疑似空壳时升级浏览器且只接受质量通过的渲染结果（不佳保留原 HTTP 结果），`--no-compress` 可关闭；`fetch.sh` 仍是 CLI、doctor 与兼容路径；`smart3w_executors.py` 将 MCP 工具隔离到 control（`smart3w_job`/`smart3w_doctor`，4 线程）与 data（16 线程）线程池并透传 contextvars；
> `smart3w_fetch` 的抓取缓存由 `fetch.sh` 外的 `mcp_server.py` + `smart3w_fetch_cache.py` + `smart3w_cache_metrics.py` 管理：同进程相同缓存键并发单飞；命中过期缓存时可用已有 ETag/Last-Modified 发条件请求，304 复用旧成功正文并标 `revalidated=true`；`SMART3W_FETCH_CACHE_FILE` 显式设置时才持久化，v2.23.0 起同一路径可由多进程读写，通过固定 `.lock` 旁车文件锁、锁内重读合并、临时文件 + fsync + 原子替换及字节/条数/7 天清理避免覆盖；磁盘与 `.metrics.json` 含明文正文/URL（不存 API Key），锁超时按未命中/不写入处理。读取持久缓存带硬字节上限（最大 256 MiB 或按配置推导的较小值），超限、不可读、非 UTF-8 或 JSON/版本/结构损坏时按未命中处理且拒绝写入覆盖原文件，避免丢失旧缓存。共享的是磁盘结果和计数，不是跨进程 single-flight：多 worker 仍可能并发各回源一次。WebUI 与 doctor 只读展示计数与比率。v2.26.0 起持久指标改为快照 + `<缓存>.metrics.json.journal` 追加日志（每 128 行/32KB 压缩、约每 16 行/1 秒 fsync，旧快照摘要 token 使陈旧日志失效；掉电或 fsync 失败最多丢短窗观测计数，不影响 entries）；同进程冷搜索同键单飞与外部 provider HTTP 连接池只在进程内，不跨进程。
> `smart3w_fetch` 的相关段落筛选复用 `smart3w_content.py`；
> `smart3w_interact` 使用真实 Chrome 执行声明式动作，不执行任意 JavaScript。

**智能体输出模式**：`smart3w_search(..., response_mode="compact"|"full"|"debug", max_total_chars=20000)`。MCP 默认 `compact`：每条仅有非空的 `title`、`url`、`site_name`、`published_at`、`provider`、≤300 字 `snippet`、`rerank_score` 及同事件折叠数 `duplicates`，附 `trust="untrusted"`；不再重复 summary、空 content、rank_breakdown/search_quality/rank_reason。`read_top=2` 时只有前 2 条附 `content`（受 `content_max_chars` 限制），其余条目没有 content。compact 顶层保留 success/query/provider/provider_requested/providers_succeeded/result_count/results/cached/cache_age_seconds/low_confidence/truncated/has_more/response_mode，错误附 error/error_code；`max_total_chars` 默认 20000，超出按排名丢弃尾部整条并标 `truncated:true`、`has_more:true`。`full`/`debug` 保留旧版全部字段并附显式 trust，不进入总预算裁剪。投影发生在缓存/正文补全之后，模式不参与缓存键；非法模式或预算返回 INVALID_ARGUMENT。

**搜索即读**：`smart3w_search(read_top=2, content_max_chars=5000)` 会在搜索后直接抓取前 2 条结果正文；若 `need_content=true` 且 provider 已返回正文，则按预算截断复用，不重复抓取。每条结果增加 `content`、`content_truncated`、`content_total_length`、`effective_url`、`read_error`、`read_error_code`，顶层增加 `read_top`、`read_succeeded`、`read_failed`、`read_reused`。

### 搜索 provider、操作符与重排

- **provider**：`smart3w_search(provider="searxng|deepseek|tavily|brave|exa|firecrawl|yuanbao|doubao|anysearch|auto|free|priority|multi|fusion|balanced|deep")`。优先级：单次显式 `provider` > WebUI 保存的默认策略 > `SMART3W_SEARCH_PROVIDER` > `multi`（WebUI 与变量均未设时默认 balanced 多源融合）。`priority` 严格按 WebUI 卡片顺序选首个已启用且配置完整的来源（停用或既无 key 又无匿名档自动跳过；运行中首个可用来源失败后落到下一来源时 `fallback_used=true`）。`auto` 时站点/语言/时间过滤优先外部 provider，`engines`/`categories` 优先 SearXNG，`need_content` 优先 DeepSeek/Tavily/Exa/Firecrawl/豆包/AnySearch/元宝。`provider` 还接受 `multi` / `fusion`（多源融合）以及 `balanced` / `deep` 简写，`fusion_mode` 可为 `balanced`（最多 3 个来源）或 `deep`（最多 6 个来源）。WebUI 默认策略也可选择 `multi`（均衡，最多 3 个来源）或 `deep`（深度，最多 6 个来源）：`provider` 留空时按 WebUI 默认进入多源融合；默认选择 `free` / `priority` / `auto` / 单个 provider 时为单源；`provider` 留空且未保存 WebUI 策略、未设环境变量时默认 `multi`（balanced）。显式 `provider` 始终优先于 WebUI 默认。`intent` 只用于本地重排；DeepSeek provider 额外将 `intent`（截断 128 字符）作为 `ori_question`，并将 `language`/`time_range` 映射为 `lang:`/`after:` 操作符（`language` 取主语言代码，如 `zh-CN`→`zh`）。
- **外部搜索 provider 与免费优先**：`exa`（Exa Search API）、`firecrawl`（Firecrawl v2 Search）、`yuanbao`（腾讯云元宝搜索 SearchPro，服务 API KEY 模式）、`doubao`（火山引擎豆包联网搜索 `web_search`，Bearer 服务 API Key）与 `anysearch`（AnySearch v1，Bearer API Key）均已接入统一 `SearchResult`、重排与健康冷却。`exa` / `firecrawl` / `yuanbao` / `doubao` 支持 `site:` / `-site:`、日期与 `time_range`（按上游支持范围）及 `need_content`，其中豆包最多 50 条；`anysearch` 仅发送清洗后的查询词与 `max_results`（上限 10），不转发站点/日期/语言/时间过滤，只返回标题、链接与摘要（不返回正文，需要正文可配合 `read_top`）。`provider="free"`（或 WebUI 默认策略 / `SMART3W_SEARCH_PROVIDER=free`）先按实际生效的免费清单尝试：WebUI 保存值优先（保存空清单表示显式无免费来源），否则 `SMART3W_SEARCH_FREE_PROVIDERS`（逗号分隔，默认仅 `searxng`；空/无效回退 `searxng`）；随后自动追加全部匿名免 Key 来源（`tavily`、`exa`、`firecrawl`、`anysearch`，即使配置了 key 也只走匿名档），再按 `fallback` / `SMART3W_SEARCH_FALLBACKS` 与 WebUI 卡片顺序尝试其余已启用且配置完整的来源，全程去重。存在有效时间窗口时，声明免费清单与匿名免 Key 档按各自匿名/认证实际档位的时间能力稳定排序。免费清单由用户声明，不探测真实计费/剩余额度；落到声明清单外且非匿名免 Key 档的来源时 `fallback_used=true`。`auto` 不保证免费优先。
- **匿名免 Key 档**：Tavily/Exa/Firecrawl/AnySearch 无 key 时自动匿名；有 key 时默认认证档，使用 `free` 模式（或内部 `prefer_keyless=true`）强制匿名档且不借用真实 key。匿名与认证严格不跨档回退，冷却/失败/限流独立记录；匿名档使用 provider 匿名指纹，不写入真实 key 指纹。Exa 匿名档走公共 MCP `https://mcp.exa.ai/mcp`，无日期参数，只按返回发布时间客户端近似过滤；上游可能限流或能力不同。WebUI “测试匿名免 Key 档”即使有 key 也只发匿名请求（会真实消耗上游匿名额度，成功/失败记入匿名健康）。
- **时间能力矩阵**：`time_range` 接受固定档 `day/week/month/year`（1/7/30/365 天）或任意 `<数字><h|d|w|mo|y>`（h=小时、d=天、w=7天、mo=30天、y=365天，不接受 `m` 或 0）；显式 `after:`/`before:` 绝对边界优先于相对 `time_range`。有有效时间窗口并尝试外部 provider 时，顶层附 `time_filter`：`time_range`、`window{after,before,kind,canonical}`、`mode`（exact / approximate / unsupported，取相关来源最弱）、`supports`、`degraded`、`provider`、`access_mode`、`fields`、`notes` 及 `providers[{provider,access_mode,succeeded,level,supports,fields,notes}]`；`exact` 表示上游原生精确过滤，`approximate` 表示映射更粗固定桶/换算日期/客户端后过滤，`unsupported` 表示未下发时间过滤。各 provider 能力不同（例如 AnySearch 不支持；SearXNG/Brave/元宝映射固定桶；Firecrawl 自定义换算 `cdr:1`；Tavily/Exa 认证用日期边界；DeepSeek 自定义只映射下界；豆包可映射日期区间；Exa 匿名仅客户端过滤）。`degraded=true` 时不应把结果当作严格时间过滤。
- **多源融合**：`provider=multi`（或 `balanced` / `deep`，`fusion_mode` 仍可显式设置）并发查询优先级链前 3 / 6 个可用来源；所有来源共享墙钟预算 `fusion_search_budget_seconds`（运行期默认 30 秒，范围 2-120，无环境变量），超时记 `fusion.timed_out` 且不等待后台线程，已返回结果仍可融合；融合等待预算同时限制各来源每次 HTTP 请求与流式响应读取（与外层搜索总预算取更早截止，到点抛 `SEARCH_BUDGET_EXCEEDED` 且不重试），避免已超时后后台请求继续占用额度；单来源失败记 `provider_failures` / `fusion.failed`，全部失败才报错。结果按规范化 URL 合并：`run_fusion` 独立 API 默认最多保留 `count*2` 个唯一 URL，搜索主流程传入覆盖全部来源预期行数的上限以避免 `query` 过滤前提前截断，最终统一重排/过滤/截取；`title`/`snippet`/`summary`/`content` 从贡献行选取信息更丰富的文本（明显更长的才替换，相近保持主来源）；同事件聚类还会用规范化 URL（跟踪参数、fragment、移动/AMP 别名）和保守标题相似度折叠同一事件报道，`duplicates` 为折叠掉的条数，重排后仍执行正文近重复合并；每条带 `provider`、`engine`、`providers`、`seenIn`、`agreement_count`、`confidence`（≥3 来源 high，2 medium，1 low）与 `uncertain`；顶层 `provider=engine=fusion`、`providers_tried/succeeded`、`fusion{mode,provider_limit,budget_seconds,elapsed_ms,succeeded,failed,timed_out,low_confidence,result_count}`。融合选源会跳过健康冷却中的来源并记录 `fusion.cooling_skipped`（不占融合名额）；当成功来源<2 或无结果被≥2 来源共同命中时 `fusion.low_confidence=true`，此时在共享墙钟预算内串行补跑尚未尝试且未冷却的健康来源，每次补跑后重新合并并评估共识，输出 `fusion.top_up{attempted,skipped_cooling,stop_reason}`；初始批次已有 `timed_out` 来源时直接以 `budget_exhausted` 停止补跑，不等待后台线程。补跑后仍低置信度时 MCP 搜索不写入搜索缓存，结果可能 `uncertain`。`balanced/deep` 等不使用 `fallback` 串行降级。WebUI 默认设为 `multi` 时未显式传 `provider` 的调用走多源融合（`fusion_mode` 仍可覆盖为 `deep`），设为 `deep` 时强制深度档；默认设为单源策略或显式传单源 `provider` 时按单源路由；未保存 WebUI 默认且未设置 `SMART3W_SEARCH_PROVIDER` 时也默认 `multi`（balanced）。搜索响应会同时回显 `provider_requested` 与实际 `provider`/`providers_succeeded`，单源成功也记录实际来源。多源可能使用已配置 Key 的认证档并消耗额度，免费优先请选 `free` 单源。默认策略变化会改变路由缓存签名。
- **单源低质量回退**：单源搜索结果平均质量分低于 `SMART3W_SEARCH_LOW_QUALITY_THRESHOLD`（默认 `0.5`，仅接受 `(0, 1]` 内有限数值，非法回退默认）或严重质量标志（`empty`/`template`/`promotional`/`keyword_stuffing`）占比≥0.5 时视为低质，继续尝试回退链下一来源；全部来源均低质时保留平均分最高（同分结果更多）的候选并标记 `fallback_selected`。结果附 `search_quality{threshold,average_score,low_quality,low_confidence,flags,provider_attempts}` 与顶层 `low_confidence`，不是语义相关性模型，仅基于已有质量分与确定性标志。
- **统一结果元数据**：`smart3w_search` 的成功、失败、缓存命中、singleflight 共享与参数校验失败响应统一附 `resultMeta{engineUsed,latencyMs,degraded,fallbackChain,failureReason,resultCount,quality{level,reasons},uncertainty{level,reasons}}`，只从已有字段确定性派生，不改变排序或原始结果，不发起额外请求。`latencyMs` 是整次调用实测毫秒；`quality`/`uncertainty` 为 `high`/`medium`/`low` 启发式标注，不是统计置信度；失败或零结果标 `degraded=true`、质量 `low`、不确定性 `high`。
- **Provider 单次尝试超时**：每次外部 provider 或 SearXNG 尝试默认最多 20 秒，可用 `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>` 单独设置（如 `SMART3W_PROVIDER_TIMEOUT_DEEPSEEK=8`、`SMART3W_PROVIDER_TIMEOUT_SEARXNG=12`），上限 120 秒，非法/非正值回退默认。生效截止取 `min(当前时间 + 单次超时, 外层共享总预算)`，同时限制请求与流式读取；单次超时返回 `PROVIDER_TIMEOUT`（可重试）且不写长冷却，外层总预算耗尽仍为 `SEARCH_BUDGET_EXCEEDED` 且不重试。
- **DNS 缓存与域名多样性**：`resolve_target_ips` 对原始解析地址使用线程安全 TTL+LRU 缓存（`SMART3W_DNS_CACHE_TTL` 默认 30 秒，最多 1024 项，`0` 禁用缓存但仍合并并发在途查询），只缓存原始地址、不缓存策略，每次校验仍按当前 `SMART3W_ALLOW_PRIVATE_IPS`/allowlist 逐地址重算；失败不缓存，超时不回填。`select_diverse` 的同域计数改用 eTLD+1（如 `a.example.co.uk` 与 `b.example.co.uk` 同域、`x.github.io` 与 `y.github.io` 同 `github.io`），内置常见公共后缀表，未收录后缀回退最后两标签；不改变权威分层或排序。
- **离线证据审计（非 MCP 工具）**：`smart3w_evidence_audit.audit_report(report_markdown, sources, evidence_ids=None)` 与 `python scripts/evidence_audit.py --report answer.md --sources sources.json [--evidence-id E1 ...] [--fail-on-flagged]` 以零 LLM、零网络核对 Markdown 报告中的 URL、证据 ID `[E1]`/`[E1, E2]`、引号断言与数字断言，输出 `success`/`passRate`/`verifiedClaims`/`flaggedClaims`/`unknownUrls`/`unfetchedUrls`/`unknownEvidenceIds` 与逐条 `claims`。`passRate=verified/(verified+flagged)`，无断言 fail-closed 为 `0.0`；未知证据 ID、不在来源集或正文为空的 URL、未带引用的断言会被标记。引号按空白折叠+大小写不敏感字面子串匹配，数字按完整 token 精确比较（`1,000` 与 `1000` 不同、`50` 不命中 `50%`），不支持语义蕴含；代码块、行内代码与纯数字脚注不参与断言。
- **脱敏与子进程最小环境**：`smart3w_redact.py` 集中脱敏环境密钥（`*_API_KEY`/`*TOKEN`/`*SECRET`/`*BEARER`）、URL userinfo、`Authorization`/`Bearer`/`Cookie`、敏感 query 参数与常见 API key 形态，MCP 抓取日志/任务错误/缓存错误与真实评测共用；抓取管线与浏览器子进程使用白名单环境构造，过滤 API Key、Token、Secret、Password、`SMART3W_AUTH_TOKEN(S)` 与 `SMART3W_PROVIDER_CONFIG_FILE`，仅保留 PATH/locale/Python/代理/SSL/允许列表/必要 `SMART3W_*` 运行变量。
- **不可信网页内容边界**：MCP 返回的网页文本字段（`title`/`snippet`/`summary`/`content`/`abstract`/`excerpt`/`fulltext` 及 `extract.data` 的字符串值）会包裹为带 `source` 的 `<untrusted-web-content>` 标签并中和伪造边界标签；原始 Python/缓存内容不变。该边界是提示注入缓解，不是访问控制，也不能替代出站限制与人工核验。
- **轻量搜索活动轨迹（第三批）**：`smart3w_activity.py` 用进程内有界缓冲记录搜索调用与引擎尝试，默认最多 256 条 / 128 KiB（`SMART3W_ACTIVITY_MAX_ENTRIES` / `SMART3W_ACTIVITY_MAX_BYTES`），每条含状态、耗时、结果数、阶段、错误码/分类、provider、缓存标记与脱敏后的 ≤80 字符查询摘要；不保存完整查询、正文、片段、异常原文或密钥。`totals.byStatus.cached` 是叠加维度（缓存命中的记录 `status` 仍为 `ok`/`empty`，同时计入 `cached`），与 `ok`/`empty`/`failed` 不互斥。WebUI 只读展示最近 20 条与统计，`smart3w_doctor` JSON 的 `activity` 返回最近 5 条；设置 `SMART3W_ACTIVITY_LOG` 可追加脱敏 JSONL 并按大小轮转为 `.N.gz`，日志失败静默不影响搜索。
- **provider 元数据单一来源（第三批）**：`smart3w_provider_meta.py` 的冻结 `ProviderMeta`/`PROVIDER_METAS` 统一 9 个来源的 label、description、docs_url、accent、monogram、匿名免 Key、访问档、时间能力、单/多 key 环境变量名与显式启用标记；provider 配置、搜索 provider、健康分类、时间能力、官方用量查询与 WebUI 从该处派生，旧导出与行为保持兼容。
- **已抓正文全文检索（第三批）**：`smart3w_cache_search(query, limit=5, max_snippet_chars=300)`（`smart3w_fulltext.py`）只读检索已启用持久抓取缓存（`SMART3W_FETCH_CACHE_FILE`）中 `success=true`、未过期、非原始 HTML 的正文；BM25（k1=1.5、b=0.75）、NFKC+casefold、CJK unigram+bigram，优先全部查询词，无命中回退任一词。返回 `results[{url,title?,snippet,score,matched_terms,age_seconds,content_length,format?,stored_at}]`、`result_count`、`cache_entries`、`searched_entries`、`engine="cache-bm25"`、`cached_only=true`，不返回完整正文；不联网、不写缓存，未启用/不可读返回 `CACHE_UNAVAILABLE`，锁忙返回 `CACHE_BUSY`；不检索仅存在进程内的缓存。
- **WebUI（仅 HTTP 模式）**：浏览器打开 `/ui` 或 `/ui/`（均直接返回登录/控制台页面，不做斜杠重定向）；访问根地址 `GET/HEAD /` 会收到 307 跳转到 `/ui`（仅根路径的只读跳转，其他路径/方法仍按原规则鉴权），用 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` / `SMART3W_ADMIN_TOKEN` / `SMART3W_ADMIN_TOKENS` 中的现有 token 登录（仅管理员 token 可修改全局配置/密钥/运行期设置、执行连通性测试或查询官方用量，其余 token 只读且前端禁用写控件；管理员判定：显式管理员 token > `SMART3W_AUTH_TOKEN` > 单 token 自动管理员，多 token 未指定管理员时 fail-closed 只读，本地 `ALLOW_INSECURE=1` 无 token 模式视为管理员；内存 Cookie 会话，`HttpOnly` + `SameSite=Strict` + `Path=/ui`，HTTPS 下带 `Secure`；重启失效）；页面自动附带 `X-Smart3W-UI: 1` CSRF 头，管理 API 也接受 Bearer。可编辑 SearXNG 主实例地址（仅 http/https，拒绝 userinfo、query/fragment 与非法端口；保存时去首尾空白和尾部 `/`；保存阶段只做形状校验，实际搜索/测试逐跳执行 URL 策略并默认拒绝私网/回环/云元数据、直连固定解析 IP，确需内网 SearXNG 用 `SMART3W_ALLOW_PRIVATE_SEARXNG=1` 单独放行）或“恢复跟随环境变量”，也可拖拽/上下按钮重排全部 9 个来源（SearXNG、DeepSeek、Tavily、Brave、Exa、Firecrawl、元宝、豆包、AnySearch）、启停、把任意来源声明为“免费”、设置默认策略（env / free / priority / auto / 单个 provider 等单源，或 multi 均衡 / deep 深度显式多源融合）、调整 14 项运行期设置（数量/缓存/超时/递归默认）、为各 provider 增删密钥真实测试连通性（含匿名免 Key 档）、只读查询各来源官方用量、「抓取缓存与回源指标」与「搜索活动轨迹」（进程内命中/回源率及持久缓存累计计数，不含 URL/正文，刷新不重置）；标记免费不会探测套餐或额度。SearXNG 生效优先级：调用方显式传入的实例地址 > WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认占位地址；保存/恢复会参与路由缓存签名并在下一次搜索或连通性测试生效，备用 `SEARXNG_INSTANCES` 仍由环境变量提供。环境变量 key 只读，WebUI 保存的 key 追加去重，页面只返回掩码/指纹且仅能删除 WebUI 自己添加的 key。测试按钮会真实调用（默认 `query="OpenAI"`、`count=3`、不取正文），可能耗费额度；它绕过已有冷却直接调用所选密钥（未指定时优先未冷却的 key）并记录健康结果，不自动轮换其他 key。保存修改后下一次搜索生效，MCP 缓存会按路由配置签名隔离。运行期设置保存/恢复后按实际影响生效：搜索缓存键包含路由签名与相关生效运行参数摘要，抓取默认 TTL 读取时判定，仅 `cache_max_entries` 变化清空内存搜索/抓取缓存并按新容量裁剪持久抓取缓存；显式工具参数仍优先，显式 URL 列表不会因 `crawl_max_depth` 默认值变成递归（运行期默认只影响 `seed_url` 或显式递归请求）。Tavily/Firecrawl/DeepSeek 通过固定官方 HTTPS 只读接口查询，其余来源标明不可查或文档免费规则（非实时余额），不消耗搜索、不伪造余额、不回显明文密钥。Docker 镜像默认设置 `SMART3W_PROVIDER_CONFIG_FILE=/data/jobs/provider_config.json`，挂载 `./smart3w_data:/data/jobs` 后 WebUI 配置自动持久化，Compose 无需再传该变量；显式设置仍可覆盖路径。其他运行方式或未显式设置时，配置写到 `SMART3W_JOB_STATE` 同目录（若已设置），否则 `SMART3W_HOME`/默认 `~/.smart3w` 下的 `provider_config.json`。WebUI 保存的 key 为磁盘明文（POSIX `0600`），需按密钥保护/备份且勿提交 Git。写入只做进程内加锁，按单进程/单 worker 使用，不支持多 worker 共享。显式 `provider` 参数不受 WebUI 默认策略影响；需要免费优先时可由用户设置策略或显式传 `provider="free"`/`"priority"`。仓库 `docker-compose.yml` 只保留 `SMART3W_AUTH_TOKEN`、`SMART3W_HOST`、`SMART3W_PORT` 与可选 `SMART3W_PROXY_URL` 四项基础设施变量，搜索相关设置全部在 WebUI 保存；镜像已内置持久化与 Chrome 路径默认值（见环境变量表），显式环境变量仍可覆盖。
- **运行期设置（WebUI 保存即生效）**：`/ui/` 可编辑 14 项：`search_count`(1-100,默认10)、`read_top`(0-5,默认0)、`read_top_timeout`(1-60秒,默认8)、`search_cache_ttl`(0-604800秒,默认300)、`search_recent_cache_ttl`(0-604800秒,默认60)、`cache_ttl`(0-604800秒,默认300)、`cache_max_entries`(1-4096,默认64)、`fetch_timeout`(1-120秒,默认30)、`max_fetch_seconds`(10-600秒,默认110)、`request_budget_seconds`(10-600秒,默认110)、`max_crawl_seconds`(10-600秒,默认110)、`crawl_max_depth`(1-5,默认1)、`crawl_max_pages`(1-500,默认20)、`fusion_search_budget_seconds`(2-120秒,默认30，多源融合共享墙钟预算，无环境变量)。保存值必须为范围内 JSON 整数，整批校验失败不写盘；省略工具参数时生效优先级为 WebUI 覆盖 > 对应环境变量 > 出厂默认，`search_cache_ttl` 未单独覆盖且 `SMART3W_SEARCH_CACHE_TTL` 未设时继承生效抓取 `cache_ttl`。显式 `count`/`read_top`/`timeout`/递归参数仍优先；TTL `0` 禁用相应缓存写入或默认新鲜度复用。持久化同 `provider_config.json`，整体运行仍按单进程/单 worker；配置保存/恢复按变更项生效（搜索缓存键隔离、抓取 TTL 读取时判定、仅容量变化清理/裁剪缓存），无需重启。

  对应环境变量取值越界时按运行期规格夹取到最近边界（如 `SMART3W_TIMEOUT` 1-120、`SMART3W_CACHE_TTL` 0-604800 等）；显式工具参数仍严格校验，越界返回 `INVALID_ARGUMENT`。provider 配置损坏、超限或不可读时 `load_provider_config(strict=False)` 返回 `degraded=true` / `config_error`，搜索响应带 `config_degraded` 且 `resultMeta.degraded=true`（原因 `provider_config_degraded`），降级结果不写入搜索缓存。
- **官方用量查询（只读）**：`POST /ui/api/provider-usage/query`（需登录与 `X-Smart3W-UI: 1`）逐个来源返回 `status` / `summary` / 明细及 `quota_note`。Tavily 查 `GET https://api.tavily.com/usage`、Firecrawl 查 `GET https://api.firecrawl.dev/v2/team/credit-usage`（团队 credits，非纯搜索免费次数）、DeepSeek 查 `GET https://api.deepseek.com/user/balance`（账户余额/币种，非每月搜索次数）；Brave/Exa 需更高权限凭据，腾讯元宝需腾讯云 TC3 凭据，豆包/AnySearch/SearXNG 无普通搜索 Key 的实时额度接口，仅展示对应控制台/文档口径（非实时余额）。部分 key 失败保留 `partial`，全部失败为 `error`；多 key 仅全成功且单位一致才汇总，不跨币种/单位累计，不返回明文 key 或上游正文。
- **本地免费额度估算（非官方）**：`/ui/` 在官方用量面板前展示本地账本 `provider_usage_ledger.json`（与 provider 配置同目录；Docker 默认 `/data/jobs`，无新增环境变量/Compose 项）的三个固定桶：腾讯元宝 2,000 次/自然月（北京时间每月 1 日 00:00 重置）、豆包搜索与豆包搜索 Fetch 共用 500 次/自然月（北京时间每月 1 日 00:00 重置；当前仅能记录豆包搜索成功响应，不观察 Fetch）、AnySearch 2,000 次/天（UTC 00:00，即北京时间 08:00 重置；匿名与全部认证 key 共桶）。上游返回可解析成功响应才记 1 次（结果为空亦计，真实连通性测试同样计）；鉴权/配额/限流/网络/结构错误、参数拒绝、MISSING_KEY 和 MCP 搜索缓存命中不重复计数。账本以进程内线程锁加跨进程排他文件锁串行读改写，并原子写（临时文件+文件及父目录 fsync+rename）；共享同一账本文件的多个进程（含多 worker、共享卷容器）不会因并发写入丢失计数。损坏/无权限会显示未知或错误且不覆盖，搜索继续；仅统计通过该账本文件记录的调用，多账号、豆包 Fetch、其他客户端或上游已计费但客户端判定失败等可能漏计，剩余仅为估算，以各服务商控制台为准。
- **降级**：`fallback="tavily,searxng"` 或环境变量 `SMART3W_SEARCH_FALLBACKS`；参数错误立即返回；配额、鉴权与 bot 风控可换 provider，网络/超时/服务端错误/无效响应也可降级；无 key 且不支持匿名免 Key 档的 provider 自动跳过并记录到 `provider_skipped`；支持匿名档的 provider 在无 key 时自动使用匿名档，匿名档与认证档不跨档回退。
- **provider 健康与多 key**：DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch 可用 `SMART3W_*_API_KEYS`（逗号/分号/换行分隔，优先于单 key 变量；元宝也接受 `YUANBAO_SEARCH_API_KEYS`，豆包/AnySearch 也接受无前缀别名如 `DOUBAO_API_KEYS`、`ANYSEARCH_API_KEYS`）。失败分类为 `auth` / `quota` / `rate_limit` / `bot_wall` / `server_error` / `timeout` / `network` / `invalid_response` / `client_error` / `unknown`；前四类按 key 冷却并自动轮换其它 key，服务级类别按 provider 冷却。默认冷却依次为 15 分钟 / 6 小时 / 60 秒 / 5 分钟 / 30 秒 / 20 秒 / 20 秒 / 60 秒；上游 `Retry-After` 显式值优先，受 `SMART3W_PROVIDER_COOLDOWN_MAX` 上限约束（默认 86400 秒，最大 7 天）。默认仅内存，`SMART3W_PROVIDER_HEALTH_FILE` 指向可写路径时以快照 + `<state>.journal` NDJSON 追加日志持久化（锁内追加、锁外组提交 fsync，256 事件/64KB 压缩、4MB 日志上限、撕裂尾截断、陈旧代际跳过）；只存 key 指纹与冷却事件，不存明文或原始上游错误体；不支持多进程并发写或并发压缩同一健康状态文件（仍按单进程/单 worker 使用）。`provider_failures` 在外部 provider 失败时列出类别、可重试性、HTTP 状态与冷却剩余秒数（某 key 失败但后来轮换成功也可能保留该条，不等于最终失败）；匿名档使用独立的 provider 匿名指纹记录健康/冷却（不写入真实 key 指纹），认证与匿名互不回退；`doctor` 的 `providers` 仅展示健康快照，不发起额外请求。
- **查询操作符**：`site:example.com`、`-site:example.com`、`lang:zh`、`after:2025-01-01`、`before:2025-12-31`、`"exact phrase"`、`-exclude`；解析结果写入顶层 `params.operators`，并在本地按域名/短语/日期过滤。
- **统一字段**：每条结果含 `rerank_score`（0-3）、`authority`（0-4）、`summary`、`published_at`、`site_name`、`provider`；基础权重为相关性 0.45、权威 0.25、时效 0.15、共识 0.15，并做近重复合并与同域最多 2 条（不足回填）；v2.23.0 起最终分 = 3.0 × 基础分 × (0.55 + 0.45 × quality_score)，并附 `search_quality` / `quality_factor` / `rank_breakdown` / `rank_reason`。DeepSeek/Tavily 结果额外带 `provider_score`、`provider_signal`（0-1）、`quality`（high/medium/low），仅作同分 tiebreaker；`authority=-1` 按未知回退域名规则。
- **搜索质量分析（v2.23.0，本地确定性规则）**：`smart3w_search_quality.py` 分析查询类型/意图、拉丁词边界/轻量词干/停用词、中文停用短语与二元组、短语精确/位置/邻近度及小规模人工双语概念词表；质量分识别空/模板/强推广/重复堆砌并降低其贡献，权威按域+文档路径细化（例如 `docs.rs` 域基础权威 1，而 `docs.rs/.../struct.Runtime.html` 等文档路径为 3；`docs.docker.com`、`docs.searxng.org` 文档路径同样提升），共识按去重后的真实 provider 数（不计 fusion 合成来源）及可见 engine 加权，不按结果行数或私有 fusion confidence。是离线启发式，不是 embedding/LLM：缺少共享词的语义改写会漏，伪装成教程的推广或合法教程中的强推广措辞可能误判；未使用任何在线模型。库函数 `recommend_search_strategy(metrics)` 仅在调用方提供指标时给出 `free` / `multi`（内部 `fusion=True`, `fusion_mode="balanced"`）/ 具体付费 provider / `keep_default` 建议，默认阈值 0.95 成功率、50 次剩余、0.01 质量提升、6000ms 总延迟预算等，**未接入** MCP/WebUI 自动路由；当前真实匿名数据不足以证明默认 fusion 优于最佳单源，保持显式可选。
- **SearXNG 透传**：每条结果带 `category`、主引擎 `engine`、`positions`、`engine_positions`（引擎→原始位置，合并取最早）与 `extra`。`extra` 仅保留白名单中的非空标量或标量列表：`author` / `source` 通用；`images` 的 `img_src` / `thumbnail_src` / `resolution` / `img_format`；`science` 的 `doi` / `pdf_url` / `html_url` / `journal` / `publisher` / `authors` / `date_of_publication` / `issn` / `isbn`；`it` 的 `package_name` / `homepage` / `source_code_url` / `license_name` / `license_url` / `maintainer` / `tags` / `popularity`。发布时间可解析时返回 `published_at` / `published_at_source`，解析失败保留 `published_raw`。
- **翻页与原始对象**：SearXNG 顶层返回 `pages_fetched` 与 `has_more`，实例提供合法 `number_of_results` 时附 `total_results`；仅有 `answers` / `infoboxes` 的响应也算成功。`include_raw=true` 额外返回每条结果的原始 `raw`，默认 `false`（增大响应与缓存，仅 SearXNG，开关参与缓存隔离）。
- **评估**：`python scripts/search_eval.py --limit 10 --k 10 --fail-under 0.6` 可运行旧检索集（40 条，Hit@K/MRR/域名术语命中）；分级排序与多运行对照用 `smart3w_benchmark`（见下）。
- **搜索即读预算**：单页预算默认取 `SMART3W_READ_TOP_TIMEOUT`（默认 8 秒），可被 WebUI 运行设置 `read_top_timeout` 覆盖；它限制每条 `read_top` 正文抓取；最多并行 5 条，单条超时记入该条的 `read_error`，不占满后续条目预算。

### 学术检索（`smart3w_scholar`）

- **入口**：`smart3w_scholar(action="search", query="...", identifier="", source="auto", count=10, page=1, year_from=0, year_to=0, open_access_only=false, sort="relevance", include_abstract=true, fetch_mode="smart", timeout=20, max_chars=20000, content_query="", max_tokens=0)`。CLI：`./scripts/fetch.sh scholar <action> [target] [flags]`。
- **actions**：`search` 使用 `query`（1-500 字符）；`work` / `citations` / `references` / `fulltext` 使用 `identifier`（DOI、OpenAlex Work ID 如 `W1986241456`、arXiv ID 如 `1706.03762`、PMID 或 PMCID）。`count` 1-25、`page` 1-50、年份 `0`（不限）或 `1000-9999`、`timeout` 为每次元数据/全文请求超时（1-120 秒，非整次调用总预算）。
- **来源与合并**：`search` 的 `source=auto` 按主题路由多源：生物医学词走 `europepmc → openalex → crossref`，arXiv/物理/计算机或中文主题走 `openalex → crossref → arxiv`，其余 `openalex → crossref`；`open_access_only=true` 时生物医学走 `europepmc → openalex`，其余仅 `openalex`。多源结果按 arXiv ID、DOI、标题±1 年与相似标题（≥0.92）合并，采用加权 RRF（k=60；OpenAlex 1.0 / Europe PMC 0.9 / arXiv 0.85 / Crossref 0.8）排序，每条可带 `sources` / `source_ranks` / `rrf_score`；`coverage{queried,failed,skipped,cached}` 报告实际参与来源，部分来源失败时成功结果保留 `source_failures`。多源搜索有进程内 TTL 300 秒 / 最多 256 条缓存，并在源失败冷却期内跳过该源（显式单源不走冷却跳过）。`work` / `fulltext` 的 `auto` 按标识符路由：DOI→OpenAlex（失败回退 Crossref），arXiv ID→arXiv，PMID/PMCID→Europe PMC。`citations` / `references` 仅 OpenAlex；`open_access_only` 仅支持 OpenAlex/Europe PMC，Crossref 不支持；Crossref 只支持搜索、DOI 作品及显式全文，arXiv 只支持搜索与 arXiv ID，Europe PMC 只支持搜索与 DOI/PMID/PMCID。该工具不替换 `smart3w_search` 默认链，也不会自动降级到普通网页搜索。
- **结果**：`success`、`action`、`source`，`search`/`citations`/`references` 返回 `results`、`returned`、`has_more` 与（上游提供时）`total_results`（多源为各成功来源上游总数之和，可能含重复论文）；`search` 另带 `coverage` 与可选 `sources` / `source_failures`；`work` / `fulltext` 返回经白名单清洗的 `paper`（含 `title`、`authors`、`doi`、`year`/`published_at`、`open_access`、`primary_location`/`best_oa_location`、`cited_by_count`、`referenced_works_count` 等，按上游可用字段为准；摘要最长 4000 字符）。`source_failures` 仅代表曾失败的来源，不等于最终失败。
- **开放全文**：`auto` 下按标识符选择 arXiv / Europe PMC / OpenAlex，只选择开放获取位置（最多 3 个候选）：Europe PMC 依次为 `fulltext_xml_url`、landing、PDF、OA URL，arXiv 为 landing、PDF，OpenAlex 为 OA PDF/URL/落地页，不把付费出版社落地页当开放全文；仅显式 `source=crossref` 时才尝试 Crossref 记录的 `publisher_pdf` / `publisher_landing`（不保证开放或可读）。候选按顺序交给 `smart3w_fetch`（复用 SSRF/robots/限速/缓存），失败后尝试下一个。Europe PMC 的 JATS XML 会清洗为纯文本（去除 `ref-list`/`back` 等引用与声明节点、保留 `front` 元数据），结果标记 `jats_cleaned=true` 且 `format=text`。成功时带 `paper`、`fulltext_url`、`fulltext_kind`（`fulltext_xml` / `oa_pdf` / `oa_url` / `oa_landing` / `publisher_pdf` / `publisher_landing` / `arxiv_landing` / `arxiv_pdf` / `epmc_*`）、`attempts` 及抓取正文/压缩字段；支持 `max_chars`（0 不限，最高 200000）、`content_query`、`max_tokens`（0 不限）。
- **错误**：参数错误 `INVALID_ARGUMENT`（不产生上游请求）；元数据来源全部失败 `SCHOLAR_PROVIDER_ERROR`；没有开放获取候选 `NO_OPEN_ACCESS`；候选全部抓取失败 `FULLTEXT_FETCH_FAILED`。失败/诊断字段仅为脱敏类别、状态码、可重试性与冷却秒数，绝不返回 API key 或原始上游错误体。可选 `SMART3W_OPENALEX_API_KEY` / `OPENALEX_API_KEY` 仅用于元数据请求，不输出。

**文档解析**：`smart3w_fetch` 自动把 PDF、DOCX、XLSX、PPTX 解析为 Markdown；结果增加 `format`、`pages`、`sheets`、`slides`、`paragraphs`、`tables`、`chars`、`document`。DOCX 除段落和表格外保留外部/内部超链接（文字只出现一次）、列表样式/编号与嵌套缩进、代码样式围栏块、多节页眉页脚（去重）、批注/脚注/尾注引用及定义，合并单元格水平续列留空、垂直续行标 `↑`；v2.23.0 起修订删除（`w:del` / `w:moveFrom` 的 `w:delText`）以删除线保留、插入/移入正常可见，单元格递归展开嵌套表格并处理换行/管道符转义，批注/脚注/尾注按 `word/_rels/document.xml.rels` 关系定位（支持相对路径与非标准部件名，拒绝外部关系/路径逃逸）。`document` 另含 `headings`/`hyperlinks`/`lists`/`code_blocks`/`headers`/`footers`/`comments`/`footnotes`/`endnotes`/`merged_cells`/`sections`/`revisions`/`deleted_chars`/`nested_tables`。PDF 的 OCR 默认调度开启但需环境提供 tesseract 及语言包（或用 `SMART3W_TESSERACT_CMD` 指定；`SMART3W_OCR_ENABLED=0|false|no|off` 可关闭）；对提取字符数低于 `SMART3W_OCR_MIN_TEXT_CHARS`（默认 20，0 仅空白页）的页按页渲染、识别并按页序合并，已有文字优先保留；逐页受 `SMART3W_OCR_MAX_PAGES`（默认 20，1-500）、`SMART3W_OCR_PAGE_TIMEOUT`（默认 30 秒）和 `SMART3W_OCR_RENDER_DPI`（默认 300，72-400）限制，单页失败/超时不阻断其他页，临时文件会清理；多词页在普通 OCR 后再以安全 TSV 词框重建段落、多栏（XY-cut）与简单网格表格，中英文/小数转场粘合，纯单行不重复调用；TSV 不可用/空/异常保留 plain 文本并记 `ocr_layout_failed`，版面是启发式，不等价于原版式/公式/跨页复杂合并。未安装引擎时跳过 OCR，`document` 可见 `ocr_available=false`/`ocr_skipped`，混合 PDF 保留原文本、纯扫描件仍返回需要 OCR 的明确错误。OCR 元数据可含 `ocr_pages`/`ocr_attempted`/`ocr_failed`/`ocr_empty`/`ocr_errors` 及版面统计 `ocr_layout_lines`/`ocr_layout_paragraphs`/`ocr_layout_columns`/`ocr_layout_tables`/`ocr_layout_table_rows`/`ocr_layout_table_columns`；`ocr_empty` 与 `ocr_errors` 仅计数大于 0 时出现。旧版 Office 文件和未配置 OCR 的扫描版 PDF 会返回明确错误。PDF / XLSX / CSV 在 Rust 后端可用且未触发 PDF OCR 时优先由 `smart3w-rs` 解析，失败自动回退纯 Python；OCR 路径按页使用 Python/PDF 库并调用 tesseract（无 shell，参数列表）。Docker 运行镜像 v2.23.0 起用 apt 安装 `tesseract-ocr`、`tesseract-ocr-eng`、`tesseract-ocr-chi-sim`；裸机仍需自装或指定 `SMART3W_TESSERACT_CMD`，缺失安全降级。

**正文筛选与缓存新鲜度**：`smart3w_fetch(query="关键词", max_tokens=2000, max_age_seconds=60)` 只保留最相关段落并控制上下文预算（4 字符≈1 token），同时限制缓存年龄；成功响应会记录 ETag/Last-Modified。`max_age_seconds=0` 跳过缓存新鲜命中，若本地仍有可复用旧正文与校验器，则发首跳条件请求；收到 304 时复用旧正文、更新抓取信息并返回 `revalidated=true`、`cached=true`、`cache_age=0`，没有旧正文时明确返回 `FETCH_FAILED`。缓存新鲜命中带 `cached=true` 与 `cache_age` / `cache_source`。同 worker 相同缓存键（规范化 URL、模式、压缩、Accept）的并发抓取单飞，共享结果带 `coalesced=true`；leader 取消时等待者重选 leader，失败/成功均受各自预算约束。可选持久化缓存通过 `SMART3W_FETCH_CACHE_FILE` 指定 JSON（默认关闭、Compose 不预设；只缓存成功且正文 ≤2,000,000 字符，单条≤8 MiB，最多 7 天、条目数沿用 `cache_max_entries`，总量由 `SMART3W_FETCH_CACHE_MAX_BYTES` 默认 64 MiB 限制，临时文件+fsync+rename、尽量 `0600`、损坏/无写权限/锁超时 fail-open；文件含明文正文/URL、不含 Key）。v2.23.0 起跨进程共享同一路径：固定 `<缓存>.lock` 旁车（永不删除）用 fcntl.flock / msvcrt.locking 加进程内线程锁，lookup/put/clear/指标串行化；put 锁内重读合并、裁剪、原子替换，锁超时 `SMART3W_FETCH_CACHE_LOCK_TIMEOUT` 默认 5 秒。磁盘结果与 `<缓存>.metrics.json` 快照 + `.metrics.json.journal` 追加日志持久指标（查找命中/未命中/过期、写入/拒绝/淘汰/损坏/锁超时及合法事件，每 128 行/32KB 压缩、约每 16 行/1 秒 fsync，掉电可能丢短窗计数）可多 worker 共享；内存 TTL/过期正文与同 URL 单飞仍是进程内，多进程可同时未命中并各回源一次，不是分布式 single-flight。`smart3w_cache_metrics.snapshot()` 汇总进程累计事件和持久 stats：`cache_hit_rate=(memory_hit+disk_hit+revalidated+coalesced)/fetch_request`，`fresh_hit_rate=(memory+disk)/requests`，`origin_body_rate=(upstream_fetch-not_modified_304)/requests`，`not_modified_rate=304/conditional_request`；分母为 0 返回 `None`，计数无 URL/查询/正文/凭据，仅诊断不是账单。WebUI「抓取缓存与回源指标」和 doctor.cache 只读展示；刷新 WebUI 不重置计数。重试默认每策略 2 次（CLI `--retry N`/`--attempts N`），指数退避加入半区间抖动（HTTP 基础 `SMART3W_RETRY_BASE_MS` 默认 500ms，浏览器自带 1000ms；上限 `SMART3W_RETRY_MAX_MS` 默认 8000ms）；HTTP 响应带合法 `Retry-After` 时提高等待，最高按 `SMART3W_RETRY_AFTER_MAX_MS` 默认 30000ms 封顶；安全策略拒绝、304 与最终 URL 复检失败不重试，总时长仍受请求/抓取预算约束。

**离线与真实基准（v2.24.0）**：默认严格离线。`python -m smart3w_benchmark --suite all --json report.json --markdown report.md`（`--suite search|extraction|pages`、`--k 5`、重复 `--runs` 比较命名运行），夹具在 `eval/benchmark_search.json`（5 查询、qrels、3 个模拟运行）、`eval/benchmark_extraction.json`（3 HTML 样本）与 `eval/benchmark_pages.json`（8 页门控样本）。最新离线搜索 nDCG@5/MRR@5/Hit@5：baseline 0.4952/0.3666/1.0000，optimized 与 fusion 均 0.9790/1.0000/1.0000（同一确定性重排与候选集，小样本饱和不代表融合真实更优；逐 provider 原序不重排）；抽取优化版召回/清洁度/结构保持均 1.0000、基线综合 0.5121（压缩比仅描述，随后端 0.52–0.57）；页面门控真实模块离线 1.0000/0.0000（旧朴素启发式误报 0.8）。离线夹具由仓库手标，只作回归/消融，不代表公网。

真实评测为显式 opt-in：`python -m smart3w_benchmark --live --write-report eval/live_benchmark_report.json`（约 2–3 分钟，会请求公开网络与匿名免费档，消耗可能的匿名额度；先设置 `SMART3W_PYTHON` 指向项目 venv 的 python.exe、并让 Git 在 PATH 中；可选 `--allow-live`、`--live-manifest 文件`、`--record-fixtures 忽略目录`、`--json` / `--markdown` 不能同时为 `-`）。报告脱敏无 key/cookie/header；`--record-fixtures` 仅公开页面白名单摘要，默认 `.venv/livebench_probe/fixtures`。`--write-report` 写 JSON 并同写同名 `.md`。**2026-12-24 最终实跑快照（v2.24.0，报告 generated_at=2026-12-24T03:27:35+00:00）**：匿名搜索 4 查询 k=10：tavily 0/4（全 HTTP429，均539ms/P95765ms）、exa 4/4 nDCG@10 .7232/MRR.75/Hit.75 均824ms/P95859ms、firecrawl 4/4 .1863/.25/.25 均996ms/P951359ms、anysearch 0/4（全 HTTP402，均465ms/P95625ms）；fusion balanced(exa+firecrawl+anysearch) 4/4 nDCG .6919/MRR.75/Hit.75、均1062ms/P951375ms、12 次尝试/低置信2。相对最佳单源 exa，fusion nDCG 低 .0313、延迟 +238ms（约 +28.9%）、调用 3 倍；同会话早先匿名复测曾 AnySearch 2/4 后 0/4、fusion .4553 至 .6919 波动。清单显式匿名费率 0 → 估算 $0，非账单/剩余额度；**不据此把 fusion 改默认**，单源/免费优先稳妥，可选融合按实测。真实抓取 8 URL（7 预期成功：4 静态+3 JS；另 1 个 403 对照），timeout15s/retries1/阈值.8：get 5/7（71.43%）Recall .8214/Accuracy .9524/Structure1.0，均2545ms/P953156ms/浏览器0；smart 7/7（100%）三项质量均1.0，均4937ms/P9518219ms，门控升级浏览器2次、失败0/回退0；显式 fetch 2/2 三项1.0，均6664ms/P958812ms、浏览器2次无失败。静态4页 get/smart 均4/4质量1.0，均2203/1758ms（smart 未用浏览器）；JS3页 get1/3（.3333，Recall.5833/Accuracy.8889，均3000ms），smart3/3均9177ms，显式fetch2/2均6664ms。逐样本：quotes-js-data 内联JSON由 python-http 恢复（get3156/smart2141ms）；quotes-scroll-js-shell get 仅得含 Loading... 的HTTP200外壳失败（Recall0/Accuracy.6667），smart 升级 scrapling-http 18219ms、显式fetch8812ms 均成功；todomvc-react-spa get 缺渲染后主标题失败（Recall.75），smart scrapling-http7171ms、显式fetch4516ms 均成功；403对照 get 按预期失败无正文不计均值。v2.24.0 修复同步 Playwright 路由/WebSocket 回调（原 async 回调不被同步 API await，曾致显式 fetch 0/2 约49秒导航超时），隐藏脚本检测先剥引号字符串/注释避免误拒内联JSON、命中真实泄漏改仅可见DOM。默认为匿名/普通抓取，不启用 stealthy/验证码绕过；单轮小样本，不保证任意站点，报告与局限见 eval/live_vs_offline.md。

**站点发现**：`smart3w_map(url, limit=200, search="", include_sitemap=True, include_homepage=True, same_domain=True, path_include="", path_exclude="")` 返回 `urls: [{url, source}]` 与来源计数。成功语义固定为「至少发现 1 个 URL」：`success = count > 0`；只有 `success=true` 且所有来源无错误、未截断时 `complete=true`；有结果但部分来源失败或截断时 `partial=true`、`complete=false`；一个 URL 都没发现时 `success=false`、`complete=false`、`error_code=MAP_FAILED`。

**递归抓取与后台任务**：`smart3w_crawl(seed_url="https://example.com/", max_depth=2, max_pages=20, same_domain=True, concurrency=3)` 进入 BFS 站点抓取；v2.26.0 起 `concurrency`（1-8，默认 3）也适用于显式 URL 列表与递归按层并行（保持结果顺序、失败隔离、取消/超时会终止在途抓取）；达到 `max_pages` 且本层仍有未处理候选时 `truncated=true`。加 `run_async=true` 返回 `job_id`，用 `smart3w_job(job_id)` 查询、`smart3w_job(job_id, cancel=true)` 取消。任务仅存在于当前 MCP 进程。

**结构化抽取**：`smart3w_extract(urls=[...], schema={"title": "h1", "links": {"selector": "a", "attr": "href", "all": true}}, mode="css")` 返回每条 URL 的 `data` 与 `missing`。

**浏览器交互**：`smart3w_interact(url="https://example.com/login", actions=[{"type": "fill", "selector": "#user", "value": "alice"}, {"type": "fill", "selector": "#pass", "value": "..."}, {"type": "click", "selector": "button[type=submit]"}], profile="demo")` 在真实 Chrome 中执行动作并返回最终页面内容；再次使用 `profile="demo"` 可复用登录状态。支持 `return_cookies=true` 导出 Cookie。

### 批量抓取

```bash
# MCP 工具：smart3w_crawl(urls=[...], mode="get", concurrency=3, respect_robots=true)
# 支持 URL 去重、robots.txt 检查、按域名限速、429 指数退避与 TTL 缓存
```

### 智能抓取（默认，推荐）

```bash
# 自动按 Python HTTP → curl → scrapling fetch → scrapling stealthy 降级
./scripts/fetch.sh smart "https://example.com" ./output.md

# 跳过压缩，获取原始 HTML
./scripts/fetch.sh smart "https://example.com" ./output.html --no-compress
```

### 快速抓取

```bash
# Python HTTP（逐跳 SSRF/robots，优先 Accept Markdown），失败回退 curl
./scripts/fetch.sh get "https://example.com" ./output.md

# 获取原始 HTML（未压缩）
./scripts/fetch.sh get "https://example.com" ./output.html --no-compress
```

### 动态页面

```bash
# 仅使用内置 scrapling 包装器（DynamicFetcher + --real-chrome，抓后复检最终 URL）
./scripts/fetch.sh fetch "https://spa-website.com" ./output.md
```

### 反爬保护网站

```bash
# 仅使用内置 scrapling 包装器（StealthyFetcher + --real-chrome，抓后复检最终 URL）
./scripts/fetch.sh stealthy "https://protected-site.com" ./output.html
```

### Sitemap 解析

```bash
./scripts/fetch.sh sitemap "https://example.com/sitemap.xml" 50
# 递归展开 Sitemap Index（最多 2 层）
./scripts/fetch.sh sitemap "https://example.com/sitemap.xml" 50 --recursive
```

## 环境自检

```bash
./scripts/fetch.sh doctor
./scripts/fetch.sh doctor --check-search
```

用于检查 `curl`、Python 解释器（`SMART3W_PYTHON`，默认 `python3`）、`scrapling`、Python 模块 `httpx` / `readability` / `bs4`，以及自动探测到的 Chrome、Rust 加速后端（`smart3w-rs`）是否可用。

传入 `--check-search` 时，还会额外检查生效的主 SearXNG 实例（WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认地址）的连通性；该检查会发起真实网络请求。

## 选择策略

| 场景 | 推荐方式 | 命令 |
| --- | --- | --- |
| 网页搜索 | SearXNG | `fetch.sh search "关键词"` |
| 普通静态网页、博客 | Python HTTP（回退 curl） | `fetch.sh get <URL>` |
| 需要更强页面处理能力 | 内置 scrapling 包装器（DynamicFetcher，抓后复检最终 URL） | `fetch.sh fetch <URL>` |
| Cloudflare 保护 | 内置 scrapling 包装器（StealthyFetcher，抓后复检最终 URL） | `fetch.sh stealthy <URL>` |
| 不确定站点类型 | 自动降级（Python HTTP → curl → fetch → stealthy） | `fetch.sh smart <URL>` |
| 需要原始 HTML | 任意 + --no-compress | `fetch.sh get <URL> --no-compress` |

## CLI 参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--timeout N` | `15` | 所有抓取模式的超时时间（秒，正整数；MCP 工具默认为 30） |
| `--retry N` | `2` | 每个策略的最大尝试次数（正整数；`--attempts` 同义） |
| `--no-compress` | 关闭 | 跳过正文压缩，输出原始 HTML |
| `--ua 'UA'` | Chrome UA | 自定义 User-Agent |
| `search --include-raw` | 关闭 | 为每条 SearXNG 结果附带上游原始 `raw`（增大输出与缓存） |

> **部署精简**：仓库 Compose 模板只传 `SMART3W_AUTH_TOKEN`、`SMART3W_HOST`、`SMART3W_PORT`、可选的 `SMART3W_PROXY_URL` 四项基础设施变量；搜索 API Key、SearXNG 地址、顺序、免费清单/启停/默认策略、14 项运行期设置均在 `/ui/` 设置并写入已挂载的 `/data/jobs`，官方用量查询为只读不写盘，免费额度本地账本自动写入配置同目录。Docker 镜像内置配置、任务、provider 健康与浏览器路径默认值。OCR（DPI 默认 300、镜像已安装 tesseract-ocr 及 eng/chi_sim 包）、持久化抓取缓存（默认仍关闭）、缓存/回源指标与重试参数均不新增 Compose 项；下表是底层变量（供 CLI、非 Docker 或显式高级覆盖使用），无需全量写进 Compose。

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `SEARXNG_INSTANCE` | `https://searxng.example.com:59826` | SearXNG 主实例地址（内置占位默认值）。WebUI 保存值优先于此变量；调用方显式传入的实例地址优先于两者。CLI/非 Docker 可继续使用本变量，HTTP 部署推荐在 `/ui/` 设置 |
| `SEARXNG_INSTANCES` | 空 | 备用 SearXNG 实例（逗号分隔，仅环境变量，WebUI 暂不管理）；主实例报错或 0 条时自动兜底 |
| `SMART3W_SEARXNG_PAGE_SIZE` | `0` | 每页条数假设；`0`=按首页自适应，实例页大小小于 10 时显式设置以恢复翻页 |
| `SMART3W_SEARCH_PROVIDER` | `searxng` | 默认搜索策略：`searxng` / `deepseek` / `tavily` / `brave` / `exa` / `firecrawl` / `yuanbao` / `doubao` / `anysearch` / `auto` / `free` / `priority`（单源）/ `multi` / `deep`（多源融合）。优先级：单次显式 `provider` > WebUI 默认策略 > 本变量 > `searxng`；WebUI 默认仅接受单源策略与 `multi`/`deep` |
| `SMART3W_SEARCH_FALLBACKS` | `searxng` | 降级顺序（逗号分隔）；无 key 且不支持匿名免 Key 档的 provider 自动跳过 |
| `SMART3W_DEEPSEEK_API_KEY` | 空 | DeepSeek Search key（也接受 `DEEPSEEK_API_KEY`） |
| `SMART3W_TAVILY_API_KEY` | 空 | Tavily key（也接受 `TAVILY_API_KEY`） |
| `SMART3W_BRAVE_API_KEY` | 空 | Brave key（也接受 `BRAVE_SEARCH_API_KEY` / `BRAVE_API_KEY`） |
| `SMART3W_DEEPSEEK_API_KEYS` / `SMART3W_TAVILY_API_KEYS` / `SMART3W_BRAVE_API_KEYS` / `SMART3W_EXA_API_KEYS` / `SMART3W_FIRECRAWL_API_KEYS` / `SMART3W_YUANBAO_API_KEYS` / `SMART3W_DOUBAO_API_KEYS` / `SMART3W_ANYSEARCH_API_KEYS` | 空 | 各 provider 多个 key（逗号/分号/换行分隔，优先于单 key；也接受对应无前缀复数变量，元宝另有 `YUANBAO_SEARCH_API_KEYS`，豆包另有 `VOLCENGINE_SEARCH_API_KEYS`/`VOLCENGINE_API_KEYS`，AnySearch 另有 `ANY_SEARCH_API_KEYS`/`ANYSEARCH_SEARCH_API_KEYS`） |
| `SMART3W_SEARCH_FREE_PROVIDERS` | `searxng` | 免费优先顺序（逗号分隔，如 `searxng,yuanbao`）；WebUI 保存的免费清单（包括显式空清单）优先于此变量。仅按用户声明排序，不探测计费；之后自动追加全部匿名免 Key 来源（Tavily/Exa/Firecrawl/AnySearch）再走 fallback/优先级链；本变量空/无效回退 `searxng` |
| `SMART3W_EXA_API_KEY` / `SMART3W_FIRECRAWL_API_KEY` / `SMART3W_YUANBAO_API_KEY` / `SMART3W_DOUBAO_API_KEY` / `SMART3W_ANYSEARCH_API_KEY` | 空 | 各 provider 单个 key；元宝用服务 API KEY（Bearer），豆包为火山引擎豆包联网搜索服务 API Key（Bearer）；分别接受 `EXA_API_KEY` / `FIRECRAWL_API_KEY` / `YUANBAO_API_KEY` / `DOUBAO_API_KEY`（及 `DOUBAO_SEARCH_API_KEY`、`VOLCENGINE_SEARCH_API_KEY`、`VOLCENGINE_API_KEY`）/ `ANYSEARCH_API_KEY`（及 `ANY_SEARCH_API_KEY`、`ANYSEARCH_SEARCH_API_KEY`）等别名 |
| `SMART3W_EXA_API_KEYS` / `SMART3W_FIRECRAWL_API_KEYS` / `SMART3W_YUANBAO_API_KEYS` | 空 | 各 provider 的多个 key（逗号/分号/换行分隔，优先于单 key；也接受对应的无前缀复数变量及 `YUANBAO_SEARCH_API_KEYS`） |
| `SMART3W_PROVIDER_HEALTH_FILE` | 空（仅内存）；Docker 镜像 `/data/jobs/provider_health.json` | provider 冷却状态持久化文件，只存 key 指纹；镜像已指向已挂载的可写目录，显式覆盖仍生效 |
| `SMART3W_PROVIDER_COOLDOWN_MAX` | `86400` | 单次冷却上限秒数（含 `Retry-After`），最大 7 天 |
| `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>` | `20` | 单个 provider 每次尝试的超时秒数（如 `SMART3W_PROVIDER_TIMEOUT_DEEPSEEK=8`、`SMART3W_PROVIDER_TIMEOUT_SEARXNG=12`）；上限 120 秒，非法/非正值回退 20 秒；生效截止取与外层共享总预算的较早者，限制请求和流式读取；单次超时返回 `PROVIDER_TIMEOUT` 且不写长冷却，外层预算耗尽仍为 `SEARCH_BUDGET_EXCEEDED` 且不重试 |
| `SMART3W_PROVIDER_CONFIG_FILE` | Docker 镜像：`/data/jobs/provider_config.json`；其他运行方式见说明 | WebUI 持久化 JSON 路径。Docker 镜像已内置默认值，挂载 `/data/jobs` 即可持久化，Compose 无需重复设置；其他运行方式未显式设置时，在 `SMART3W_JOB_STATE` 同目录，否则 `SMART3W_HOME`（默认 `~/.smart3w`）下的 `provider_config.json`。显式环境变量始终优先。含 WebUI 保存的明文 API key（POSIX `0600`）；仅当前进程内加锁、单进程/单 worker 使用，请限制访问并勿提交 Git |
| `SMART3W_UI_SESSION_TTL` | `43200` | WebUI 会话绝对有效期（秒），范围 60-604800；仅内存，重启失效 |
| `SMART3W_UI_MAX_SESSIONS` | `128` | 每个 owner 的 WebUI 内存会话上限，范围 1-4096，超限只淘汰该 owner 最早到期会话；总量上限为 `max_sessions × 8`（最多 65536），全表满且无自有可淘汰会话时登录返回 503 `SESSION_CAPACITY` |
| `SMART3W_UI_LOGIN_RATE_LIMIT` | `10` | 每客户端 IP 每分钟登录尝试上限，范围 1-1000；独立于业务限流 |
| `SMART3W_OPENALEX_API_KEY` | 空 | 可选 OpenAlex API key（也接受 `OPENALEX_API_KEY`），仅用于 `smart3w_scholar` 元数据请求，不作用于通用网页搜索 |
| `SMART3W_SSL_VERIFY` | `1` | 是否校验 TLS 证书；自签证书实例可设为 `0`（不推荐） |
| `SMART3W_MAX_DOWNLOAD_BYTES` | `52428800` | 单次下载上限（字节）；Python HTTP 与 curl 生效，scrapling/stealthy 无法强制中断 |
| `SMART3W_MAX_REDIRECTS` | `10` | curl 回退时手动跟随的最大重定向次数；每跳重新做策略校验 |
| `SMART3W_PYTHON` | 空（`python3`） | `fetch.sh` 调用的 Python 解释器；MCP 自动传入当前解释器 |
| `SMART3W_CHROME` | 空（自动探测）；Docker 镜像 `/opt/google/chrome/chrome` | `fetch` / `stealthy` 使用的 Chrome 可执行文件路径 |
| `SMART3W_CHROME_PATH` | 空（自动探测）；Docker 镜像 `/opt/google/chrome/chrome` | `smart3w_interact` 使用的 Chrome 路径 |
| `SMART3W_PROFILE_DIR` | `~/.smart3w/profiles`；Docker 镜像 `/data/profiles` | 浏览器登录态 profile 存放目录；镜像已内置默认值 |
| `SMART3W_BROWSER_HEADLESS` | `1` | 浏览器是否无头运行 |
| `SMART3W_BROWSER_NO_SANDBOX` | `0` | 是否给 Chrome 加 `--no-sandbox`；root 容器自动启用。默认镜像为非 root；若容器内核限制 Chrome 沙箱导致交互失败，可设为 `1`（降低隔离） |
| `SMART3W_HOST` | `127.0.0.1` | MCP HTTP 监听地址；Docker 镜像与 Compose 同样默认 `127.0.0.1`；对外监听时必须配置 token |
| `SMART3W_AUTH_TOKEN` | 空 | HTTP 模式必填：静态 Bearer token（至少 16 字符）。未配置时 Streamable HTTP 模式拒绝启动。配置后 `/mcp` 需带 `Authorization: Bearer <token>`；`/ui/` 登录页公开、用同一 token 登录换取内存会话 Cookie（管理 API 也接受 Bearer），`/healthz` 公开；每 token 每分钟默认限流 600 次；stdio 模式不需要。单 token 且未显式配置管理员时该 token 自动为 WebUI 管理员 |
| `SMART3W_AUTH_TOKENS` | 空 | 可选：多个 token（逗号分隔），每个 token 对应独立 owner；任务、浏览器 profile 与 WebUI 登录会话按 owner 隔离（搜索 provider 配置为全局共享）。多 token 且未指定管理员时 WebUI 默认全部只读（fail-closed） |
| `SMART3W_ADMIN_TOKEN` | 空 | 可选：WebUI 管理员 token（至少 16 字符），自动并入 token 列表，无需出现在 `SMART3W_AUTH_TOKEN(S)`。管理员可修改全局配置/密钥/运行期设置、执行连通性测试与查询官方用量；其余 token 只读，写接口返回 403 `FORBIDDEN` |
| `SMART3W_ADMIN_TOKENS` | 空 | 可选：多个 WebUI 管理员 token（逗号分隔），语义同 `SMART3W_ADMIN_TOKEN` |
| `SMART3W_AUTH_RATE_LIMIT` | `600` | 每个 token（显式 `SMART3W_ALLOW_INSECURE=1` 时为 `local`）每分钟请求数上限；MCP 与 WebUI 业务 API 共用 per-owner 配额，超限返回 429 + `Retry-After`；登录限流分桶：无效 token 按来源 IP 计数，有效 token 按 owner 计数 |
| `SMART3W_ALLOW_INSECURE` | `0` | 仅限本机开发的逃生阀：设为 `1` 才允许无 token 启动 HTTP 服务并匿名放行（仍限流），切勿用于公网或共享环境 |
| `SMART3W_REQUEST_BUDGET_SECONDS` | `110` | 单次 MCP 请求总时长预算（秒） |
| `SMART3W_MAX_CONCURRENT_FETCHES` | `8` | 进程内并发抓取上限 |
| `SMART3W_MAX_FETCH_OUTPUT_BYTES` | `8388608` | 抓取结果字节预算；crawl/extract 超预算返回 `truncated_by_budget` |
| `SMART3W_ALLOW_UNRESOLVED` | `0` | 设为 `1` 允许本地 DNS 解析失败的域名放行（默认拒绝）；不绕过直连 DNS 固定失败 |
| `SMART3W_PORT` | `50826` | MCP HTTP 服务端口 |
| `SMART3W_TIMEOUT` | `30` | MCP 层默认请求超时（秒），也是 `fetch` / `crawl` / `extract` 默认单请求超时 |
| `SMART3W_MAX_FETCH_SECONDS` | `110` | 单次抓取子进程整体墙钟上限（秒） |
| `SMART3W_MAX_SUBPROCESS_OUTPUT_BYTES` | `4194304` | 子进程 stdout/stderr 保留上限（字节） |
| `SMART3W_MAX_DOCUMENT_BYTES` | `52428800` | PDF/Office/CSV 解析输入上限（字节，默认 50MB） |
| `SMART3W_MAX_UNCOMPRESSED_DOCUMENT_BYTES` | `209715200` | Office ZIP 解压后总大小上限（字节，默认 200MB），用于防止 ZIP 炸弹 |
| `SMART3W_OCR_ENABLED` | `1` | PDF 低文字/扫描页 OCR 与 TSV 版面/表格重建开关；`0`/`false`/`no`/`off` 关闭。Docker 运行镜像内置 tesseract 及 eng/chi_sim 基础包，裸机需自装或指定路径；缺引擎时安全跳过 |
| `SMART3W_TESSERACT_CMD` | 空（PATH 查找 `tesseract`） | 可选 tesseract 路径或命令名；按参数列表调用、不经 shell |
| `SMART3W_OCR_LANG` | `eng` | tesseract 语言参数，如 `chi_sim+eng`；仅允许字母/数字及 `_ + . -` |
| `SMART3W_OCR_MAX_PAGES` | `20` | 单 PDF 最多 OCR 页数，范围 1-500 |
| `SMART3W_OCR_PAGE_TIMEOUT` | `30` | 单页 OCR 超时秒数（正整数）；超时/失败页不阻断其他页 |
| `SMART3W_OCR_RENDER_DPI` | `300` | 低文字页渲染 DPI，范围 72-400；200 DPI 在真实样张上偶发漏行/拆词，默认已提高 |
| `SMART3W_OCR_MIN_TEXT_CHARS` | `20` | 提取可见字符低于此值才 OCR；`0` 仅空白页 |
| `SMART3W_INTERACT_MAX_SECONDS` | `300` | `smart3w_interact` 单次交互总时长上限（秒）；同时受单次 MCP 请求总预算约束 |
| `SMART3W_MAX_CONCURRENT_INTERACTS` | `2` | 浏览器交互并发上限；满额在剩余预算内等待许可，超时返回 `INTERACT_BUSY` |
| `SMART3W_DNS_TIMEOUT` | `5` | SSRF 校验 DNS 解析超时（秒） |
| `SMART3W_DNS_CACHE_TTL` | `30` | DNS 原始解析结果缓存秒数（非负有限数，非法/负数回退 30，`0` 禁用缓存但仍合并并发在途查询）；TTL+LRU 最多 1024 项，仅缓存原始地址、不缓存策略，每次策略校验仍按当前 `SMART3W_ALLOW_PRIVATE_IPS`/allowlist 逐地址重算；解析失败不缓存，超时移除在途且迟到结果不回填 |
| `SMART3W_DNS_PIN` | `1` | 直连 httpx 请求固定已校验 DNS IP（保留 Host/SNI 证书校验）防 DNS 重绑定；解析/固定失败 fail-closed 报错；显式代理路径不固定；`0` 显式关闭，仅用于测试或明确依赖代理的环境 |
| `SMART3W_ALLOW_SERVICE_WORKERS` | `0` | 是否允许 Service Worker；默认阻断以保持 SSRF 防线 |
| `SMART3W_RUST` | `auto` | Rust 加速后端开关：`auto` / `on` / `off` |
| `SMART3W_RS_BIN` | 空（自动探测） | Rust 二进制路径；Docker 镜像为 `/usr/local/bin/smart3w-rs` |
| `SMART3W_CACHE_TTL` | `300` | 缓存全局 TTL（秒）；`max_age_seconds=-1` 使用该值；缓存最多保留 7 天以支持显式大值 |
| `SMART3W_SEARCH_CACHE_TTL` | `300` | 搜索缓存默认 TTL（秒），默认取 `SMART3W_CACHE_TTL` |
| `SMART3W_SEARCH_RECENT_CACHE_TTL` | `60` | `time_range=day/week` 的搜索缓存 TTL（秒） |
| `SMART3W_CACHE_SIZE` | `64` | 抓取结果缓存最大条目数（LRU 淘汰）；持久化缓存条目上限沿用该值 |
| `SMART3W_ACTIVITY_MAX_ENTRIES` | `256` | 搜索活动轨迹内存环形缓冲最大条数（正整数，上限 100000，非法或非正值回退默认）；搜索调用与引擎尝试共用容量，满额淘汰最旧记录 |
| `SMART3W_ACTIVITY_MAX_BYTES` | `131072` | 活动轨迹内存缓冲估算字节上限（正整数，上限 64 MiB，非法或非正值回退默认）；超出时淘汰最旧记录 |
| `SMART3W_ACTIVITY_LOG` | 空（仅内存） | 可选活动轨迹 JSONL 追加日志路径（新建文件权限 `0600`）；只写脱敏摘要，不写正文、完整查询或密钥；写入/轮转失败静默，不影响搜索 |
| `SMART3W_ACTIVITY_LOG_MAX_BYTES` | `262144` | 活动日志单文件轮转阈值（正整数，上限 64 MiB，非法或非正值回退默认）；超过后轮转为 `.N.gz` 归档 |
| `SMART3W_ACTIVITY_LOG_MAX_ARCHIVES` | `3` | 活动日志保留的 gzip 归档数量上限（正整数，上限 64，非法或非正值回退默认）；更旧归档自动清理 |
| `SMART3W_FETCH_CACHE_FILE` | 空（关闭，Compose 不预设） | 可选持久化抓取缓存 JSON 路径；只保存成功且正文 ≤2,000,000 字符，最多 7 天、原子写并尽量 `0600`；读取带硬字节上限（最大 256 MiB 或按配置推导的较小值），损坏、超限或不可读时按未命中处理且拒绝覆盖原文件；含明文正文/URL 不含 Key。v2.23.0 起同路径可多进程共享（旁车 `.lock` 文件锁、锁内重读合并、旁车 `.metrics.json` 持久计数），共享磁盘结果不是跨进程 single-flight；Docker 如需启用可显式指向已挂载 `/data/jobs` |
| `SMART3W_FETCH_CACHE_LOCK_TIMEOUT` | `5.0` | 共享持久缓存/指标等文件锁超时秒数（正数）；超时按 miss/不写入或延后合并计数 fail-open，不无限阻塞 |
| `SMART3W_FETCH_CACHE_MAX_BYTES` | `67108864`（64 MiB） | 持久缓存总量上限；锁内合并裁剪，优先保较新条目并淘汰最旧；单条仍≤8 MiB |
| `SMART3W_RETRY_BASE_MS` | `500` | HTTP/Python HTTP/curl 重试基础退避毫秒数；指数加半区间抖动；浏览器策略使用自带 1000ms 基础 |
| `SMART3W_RETRY_MAX_MS` | `8000` | 重试退避间隔上限（毫秒） |
| `SMART3W_RETRY_AFTER_MAX_MS` | `30000` | HTTP `Retry-After` 额外等待封顶（毫秒）；不突破请求/抓取预算 |
| `SMART3W_RESPECT_ROBOTS` | `0` | 单个 `smart3w_fetch` 是否默认遵守 robots.txt（`smart3w_crawl` 默认开启） |
| `SMART3W_ROBOTS_TTL` | `3600` | robots.txt 按 origin 缓存时间（秒） |
| `SMART3W_ROBOTS_UA` | Smart3W UA | 检查 robots.txt 时使用的 User-Agent |
| `SMART3W_MIN_INTERVAL` | `0.2` | 同一域名两次请求的最小间隔（秒） |
| `SMART3W_ALLOW_PRIVATE_IPS` | `0` | 是否放行内网/保留地址（SSRF 防护；`1` 关闭拦截，仅限内网可信环境） |
| `SMART3W_ALLOW_PRIVATE_SEARXNG` | `0` | 仅放行 SearXNG 目标的私网/回环地址（自建内网 SearXNG），不放开抓取与其他搜索；默认 SearXNG 搜索、重定向与连通性测试拦截私网/链路本地/云元数据目标并固定解析 IP |
| `SMART3W_ALLOWED_HOSTS` | 空 | 可选主机白名单，逗号分隔；支持精确域名、IP 和 `*.example.com` |
| `SMART3W_PROXY_URL` | 空 | 显式出口代理，优先于标准代理变量；供抓取（Python HTTP、curl、scrapling）、外部/学术搜索 provider、SearXNG 搜索及回退、Sitemap 与 robots.txt 使用；支持 HTTP(S) 与 `socks5h://`（SOCKS 仅 httpx/curl 路径） |
| `SMART3W_TRUST_PROXY_DNS` | `0` | 设为 `1` 且配置代理时，主机名交由代理侧解析；代理必须限制出口 |
| `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` | 空 | 标准代理回退（未设置 `SMART3W_PROXY_URL` 时），覆盖抓取、搜索 provider、SearXNG、Sitemap、robots.txt 与 curl |
| `NO_PROXY` | 空 | 不走代理的主机（显式代理与标准回退均遵守；支持精确主机、后缀域、`*`、方括号 IPv6）；使用代理时包含内部服务地址 |
| `MCP_TRANSPORT` | `streamable-http` | MCP 传输方式（`stdio` / `streamable-http`） |
| `MCP_PATH` | `/mcp` | Streamable HTTP 端点路径 |

> Windows 下需要可用的 `bash`（Git Bash / Cygwin / WSL）；MCP 服务会把当前 Python 解释器通过
> `SMART3W_PYTHON` 传给 `fetch.sh`。

## 注意事项

- **Token 节省**：默认压缩，重复请求可节省 50-80% token
- **降级机制**：压缩失败时自动回退为原始 HTML，确保不丢失内容
- SearXNG 搜索优先使用自建实例，隐私友好
- SSRF / allowlist 防护作用于 MCP 工具层与 `scripts/fetch.sh` 的抓取预检；
  `fetch` / `stealthy` 会在抓取完成后读取 `scripts/scrapling_extract.py` 写出的最终 URL 并复检，
  但浏览器内部重定向无法逐跳拦截，仍需叠加出站网络策略
- 大规模抓取考虑使用 Python Spider 框架
- 尊重网站 robots.txt 和服务条款
