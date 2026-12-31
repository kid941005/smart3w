# Smart3W - 智能网页搜索与抓取工具

[![OpenClaw](https://img.shields.io/badge/OpenClaw-Compatible-green)](https://github.com/openclaw/openclaw)
[![MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Version](https://img.shields.io/badge/Version-2.29.0-blue)](https://github.com/kid941005/smart3w/releases)

集 **SearXNG 网页搜索**、**Sitemap 解析** 与 **智能网页抓取** 于一体。

---

## 核心特性

| 特性 | 说明 |
|------|------|
| 🔍 **网页搜索** | SearXNG、DeepSeek、Tavily、Brave、Exa、Firecrawl、元宝、豆包、AnySearch 九个搜索来源；支持免费优先、匿名免 Key 档、多 key 轮换与多源融合；WebUI 可将默认搜索设为单源或显式多源 |
| 🕒 **时间能力矩阵** | `day` / `week` / `month` / `year` 与自定义 `<数字><h\|d\|w\|mo\|y>` 相对范围；按 provider 与访问档映射上游过滤，并在 `time_filter` 中如实标注 `exact` / `approximate` / `unsupported` 与 `degraded` |
| 🧬 **多源结果融合** | `provider=multi`（或 `balanced` / `deep` 简写）并发查询多个来源，共享预算、按规范 URL 合并、标注跨源共识与置信度；融合选源跳过冷却中的来源，低置信度时在共享预算内补跑未试的健康来源，仍低置信度的结果不写入搜索缓存 |
| 🎯 **搜索质量重排** | 确定性分析查询意图、短语/位置/邻近度与轻量词干/概念词表，识别推广模板、重复堆砌与空摘要，并按去重来源数衡量共识；结果透出 `search_quality` / `quality_factor` / `rank_breakdown` |
| 🛡️ **提示注入缓解** | MCP 输出把不可信网页正文包裹在带来源的 `<untrusted-web-content>` 边界内，并中和正文里伪造的同名边界标签；只是输出层缓解，不是访问控制 |
| 🎓 **学术检索** | OpenAlex / Crossref / arXiv / Europe PMC：多源论文搜索（RRF 合并）、作品、引用、参考文献与开放获取全文 |
| 🩺 **Provider 健康管理** | 外部 provider 故障分类、按 key/服务冷却、多 key 轮换与可选持久化；追加日志与组提交降低写盘延迟 |
| 📄 **网页抓取** | MCP 路径默认进程内管线（Python HTTP → curl → scrapling → stealthy）；压缩启用的 smart 质量门控自动升级浏览器；同 URL 并发单飞、ETag / Last-Modified 条件请求与 304 复用、抖动重试 |
| **搜索 API 控制台（WebUI）** | HTTP 模式内置 `/ui`（或 `/ui/`）管理页：用现有 token 登录；单 token 或配置管理员 token 时可设置 SearXNG 主实例地址、排序、启停、标记免费来源、将默认搜索设为单源策略或显式多源融合、调整运行期数量/缓存/超时、管理密钥、真实测试连通性，将各来源的官方剩余额度、本地免费额度测算与不可查说明合并到统一的“搜索剩余额度”面板，逐卡标注实际值与测算值，以及只计数的抓取缓存/回源指标；多 token 未指定管理员时其余 token 只读 |
| 📚 **文档解析** | PDF / Word / Excel / PowerPoint / CSV 自动转 Markdown；PDF 低文字/扫描页可选 tesseract OCR（OCR 文本重建段落、多栏与表格）；DOCX 保留超链接、列表、代码块、页眉页脚、批注脚注、合并与嵌套表格，修订删除用删除线保留 |
| ⚡ **Rust 加速** | 可选 sidecar 二进制加速 HTML→Markdown / PDF / XLSX / CSV，缺失或失败自动回退纯 Python |
| 🧾 **搜索即读** | 可选直接读取前 N 条搜索结果的正文 |
| 🚀 **批量/递归抓取** | `smart3w_crawl` 并发抓取显式 URL（1-8），或从 seed_url 按深度有界并行 BFS 递归抓取（`concurrency` 控制每层并发） |
| 🗺️ **站点发现** | `smart3w_map` 合并 sitemap、首页链接与可选搜索结果，快速盘点站点 URL |
| 🧩 **结构化抽取** | `smart3w_extract` 用 CSS / XPath schema 抽取字段 |
| 🧵 **后台任务** | `smart3w_crawl(run_async=true)` + `smart3w_job` 查询/取消长任务 |
| 🧵 **执行器隔离** | MCP 工具异步注册到 control（job/doctor，4 线程）与 data（其余工具，16 线程）线程池；长抓取不阻塞诊断/取消；外部搜索 provider 复用有界 HTTP 客户端池 |
| 🖱️ **浏览器交互** | `smart3w_interact` 在真实 Chrome 中点击、填写、登录、翻页并保存/复用登录状态 |
| ✂️ **正文筛选** | `smart3w_fetch(query=..., max_tokens=...)` 只保留相关段落并控制上下文长度 |
| 🕒 **缓存新鲜度** | `smart3w_fetch(max_age_seconds=...)` 控制缓存年龄；ETag / Last-Modified 条件刷新，304 复用正文并标记 `revalidated`；支持可选跨进程共享的持久化抓取缓存、文件锁与持久指标 |
| 📈 **离线与真实基准** | `python -m smart3w_benchmark` 用受控夹具评估搜索排序（nDCG@k / MRR / Hit@k）、正文抽取保真与页面质量门控；显式 `--live` 可对公开网页运行匿名免费档真实评测，输出脱敏 JSON / Markdown 报告 |
| 🗓️ **发布时间** | 搜索结果与抓取结果在页面显式声明时附带 `published_at` / `published_at_source`（JSON-LD、meta、time），无声明不猜测 |
| 🔁 **多实例容灾** | 搜索主实例失败自动切换备用 SearXNG 实例 |
| 🧠 **去重缓存** | URL 规范化 + TTL 缓存，重复请求秒回 |
| 🗃️ **搜索缓存** | 搜索结果 TTL 缓存 + 透传 answers/corrections/suggestions/infobox；同键冷缓存并发请求合并（singleflight），失败与低置信度结果不缓存 |
| 🧾 **搜索透传** | SearXNG 结果带 category/engine/extra/engine_positions；顶层 pages_fetched/has_more/可选 total_results；include_raw 可按需取回原始对象 |
| 🤖 **Robots/限速** | 可选遵守 robots.txt，按域名限速防封 |
| 📱 **微信专取** | 自动识别微信文章，精准提取正文 |
| 📦 **内容压缩** | readability-lxml 提取正文，节省 50-80% token |
| 🗺️ **Sitemap** | 支持 Index 和 URL Set 格式 |
| 🛡️ **SSRF 防护** | MCP 工具层默认拦截内网/保留/特殊用途地址，防服务端请求伪造；直连 httpx 请求默认固定已校验 DNS IP，失败 fail-closed |
| ⚙️ **可定制** | 支持自定义 UA、超时、重试次数 |

---

## 安装

要求 Python 3.10+。

```bash
git clone https://github.com/kid941005/smart3w.git ~/.openclaw/skills/smart3w
cd ~/.openclaw/skills/smart3w
```

**依赖**（推荐使用项目声明的依赖，包含 MCP SDK）：
```bash
pip install -e .
```

只安装运行依赖时：
```bash
pip install "mcp>=2.3.0,<3" "scrapling[all]>=0.4.2" "playwright>=1.40" "readability-lxml>=0.8.0" beautifulsoup4 \
  "pypdf>=4.0.0" "python-docx>=1.1.0" "openpyxl>=3.1.0" "python-pptx>=0.6.23"
```

**压缩依赖检查**：
- 默认压缩依赖 `readability-lxml` 和 `beautifulsoup4`
- 如果缺失，脚本会提示：`压缩依赖缺失，需安装: readability-lxml beautifulsoup4`
- 缺失时不会中断抓取，只会跳过压缩并保留原始 HTML

**浏览器依赖（`fetch` / `stealthy` / `smart3w_interact` 必需）**：

- `get` 默认使用 Python HTTP（`httpx`），失败时回退 `curl`
- `fetch` / `stealthy` 默认依赖 `Google Chrome Stable`，并使用 `--real-chrome`
- 启动时会自动探测常见安装路径（Linux / macOS / Windows），也可用 `SMART3W_CHROME` 显式指定
- 探测顺序：`SMART3W_CHROME` → 常见安装路径 → `PATH` 中的 `google-chrome` / `chromium` / `chrome`

```bash
# 自动探测 Chrome（doctor 会打印实际路径）
./scripts/fetch.sh doctor

# 也可显式指定路径后确认
export SMART3W_CHROME="/path/to/chrome"
"$SMART3W_CHROME" --version
```

**说明**：
- `scrapling[all]` 是当前推荐安装方式
- 安装后可先运行 `./scripts/fetch.sh doctor` 做环境自检
- 如需同时验证搜索连通性，可运行 `./scripts/fetch.sh doctor --check-search`（该命令会向 `SEARXNG_INSTANCE` 发起真实网络请求）
- Windows 下运行 CLI `scripts/fetch.sh`、`smart3w_doctor` 或兼容路径需要可用的 `bash`（Git Bash / Cygwin / WSL）；MCP 服务会把当前 Python 解释器通过 `SMART3W_PYTHON` 传给该脚本。MCP 的 `smart3w_fetch` 默认走进程内 `smart3w_fetch_pipeline.py`，不依赖 bash 启动抓取
- `fetch` = 浏览器阶段启动 `scripts/scrapling_extract.py`（DynamicFetcher，等价 `scrapling extract fetch + --real-chrome`），抓取后把最终 URL 写入侧车文件并做安全复检；`stealthy` 同理使用 StealthyFetcher
- `smart` 在进程内按 `Python HTTP → curl → fetch → stealthy` 自动降级（curl 回退调用系统 curl 可执行文件）；启用压缩时另做页面质量门控：HTTP 成功但疑似挑战页/JS 外壳等空壳时会尝试浏览器渲染，仅采用质量通过的渲染结果，全部不佳或失败则保留原 HTTP 结果；`--no-compress` 不触发该升级，质量检查不可用时保留原结果。MCP 的 HTTP/页面元数据/文档解析/压缩都在服务进程内执行，浏览器阶段以独立进程组运行，取消或超时会终止其进程树并复检最终 URL
- 默认输出尽量为 Markdown
- 普通网页会提取正文并尽量保留图片为 Markdown 图片链接：`![alt](URL "title")`（保留 alt/title 并转义，按图片 URL 去重）
- 微信文章会优先按正文段落输出 Markdown，并保留正文插图

---

## 快速开始

### 最小抓取 smoke test
```bash
./scripts/fetch.sh smoke
```

用于验证最基本的抓取、落盘和输出非空是否正常。

### 搜索
```bash
./scripts/fetch.sh search "关键词" [结果数量]
# 进阶：语言 / 时间范围 / 分类 / 安全搜索 / 指定引擎
./scripts/fetch.sh search "关键词" 10 --language zh-CN --time-range week --categories news --safesearch 1 --engines google,bing
```

### 学术检索
```bash
# 论文搜索（auto 按主题路由多源并合并去重；返回 JSON）
./scripts/fetch.sh scholar search "quantum computing" --count 5 --year-from 2020
# 指定来源：openalex / crossref / arxiv / europepmc
./scripts/fetch.sh scholar search "retrieval augmented generation" --source arxiv --count 5
# 作品详情 / 引用 / 参考文献 / 开放获取全文（DOI、OpenAlex Work ID、arXiv ID、PMID 或 PMCID）
./scripts/fetch.sh scholar work "10.1371/journal.pone.0090087"
./scripts/fetch.sh scholar citations "10.1371/journal.pone.0090087" --count 5
./scripts/fetch.sh scholar fulltext "10.1371/journal.pone.0090087" --max-chars 8000
```

### 抓取
```bash
./scripts/fetch.sh get "https://example.com" ./output.md
```

### 作为 MCP 服务运行

```bash
# stdio（适合本地 MCP 客户端）
smart3w-mcp --transport stdio
# Streamable HTTP（默认监听 127.0.0.1:50826，端点 /mcp；必须配置 SMART3W_AUTH_TOKEN，否则 fail-closed 拒绝启动）
# 仅本机开发可显式关闭鉴权（切勿暴露公网）：SMART3W_ALLOW_INSECURE=1 smart3w-mcp
smart3w-mcp
```

启动时会在 stderr 打印一行 `INFO` 日志，包含版本号与构建信息，便于确认线上实际运行的版本：

```text
2026-12-18 15:00:00 INFO smart3w: starting smart3w-mcp version=2.29.0 commit=unknown build_time=unknown transport=streamable-http endpoint=http://127.0.0.1:50826/mcp python=3.12.11
```

`commit` / `build_time` 可在构建镜像时通过 `SMART3W_BUILD_COMMIT` / `SMART3W_BUILD_TIME` 构建参数注入；官方 CI 在 tag 构建时会自动注入当前 commit 与构建时间。
未注入时显示 `unknown`，不会导致启动失败。

| MCP 工具 | 说明 |
| --- | --- |
| `smart3w_search` | 多 provider 搜索（SearXNG / DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch）、匿名免 Key 档、时间范围能力标注、多源融合、查询操作符、统一重排、去重与来源多样性、TTL 缓存；`response_mode=compact`（MCP 默认）/`full`/`debug`、`max_total_chars` 输出预算；`count`/`read_top` 省略时取 WebUI 运行设置，`read_top` 可直接复用正文或抓取前 N 条；默认仅保留智能体必需字段与显式 `trust` 标记，`full`/`debug` 保留旧版字段并附诊断元数据与轻量活动记录 |
| `smart3w_scholar` | 学术检索（OpenAlex / Crossref / arXiv / Europe PMC）：多源论文搜索与 RRF 合并、作品、引用、参考文献与开放获取全文抓取；独立于通用搜索 provider 链 |
| `smart3w_fetch` | 单 URL 抓取（smart/get/fetch/stealthy，缓存 + robots + 限速；省略 `timeout` 取 WebUI 运行设置；自动解析 PDF/Office；可选 `query` 相关段落筛选与 `max_age_seconds` 缓存新鲜度） |
| `smart3w_crawl` | 批量抓取显式 URL，或用 `seed_url` + `max_depth`/`max_pages` 递归 BFS 抓取（省略时取 WebUI 运行默认）；`run_async=true` 提交后台任务 |
| `smart3w_map` | 站点 URL 发现（sitemap + 首页链接 + 可选搜索） |
| `smart3w_extract` | 按 CSS / XPath schema 结构化抽取字段 |
| `smart3w_job` | 查询或取消 `smart3w_crawl(run_async=true)` 的后台任务 |
| `smart3w_interact` | 真实浏览器交互：点击 / 填写 / 登录 / 翻页，支持 Cookie 与持久化 profile |
| `smart3w_sitemap` | Sitemap / Sitemap Index 解析（可选 `recursive` 递归展开） |
| `smart3w_doctor` | 运行依赖与环境自检（含外部 provider 健康快照；不查询账户额度）；`format="text"` 返回脱敏文本诊断，`check_search=true` 可选真实检查搜索连通性；JSON 的 `activity` 返回最近搜索调用/引擎尝试的脱敏摘要 |
| `smart3w_cache_search` | 只读全文检索已持久化的抓取缓存（BM25，中英文分词；仅在启用 `SMART3W_FETCH_CACHE_FILE` 且缓存中存在可检索正文时返回片段，不联网、不写缓存） |

**关键参数**

- `smart3w_search` 支持 `provider`（`searxng` / `deepseek` / `tavily` / `brave` / `exa` / `firecrawl` / `yuanbao` / `doubao` / `anysearch` / `auto` / `free` / `priority` / `multi` / `fusion` / `balanced` / `deep`）、`fallback`、`intent`、`fusion_mode` 与 `need_content`。单次显式 `provider` 优先；留空时按 WebUI 默认策略 > `SMART3W_SEARCH_PROVIDER` > `multi` 解析。`priority` 严格按 WebUI 卡片顺序选择首个已启用且配置完整的来源（停用或既无 key 又无匿名档的自动跳过，运行中首个可用来源失败后落到后续来源时 `fallback_used=true`）；`auto` 会按查询特征选择（站点/语言/时间过滤优先外部 provider，`engines`/`categories` 优先 SearXNG）。首次成功即返回；参数错误不降级，配额不足、鉴权失败与 bot 风控允许换 provider，网络/超时/服务端错误及无效响应可降级。`intent` 不拼进关键词，仅用于本地重排；DeepSeek provider 会把它（截断 128 字符）作为 `ori_question` 发送，并把 `language` / `time_range` 映射为 `lang:` / `after:YYYY-MM-DD` 查询操作符（`language` 取主语言代码，如 `zh-CN`→`zh`、`en-US`→`en`），已有同名操作符时不重复；超长 query 会裁剪到 128 字符。`language` 默认不发送，由 SearXNG 按引擎/站点默认决定（需要中文结果时显式传 `language="zh-CN"`）；SearXNG 的 `unresponsive_engines` 会透传，指定 `engines` 且全部不可用时返回 `SEARCH_ENGINES_UNAVAILABLE` 并附具体原因。`doubao`（火山引擎豆包联网搜索 `web_search`）支持 `site:` / `-site:`、日期与 `time_range`（映射为上游 `TimeRange` 或 `OneDay`–`OneYear`）、`need_content` 与最大 50 条结果，使用 Bearer 服务 API Key 并按统一规则分类错误、冷却与轮换多 key；`anysearch`（AnySearch v1）仅发送清洗后的查询词与 `max_results`（上限 10），不转发站点/日期/语言/`time_range` 过滤，上游只返回标题、链接与摘要（不返回正文，需要正文可配合 `read_top`），多 key 同样支持冷却轮换。
- **外部搜索 provider 与免费优先**：新增 `exa`（Exa Search API）、`firecrawl`（Firecrawl v2 Search API）与 `yuanbao`（腾讯云元宝搜索 SearchPro，服务 API KEY 兼容模式）。三家均支持 `site:` / `-site:`、日期与 `time_range` 过滤（各 API 支持范围不同）、来源元数据、多 key 轮换与冷却；`need_content=true` 时请求正文，元宝最多返回 50 条，Exa/Firecrawl 最多 100 条。`provider="free"`（或 WebUI 默认策略 / `SMART3W_SEARCH_PROVIDER=free`）先按 WebUI 保存的免费清单，否则按 `SMART3W_SEARCH_FREE_PROVIDERS`（逗号分隔，默认仅 `searxng`）顺序优先尝试（WebUI 可显式保存空清单，表示没有声明为免费的来源）；随后自动追加全部匿名免 Key 来源（`tavily`、`exa`、`firecrawl`、`anysearch`，即使已配置 key 也只走匿名档），再按 `fallback` / `SMART3W_SEARCH_FALLBACKS` 与 WebUI 卡片顺序尝试其余已启用且配置完整的来源，全程去重。免费清单由用户声明，不会自动探测各家的计费或剩余额度；落到声明清单之外但属于匿名免 Key 档的来源不算付费后备（`fallback_used=false`），落到其它来源才为 `true`。`auto` 不保证免费优先。`free` 模式在存在有效时间窗口时按各来源匿名/认证档的实际时间能力稳定排序后再尝试。
- **provider 故障分类与冷却（多 key 轮换）**：DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch 支持多个 API key，可用 `SMART3W_*_API_KEYS` 以逗号、分号或换行分隔（豆包/AnySearch 也接受对应的无前缀别名，如 `DOUBAO_API_KEYS`、`ANYSEARCH_API_KEYS`；元宝也接受 `YUANBAO_SEARCH_API_KEYS`），优先于单 key 变量；`doctor` 的 `providers` 与搜索失败的 `provider_failures` 会给出 `category`（`auth` / `quota` / `rate_limit` / `bot_wall` / `server_error` / `timeout` / `network` / `invalid_response` / `client_error` / `unknown`）、是否可重试、冷却剩余秒数。默认冷却：限流 60 秒、配额 6 小时、鉴权 15 分钟、bot 风控 5 分钟、服务端错误 30 秒、超时/网络 20 秒、无效响应 60 秒；上游提供 `Retry-After`（秒数或 HTTP-date）时取显式值并受 `SMART3W_PROVIDER_COOLDOWN_MAX` 上限约束（默认 86400 秒，最大 7 天，不接受时长为 0 的永久跳过）。鉴权/配额/限流/风控按 key 冷却并自动轮换到其它可用 key；服务级类别按 provider 冷却。默认仅进程内记忆，设置 `SMART3W_PROVIDER_HEALTH_FILE` 才写盘并跨重启复用（损坏或超过 1 MiB 的状态文件忽略，写入失败降级为内存）。v2.26.0 起采用快照 + `<state>.journal` NDJSON 追加日志：锁内追加事件、锁外组提交 fsync，256 事件或 64KB 触发压缩并原子替换快照；journal 上限 4MB，撕裂尾部截断，陈旧代际日志跳过。文件只保存 key 的 SHA-256 短指纹与冷却事件，不含明文 key 或原始上游错误体；仍不支持多进程并发写或并发压缩同一健康状态文件（最后写者可能覆盖），按单进程/单 worker 使用。匿名档使用独立的 provider 匿名指纹记录冷却与健康（不写入真实 key 指纹），认证档与匿名档互不切换、互不共享冷却；`provider_failures` 在发生外部 provider 失败时返回（key 轮换成功后也可能保留已恢复的失败记录，它不是最终失败证明）；`doctor` 只读快照不发起检索，也不占用额外 key。

**匿名免 Key 档（v2.19.0）**

Tavily、Exa、Firecrawl 与 AnySearch 支持匿名免 Key 档（`KEYLESS_PROVIDERS`），无需配置 API Key 即可尝试搜索；SearXNG 固定走匿名档，其余 DeepSeek/Brave/元宝/豆包为仅认证档。规则如下：

- 未配置任何 key 且 provider 支持匿名档时自动走匿名档；有 key 时默认走认证档并按多 key 健康状态轮换。`provider="free"` 对支持匿名档的来源强制只用匿名档（`prefer_keyless=true`），即使配置了 key 也不会借用或消耗真实 key。
- 匿名档与认证档严格隔离：匿名档冷却或失败绝不切换到真实 key，认证档失败也绝不回退匿名档；两档的健康状态、冷却时间与限流独立记录（匿名档使用 provider 的匿名指纹，不占用真实 key 的指纹）。`access_mode` 在顶层与每条结果上标注 `anonymous` / `authenticated`。
- 匿名档可能受更低限流、不同结果数/正文范围与不同上游端点影响。Exa 匿名档走公共 MCP `https://mcp.exa.ai/mcp`，没有日期参数，时间范围只能对返回的发布时间做客户端近似筛选；匿名档的限流与可用性由上游决定，不保证无限额度或 SLA。
- 健康持久化中匿名档只保存按 provider 计算的匿名指纹与冷却时间，不含任何 key。WebUI 的“测试匿名免 Key 档”会真实调用上游（`query="OpenAI"`、`count=3`），即使已有 key 也只测匿名档并记录到匿名指纹；缺少 key 的仅认证 provider 仍会显示鉴权失败/缺少 key。

**时间范围能力矩阵（v2.19.0）**

`time_range` 接受固定档 `day` / `week` / `month` / `year`（分别按 1 / 7 / 30 / 365 天），或自定义相对时长 `<数字><h|d|w|mo|y>`（h=1 小时、d=1 天、w=7 天、mo=30 天、y=365 天；不识别 `m`，值必须 >0）。查询操作符中显式的 `after:` / `before:` 日期边界优先于相对 `time_range`，边界仍按 UTC 处理。

只要存在有效时间窗口，每次实际尝试后成功结果顶层会附 `time_filter`：`time_range`、`window{after,before,kind,canonical}`、汇总的 `mode`（`exact` / `approximate` / `unsupported`，多个相关来源取最弱能力）、`supports`、`degraded`、`provider`、`access_mode`、`fields`、`notes` 与 `providers[{provider,access_mode,succeeded,level,supports,fields,notes}]`。`level=exact` 表示上游原生支持该边界；`approximate` 表示映射到较粗固定桶、换算日期范围或客户端后过滤；`unsupported` 表示该来源没有下发时间过滤（或无法映射）。`degraded=true` 表示至少一个相关来源不是精确过滤，调用方不应把近似结果当成严格时间过滤。没有有效时间窗口时省略 `time_filter`。各来源能力（以源码 `smart3w_time_capabilities.py` 为准）：

| 来源 / 访问档 | 固定档与绝对边界 | 自定义相对 / 单边边界 |
| --- | --- | --- |
| Exa 认证档 | 绝对边界用 `startPublishedDate` / `endPublishedDate`（UTC ISO，exact） | 由绝对边界表达；不支持的范围不下发并标记 unsupported/approximate |
| Exa 匿名档 | 公共 MCP 无日期参数，只能按结果的 `published_at` 客户端过滤（天精度，approximate；无日期或窗外结果会被丢弃） | 同上，approximate |
| Tavily | 固定档 `time_range` 或双绝对边界 `start_date` / `end_date`（UTC 日期，exact） | 映射到覆盖它的最小固定桶 approximate；无法映射 unsupported；单绝对边界只下发存在的日期字段 |
| Firecrawl | 固定档 `tbs=qdr:d/w/m/y` 或 `cdr` 绝对日期范围 exact | 自定义 ≤1 天近似 `qdr:d`，其余换算当前 UTC 日期范围 `cdr:1` approximate；无法映射 unsupported |
| 元宝 | 固定档 `Freshness=d1/d7/m1/y1` exact | 映射固定桶 approximate；单绝对边界/超长范围 unsupported |
| Brave | 固定档 `freshness=pd/pw/pm/py` exact | 自定义/绝对边界映射固定桶 approximate；单边界/超长 unsupported |
| 豆包 | 固定档 `TimeRange=OneDay/OneWeek/OneMonth/OneYear` exact；双绝对边界映射日期区间 exact | 相对范围映射 UTC 日期范围 approximate；仅 after 时以今天为上界构造（approximate），仅 before unsupported |
| DeepSeek | 显式日期边界用原查询 `after:` / `before:` 操作符 exact | 自定义相对只映射下界 `after:YYYY-MM-DD`（approximate，无上界） |
| AnySearch | 无时间过滤参数 unsupported | unsupported |
| SearXNG | 固定档映射 SearXNG `time_range`（`day/week/month/year`），全部标 approximate | 绝对/自定义映射固定桶 approximate，无法映射 unsupported |

**统一结果元数据（第二批）**：`smart3w_search` 的成功、失败、缓存命中、singleflight 共享与参数校验失败响应统一附带 `resultMeta{engineUsed,latencyMs,degraded,fallbackChain,failureReason,resultCount,quality{level,reasons},uncertainty{level,reasons}}`。它只从已有结果字段确定性派生，不发起额外请求、不改变排序或原始结果；`latencyMs` 为整次调用实测耗时（四舍五入毫秒），`quality` / `uncertainty` 的 `high` / `medium` / `low` 是保守启发式标注，不是统计置信度；失败或零结果标 `degraded=true`、质量 `low`、不确定性 `high`。
- **Provider 单次尝试超时（第二批）**：每次外部 provider 或 SearXNG 尝试默认最多 20 秒，可用 `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>` 单独配置（如 `SMART3W_PROVIDER_TIMEOUT_DEEPSEEK=8`、`SMART3W_PROVIDER_TIMEOUT_SEARXNG=12`），上限 120 秒，非法或非正值回退默认。生效截止时间取 `min(当前时间 + 单次超时, 外层共享总预算)`，限制请求与流式读取；单次尝试超时返回 `PROVIDER_TIMEOUT`（可重试）且不写入长冷却，外层总预算耗尽仍返回 `SEARCH_BUDGET_EXCEEDED` 且不重试。
- **域名多样性按 eTLD+1 计数（第二批）**：搜索结果的同域多样性限制按可注册域（如 `a.example.co.uk` 与 `b.example.co.uk` 同域、`x.github.io` 与 `y.github.io` 同 `github.io`）计数，减少多标签公共后缀被当作不同站点。内置常见公共后缀表，未收录后缀回退最后两标签；仅影响 `select_diverse` 计数，不改变权威分层、相关性或排序。
- **离线证据审计（第二批，非 MCP 工具）**：`smart3w_evidence_audit.audit_report(report_markdown, sources, evidence_ids=None)` 与 `scripts/evidence_audit.py` 以零 LLM、零网络、纯标准库核对 Markdown 报告中的 URL 引用、证据 ID `[E1]`/`[E1, E2]`、引号断言与数字断言，输出 `success`、`passRate`、`verifiedClaims`、`flaggedClaims`、`unknownUrls`、`unfetchedUrls`、`unknownEvidenceIds` 与逐条 `claims`。`passRate = verified / (verified + flagged)`，无断言时 fail-closed 为 `0.0`；未知证据 ID、未出现在来源集或正文为空的 URL、未带引用的断言会被标记。引号按空白折叠+大小写不敏感字面子串匹配，数字按完整 token 精确比较（`1,000` 与 `1000` 不同、`50` 不命中 `50%`），不支持语义蕴含；代码块、行内代码与纯数字脚注不参与断言。

**第三批借鉴增强（活动轨迹、provider 元数据与缓存全文检索）**

- **轻量搜索活动轨迹（只读）**：`smart3w_activity.py` 在进程内用有界缓冲记录搜索调用与引擎尝试，默认最多 256 条 / 128 KiB（`SMART3W_ACTIVITY_MAX_ENTRIES` / `SMART3W_ACTIVITY_MAX_BYTES` 可调），包含状态、耗时、结果数、阶段、错误码/分类、provider 与缓存标记；查询仅保留脱敏后的 ≤80 字符预览（短查询可能完整显示），不保存结果正文、片段、异常原文或密钥。快照按当前 owner 过滤（recent/totals/storedCount/droppedCount 仅统计该 owner），WebUI 与 doctor 不展示其他 token 的查询摘要。`totals.byStatus.cached` 是叠加维度：缓存命中的记录 `status` 仍为 `ok` 或 `empty`，同时计入 `cached`，不是互斥分类。WebUI 新增“搜索活动轨迹”只读面板（最近 20 条与统计），`smart3w_doctor` 的 JSON 增加 `activity` 摘要（最近 5 条）。设置 `SMART3W_ACTIVITY_LOG` 可额外追加脱敏 JSONL 并按大小轮转为 `.N.gz`，写入或轮转失败静默、不影响搜索。
- **provider 元数据单一来源**：新增 `smart3w_provider_meta.py`（冻结的 `ProviderMeta` 与 `PROVIDER_METAS`），统一 9 个搜索来源的展示字段（label/description/docs_url/accent/monogram）、匿名免 Key 标记、访问档、时间能力、单/多 key 环境变量名与显式启用标记；provider 配置、搜索 provider、健康分类、时间能力、官方用量查询与 WebUI 均从该处派生，保留原有导出与行为兼容。
- **已抓正文全文检索（第 11 个 MCP 工具）**：新增 `smart3w_fulltext.py` 与 `smart3w_cache_search(query, limit=5, max_snippet_chars=300)`（`query` 非空且 ≤500 字符并含可检索词，`limit` 1-20，`max_snippet_chars` 80-2000）。只读检索已启用持久抓取缓存（`SMART3W_FETCH_CACHE_FILE`）中 `success=true`、未过期且非原始 HTML 的正文，采用 BM25（k1=1.5、b=0.75）、NFKC+casefold 与 CJK unigram+bigram 分词，优先匹配全部查询词，无命中时回退任一词匹配。返回 `results[{url,title?,snippet,score,matched_terms,age_seconds,content_length,format?,stored_at}]`、`result_count`、`cache_entries`、`searched_entries`、`engine="cache-bm25"` 与 `cached_only=true`，不返回完整正文；不联网、不写缓存，未启用或不可读返回 `CACHE_UNAVAILABLE`，锁忙返回 `CACHE_BUSY`；不检索仅存在进程内、未落盘的抓取缓存。

**多源融合（v2.19.0）**

- `provider="multi"`（别名 `fusion`）并发查询多个来源，也可用 `balanced` / `deep` 直接指定模式（`fusion_mode` 仍可改为 `balanced` / `deep`）。`balanced` 最多取优先级链前 3 个可用来源，`deep` 最多 6 个；路由词不会成为来源，未知/停用/缺少可用档的来源被跳过。给定时间窗口且未指定 `engines` / `categories` 时，先按时间能力把优先级链稳定排序再取前 N 个（Exa 匿名档按 approximate 排序）。已配置 key 的双档来源走认证档，无 key 的双档来源自动走匿名档；顶层 `time_filter.access_mode` 为 `mixed` 时表示结果来自多个访问档。
- 所有来源共享一个墙钟预算，默认 30 秒，可在 WebUI 运行期设置 `fusion_search_budget_seconds`（2-120 秒，无对应环境变量）。超时来源列入 `fusion.timed_out`，不会等待后台线程结束；超过预算时用已返回来源的结果继续融合。融合等待预算同时作为各来源的 HTTP 截止时间（与外层搜索总预算取更早者），限制每次请求及流式响应读取，到点抛 `SEARCH_BUDGET_EXCEEDED` 且不重试，避免等待超时后后台请求仍持续占用额度。单来源失败记入 `provider_failures` 与 `fusion.failed`，不影响其它来源。
- 结果按规范化 URL（小写 scheme/host、去默认端口、fragment、userinfo、尾斜线、追踪参数，排序 query）合并。`run_fusion` 独立 API 默认最多保留 `count*2` 个唯一 URL；`smart3w_search` 融合会传入覆盖全部来源预期行数的上限（`count + 每次来源请求上限 * 来源数`），避免在 `query` 过滤或重排前就截掉可能命中的候选项，最终仍统一重排/去重并截取 `count` 条（查询过滤后可能更少）。每条结果带 `provider`（主来源）、`engine`、`providers`、`seenIn`（贡献来源按字母排序）、`agreement_count`、`confidence`（≥3 来源为 `high`，=2 为 `medium`，=1 为 `low`）与 `uncertain`（`confidence=="low"`）；`title`/`snippet`/`summary`/`content` 会从贡献行中选取信息更丰富的文本（去多余空白后的有效长度需达到当前的 1.25 倍且至少多 4 字符才替换，相近时保持主来源，字段有长度上限），`published_at` 取首个非空；其余空字段从其它贡献行按来源顺序补齐。
- 顶层 `provider` / `engine` 均为 `fusion`，`providers_tried` / `providers_succeeded`、`fusion{mode,provider_limit,budget_seconds,elapsed_ms,succeeded,failed,timed_out,low_confidence,result_count}` 描述本次融合；`fallback_used=false`。`fusion.low_confidence=true` 当且仅当成功来源少于 2 个或没有任何结果被至少 2 个来源共同命中；此时 MCP 搜索不把结果写入搜索缓存（仍可能正常返回并标记 `uncertain`）。多个来源都失败时返回错误，不返回半成品 `success=true`。

- **尝试级超时与冷却**：多源并发与串行回退中每个来源的每次尝试同样受 `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>` 与共享墙钟预算的较早截止约束，流式读取不越过截止时间；单次超时记 `PROVIDER_TIMEOUT` 且不写长冷却，外层预算耗尽仍为 `SEARCH_BUDGET_EXCEEDED` 且不重试。

**不可信网页内容边界（v2.19.0）**

通过 MCP 返回工具结果时，`smart3w_mcp_boundary.py` 会把网页来源的不可信文本字段（`title` / `snippet` / `summary` / `content` / `abstract` / `excerpt` / `fulltext`，以及 `extract.data` 中的字符串值）包裹为 `<untrusted-web-content source="...">...</untrusted-web-content>`；来源优先取 `effective_url` / `final_url` 等实际 URL。正文里伪造的同名边界标签会被中和，已有干净包裹保持幂等。直接调用 Python 内部函数与缓存内保存的是原始内容，只有经 MCP 工具输出时才包裹。该边界只用于提醒模型把网页文本当作数据、降低提示注入风险，并不是权限、沙箱或访问控制，也不能替代出站策略与人工核验。

- `smart3w_search` 支持查询操作符 `site:`、`-site:`、`lang:`、`after:`、`before:`、`"phrase"` 与 `-term`；结果统一输出 `rerank_score`（0-3）、`authority`、`summary`、`published_at`、`site_name`、`provider`，并按相关性、域名权威、时效性与引擎共识重排；同时做近重复合并与同域来源多样性限制。DeepSeek/Tavily 结果额外带 `provider_score`、`provider_signal`（0-1）和 `quality`（high/medium/low）；本地重排权重不变，`provider_signal` 仅作为同分 tiebreaker。`authority=-1`（未知）视为未知并回退域名规则；合法值 0 保留。
- `smart3w_search(include_raw=false)` 的 SearXNG 结果新增 `category`、`engine`、`engine_positions`（引擎→原始位置映射；合并取最早位置）与 `extra`。`extra` 只收白名单字段中的非空标量或标量列表：`author` / `source` 对所有分类通用；`images` 含 `img_src` / `thumbnail_src` / `resolution` / `img_format`；`science` 含 `doi` / `pdf_url` / `html_url` / `journal` / `publisher` / `authors` / `date_of_publication` / `issn` / `isbn`；`it` 含 `package_name` / `homepage` / `source_code_url` / `license_name` / `license_url` / `maintainer` / `tags` / `popularity`。未列入白名单、空值及嵌套对象不透传。原始发布时间可解析时返回 `published_at` / `published_at_source`；无法解析时保留原始字符串 `published_raw`。
- SearXNG 成功响应的顶层新增 `pages_fetched`（实际请求页数）与 `has_more`（是否可能还有更多；无总数时按截断、翻页受阻或末页满页保守判断）；实例提供合法的 `number_of_results` 时附 `total_results`（上游估算值）。仅 `answers` / `infoboxes` 非空而 `results` 为空的直接答案响应也视为成功。`include_raw=true` 时每条 SearXNG 结果额外附带 `raw`（对应上游原始对象，重复 URL 保留首个；默认 `false`，会增大响应与缓存，外部 provider 不透传）。
- `smart3w_search` 的 `response_mode`（`compact` 默认 / `full` / `debug`）与 `max_total_chars`（200-1000000，默认 20000，仅 compact 加总预算）：`compact` 每条只保留非空的 `title`、`url`、`site_name`、`published_at`、`provider`、≤300 字的 `snippet`、`rerank_score` 与 `duplicates`，并统一标记 `trust="untrusted"`；只有 `index < read_top` 的命中条目附带原正文 `content`（仍受 `content_max_chars` 限制），其余条目不含 `content` 空串或正文。顶层保留 `success`/`query`/`provider`/`provider_requested`/`providers_succeeded`/`result_count`/`results`/`cached`/`cache_age_seconds`/`low_confidence`/`truncated`/`has_more`/`response_mode`，错误时附 `error`/`error_code`；预算不足按排名丢弃尾部整条，绝不静默截断。`full` 与 `debug` 保留原有结果字段并附显式 `trust`（不再把边界标签塞进 title/snippet 数据字段），当前两者共享旧版诊断字段以保持 `full` 向后兼容。投影在缓存、singleflight 与正文补全之后进行，`response_mode`/`max_total_chars` 不进入缓存键或单飞键。
- `smart3w_search` 的 `count`（1-100，省略取 WebUI 运行设置 `search_count`，出厂默认 10）、`read_top`（0-5，省略取运行设置 `read_top`，出厂默认 0）与 `content_max_chars`（0-200000，默认 5000）：若 provider 已返回正文（`need_content=true` 时），直接按预算截断复用并计入 `read_reused`，否则并行抓取前 N 条，返回每条 `content` / `content_truncated` / `content_total_length` / `effective_url` / `read_error` / `read_error_code`，顶层返回 `read_top` / `read_succeeded` / `read_failed` / `read_reused`。每条即读抓取的单页墙钟预算省略时取运行设置 `read_top_timeout`（出厂 8 秒，范围 1-60），超时只记入该条 `read_error`。来源声明发布时间时附带 `published_at` / `published_at_source`。
- `smart3w_fetch` 会按 Content-Type、URL 扩展名和文件头自动识别 PDF / DOCX / XLSX / PPTX，并解析为 Markdown；成功结果增加 `format` / `pages` / `sheets` / `slides` / `paragraphs` / `tables` / `chars` / `document`。旧版 `.doc/.xls/.ppt` 会明确报错。DOCX 额外解析标准 OOXML 的关系、样式、编号、页眉页脚、批注与脚注/尾注：外部/内部超链接保留为 Markdown 链接（文字不重复），列表输出 `-`/`1.` 与嵌套缩进，代码样式段落输出独立围栏代码块，多节页眉页脚去重，批注/脚注/尾注以 `[^commentN]`/`[^fnN]`/`[^enN]` 标记并附定义，水平合并单元格只保留一次文本、垂直续行标 `↑`；`document` 元数据增加 `headings` / `hyperlinks` / `lists` / `code_blocks` / `headers` / `footers` / `comments` / `footnotes` / `endnotes` / `merged_cells` / `sections`。PDF 在环境提供 tesseract 且启用 OCR 时，对低文字/扫描页渲染后识别并把文本按页序合并（已有文本优先，单页失败/超时不阻断其他页，`document` 记录 `ocr_available` / `ocr_attempted` / `ocr_pages` / `ocr_failed` / `ocr_skipped` / `ocr_empty` / `ocr_errors`）；未安装或未配置 tesseract 时保持原文本提取行为，纯扫描件仍返回需要 OCR 的明确错误。页面显式声明发布时间时，成功结果增加 `published_at` / `published_at_source`（来源：JSON-LD、`article:published_time`、`meta[name=date]`、`time[datetime]` 等）；无声明时省略，不猜测。
- `smart3w_map` 支持 `limit` / `search` / `include_sitemap` / `include_homepage` / `same_domain` / `path_include` / `path_exclude`；返回 `urls: [{url, source}]` 与各来源计数。
- `smart3w_map` 的 `success` 固定为「至少发现 1 个 URL」：`count > 0` 才是 true；只有 `success=true` 且所有来源无错误、未截断时 `complete=true`；有结果但部分来源失败或结果被截断时 `partial=true`、`complete=false`；一个 URL 都没发现时 `success=false`、`complete=false`、`error_code=MAP_FAILED`。错误来源分别放在 `sitemap_errors` / `homepage_error` / `search_error`。
- `smart3w_crawl` 递归模式使用 `seed_url`、`max_depth`（1-5，省略取 WebUI 运行默认 `crawl_max_depth`，出厂 1）、`max_pages`（1-500，省略取 `crawl_max_pages`，出厂 20）、`same_domain` 与路径过滤；只传显式 URL 列表且未显式传 `max_depth>0` 时仍按批量抓取处理（运行期默认只影响 `seed_url` 递归或显式递归请求）；`run_async=true` 返回 `job_id`，用 `smart3w_job(job_id)` 查询、`smart3w_job(job_id, cancel=true)` 取消。后台任务只保存在当前 MCP 进程内，重启后丢失。
- `smart3w_extract` 接受 1-20 个 URL 与非空 `schema`，`mode=css|xpath`；schema 值可为选择器字符串或 `{selector|css|xpath, attr, all}` 对象，返回 `data` 与 `missing`。
- `smart3w_scholar(action="search|work|citations|references|fulltext", query="", identifier="", source="auto|openalex|crossref|arxiv|europepmc", count=10, page=1, year_from=0, year_to=0, open_access_only=false, sort="relevance|cited|newest", include_abstract=true, fetch_mode="smart", timeout=20, max_chars=20000, content_query="", max_tokens=0)`：不改变 `smart3w_search` 的默认搜索链。`search` 用 `query`，`count` 1-25、`page` 最大 50；其余 action 用 `identifier`（DOI、OpenAlex Work ID、arXiv ID、PMID 或 PMCID）。`source=auto` 的搜索按主题路由多源（生物医学词优先 Europe PMC + OpenAlex，可加 Crossref；arXiv/中文主题加 arXiv；`open_access_only=true` 用 Europe PMC/OpenAlex 的开放获取筛选），并发结果按 arXiv ID、DOI、标题±1 年与相似标题（≥0.92）合并，用加权 RRF（k=60；OpenAlex 1.0 / Europe PMC 0.9 / arXiv 0.85 / Crossref 0.8）排序，每条可带 `sources`、`source_ranks`、`rrf_score`；`coverage{queried,failed,skipped,cached}` 报告各来源实际参与情况，部分来源失败时成功结果保留 `source_failures`。多源搜索使用进程内 TTL 300 秒 / 最多 256 条的缓存，并在源失败冷却期内跳过该源（显式单源不受冷却跳过影响）。`work` 的 `auto` 按标识符路由（DOI→OpenAlex 失败回退 Crossref；arXiv ID→arXiv；PMID/PMCID→Europe PMC）；`fulltext` 的 `auto` 按标识符选择 arXiv / Europe PMC / OpenAlex，不会自动尝试付费出版社落地页。`citations` / `references` 仅 OpenAlex；Crossref 不支持 `open_access_only`，只支持搜索、DOI 作品和显式全文。`timeout` 1-120 秒且作用于每个元数据/全文请求，不是整次调用总预算。结果统一给出 `success`、`action`、`source`，以及 `paper` 或 `results`、`total_results`（单源取上游总数，多源为各成功来源上游总数之和，可能包含重复论文）、`has_more`；作品元数据白名单只保留标题、DOI/ID、作者、年份/日期、来源、开放获取位置、被引/参考文献计数与可选摘要（最长 4000 字符）。`fulltext` 在 `auto`/OpenAlex 下只尝试开放获取位置（最多 3 个候选：Europe PMC 的 `fulltext_xml_url` 优先，其后为 landing/PDF/OA URL；arXiv 为 landing/PDF），不把普通付费出版社落地页当成开放全文；仅显式 `source=crossref` 时才尝试 Crossref 记录的出版社 PDF/落地页，不保证可读；Europe PMC JATS XML 会清洗为纯文本（去除 ref-list/back 等引用与声明节点，保留 front 元数据）。抓取由 `smart3w_fetch` 完成并复用 SSRF/robots/限速/缓存策略，成功后附 `paper`、`fulltext_url`、`fulltext_kind`、`attempts` 及正文/压缩字段，支持 `max_chars`（0 不限，最高 200000）、`content_query`、`max_tokens`。`NO_OPEN_ACCESS` 表示没有全文候选，`FULLTEXT_FETCH_FAILED` 表示候选全部抓取失败，`SCHOLAR_PROVIDER_ERROR` 表示元数据来源失败；错误只透传脱敏类别、状态与上游错误码，不回显 API key 或原始错误体。`SMART3W_OPENALEX_API_KEY`（或 `OPENALEX_API_KEY`）可选。
- `smart3w_fetch` 的 `timeout`（1-120 秒）省略时取 WebUI 运行设置 `fetch_timeout`（出厂 30 秒），单次抓取整体墙钟仍受 `max_fetch_seconds`（省略时取运行设置，出厂 110 秒）约束。`smart3w_fetch` 支持 `query`（只保留最相关段落，返回 `filter` 统计与 `original_length`）、`max_tokens`（按 4 字符≈1 token 估算上下文预算）、`max_age_seconds`（-1 跟随全局 TTL；0 跳过缓存新鲜命中，仍会携带已有 ETag / Last-Modified 发条件请求，304 时复用正文；>0 限制缓存年龄；命中时返回 `cached` / `cache_age` / `cache_source`，304 复用另带 `revalidated=true`，并发等待同 URL 飞行请求另带 `coalesced=true`）。
- `smart3w_interact` 接受 `url` 与声明式 `actions` 数组（goto/click/click_text/fill/press/select/check/uncheck/wait/wait_for_load/scroll，最多 50 个）；每个动作支持 `wait_ms`；`profile` 保存登录状态，`cookies` 注入初始 Cookie，`return_cookies=true` 返回最终 Cookie；所有浏览器请求逐跳通过 SSRF/主机白名单，`goto` 会做策略预检，`respect_robots` 检查起始 URL。浏览器不可用时返回 `BROWSER_UNAVAILABLE`。

### MCP 客户端配置

> 下文的 `example.com` 只是占位符，请替换为你自己的部署域名。

通用 MCP 客户端（Streamable HTTP）：

```json
{
  "mcpServers": {
    "smart3w": {
      "type": "streamable-http",
      "url": "https://smart3w.example.com:59826/mcp"
    }
  }
}
```

通过 DeepSeek Harness（DSH）的 `cordis.patch.yml` 注册时，`@deepseek-ai/dsh-mcp-client` 可直接写 `serverName` + `url`，无需额外 `transport`（适配器按 URL 采用 streamable HTTP；如旧版本要求，也可显式加 `transport: streamable-http`）：

```yaml
- insert:
    - id: mcp-smart3w
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: smart3w
        url: https://smart3w.example.com:59826/mcp
        toolCallTimeoutMs: 120000
```

> 修改 profile 后需重启 DSH 或新开会话使其加载服务；`/mcp` 需要 Bearer token 时，还要在 DSH 的 MCP 配置中为该服务设置 `Authorization: Bearer <token>` 请求头（凭据只放 profile/环境变量，不写进仓库）。

### 搜索 API 控制台（WebUI）

HTTP 模式（`streamable-http`）内置浏览器控制台，地址 `http://<host>:<port>/ui`（或 `/ui/`；访问根地址 `http://<host>:<port>/` 会以 307 跳转到 `/ui`；`/ui` 与 `/ui/` 都直接返回同一登录/控制台页面，不做斜杠重定向；stdio 模式不提供 WebUI）。页面与 `/mcp` 共享同一份运行时配置；管理搜索 provider、SearXNG 主实例地址与运行期设置，将各来源的官方剩余额度、本地免费额度测算与不可查说明合并到同一个“搜索剩余额度”面板并逐卡标注数据来源（本地账本只是测算，不是官方实时余额），不会修改环境变量里已有的密钥。

- **登录与会话**：浏览器打开 `/ui` 或 `/ui/`，输入现有的 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` / `SMART3W_ADMIN_TOKEN` / `SMART3W_ADMIN_TOKENS` 之一即可登录。登录成功后使用内存会话 Cookie（`Path=/ui`、`HttpOnly`、`SameSite=Strict`，HTTPS 请求带 `Secure`），密钥不会通过 Cookie 或 URL 传递。重启服务会清空登录会话，但磁盘上的 provider 配置保留。管理 API 也接受 `Authorization: Bearer <token>`；写请求需要页面的 `X-Smart3W-UI: 1` 请求头，这是页面自动发送的 CSRF 防护，正常浏览器操作无需手动设置。
- **控制台角色（管理员 / 只读）**：只有管理员 token 可修改全局配置、增删密钥、保存 SearXNG 地址、运行连通性/匿名测试、查询官方用量或保存/清除运行期设置；非管理员 token 仍可登录并查看配置、指标与本地测算，页面显示只读提示并禁用写控件，后端对写接口返回 403 `FORBIDDEN`。管理员判定优先级：显式 `SMART3W_ADMIN_TOKEN` / `SMART3W_ADMIN_TOKENS`（可不在 MCP token 列表中）> `SMART3W_AUTH_TOKEN`（若已设置且在 token 列表中）> 仅配置单个 token 时该 token 自动为管理员；配置多个 token 但未指定管理员时默认全部只读（fail-closed）。仅本机开发的 `SMART3W_ALLOW_INSECURE=1` 无 token 模式视为管理员。`SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` 中的非管理员 token 仍可正常调用 `/mcp`。
- **调整调用顺序**：拖动卡片或用上移/下移按钮重排全部 9 个来源（SearXNG、DeepSeek、Tavily、Brave、Exa、Firecrawl、元宝、豆包、AnySearch）；顺序保存在配置中，不只是页面本地状态。
- **SearXNG 地址**：在 SearXNG 卡片编辑主实例地址（仅 `http://` / `https://`，拒绝 userinfo、query/fragment 与非法端口；保存时去掉首尾空白和尾部 `/`）。保存会写入配置并在下一次搜索、连通性测试与 `doctor --check-search` 生效；“恢复跟随环境变量”只清除 WebUI 覆盖。优先级：调用方显式传入的实例地址 > WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认占位地址。备用实例 `SEARXNG_INSTANCES` 仍由环境变量提供，WebUI 暂不管理。**SSRF 防护**：保存阶段只做形状校验；实际搜索/连通性测试/`doctor --check-search` 的每一次请求（含每一跳重定向）都会解析并校验目标地址，默认拒绝私网、回环、链路本地（含云元数据 `169.254.169.254`）等保留地址，直连时固定本轮解析出的 IP 防止 DNS 重绑定。确需访问内网可信 SearXNG 时显式设置 `SMART3W_ALLOW_PRIVATE_SEARXNG=1`（仅放行 SearXNG 目标，不放开抓取/其他搜索的私网拦截；`SMART3W_ALLOW_PRIVATE_IPS=1` 也会放行）。
- **启停与免费声明**：每个卡片可启用/停用；可把任一来源标记为“免费”。标记由用户自行声明，Smart3W 不探测套餐、价格或剩余额度，也不验证上游免费资格。
- **默认策略（单源 / 多源可选）**：可选“跟随环境变量”（不保存覆盖，仍读取 `SMART3W_SEARCH_PROVIDER`）或单源策略 `free` 免费优先、`priority` 按卡片顺序、`auto` 自动按查询特征、仅优先单个 provider；也可将默认搜索设为显式多源融合：`multi`（均衡，最多 3 个来源）或 `deep`（深度，最多 6 个来源）。选择多源后，MCP 调用未显式传 `provider` 时默认并发融合；`fusion_mode` 仍可在 `balanced` / `deep` 间覆盖档位。多源按优先级链选择来源，已启用且配置了 API Key 的来源会使用认证档并可能消耗额度；想免费优先请选择单源 `free`，或显式传 `provider="free"`。默认不保存覆盖时仍跟随 `SMART3W_SEARCH_PROVIDER`，**变量也未设置时缺省为 `multi`（balanced）**。MCP 调用显式传 `provider` 时始终以该参数为准（即使 WebUI 默认为多源，也可显式传 `provider="searxng"` 等走单源）；`provider` 留空时优先使用 WebUI 保存的默认策略，其次才是环境变量与 `multi`。单源与多源切换会改变路由签名，避免命中旧搜索缓存。
  - `priority`：严格选卡片顺序中第一个已启用且配置完整的来源；停用或既无 key 又无匿名档的来源直接被跳过（不算运行中回退）。首个可用来源请求失败后落到下一个来源，才返回 `fallback_used=true`。
  - `free`：先试免费清单（WebUI 保存值优先于 `SMART3W_SEARCH_FREE_PROVIDERS`；保存空清单表示没有声明免费来源），随后自动追加全部匿名免 Key 来源（Tavily、Exa、Firecrawl、AnySearch，即使有 key 也只用匿名档），再按单次 `fallback` / `SMART3W_SEARCH_FALLBACKS` 与卡片顺序补齐其余已启用且配置完整的来源，全程去重。存在有效时间窗口时，声明免费清单与匿名免 Key 档按各自的匿名/认证时间能力稳定排序。`fallback_used` 只在落到声明免费清单之外且不属于匿名免 Key 档的来源时为 `true`。
  - `auto` 按查询特征选择，不保证免费优先；实际使用的来源不是本次动态链首时返回 `fallback_used=true`，直接命中链首为 `false`。
- **密钥管理**：环境变量中的 API key 只读并排在前面；通过页面保存的 key 按 provider 追加到其后并自动去重，不替换环境变量配置。页面只返回掩码指纹，不回显明文；页面只能移除自己保存的 key，不能删除环境变量中的 key。卡片会显示来源是否支持匿名免 Key 档；每张卡片除认证连通性测试外还有“测试匿名免 Key 档”，即使已保存 key 也只发起匿名请求，匿名档与真实 key 的健康/冷却独立记录。修改启停、顺序、免费清单、策略、SearXNG 地址、运行期设置或增删 key 后，下一次 MCP 搜索即读取新配置并隔离旧路由缓存；运行期设置按实际影响生效，无需重启。
- **连通性测试**：卡片上的“测试连通性”或单把密钥的“测试此密钥”会真实发起一次小规模查询（`query="OpenAI"`、`count=3`、不取正文），可能消耗免费额度或付费额度，并受上游健康冷却/重试规则影响。测试绕过已有冷却直接针对所选密钥（未指定时优先未冷却的 key）发起一次调用，成功/失败会记入该密钥的健康状态，但不会自动轮换到其他 key。结果返回时延、结果数和脱敏错误类别；缺少 key、配额不足、鉴权失败等都会直接显示。
- **运行期设置（保存即生效）**：同一页面可编辑 14 项运行参数，按“搜索”“搜索与缓存”“抓取与超时”分组，显示生效值、覆盖状态、来源、单位与允许范围。参数必须是 JSON 整数且落在范围内，布尔、浮点、字符串、越界值或未知键会使整次保存被拒绝且不写盘。`search_count` 默认 10（1-100）、`read_top` 默认 0（0-5）、`read_top_timeout` 默认 8 秒（1-60）、`search_cache_ttl` 默认 300 秒（0-604800）、`search_recent_cache_ttl` 默认 60 秒（0-604800）、`cache_ttl` 默认 300 秒（0-604800）、`cache_max_entries` 默认 64（1-4096）、`fetch_timeout` 默认 30 秒（1-120）、`max_fetch_seconds` 默认 110 秒（10-600）、`request_budget_seconds` 默认 110 秒（10-600）、`max_crawl_seconds` 默认 110 秒（10-600）、`crawl_max_depth` 默认 1（1-5）、`crawl_max_pages` 默认 20（1-500）、`fusion_search_budget_seconds` 默认 30 秒（2-120，无对应环境变量，用于多源融合共享墙钟预算）。省略工具参数时取运行设置：WebUI 保存的覆盖值优先于对应环境变量（若绑定）与出厂默认；`search_cache_ttl` 未单独覆盖且未设置 `SMART3W_SEARCH_CACHE_TTL` 时，继承生效的抓取 `cache_ttl`（包括 WebUI 保存的 `cache_ttl`）。保存覆盖或清除全部覆盖后，下一次 MCP 调用即按新值生效：搜索缓存键包含路由签名与相关生效运行参数的摘要，旧条目不会再命中；抓取默认 TTL 在每次读取时按当前值判定；仅 `cache_max_entries` 变化时清空内存中的搜索/抓取缓存，并按新容量裁剪持久抓取缓存（保留仍符合容量与保留期的条目），不会因无关设置或仅调整 TTL 而整库清空；调用方显式参数（`count`、`read_top`、`timeout`、`max_depth`/`max_pages` 等）仍优先。显式 URL 列表不会因 `crawl_max_depth` 默认值被当作递归；递归默认只用于 `seed_url` 或显式递归请求。搜索/结果缓存 TTL 为 `0` 表示不写入缓存；抓取 `cache_ttl=0` 使默认新鲜度判定（`max_age_seconds=-1`）不复用旧条目，显式 `max_age_seconds>0` 仍按调用方给定的新鲜度判定。运行设置与 provider 配置保存于同一 `provider_config.json`，无需新增 Compose 环境变量；仍按单进程/单 worker 使用。
- **搜索剩余额度（统一面板）**：WebUI 把官方实际用量与本地免费额度测算合并为每个来源至多一张卡片，统一显示剩余额度，并用徽标区分数据来源：绿色「实际 · 官方查询」或「实际 · 部分可查」表示服务商只读接口的返回，黄色「测算 · 本地估算」表示本地账本推算，灰色/红色表示无实时值、未配置或查询失败。官方查询默认不自动发起；点击面板的“刷新额度”会先读取 `/api/state` 更新本地账本与测算值，再调用管理接口 `POST /api/provider-usage/query`（与其它管理 API 一样需要登录与 `X-Smart3W-UI: 1`，只读，不写配置或健康状态、不发起搜索、不消耗搜索额度）。只要官方接口返回了实际数值，该来源就显示实际卡（剩余/上限/已用、查询时间）；接口不可查询、未配置、个人/普通搜索 Key 无权限或查询失败时，已被本地账本覆盖的来源显示测算卡，其余来源显示不可用或错误说明，不把测算冒充官方值，也不因刷新失败丢弃上一次已取得的实际值。官方接口只返回部分 key 成功时保留 `partial`，卡片显示「实际 · 部分可查」且不合并数值，逐 key 展示掩码指纹与状态；接口详情默认折叠，不返回明文 key 或上游响应正文。Tavily、Firecrawl、DeepSeek 的接口、单位与限制如下：Tavily 调用官方只读 `GET https://api.tavily.com/usage` 显示当前 key/套餐用量与上限；Firecrawl 调用 `GET https://api.firecrawl.dev/v2/team/credit-usage`，展示团队账户 credits（可能与抓取等功能共享，不等同于纯免费搜索次数）；DeepSeek 调用 `GET https://api.deepseek.com/user/balance`，展示账户余额/赠金（按币种），不是每月免费搜索次数。Brave 与 Exa 的官方用量接口需要额外 Admin/Team Management 凭据，普通搜索 Key 不满足时显示不可用或查询失败并附控制台链接；SearXNG 无官方额度接口。腾讯元宝（需腾讯云 TC3 SecretId/SecretKey）、豆包与 AnySearch 没有可用普通搜索 Key 查询的实时额度接口：本地账本覆盖的这三个来源显示测算卡及不可查询说明，不显示伪造的官方余额。官方查询全部 key 失败时标为 `error`；多 key 仅在全部成功且单位一致时汇总顶层数值，不跨币种或跨单位相加，不可查询或缺少 key 时不伪造余额。
- **本地免费额度估算（测算值，非官方余额）**：本地账本文件为 `provider_usage_ledger.json`，位于 provider 配置同一目录（Docker 默认 `/data/jobs/provider_usage_ledger.json`，随现有 `/data/jobs` 挂载持久化，无需新增 Compose 变量或环境变量）。固定三个额度桶：腾讯元宝搜索每自然月 2,000 次（北京时间每月 1 日 00:00 重置）；豆包搜索与豆包搜索 Fetch 共享每月 500 次（北京时间每月 1 日 00:00 重置），本服务当前只接入豆包搜索，故只记录经由它发起的调用，无法观测豆包 Fetch 或其他客户端的消耗；AnySearch 每天 2,000 次（UTC 00:00，即北京时间 08:00 重置），匿名档与所有认证 key 共用同一桶。仅在上游返回可解析的成功响应时记 1 次（结果为空也计），无论来自 MCP 工具还是 WebUI 真实连通性测试；鉴权/配额/限流/网络/响应结构错误、参数拒绝、缓存命中、读取页面或刷新状态均不计。账本以进程内线程锁加跨进程排他文件锁串行读改写，并以临时文件、文件与父目录 fsync 和原子替换写入；共享同一账本文件的多个进程（含多 worker、共享卷容器）不会因并发写入丢失计数。损坏或无写权限时面板显示未知/错误且不覆盖损坏文件，搜索仍可继续。估算仅统计通过该账本文件记录的调用，不包含共享同一账号的其他应用、豆包 Fetch 或上游已计费但客户端判定失败的调用，可能与真实剩余不同；它不是服务商官方余额，也不替代各控制台用量，估算剩余仅供参考。
- **持久化与保护**：Docker 镜像默认将配置保存到 `/data/jobs/provider_config.json`；容器挂载 `./smart3w_data:/data/jobs` 后即持久化，**Compose 不需要再显式设置路径变量**。排序、策略、免费清单、密钥、SearXNG 地址与运行期参数覆盖保存在同一份配置中。其他运行方式或需覆盖路径时：`SMART3W_PROVIDER_CONFIG_FILE` 优先，否则若设置了 `SMART3W_JOB_STATE` 则为同目录的 `provider_config.json`，否则为 `SMART3W_HOME`（默认 `~/.smart3w`）下的 `provider_config.json`。写入采用校验后的原子替换；POSIX 下文件权限为 `0600`。文件包含 WebUI 保存的**明文 API key**，请按密钥保护、备份，切勿提交到 Git 或发给他人。配置写入只在当前进程内加锁，按默认单进程（单 worker）运行；多 worker 或跨进程共享配置不受支持。

---

## 命令详解

### search - 网页搜索

```bash
./scripts/fetch.sh search "OpenClaw AI" 5
```

返回 JSON 格式结果（标题、URL、摘要、评分、引擎、位置）。SearXNG 结果还带 `category`、主引擎 `engine`、`engine_positions` 与白名单字段集合 `extra`；顶层带 `pages_fetched` / `has_more`，上游提供 `number_of_results` 时附 `total_results`。当 SearXNG 返回扩展元数据时，还会透传 `answers` / `corrections` / `suggestions` / `infoboxes`；只有直接答案而没有 results 的响应同样成功。字段白名单与 `include_raw` 语义同 MCP 的 `smart3w_search`。支持：

- `--language zh-CN|en-US|...`：语言（留空表示不指定）
- `--time-range day|week|month|year`：时间范围
- `--categories general,news,images`：搜索分类
- `--safesearch 0|1|2`：安全搜索（0=关闭 1=中等 2=严格）
- `--engines google,bing`：指定引擎
- `--include-raw`：为每条 SearXNG 结果附带上游原始 `raw` 对象（默认关闭；增大输出与缓存）

多实例容灾：主实例（调用方显式地址 > WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认地址）失败时，会自动按 `SEARXNG_INSTANCES`（逗号分隔）中的备用实例依次兜底。

当请求的 `count` 超过单页结果数时，会自动请求 `pageno` 后续页（最多 10 页），直到够数或没有新增结果。

CLI 的 `search` 在 `success=false`（参数错误、无可用实例等）时返回非零退出码，便于脚本判断。

---

### get - HTTP 抓取（轻量）

**策略**：Python HTTP（逐跳 SSRF/robots；失败回退 curl）

```bash
./scripts/fetch.sh get "https://example.com" ./output.md
```

适用场景：普通静态网页、博客、文档，优先追求速度和轻量依赖。

---

### smart - 智能抓取

**自动降级策略**：Python HTTP → curl → scrapling fetch → scrapling stealthy

```bash
./scripts/fetch.sh smart "https://example.com" ./output.md
```

适用场景：不确定站点类型时，优先使用该命令。

---

### fetch - 渲染型抓取

**仅使用策略**：内置 scrapling 包装器（DynamicFetcher + `--real-chrome`），抓取后复检最终 URL

适合需要比纯 curl 更强页面处理能力的页面。

```bash
./scripts/fetch.sh fetch "https://spa-app.com" ./output.md
```

---

### stealthy - 反爬抓取

**仅使用策略**：内置 scrapling 包装器（StealthyFetcher + `--real-chrome`），抓取后复检最终 URL

处理 Cloudflare 等反爬保护网站。

```bash
./scripts/fetch.sh stealthy "https://protected-site.com" ./output.html
```

---

### doctor - 环境自检

```bash
./scripts/fetch.sh doctor
./scripts/fetch.sh doctor --check-search
```

用于检查 `curl`、Python 解释器（`SMART3W_PYTHON`，默认 `python3`）、`scrapling`、Python 模块 `httpx` / `readability` / `bs4`，以及自动探测到的 Chrome 是否可用。

传入 `--check-search` 时，还会额外检查生效的主 SearXNG 实例（WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认地址）的连通性；该检查会发起真实网络请求。MCP `smart3w_doctor` 始终附带 `providers` 只读快照：每个外部 provider 是否配置、key 数量与逐 key 的健康状态（`ready` / `cooling`、类别、剩余冷却秒数、最近成功/失败时间与连续失败次数），不返回 key 明文，也不发起额外检索。

MCP `smart3w_doctor` 默认仍返回原有 JSON 结构；`check_search=true` 才会发起真实搜索连通性检查。`format="text"` 返回 `{success:true,format:"text",diagnostics:"..."}` 的脱敏文本诊断，包含版本/Python 平台、配置摘要、provider 启用与 key 是否配置（只显示变量名和数量，不显示明文）、冷却分类、缓存与额度账本只读摘要、Rust 状态；主目录/数据/配置路径替换为 `~`/`<data>`/`<config>`，敏感环境变量值与已配置 key 统一脱敏，不输出完整环境或原始配置，子观测失败只记录异常类型。`format` 仅接受 `json` 或 `text`，否则返回 `INVALID_ARGUMENT`。

---

### sitemap - Sitemap 解析

```bash
./scripts/fetch.sh sitemap "https://example.com/sitemap.xml" [最大条数] [--recursive]
```

支持 Sitemap Index 和 URL Set 两种格式；加 `--recursive` 会递归展开 Sitemap Index
（最多 2 层），MCP 工具对应参数为 `recursive=true`。

---

### scholar - 学术检索与开放全文

```bash
./scripts/fetch.sh scholar search "query" [--count N] [--year-from YYYY] [--year-to YYYY] [--open-access-only] [--sort relevance|cited|newest] [--no-abstract] [--source auto|openalex|crossref|arxiv|europepmc]
./scripts/fetch.sh scholar work|citations|references|fulltext "DOI/OpenAlexWorkID/arXivID/PMID/PMCID" [--source auto|openalex|crossref|arxiv|europepmc] [--max-chars N] [--content-query 词] [--max-tokens N] [--fetch-mode smart|get|fetch|stealthy]
```

CLI 与 MCP 工具 `smart3w_scholar` 参数一致，stdout 只输出 JSON。学术检索走独立的 OpenAlex / Crossref / arXiv / Europe PMC 元数据通道，不会替换或自动降级到通用网页搜索；开放全文阶段复用普通抓取的 SSRF/robots/限速/缓存策略，`auto` 只选择开放获取候选，显式 `source=crossref` 时才会尝试出版社 PDF/落地页（不保证开放或可读）。`source=auto` 的搜索按主题选择多源并用加权 RRF 合并去重，`coverage` 报告 queried/failed/skipped/cached，源失败冷却期内跳过该源；`work` / `fulltext` 的 `auto` 按标识符路由（DOI、OpenAlex Work ID、arXiv ID、PMID、PMCID）。指定 `source=crossref` 时只支持检索、DOI 作品和显式全文，不能做引用/参考文献或开放获取筛选；arXiv 支持检索与 arXiv ID；Europe PMC 支持检索与 DOI/PMID/PMCID。`--open-access-only` 使用 OpenAlex（生物医学主题同时用 Europe PMC）的开放获取筛选。允许年份 `1000-9999`（`0` 表示不限），每页 1-25 条，页码 1-50。

---

## 参数选项

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `--no-compress` | 跳过压缩，获取原始 HTML | - |
| `--ua 'UA'` | 自定义 User-Agent | Chrome |
| `--timeout N` | 所有抓取模式的超时时间（秒，正整数；MCP 工具 `smart3w_fetch` 默认为 30） | 15 |
| `--retry N` | 每个策略的最大尝试次数（正整数；`--attempts` 为同义参数） | 2 |
| `search <关键词> [数量]` | 搜索结果数量（正整数） | 10 |
| `search --language <lang>` | 搜索语言，如 zh-CN / en-US（默认留空，不向 SearXNG 发送） | 空 |
| `search --time-range <范围>` | 时间范围：day/week/month/year | 不限 |
| `search --categories <分类>` | 搜索分类，逗号分隔，如 general,news | 默认 |
| `search --safesearch <0|1|2>` | 安全搜索：0=关闭 1=中等 2=严格 | 0 |
| `search --engines <引擎>` | 指定引擎，逗号分隔，如 google,bing | SearXNG 默认 |
| `search --include-raw` | 为每条 SearXNG 结果附带上游原始 `raw` 对象（增大输出与缓存） | 关闭 |
| `sitemap <url> [最大条数]` | Sitemap 输出条数（正整数） | 50 |

**示例**：
```bash
./scripts/fetch.sh get "https://example.com" ./output.md \
    --ua "Mozilla/5.0 (iPhone; CPU iPhone OS 14_0 like Mac OS X)" \
    --timeout 20 \
    --retry 3
```

---

## 工作流程

```
get <URL>
    └─► Python HTTP（逐跳 SSRF/robots，优先 Accept Markdown）
         └─► 失败时回退 curl ─► 成功后内容压缩（默认） ─► 输出结果

fetch <URL>
    └─► scrapling_extract.py fetch（DynamicFetcher + --real-chrome）
         └─► 抓后复检最终 URL ─► 成功后内容压缩（默认） ─► 输出结果

stealthy <URL>
    └─► scrapling_extract.py stealthy（StealthyFetcher + --real-chrome）
         └─► 抓后复检最终 URL ─► 成功后内容压缩（默认） ─► 输出结果

smart <URL>
    ├─1─► Python HTTP（逐跳 SSRF/robots） ─► [成功] ──┐
    ├─2─► curl ──────────────────────────► [成功] ──┤
    ├─3─► scrapling extract fetch + --real-chrome ─► [成功] ──┼─► 内容压缩（默认） ─► 输出结果
    └─4─► scrapling extract stealthy-fetch + --real-chrome ─► [成功] ─┘

补充：
- 抓取成功但压缩失败时，保留原始 HTML
- 全部抓取策略失败时，命令直接失败
- 上述流程对 CLI `fetch.sh` 与 MCP `smart3w_fetch` 语义一致；MCP 默认由进程内 `smart3w_fetch_pipeline.py` 编排（仅 curl 回退与浏览器阶段启动外部进程）
```

---

## 微信文章提取

Smart3W 支持自动识别并优化提取微信公众号文章。

**工作原理**：
- URL 包含 `mp.weixin.qq.com` → 自动使用 BeautifulSoup 提取 `id='js_content'` 的正文
- 输出优先按正文段落组织为 Markdown
- 正文中的图片会保留为 Markdown 图片链接：`![](URL)`
- 其他网站 → 使用 readability-lxml 进行通用提取

**压缩效果**：

| 页面类型 | 原始 | 压缩后 | 节省 |
|----------|------|--------|------|
| 普通网页 | 100KB | 15KB | 85% |
| 微信文章 | 2.8MB | 841B | 99%+ |

---

## 内容压缩

默认启用正文提取，输出尽量为 Markdown，自动去除：
- 导航栏、侧边栏、页脚
- 广告、追踪脚本、CSS
- 非正文噪音内容

输出补充：
- 普通网页会尽量保留正文图片为 **Markdown 图片语法（保留 alt 与 title，转义后按 URL 去重）**
- 微信文章会按正文段落输出，并保留正文插图

### 文档保真与 OCR（v2.23.0）

- **DOCX 保真**：除段落和表格外，标准 OOXML 文档会保留外部/内部超链接为 Markdown 链接（链接文字只输出一次）、样式/编号列表（`-` / `1.` 与嵌套缩进）和代码样式段落的独立围栏代码块；读取多节页眉/页脚并按内容去重，批注、脚注和尾注以引用标记输出并附定义；水平合并单元格文本只保留一次，垂直合并续行以 `↑` 标记。`document` 元数据记录 `headings` / `hyperlinks` / `lists` / `code_blocks` / `headers` / `footers` / `comments` / `footnotes` / `endnotes` / `merged_cells` / `sections`。修订内容按可见性保留：`w:del` / `w:moveFrom` 的 `w:delText` 输出为 `~~删除~~`，插入/移入文本正常显示，元数据记录 `revisions` / `deleted_chars`。表格单元格递归展开嵌套表格，`<br>` 转行、管道符转义，元数据记录 `nested_tables`。批注、脚注和尾注按 `word/_rels/document.xml.rels` 中的关系类型与目标定位（支持包内相对路径与非标准部件名），拒绝外部关系或逃出包根的路径。仍是标准 OOXML 的尽力保真，不保证 Word 全部版式、域代码、批注回复线程或任意嵌套结构完全等价。
- **PDF OCR（可选，失败安全）**：默认启用 OCR 调度（`SMART3W_OCR_ENABLED=1`），只对去空白后可见字符数低于 `SMART3W_OCR_MIN_TEXT_CHARS`（默认 20）的页渲染并识别；把 OCR 文本按原页序补回，已有提取文本优先保留。逐页限制 `SMART3W_OCR_MAX_PAGES`（默认 20 页，范围 1-500）、`SMART3W_OCR_PAGE_TIMEOUT`（默认 30 秒）和 `SMART3W_OCR_RENDER_DPI`（默认 300，范围 72-400）；单页识别失败或超时不阻断其他页，临时图片会清理，子进程不经过 shell。
- **OCR 版面重建**：在普通文本 OCR 后，对多词页再以 tesseract TSV 词框做一次版面分析，按行与词间几何恢复段落、多栏（XY-cut）及简单网格表格为 Markdown；中英文混排与小数被拆词时按语言/数字转场粘合。TSV 不可用、为空或格式异常时保留普通 OCR 文本并标记 `ocr_layout_failed`。`ocr_layout_lines` / `ocr_layout_paragraphs` / `ocr_layout_columns` / `ocr_layout_tables` / `ocr_layout_table_rows` / `ocr_layout_table_columns` 记录重建统计；纯单行文本不重复调用 OCR。它是启发式版面，不等价于原 PDF 的字体、公式、跨页复杂合并表格或精确坐标。
- **引擎要求**：需要环境中存在 `tesseract` 可执行文件及对应语言包，或用 `SMART3W_TESSERACT_CMD` 指定路径；`SMART3W_OCR_LANG` 默认 `eng`，如 `chi_sim+eng`。仓库源码不附带二进制；Docker 运行镜像（v2.23.0 起）通过 apt 安装 `tesseract-ocr`、`tesseract-ocr-eng`、`tesseract-ocr-chi-sim`。本机直接运行（非容器）仍需自行安装 tesseract 与语言包，或用 `SMART3W_TESSERACT_CMD` 指定。未提供时 PDF 保持原有文本提取行为，混合文档返回已有文字并标记 `ocr_available=false` / `ocr_skipped`，纯扫描件仍返回需要 OCR 的明确错误。`document` 元数据在适用时包含 `ocr_available` / `ocr_attempted` / `ocr_pages` / `ocr_failed` / `ocr_skipped` / `ocr_empty` / `ocr_errors`（其中 `ocr_empty`、`ocr_errors` 仅在计数大于 0 时出现）。

### 抓取缓存、条件请求与重试弹性（v2.23.0）

- **两层抓取缓存**：内存 `FETCH_CACHE` 保存成功抓取结果，最多按 `SMART3W_CACHE_TTL` / 运行设置 `cache_ttl` 的新鲜期复用（出厂 300 秒；底层条目最多保留 7 天以支持显式 `max_age_seconds`）。可选持久化缓存由 `SMART3W_FETCH_CACHE_FILE` 指定 JSON 路径，**默认关闭，Compose 不预设**；Docker 中若确需启用，可自行在私有环境配置里指向 `/data/jobs/fetch_cache.json` 并使用已挂载目录。只缓存成功且正文不超过 2,000,000 字符的结果；带缓存 `cached` / `cache_age` / `cache_source` 指标，不重复写入内存与磁盘的瞬态标记。
- **持久缓存边界**：文件使用临时文件 + `fsync` + 原子重命名，POSIX 下尽量设为 `0600`，最多保留 7 天、条目数沿用运行设置 `cache_max_entries`（`SMART3W_CACHE_SIZE`，出厂 64），清理最旧条目。读取带字节上限（`min(256 MiB, max(总量上限 + 1 MiB, 条目数 × 128 + 1 MiB))`），超限/不可读/非 UTF-8/JSON 或结构损坏时按缓存未命中处理，并**拒绝写入覆盖原文件**（不把仅含新条目的内容写回而丢失旧缓存），不影响抓取。缓存包含正文与 URL，均为明文，不存 API Key，请保护文件权限。
- **多进程共享与锁（v2.23.0）**：同一持久缓存路径可由多个 worker/进程共同读写；读写与指标更新通过固定 0 字节旁车文件 `<缓存文件>.lock` 串行化（POSIX `fcntl.flock` / Windows `msvcrt.locking`，进程内再加线程锁），锁内重读最新文件、合并条目、裁剪后原子替换，避免互相覆盖；锁超时由 `SMART3W_FETCH_CACHE_LOCK_TIMEOUT`（默认 5 秒）控制并按 fail-open 处理，不无限等待。持久缓存总量由 `SMART3W_FETCH_CACHE_MAX_BYTES`（默认 64 MiB）限制，单条仍最多 8 MiB、正文最多 2,000,000 字符，淘汰最旧条目。共享的是磁盘结果与指标，**不是**跨进程的 single-flight 或分布式锁：多个 worker 仍可能同时未命中并各回源一次，随后共享写入与磁盘命中。内存 TTL 缓存、ETag 过期正文与同 URL 合并等待仍只在各自进程内生效。v2.26.0 起持久指标改用快照 + `<缓存>.metrics.json.journal` 追加增量并按阈值/周期组提交压缩；掉电或 fsync 失败最多丢失极短窗口的观测计数，不影响缓存条目持久化。
- **缓存观测（v2.23.0）**：WebUI「抓取缓存与回源指标」和 `smart3w_doctor` 的 `cache` 字段展示进程累计计数（抓取请求、内存/磁盘/304 再验证/单飞共享命中、条件请求、实际回源、304）及派生比率，并显示持久缓存文件中的跨进程累计指标（查找命中/未命中/过期、写入、拒绝、淘汰、损坏、锁超时）。计数不含 URL、查询词、正文或凭据，仅诊断用非计费/账单口径；WebUI 刷新不会重置计数。v2.26.0 起持久指标以快照 + `.metrics.json.journal` 追加日志维护，每 128 行或 32KB 触发压缩，约每 16 行/1 秒 fsync；旧快照对应的日志会按摘要 token 失效清理，掉电或 fsync 失败可能丢失短窗观测计数但不影响缓存条目。
- **ETag / Last-Modified 条件刷新**：成功响应记录校验器；当缓存过期，或 `max_age_seconds=0` 强制跳过新鲜命中时，如果本地仍有可复用的旧成功正文且包含 `ETag` 或 `Last-Modified`，会向首跳发送 `If-None-Match` / `If-Modified-Since`。收到 `304 Not Modified` 时复用旧正文、更新抓取元数据并返回 `revalidated=true`（`cache_source=revalidated`，`cached=true`、`cache_age=0`）；没有可复用旧正文时返回 `FETCH_FAILED` 明确错误，不把空的 304 响应当正文。条件头拒绝 CR/LF，304 不参与重试。
- **同 URL 单飞（single-flight）**：同一 worker 内相同缓存键（规范化 URL、抓取方式、压缩、Accept 类型）的并发 `smart3w_fetch` 只发起一次上游抓取；等待者共享成功或失败结果，受各自剩余预算/取消约束。成功共享结果带 `coalesced=true`；若 leader 被取消，等待者会重新竞选 leader 而不是无限等待。上限按 worker 生效，不是跨进程分布式锁；v2.23.0 的共享磁盘缓存只复用结果，不合并不同进程同时发起的上游请求。
- **搜索冷缓存单飞（v2.26.0）**：同进程内相同查询与参数键的并发 `smart3w_search` 在冷缓存/过期时合并为一次上游检索，leader 不持锁执行，失败与低置信度结果不写入缓存；等待者各自受剩余预算/截止时间、`read_top` 与 `content_max_chars` 约束，并取得独立结果副本，取消或错误不会污染共享缓存。该合并为进程内机制，不跨进程。
- **抖动退避与 Retry-After**：HTTP 策略失败后默认最多尝试 2 次（CLI `--attempts N` / `--retry N` 可指定正整数次数），重试间隔采用指数退避与半区间抖动（HTTP 基础 `SMART3W_RETRY_BASE_MS` 默认 500ms，浏览器策略自带 1000ms 基础；上限 `SMART3W_RETRY_MAX_MS` 默认 8000ms）。HTTP 响应提供合法 `Retry-After`（秒数或 HTTP 日期）时提高等待，最高按 `SMART3W_RETRY_AFTER_MAX_MS`（默认 30000ms）封顶。安全策略拒绝、304 和最终 URL 复检失败不重试、不降级绕过；总耗时仍受请求预算/抓取超时约束。
- **页面质量门控与正文洁净（v2.21.0 起，v2.24.0 扩展）**：压缩启用的 `smart` 抓取遇到挑战页或 JS 空壳时会尝试浏览器渲染升级，只有质量更好的结果才替换原响应。除挑战短语/重脚本与 v2.23.0 的 SPA 空挂载点/短页内嵌 Loading 规则外，v2.24.0 在抽取结果疑似泄漏隐藏脚本标识符时改用仅可见 DOM 的 Markdown，并在脚本扫描前剥离字符串字面量与注释，避免合法内联 JSON 数据页被误判；相关说明与离线/真实基准见下文。

### 离线与真实基准（v2.24.0）

运行 `python -m smart3w_benchmark --suite all --json report.json --markdown report.md`（或 `--suite search|extraction|pages`、`--k 5`、重复 `--runs file.json` 比较命名运行）即可用受控夹具评测三类能力：

| 套件 | 输入 | 指标 |
| --- | --- | --- |
| 搜索排序 `search` | `eval/benchmark_search.json`（5 查询、分级 qrels、3 个模拟运行） | `nDCG@k`、`MRR`、`Hit@k`，并逐 query / 逐 provider 汇总 |
| 正文抽取 `extraction` | `eval/benchmark_extraction.json`（3 个 HTML 样本与预期事实/噪声/结构） | 必现事实召回、噪声清洁度、结构保持、综合分；压缩比仅作描述不计分 |
| 页面门控 `pages` | `eval/benchmark_pages.json`（5 个正常页 + 3 个挑战/JS 壳） | 检出率、误报率、精确率、准确率与 TP/FP/TN/FN；对照朴素 `script` 启发式 |

**离线受控夹具（默认，不联网）**：搜索 baseline 的 nDCG@5/MRR@5/Hit@5 为 `0.4952 / 0.3666 / 1.0000`，optimized 与 fusion 均为 `0.9790 / 1.0000 / 1.0000`。v2.23.0 的确定性查询相关性、质量因子与来源加权共识使两者在该小样本上排名一致并饱和；optimized 与 fusion 使用同一重排，不代表融合在真实网络更优或退化，逐 provider 原始结果不重排。正文抽取 baseline 综合分 `0.5121`（召回 1.0000、清洁度 0、结构 0.0486），optimized 召回/清洁度/结构保持均为 `1.0000`（输入 3809 字节，压缩比约 0.52–0.57，随 Rust/Python 抽取后端与平台换行变化，仅作描述不计分）；页面门控离线夹具 baseline 检出率 `0.6667` / 误报率 `0.8000`，真实质量模块检出率/准确率/精确率均 `1.0000`、误报率 `0.0000`。离线样本为手工标注、质量分确定，只适合回归与消融，**不能**当作公网检索质量或任意真实站点成功率；出厂 CLI 不访问网络、不调用任何搜索 API。

**真实匿名评测（显式开启，会产生外部请求并可能消耗匿名免费额度）**：

```powershell
$env:PATH='C:\Program Files\Git\bin;'+$env:PATH
$env:SMART3W_PYTHON=(Resolve-Path '.venv\Scripts\python.exe').Path
.venv\Scripts\python.exe -m smart3w_benchmark --live --write-report eval/live_benchmark_report.json
```

`--live` 需要显式开关；仓库内 `eval/live_benchmark_manifest.json` 固定公开查询、公开页面与匿名免费档（不使用仓库里的 Key，不调用付费档），`--allow-live` 等价于显式允许；`--live-manifest 文件` 可指定清单。`--record-fixtures 目录` 仅对标记为公开夹具的页面录制脱敏摘要（默认在忽略目录 `.venv/livebench_probe/fixtures`），不会录制 Key、Cookie、请求头或账号数据。`--write-report eval/live_benchmark_report.json` 同时写出同名 `.md`；`--json` / `--markdown` 输出到 `-` 时二者不能同时使用。真实评测需要联网，单次约 2–3 分钟，限额、站点反爬和排名会随时间波动。

**2026-12-24 最终实跑快照（v2.24.0）**（脱敏报告 `eval/live_benchmark_report.json` / `.md`，`generated_at=2026-12-24T03:27:35+00:00`，报告记录运行时 `2.24.0`；逐项对比与局限见 `eval/live_vs_offline.md`）：

- **搜索**：4 条公开查询、k=10、匿名免 Key 档。Tavily 0/4 成功（全部 HTTP 429，nDCG/MRR/Hit 均为 0，平均 539 ms、P95 765 ms）；Exa 4/4，nDCG@10 0.7232 / MRR 0.75 / Hit@10 0.75，平均 824 ms、P95 859 ms；Firecrawl 4/4，0.1863 / 0.25 / 0.25，平均 996 ms、P95 1359 ms；AnySearch 0/4（全部 HTTP 402，平均 465 ms、P95 625 ms）。融合 `balanced`（Exa+Firecrawl+AnySearch）4/4，nDCG 0.6919 / MRR 0.75 / Hit 0.75、低置信 2 条、共 12 次上游尝试，平均 1062 ms、P95 1375 ms。相对最佳单源 Exa，融合 nDCG 低 0.0313、平均延迟高 238 ms（约 +28.9%）、调用数为 3 倍。清单显式匿名费率为 0，所以估算成本为 $0，只是按尝试口径的估算，**不是账单或官方剩余额度**。同会话早先匿名运行曾出现 Tavily 全 429、AnySearch 从 2/4 成功变为 0/4（402）、融合 nDCG 0.4553 至 0.6919 的波动；这是单轮小样本时点观测，不是置信区间。**结论**：当前证据不支持把多源融合改为默认；保留单源/免费优先为稳妥默认，按实测选择可选融合。
- **真实抓取**：8 个公开 URL（7 个预期成功 = 4 静态 + 3 JS，另 1 个 403 对照），超时 15s、重试 1 次、通过阈值三项质量分均 ≥0.8。`get` 5/7 成功（71.43%），平均 Recall 0.8214 / Accuracy 0.9524 / Structure 1.0，平均 2545 ms、P95 3156 ms、浏览器尝试 0。`smart` 7/7 成功（100%），三项质量均 1.0，平均 4937 ms、P95 18219 ms，按质量门控升级浏览器 2 次、失败 0、回退 0；显式 `fetch` 2/2，三项质量均 1.0，平均 6664 ms、P95 8812 ms，浏览器 2 次无失败。静态 4 页 `get`/`smart` 均 4/4、三项质量 1.0，平均 2203/1758 ms（smart 未用浏览器）。JS 类 3 页：`get` 仅 1/3（Recall 0.5833 / Accuracy 0.8889，平均 3000 ms），`smart` 3/3（平均 9177 ms，浏览器 2 次无失败），显式 `fetch` 2/2（平均 6664 ms）。逐样本：`quotes-js-data` 内联 JSON 由 `python-http` 恢复（get 3156 ms / smart 2141 ms）；`quotes-scroll-js-shell` 的 get 因只拿到含 `Loading...` 的 HTTP 200 外壳失败（Recall 0），smart 门控升级 `scrapling-http` 18219 ms 后成功、显式 fetch 8812 ms 成功；`todomvc-react-spa` 的 get 缺少渲染后的主标题失败，smart 升级 `scrapling-http` 7171 ms、显式 fetch 4516 ms 均成功；403 对照 get 按预期失败且不产出正文，不计质量均值。
- **如何解读与修复验证**：v2.24.0 修复了同步 Playwright 路由/WebSocket 回调（原异步回调在同步 API 中不会被 await，曾使显式 `fetch` 0/2 在导航等待阶段超时），并让智能抓取的隐藏脚本过滤与可见 DOM 兜底在实际 JS 外壳上生效且不误拒合法内联 JSON；浏览器诊断及建议按本轮门控升级/失败情况动态生成。现在静态 HTTP 路径仍快且稳定，JS 渲染收益伴随最高约 18 秒延迟，因此保留 HTTP-only 优先、按门控升级，默认不启用 stealthy/验证码绕过，不为绕过站点防护换出口。上述是单轮小样本匿名结果，不能外推到任意站点或付费档；延迟、匿名限流与站点结构均可能变化。
- **离线与真实对照**：离线 optimized 搜索 nDCG@5 0.9790 只证明固定夹具上规则有效，真实最佳单源 Exa nDCG@10 0.7232，融合 0.6919；离线页面门控与抽取高分也不代表任意真实页面。

---

> **部署精简（v2.19.0）**：仓库 `docker-compose.yml` 只向容器传入 4 个基础设施变量：`SMART3W_AUTH_TOKEN`、`SMART3W_HOST`、`SMART3W_PORT`，以及可选的 `SMART3W_PROXY_URL`。搜索 API Key、SearXNG 主实例地址、调用顺序、启停、免费清单、默认策略与运行期设置全部在 `/ui/` 设置并保存到 `./smart3w_data`（容器内 `/data/jobs`）；镜像已内置配置文件、任务状态、provider 健康状态、浏览器 profile 与 Chrome 的路径默认值，无需在 Compose 重复设置。下表仍完整列出底层可用的环境变量，供 CLI、非 Docker 或需要显式覆盖的高级部署使用；不需要把它们搬进 Compose。

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `SMART3W_HOST` | `127.0.0.1` | MCP HTTP 监听地址（仅 streamable-http 生效）。默认仅本机；容器镜像与 Compose 同样默认 `127.0.0.1` |
| `SMART3W_AUTH_TOKEN` | 空 | HTTP 模式必填：静态 Bearer token 集合（至少 16 字符；stdio 模式不需要）。未配置时 streamable-http 服务 fail-closed 拒绝启动。配置后 `/mcp` 请求需带 `Authorization: Bearer <token>`；`/ui` 登录页公开、用同一 token 登录换取内存会话 Cookie（管理 API 也接受 Bearer）；`/healthz` 无需鉴权 |
| `SMART3W_AUTH_TOKENS` | 空 | 多个 Bearer token（逗号分隔）；每个 token 映射为独立 owner，后台任务与浏览器 profile 相互隔离。WebUI 中多 token 且未指定管理员时默认只读（fail-closed） |
| `SMART3W_ADMIN_TOKEN` | 空 | 可选的 WebUI 管理员 token（至少 16 字符）；自动并入可用 token 列表，但不要求出现在 `SMART3W_AUTH_TOKEN(S)` 中。管理员可修改全局配置/密钥/运行期设置并查询官方用量；未设置时见上文角色判定优先级 |
| `SMART3W_ADMIN_TOKENS` | 空 | 可选的多个 WebUI 管理员 token（逗号分隔），语义同 `SMART3W_ADMIN_TOKEN` |
| `SMART3W_AUTH_RATE_LIMIT` | `600` | 每个 token（显式不安全模式下为 `local`）每分钟请求数上限；MCP 与 WebUI 业务 API 共用每个 owner 的配额，超限返回 HTTP 429 与 `Retry-After`。登录限流分桶：无效 token 按来源 IP 计数（防爆破），有效 token 按 owner 计数（反代共享 IP 时匿名失败不会锁住管理员登录） |
| `SMART3W_ALLOW_INSECURE` | `0` | 仅限本机开发的逃生阀：设为 `1` 时允许在未配置 token 的情况下启动 HTTP 服务并匿名放行（仍限流）；会记录告警，切勿在公网或共享环境使用 |
| `SMART3W_PYTHON` | 空（使用 `python3`） | `fetch.sh` 调用的 Python 解释器；MCP 服务会自动传入当前解释器 |
| `SMART3W_CHROME` | 空（自动探测）；Docker 镜像 `/opt/google/chrome/chrome` | `fetch` / `stealthy` 使用的 Chrome 可执行文件路径 |
| `SMART3W_CHROME_PATH` | 空（自动探测）；Docker 镜像 `/opt/google/chrome/chrome` | `smart3w_interact` 使用的 Chrome 路径；未设置时自动探测 |
| `SMART3W_PROFILE_DIR` | `~/.smart3w/profiles`；Docker 镜像 `/data/profiles` | 浏览器登录态 profile 存放目录；镜像已指向持久化目录并默认挂载 `./smart3w_profiles` |
| `SMART3W_JOB_STATE` | `~/.smart3w/jobs.json`；Docker 镜像 `/data/jobs/jobs.json` | 后台任务状态持久化文件。重启后未完成任务标记为 `failed`，避免出现永远 `running` 的假象 |
| `SMART3W_BROWSER_HEADLESS` | `1` | 浏览器是否无头运行（`1` / `0`） |
| `SMART3W_BROWSER_NO_SANDBOX` | `0` | 是否给 Chrome 加 `--no-sandbox`；root 容器会自动启用。默认镜像为非 root；若容器内核限制 Chrome 沙箱导致 `smart3w_interact` 启动失败，可设为 `1`（会降低浏览器隔离） |
| `SEARXNG_INSTANCE` | `https://searxng.example.com:59826` | SearXNG 主实例地址（内置占位默认值）。WebUI 保存值优先于此变量，建议在 `/ui/` 的 SearXNG 卡片设置；调用方显式传入的实例地址优先于两者。CLI/非 Docker 可继续用本变量 |
| `SEARXNG_INSTANCES` | 空 | 备用 SearXNG 实例（逗号分隔，仅环境变量，WebUI 暂不管理）；主实例报错或返回 0 条时自动兜底 |
| `SMART3W_SEARXNG_PAGE_SIZE` | `0` | SearXNG 实例每页条数的假设值；`0` 表示按首页实际条数自适应（首页不足假设值时不再空翻页）。实例页大小小于 10 时显式设置可恢复翻页 |
| `SMART3W_SEARCH_PROVIDER` | `multi` | 默认搜索策略：`searxng` / `deepseek` / `tavily` / `brave` / `exa` / `firecrawl` / `yuanbao` / `doubao` / `anysearch` / `auto` / `free` / `priority` / `multi`（均衡多源，最多 3 个）/ `deep`（深度多源，最多 6 个）。优先级：单次显式 `provider` > WebUI 默认策略 > 本变量 > `multi`（WebUI 与变量均未设置时为 balanced 多源融合）；WebUI 默认只接受单源策略、`multi` 与 `deep`，显式调用仍接受 `balanced`/`fusion` 等别名 |
| `SMART3W_SEARCH_FALLBACKS` | `searxng` | 首个 provider 失败后的降级顺序（逗号分隔）；无 key 且不支持匿名免 Key 档的 provider 自动跳过，支持匿名档的来源无 key 时自动用匿名档 |
| `SMART3W_DEEPSEEK_API_KEY` | 空 | DeepSeek Search API key（也接受 `DEEPSEEK_API_KEY`） |
| `SMART3W_TAVILY_API_KEY` | 空 | Tavily Search API key（也接受 `TAVILY_API_KEY`） |
| `SMART3W_BRAVE_API_KEY` | 空 | Brave Search API key（也接受 `BRAVE_SEARCH_API_KEY` / `BRAVE_API_KEY`） |
| `SMART3W_DEEPSEEK_API_KEYS` | 空 | DeepSeek 多个 key（逗号/分号/换行分隔，优先于单 key 变量；也接受 `DEEPSEEK_API_KEYS`） |
| `SMART3W_TAVILY_API_KEYS` | 空 | Tavily 多个 key（逗号/分号/换行分隔，优先于单 key 变量；也接受 `TAVILY_API_KEYS`） |
| `SMART3W_BRAVE_API_KEYS` | 空 | Brave 多个 key（逗号/分号/换行分隔，优先于单 key 变量；也接受 `BRAVE_SEARCH_API_KEYS` / `BRAVE_API_KEYS`） |
| `SMART3W_SEARCH_FREE_PROVIDERS` | `searxng` | `provider=free` / 默认策略 `free` 的免费优先顺序（逗号分隔，如 `searxng,yuanbao`）；WebUI 保存的免费清单（包括显式空清单）优先于此变量。仅按用户声明排序，不自动判断计费或额度；本变量为空或无效时回退 `searxng` |
| `SMART3W_EXA_API_KEY` | 空 | Exa Search API key（也接受 `EXA_API_KEY`） |
| `SMART3W_EXA_API_KEYS` | 空 | Exa 多个 key（逗号/分号/换行分隔，优先于单 key；也接受 `EXA_API_KEYS`） |
| `SMART3W_FIRECRAWL_API_KEY` | 空 | Firecrawl Search API key（也接受 `FIRECRAWL_API_KEY`） |
| `SMART3W_FIRECRAWL_API_KEYS` | 空 | Firecrawl 多个 key（逗号/分号/换行分隔，优先于单 key；也接受 `FIRECRAWL_API_KEYS`） |
| `SMART3W_YUANBAO_API_KEY` | 空 | 腾讯云元宝搜索服务 API KEY（`Authorization: Bearer`；也接受 `YUANBAO_API_KEY` / `YUANBAO_SEARCH_API_KEY` / `TENCENT_YUANBAO_API_KEY`） |
| `SMART3W_YUANBAO_API_KEYS` | 空 | 元宝搜索多个 key（逗号/分号/换行分隔，优先于单 key；也接受 `YUANBAO_API_KEYS` / `YUANBAO_SEARCH_API_KEYS` / `TENCENT_YUANBAO_API_KEYS`） |
| `SMART3W_DOUBAO_API_KEY` | 空 | 火山引擎豆包联网搜索服务 API Key（Bearer；也接受 `DOUBAO_API_KEY` / `DOUBAO_SEARCH_API_KEY` / `VOLCENGINE_SEARCH_API_KEY` / `VOLCENGINE_API_KEY`） |
| `SMART3W_DOUBAO_API_KEYS` | 空 | 豆包搜索多个 key（逗号/分号/换行分隔，优先于单 key；也接受 `DOUBAO_API_KEYS` / `DOUBAO_SEARCH_API_KEYS` / `VOLCENGINE_SEARCH_API_KEYS` / `VOLCENGINE_API_KEYS`） |
| `SMART3W_ANYSEARCH_API_KEY` | 空 | AnySearch v1 Search API key（Bearer；也接受 `ANYSEARCH_API_KEY` / `ANY_SEARCH_API_KEY` / `ANYSEARCH_SEARCH_API_KEY`） |
| `SMART3W_ANYSEARCH_API_KEYS` | 空 | AnySearch 多个 key（逗号/分号/换行分隔，优先于单 key；也接受 `ANYSEARCH_API_KEYS` / `ANY_SEARCH_API_KEYS` / `ANYSEARCH_SEARCH_API_KEYS`） |
| `SMART3W_PROVIDER_HEALTH_FILE` | 空（仅内存）；Docker 镜像 `/data/jobs/provider_health.json` | 外部 provider 冷却与 key 健康状态的持久化 JSON 文件；只保存 key 指纹与时间，不保存明文 key。镜像已指向已挂载的可写目录，显式覆盖仍生效 |
| `SMART3W_PROVIDER_COOLDOWN_MAX` | `86400` | 单次故障冷却秒数上限（包括上游 `Retry-After`），最大 7 天；无效或非正值回退默认 |
| `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>` | `20` | 单个 provider 每次尝试的超时秒数（如 `SMART3W_PROVIDER_TIMEOUT_DEEPSEEK=8`、`SMART3W_PROVIDER_TIMEOUT_SEARXNG=12`）；上限 120 秒，非法或非正值回退 20 秒；生效截止取与外层共享总预算的较早者，限制请求和流式读取；单次超时返回 `PROVIDER_TIMEOUT` 且不写长冷却，外层预算耗尽仍为 `SEARCH_BUDGET_EXCEEDED` 且不重试 |
| `SMART3W_PROVIDER_CONFIG_FILE` | Docker 镜像：`/data/jobs/provider_config.json`；其他运行方式见说明 | WebUI 持久化 JSON 路径。Docker 镜像已内置默认值，只要挂载 `/data/jobs` 即可持久化，Compose 无需重复设置；其他运行方式未显式设置时，在 `SMART3W_JOB_STATE` 同目录，否则在 `SMART3W_HOME`（默认 `~/.smart3w`）下保存为 `provider_config.json`。显式环境变量始终优先。文件含 WebUI 保存的明文 API key（POSIX 权限 `0600`），只用于当前单进程/单 worker，请保护并勿提交 Git |
| `SMART3W_UI_SESSION_TTL` | `43200` | WebUI 登录会话绝对有效期（秒），范围 60-604800；会话仅存于内存，重启失效 |
| `SMART3W_UI_MAX_SESSIONS` | `128` | 每个 owner 的 WebUI 内存会话上限，范围 1-4096；超限只淘汰该 owner 最早到期的会话。总量上限为 `max_sessions × 8`（最多 65536），全表满且无自有可淘汰会话时登录返回 503 `SESSION_CAPACITY` |
| `SMART3W_UI_LOGIN_RATE_LIMIT` | `10` | 每个客户端 IP 每分钟登录尝试上限，范围 1-1000；与 MCP 业务限流分开计算 |
| `SMART3W_OPENALEX_API_KEY` | 空 | 可选 OpenAlex API key（也接受 `OPENALEX_API_KEY`），仅用于学术元数据请求；不作用于通用网页搜索 |
| `SMART3W_SEARCH_LOW_QUALITY_THRESHOLD` | `0.5` | 单源搜索结果低质阈值，范围 `(0, 1]`，非法值回退默认；结果平均质量分低于阈值或严重质量标志占比≥0.5 时继续回退下一来源，全部低质时保留平均分最高/结果更多的候选 |
| `SMART3W_SSL_VERIFY` | `1` | 是否校验 TLS 证书；自签证书实例可设为 `0`（不推荐） |
| `SMART3W_MAX_DOWNLOAD_BYTES` | `52428800` | 单次下载上限（字节，默认 50MB）；Python HTTP 与 curl 生效，scrapling/stealthy 无法强制中断 |
| `SMART3W_MAX_REDIRECTS` | `10` | curl 回退时手动跟随的最大重定向次数；每一跳都会重新做策略校验 |
| `SMART3W_PORT` | `50826` | MCP HTTP 服务端口 |
| `SMART3W_TIMEOUT` | `30` | MCP 层默认请求超时（秒），也是 `smart3w_fetch` / `crawl` / `extract` 的默认单请求超时 |
| `SMART3W_REQUEST_BUDGET_SECONDS` | `110` | 单个 MCP 请求的总时长预算（秒）；解析、抓取、重试共用，预算耗尽快速失败 |
| `SMART3W_MAX_CONCURRENT_FETCHES` | `8` | 进程内并发抓取上限；超出时排队并受剩余预算约束 |
| `SMART3W_MAX_FETCH_OUTPUT_BYTES` | `8388608` | 单次抓取结果内容字节上限（默认 8MB）；crawl/extract 按总预算截断并标记 `truncated_by_budget` |
| `SMART3W_MAX_FETCH_SECONDS` | `110` | 单次抓取子进程的整体墙钟上限（秒）；smart 多策略重试不会超过该值，应小于 MCP 客户端超时 |
| `SMART3W_MAX_SUBPROCESS_OUTPUT_BYTES` | `4194304` | 单次抓取保留的子进程 stdout/stderr 上限（字节），超出截断 |
| `SMART3W_MAX_DOCUMENT_BYTES` | `52428800` | PDF/Office/CSV 文档解析输入上限（字节，默认 50MB） |
| `SMART3W_MAX_UNCOMPRESSED_DOCUMENT_BYTES` | `209715200` | Office ZIP 文档解压后总大小上限（字节，默认 200MB），用于防止 ZIP 炸弹 |
| `SMART3W_OCR_ENABLED` | `1` | PDF 低文字/扫描页 OCR 及 TSV 版面/表格重建开关；`0`/`false`/`no`/`off` 关闭。仍需环境提供 tesseract（镜像内置基础中英文包，裸机需自装或指定路径），缺失时安全跳过 |
| `SMART3W_TESSERACT_CMD` | 空（在 PATH 查找 `tesseract`） | 可选 tesseract 可执行路径或命令名，支持带空格路径；OCR 子进程以参数列表调用，不经过 shell |
| `SMART3W_OCR_LANG` | `eng` | tesseract 语言参数，如 `chi_sim+eng`；只允许字母、数字、`_ + . -` |
| `SMART3W_OCR_MAX_PAGES` | `20` | 单次 PDF 解析最多 OCR 的页数，范围 1-500 |
| `SMART3W_OCR_PAGE_TIMEOUT` | `30` | 单页 OCR 超时（秒，正整数）；单页超时或失败不阻断其他页 |
| `SMART3W_OCR_RENDER_DPI` | `300` | 低文字 PDF 页渲染为临时图片的 DPI，范围 72-400；低于默认值时小字识别可能变差 |
| `SMART3W_OCR_MIN_TEXT_CHARS` | `20` | 提取的可见字符数低于该值才尝试 OCR；设为 `0` 时仅对完全空白的页 OCR |
| `SMART3W_FETCH_CACHE_FILE` | 空（关闭） | 可选持久化抓取缓存 JSON 文件路径。默认关闭，Compose 不设置；启用后跨重启与同路径多 worker 复用成功结果。文件含明文正文/URL，不含 API Key；旁车 `<缓存>.lock` 协调跨进程读写、旁车 `<缓存>.metrics.json` 保存持久计数；原子写入并尽量设 `0600`，最多保留 7 天，读取有字节上限；损坏、超限或不可读时按未命中处理且不覆盖原文件，不影响抓取。共享磁盘结果不等于跨进程单飞 |
| `SMART3W_FETCH_CACHE_LOCK_TIMEOUT` | `5.0` | 持久缓存与指标文件等锁超时（秒，正数）；超时按未命中/不写入或延后合并计数处理，不无限阻塞抓取 |
| `SMART3W_FETCH_CACHE_MAX_BYTES` | `67108864`（64 MiB） | 持久缓存总字节上限；锁内合并后优先保留较新条目并淘汰最旧，单条仍受 8 MiB 上限约束；内存缓存条目数由运行设置 `cache_max_entries` 控制 |
| `SMART3W_RETRY_BASE_MS` | `500` | HTTP/Python HTTP/curl 抓取重试的基础退避毫秒数；指数退避加半区间抖动，浏览器策略使用自带 1000ms 基础 |
| `SMART3W_RETRY_MAX_MS` | `8000` | 重试指数退避间隔上限（毫秒） |
| `SMART3W_RETRY_AFTER_MAX_MS` | `30000` | HTTP 响应带 `Retry-After` 时对额外等待的上限（毫秒）；只影响 HTTP 重试，不突破总请求预算/抓取超时 |
| `SMART3W_INTERACT_MAX_SECONDS` | `300` | `smart3w_interact` 单次交互总时长上限（秒）；同时受单次 MCP 请求总预算约束，生效上限取二者剩余时间的较小值 |
| `SMART3W_MAX_CONCURRENT_INTERACTS` | `2` | 浏览器交互并发上限（每个会话是完整 Chrome）；达到上限时请求在剩余预算内等待许可，仍未取得则返回 `INTERACT_BUSY` |
| `SMART3W_DNS_TIMEOUT` | `5` | SSRF 校验时 DNS 解析超时（秒）；超时按解析失败处理 |
| `SMART3W_DNS_CACHE_TTL` | `30` | DNS 原始解析结果缓存秒数（非负有限数，非法/负数回退 30，`0` 禁用缓存但仍合并并发在途查询）；线程安全 TTL+LRU（最多 1024 项），仅缓存原始地址、不缓存策略，每次策略校验仍基于当前 `SMART3W_ALLOW_PRIVATE_IPS`/allowlist 逐地址重算；解析失败不缓存，超时移除在途查询且迟到结果不回填 |
| `SMART3W_DNS_PIN` | `1` | 对直连的 httpx 请求固定已校验的 DNS 解析结果并连接该 IP（保留 Host/SNI 证书校验），防止校验后域名重绑定；解析/固定失败按 fail-closed 返回 `OutboundPinningError` 类错误，不自动改为未固定连接。显式配置代理时不固定（解析与出口交给代理，见 `SMART3W_TRUST_PROXY_DNS`）。设为 `0` 可关闭固定，仅建议在明确依赖的代理/测试环境使用 |
| `SMART3W_ALLOW_UNRESOLVED` | `0` | 设为 `1` 时允许本地无法解析的域名放行（默认拒绝，fail-closed）；仅在 DNS 受限但网络可达时使用 |
| `SMART3W_ALLOW_SERVICE_WORKERS` | `0` | 是否允许 Service Worker；默认 `0` 阻断，避免绕过请求级 SSRF/allowlist 校验 |
| `SMART3W_BUILD_COMMIT` | `unknown` | 启动日志显示的构建 commit；镜像构建时通过 `--build-arg SMART3W_BUILD_COMMIT=...` 注入 |
| `SMART3W_BUILD_TIME` | `unknown` | 启动日志显示的构建时间（ISO8601）；镜像构建时通过 `--build-arg SMART3W_BUILD_TIME=...` 注入 |
| `SMART3W_CACHE_TTL` | `300` | 缓存全局 TTL（秒）；`max_age_seconds=-1` 使用该值。抓取缓存最多保留 7 天，以支持显式传入更大的 `max_age_seconds` |
| `SMART3W_SEARCH_CACHE_TTL` | `300` | 搜索缓存默认 TTL（秒），默认取 `SMART3W_CACHE_TTL` |
| `SMART3W_SEARCH_RECENT_CACHE_TTL` | `60` | `time_range=day/week` 时效查询的搜索缓存 TTL（秒），避免旧结果被长时间复用 |
| `SMART3W_READ_TOP_TIMEOUT` | `8` | `smart3w_search(read_top>0)` 每条正文抓取的单页墙钟预算（秒，1-60）；超时记为 `read_failed`，不会拖住整次搜索 |
| `SMART3W_CACHE_SIZE` | `64` | 抓取结果缓存最大条目数（LRU 淘汰） |
| `SMART3W_ACTIVITY_MAX_ENTRIES` | `256` | 搜索活动轨迹内存环形缓冲最大条数（正整数，上限 100000，非法或非正值回退默认）；搜索调用与引擎尝试共用容量，满额淘汰最旧记录 |
| `SMART3W_ACTIVITY_MAX_BYTES` | `131072` | 活动轨迹内存缓冲估算字节上限（正整数，上限 64 MiB，非法或非正值回退默认）；超出时淘汰最旧记录 |
| `SMART3W_ACTIVITY_LOG` | 空（仅内存） | 可选活动轨迹 JSONL 追加日志路径（新建文件权限 `0600`）；只写脱敏摘要（查询仅 ≤80 字符预览，短查询可能完整显示），不写结果正文或密钥；写入/轮转失败静默，不影响搜索 |
| `SMART3W_ACTIVITY_LOG_MAX_BYTES` | `262144` | 活动日志单文件轮转阈值（正整数，上限 64 MiB，非法或非正值回退默认）；超过后轮转为 `.N.gz` 归档 |
| `SMART3W_ACTIVITY_LOG_MAX_ARCHIVES` | `3` | 活动日志保留的 gzip 归档数量上限（正整数，上限 64，非法或非正值回退默认）；更旧归档自动清理 |
| `SMART3W_RESPECT_ROBOTS` | `0` | 单个 `smart3w_fetch` 是否默认遵守 robots.txt（`1` 开启；`smart3w_crawl` 默认开启） |
| `SMART3W_ROBOTS_TTL` | `3600` | robots.txt 按 origin 缓存时间（秒） |
| `SMART3W_ROBOTS_UA` | Smart3W UA | 检查 robots.txt 时使用的 User-Agent |
| `SMART3W_MIN_INTERVAL` | `0.2` | 同一域名两次请求的最小间隔（秒） |
| `SMART3W_ALLOW_PRIVATE_IPS` | `0` | 是否放行内网/保留地址（SSRF 防护；`1` 关闭拦截，仅限内网可信环境） |
| `SMART3W_ALLOW_PRIVATE_SEARXNG` | `0` | 仅放行 SearXNG 目标的私网/回环地址（用于自建内网 SearXNG），不放开抓取与其他搜索的私网拦截；默认 `0` 时 SearXNG 搜索、重定向与连通性测试均拦截私网目标 |
| `SMART3W_ALLOWED_HOSTS` | 空 | 可选主机白名单，逗号分隔；支持精确域名、IP 和 `*.example.com`。设置后只允许白名单主机 |
| `SMART3W_PROXY_URL` | 空 | 显式出口代理，优先于标准代理变量；同时用于抓取（Python HTTP、curl、scrapling）、外部/学术搜索 provider、SearXNG 搜索及其回退、Sitemap 与 robots.txt。支持 `http://`、`https://`、`socks5h://`；SOCKS 仅用于 httpx/curl 路径，`urllib` 路径仅支持 HTTP(S) 代理 |
| `SMART3W_TRUST_PROXY_DNS` | `0` | 设为 `1` 时，未被 `NO_PROXY` 命中的主机名交由代理侧解析；必须同时配置 `SMART3W_PROXY_URL`，且代理必须实施出口白名单 |
| `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` | 空 | 标准代理变量；未配置 `SMART3W_PROXY_URL` 时作为回退，对抓取、外部/学术搜索 provider、SearXNG 搜索及回退、Sitemap、robots.txt 与 curl 生效。`socks://` / `socks5h://` 在 httpx/curl 路径会规范为 `socks5://` |
| `NO_PROXY` | 空 | 不走代理的主机列表，显式代理与标准回退均遵守；支持精确主机、`.example.com` / `*.example.com` 后缀、`*` 与带方括号的 IPv6 字面量。使用代理时应包含 `localhost,127.0.0.1,::1,searxng` 等内部目标 |
| `MCP_TRANSPORT` | `streamable-http` | MCP 传输方式（`stdio` / `streamable-http`） |
| `MCP_PATH` | `/mcp` | Streamable HTTP 端点路径 |

**运行期覆盖**：`/ui/` 保存的运行设置优先于上表对应的环境变量（`read_top_timeout` → `SMART3W_READ_TOP_TIMEOUT`、`search_cache_ttl` → `SMART3W_SEARCH_CACHE_TTL`、`search_recent_cache_ttl` → `SMART3W_SEARCH_RECENT_CACHE_TTL`、`cache_ttl` → `SMART3W_CACHE_TTL`、`cache_max_entries` → `SMART3W_CACHE_SIZE`、`fetch_timeout` → `SMART3W_TIMEOUT`、`max_fetch_seconds` → `SMART3W_MAX_FETCH_SECONDS`、`request_budget_seconds` → `SMART3W_REQUEST_BUDGET_SECONDS`、`max_crawl_seconds` → `SMART3W_MAX_CRAWL_SECONDS`）。`search_count`、`read_top`、`crawl_max_depth`、`crawl_max_pages` 与 `fusion_search_budget_seconds` 没有对应环境变量，默认分别为 10、0、1、20、30；不保存覆盖时继续使用上表环境变量或出厂默认。`SMART3W_SEARCH_CACHE_TTL` 未设置且 `search_cache_ttl` 未覆盖时，跟随生效的抓取 `cache_ttl`。

环境变量取值越界时按对应运行期规格夹取到最近边界（如 `SMART3W_TIMEOUT` 夹取到 1-120、`SMART3W_CACHE_TTL` 与搜索缓存 TTL 夹取到 0-604800、并发数/输出字节/超时等同样按各自规格夹取），不再让越界默认值导致后续工具调用失败；显式工具参数仍严格校验，越界返回 `INVALID_ARGUMENT`。

```bash
SEARXNG_INSTANCE="https://your-searxng.com" ./scripts/fetch.sh search "关键词"
```

可选覆盖示例：经宿主机代理访问外网（仓库模板只需填写 `SMART3W_PROXY_URL`；以下其他代理变量属于底层高级覆盖，不是模板必需项）：

```yaml
services:
  smart3w-mcp:
    extra_hosts:
      - "host.docker.internal:host-gateway"
    environment:
      SMART3W_PROXY_URL: http://host.docker.internal:7890
      SMART3W_TRUST_PROXY_DNS: "1"
      HTTP_PROXY: http://host.docker.internal:7890
      HTTPS_PROXY: http://host.docker.internal:7890
      ALL_PROXY: http://host.docker.internal:7890
      NO_PROXY: localhost,127.0.0.1,::1,searxng
```

持久化：镜像已内置浏览器 profile、任务状态、provider 健康状态与 Chrome 路径默认值（`/data/profiles`、`/data/jobs/jobs.json`、`/data/jobs/provider_health.json`、`/opt/google/chrome/chrome`），Compose 只需保留数据卷挂载与可选的 `SMART3W_PROXY_URL`。下面的路径环境变量属于可选覆盖示例，常规部署无需添加：

```yaml
services:
  smart3w-mcp:
    shm_size: "1gb"
    environment:
      SMART3W_PROFILE_DIR: /data/profiles
      SMART3W_JOB_STATE: /data/jobs/jobs.json
      SMART3W_CHROME_PATH: /opt/google/chrome/chrome
    volumes:
      # 宿主机当前目录下的 smart3w_profiles/、smart3w_data/，与 docker-compose.yml 一致
      - ./smart3w_profiles:/data/profiles
      - ./smart3w_data:/data/jobs
```

首次部署前建议先创建目录：`mkdir -p smart3w_profiles smart3w_data`。

Docker 镜像默认将 WebUI 配置保存到 `/data/jobs/provider_config.json`。使用上面的数据卷挂载后配置会自动持久化，无需在 Compose 中设置 `SMART3W_PROVIDER_CONFIG_FILE`；只有需要把配置放到其他路径时才显式设置该变量。容器 UID `10001` 必须能写入宿主机的 `./smart3w_data`，否则 WebUI 保存会失败；浏览器 profile 仍在 `/data/profiles` 中单独持久化。

容器以非 root 用户运行（镜像内 uid/gid 默认 `10001:10001`），宿主机挂载目录需可写：

```bash
sudo chown -R 10001:10001 ./smart3w_profiles ./smart3w_data
```

也可用 `docker build --build-arg SMART3W_UID=<uid> --build-arg SMART3W_GID=<gid>` 对齐宿主机用户；或改用命名卷（named volume）由 Docker 管理属主。

#### host 网络配置

`docker-compose.yml` 使用 `network_mode: host`，容器与宿主机共享网络栈，不配置 `ports` 端口映射。服务直接监听 `SMART3W_HOST:SMART3W_PORT`：

| 场景 | 配置 | 访问地址 |
| --- | --- | --- |
| 默认，仅本机/反向代理访问 | `SMART3W_HOST=127.0.0.1`、`SMART3W_PORT=50826` | `http://127.0.0.1:50826/mcp` |
| 允许其他主机访问 | `SMART3W_HOST=0.0.0.0`、`SMART3W_PORT=50826`，并同时设置 `SMART3W_AUTH_TOKEN`（必须，否则拒绝启动） | `http://<宿主机IP>:50826/mcp`（需 Bearer token） |
| 仅本机且自定义端口 | `SMART3W_HOST=127.0.0.1`、`SMART3W_PORT=50999` | `http://127.0.0.1:50999/mcp` |

可直接在命令前覆盖，或写入同目录 `.env`（compose 会自动读取）：

```bash
SMART3W_HOST=127.0.0.1 SMART3W_PORT=50999 docker compose up -d
```

```dotenv
# .env
SMART3W_IMAGE_TAG=v2.11.2
SMART3W_HOST=127.0.0.1
SMART3W_PORT=50999
```

```bash
docker compose up -d
```

说明：`SMART3W_HOST` 是监听地址，不是对外域名；`0.0.0.0` 监听所有网卡，`127.0.0.1` 仅本机可访问。`docker-compose.yml` 默认 `127.0.0.1`，且 HTTP 模式未配置 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` 时拒绝启动；对外开放必须同时配置 token。`SMART3W_PORT` 同时被容器健康检查使用，修改后健康检查会自动使用新端口。host 模式下容器内的 `127.0.0.1` 就是宿主机，便于访问同机 SearXNG 或代理；如需改回 bridge 模式，删除 `network_mode: host` 并自行增加 `ports`（此时容器内需设置 `SMART3W_HOST=0.0.0.0` 才能被端口映射访问，并同样必须配置 token）。

`docker-compose.yml` 的镜像 tag 支持 `SMART3W_IMAGE_TAG`，默认 `latest`；生产环境建议固定版本，避免自动拉到不兼容的新版本：

```bash
SMART3W_IMAGE_TAG=v2.11.2 docker compose pull
SMART3W_IMAGE_TAG=v2.11.2 docker compose up -d
```

> **安全说明**：MCP 服务默认只监听 `127.0.0.1:50826`。HTTP 模式下鉴权默认 fail-closed：
> 必须配置 `SMART3W_AUTH_TOKEN`（或 `SMART3W_AUTH_TOKENS`）提供至少 16 字符的 token，否则拒绝启动；
> 除 `/healthz` 外的所有请求都需带 `Authorization: Bearer <token>` 并通过按 token 限流。
> 唯一例外是仅限本机开发的 `SMART3W_ALLOW_INSECURE=1`：显式开启后才允许无 token 启动并匿名放行（仍限流），切勿用于公网。
> 公网部署应在应用层启用 token，并叠加反向代理/WAF/配额。
> MCP 工具层默认开启 SSRF 防护：抓取目标解析到内网/保留地址时会被拦截
> （`SMART3W_ALLOW_PRIVATE_IPS=1` 可关闭，仅限内网可信环境）；设置 `SMART3W_ALLOWED_HOSTS` 后还会限制可访问主机。
> `SMART3W_TRUST_PROXY_DNS=1` 会把主机名解析交给代理，属于安全边界转移：代理必须限制可访问的出口目标，
> 否则无法防御“公网域名经代理解析到内网”的 SSRF。直接 IP 字面量和 localhost 仍会被拦截。
> 直连的 httpx 请求默认固定已校验的 DNS IP（`SMART3W_DNS_PIN=1`），防止校验后 DNS 重绑定；固定失败按 fail-closed 报错，
> 不会退回未固定连接。代理路径不做本地 IP 固定（`SMART3W_DNS_PIN=0` 可显式关闭直连固定）。
> MCP 工具输出中的不可信网页正文会包裹在 `<untrusted-web-content>` 边界内并中和伪造边界标签，
> 用于提示模型把网页文本当作数据；它不是访问控制，不能替代出站策略、内容核验与最小权限。
> `SMART3W_SSL_VERIFY=0` 会关闭 TLS 证书校验（存在中间人风险），仅应在自建实例使用自签证书且无法更换证书时临时开启。
>
> 重定向 SSRF：`get` / `smart` 的 Python HTTP 路径、curl 回退路径与 `smart3w_sitemap` 均已逐跳校验每个 redirect hop
> （SSRF + 可选 robots）；curl 回退不再使用 `-L`，而是手动读取 `Location` 并在每一跳重新校验。
> `fetch` / `stealthy` 的浏览器内部跳转无法关闭自动重定向，当前实现会在抓取完成后读取最终 URL
> （`scripts/scrapling_extract.py` 写入的 effective-url 侧车）并再次执行 allowlist/SSRF 校验；
> MCP 层命中时返回 `SSRF_BLOCKED`。这会把风险窗口缩短为“一次已经发出的请求”，但无法阻止该请求本身，
> 高安全场景仍应叠加出站网络策略（只允许公网出口、代理白名单或 egress firewall），不要仅依赖应用层校验。
>
> 下载上限：`SMART3W_MAX_DOWNLOAD_BYTES` 对 Python HTTP 与 curl 生效；scrapling/stealthy 由第三方库驱动，
> 无法强制中断超大响应，生产环境仍需出站流量/磁盘配额兜底。
>
> 环境变量中的非法数值会回退默认值，不会导致服务启动失败；但生产环境仍建议显式设置并纳入配置管理。

---

### 公网部署：反向代理 + API Key

HTTP 模式默认 fail-closed：未配置 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` 时服务拒绝启动；
配置后启用内置 Bearer 校验与按 token 限流。请至少配置一个 token 并在反向代理层叠加账号体系、WAF 与配额管理。
服务在 host 网络下直接监听宿主机 `SMART3W_PORT`（默认 50826）；若代理与应用同机，应绑定 `127.0.0.1`，
避免绕过代理直连。`SMART3W_ALLOW_INSECURE=1` 仅为本地开发逃生阀，禁止用于公网。

启用 token 后，客户端需在请求头带上：

```
Authorization: Bearer <SMART3W_AUTH_TOKEN>
```

`/healthz` 无需鉴权，返回 `{"status":"ok","version":"..."}`，可用于探活；`GET/HEAD /` 也无需鉴权，返回 307 并跳转到 `/ui`（仅根路径的只读跳转，其他方法与路径不豁免鉴权）；`/mcp` 缺失/错误 token 返回 401（未配置 token 时同样返回 401，且服务不会在该配置下启动），超限返回 429 与 `Retry-After`。
`/ui/` 的登录页与其静态资源公开以便输入 token；`/ui/api/login` 用任一有效 token 换取内存会话 Cookie，其余 `/ui/api/*` 需要有效会话（或 Bearer），由控制台校验 Cookie、CSRF 头与按 token/owner 的限流。只有管理员 token（见上文角色判定）可修改搜索配置、密钥、运行期设置、执行连通性测试或查询官方用量；非管理员 token 仅可查看配置、指标与本地测算，写接口返回 403。请像保护管理员 token 一样保护它；公网部署建议用 VPN、网络白名单、SSO 或 WAF 限制 `/ui` 访问，而 `/mcp` 仍保留 Bearer。
多个 token 通过 `SMART3W_AUTH_TOKENS` 配置时，每个 token 对应独立 owner：
后台任务列表/取消、`smart3w_interact` 的 profile 以及 WebUI 的同一 token 会话都按 owner 隔离，互不可见。WebUI 写权限按管理员 token 控制：显式 `SMART3W_ADMIN_TOKEN(S)` > `SMART3W_AUTH_TOKEN` > 单 token 自动管理员；多 token 且未指定管理员时默认只读。

Nginx 示例（静态 Token 用 `map` 比较，生产可换成 auth_request / JWT 校验）：

```nginx
map $http_authorization $smart3w_ok {
    default 0;
    "Bearer <TOKEN>" 1;
}

server {
    listen 443 ssl;
    server_name smart3w.example.com;

    location /mcp {
        if ($smart3w_ok = 0) { return 401; }
        proxy_pass http://127.0.0.1:50826;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_buffering off;          # MCP Streamable HTTP 需要流式转发
        proxy_read_timeout 300s;
    }

    # WebUI 登录页与控制台 API；不要套用上面的 MCP Bearer if，/ui 自己校验会话与 CSRF
    # 生产建议追加 allow/deny、VPN/SSO 或 WAF 规则，避免把管理台完整暴露给公网
    location /ui {
        proxy_pass http://127.0.0.1:50826;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;   # 让后端识别 HTTPS 并为会话 Cookie 加 Secure
        proxy_read_timeout 120s;
    }

    # 可选公开探活；若不想暴露版本号，可删除此段或限制来源
    location = /healthz {
        proxy_pass http://127.0.0.1:50826;
        proxy_set_header Host $host;
    }
}
```

客户端配置需带同名请求头（不同 MCP 客户端字段名可能不同，下例为常见 `headers` 写法）：

```json
{
  "mcpServers": {
    "smart3w": {
      "type": "streamable-http",
      "url": "https://smart3w.example.com/mcp",
      "headers": { "Authorization": "Bearer <TOKEN>" }
    }
  }
}
```

上线前请同时：启用 TLS、限制请求体大小、按 IP/Token 限流，并保留代理访问日志用于审计。`/ui` 控制台的会话 Cookie 在 HTTPS（含反代传入的 `X-Forwarded-Proto: https`）下带 `Secure`；请勿在公网明文 HTTP 登录。WebUI 保存的 key 位于 `provider_config.json`，请限制文件权限与备份访问，不要打进镜像或提交到仓库。

---

## 场景选择指南

| 场景 | 推荐命令 |
|------|----------|
| 普通静态网页/博客/文档 | `get` |
| 需要更强页面处理能力 | `fetch` |
| 反爬保护网站 | `stealthy` |
| 不确定站点类型 | `smart` |
| 网页搜索 | `search` |
| 解析站点地图 | `sitemap` |
| 获取原始 HTML | `get --no-compress` |

---

## 项目结构

```
smart3w/
├── README.md               # 本文件
├── SKILL.md                # OpenClaw Skill 元数据
├── LICENSE                 # MIT 许可证
├── pyproject.toml          # 项目元数据 / 依赖 / 打包配置
├── MANIFEST.in             # sdist 文件清单（含 scripts/）
├── uv.lock                 # 依赖锁文件（钉死版本，防上游破坏性升级）
├── requirements.txt        # Python 依赖（Docker 构建使用）
├── requirements-dev.txt    # 开发依赖（测试 / lint）
├── Dockerfile              # Docker 镜像构建（MCP 服务）
├── docker-compose.yml      # Compose 部署示例
├── mcp_server.py           # MCP 服务入口（MCPServer + Streamable HTTP）
├── smart3w_core.py         # 搜索 / Sitemap / 正文渲染核心（MCP 与 CLI 共用）
├── smart3w_query.py        # 搜索操作符解析：site/lang/after/before/短语/排除词
├── smart3w_rank.py         # 搜索重排：查询相关性/权威/时效/去重来源共识 × 内容质量因子 + 多样性
├── smart3w_search_quality.py # 确定性搜索质量分析：查询/词干/停用词/邻近度、内容质量、去重来源共识、策略推荐
├── smart3w_search_providers.py # 搜索 provider 抽象（9 来源，含匿名免 Key/认证双档、健康冷却与多 key）
├── smart3w_time_capabilities.py # 搜索时间窗口解析与各 provider 时间过滤能力矩阵/排序
├── smart3w_fusion.py        # 多源搜索并发融合：URL 合并、共识置信度、超时与预算
├── smart3w_untrusted.py     # 网页不可信文本包裹与边界中和（输出层缓解）
├── smart3w_mcp_boundary.py  # MCP 工具返回值的不可信内容边界适配
├── smart3w_provider_health.py   # provider 故障分类、冷却、多 key 指纹与可选持久化
├── smart3w_provider_config.py   # WebUI/运行时共享配置：调用顺序、启停、免费清单、策略、运行设置与密钥持久化
├── smart3w_provider_meta.py # provider 元数据单一来源：展示字段、访问档、时间能力与密钥变量声明
├── smart3w_runtime_settings.py  # 运行期设置：14 项校验/持久化/动态读取与缓存重置钩子
├── smart3w_provider_usage.py    # 官方用量只读查询：Tavily/Firecrawl/DeepSeek，其余来源说明
├── smart3w_quota_ledger.py      # 本地免费额度计量：元宝/豆包/AnySearch 三桶规则、成功调用计数、原子写入与估算状态
├── smart3w_webui.py         # /ui 控制台 API：会话 Cookie、CSRF/限流、密钥掩码、真实连通性、运行设置与额度查询
├── smart3w_webui_page.py    # 控制台自包含页面（HTML/CSS/JS，CSP nonce；排序、运行设置与额度面板）
├── smart3w_scholar.py       # 学术元数据检索（OpenAlex/Crossref/arXiv/Europe PMC，RRF 合并、缓存与源级冷却）与开放全文候选抓取
├── smart3w_redact.py        # 集中脱敏：环境密钥、URL userinfo、Authorization/Bearer/Cookie、敏感 query 与 API key 形态
├── smart3w_result_meta.py   # 统一搜索 resultMeta：质量/不确定性/降级/耗时/回退链派生（纯函数）
├── smart3w_diagnostics.py   # 脱敏文本诊断：路径/密钥替换、doctor 快照与 provider 状态摘要
├── smart3w_evidence_audit.py # 离线确定性证据审计：URL/证据 ID/引号与数字断言核对（零 LLM、零网络）
├── smart3w_eval.py         # 搜索评估集加载、分级 nDCG/MRR/Hit 评分与多运行汇总
├── smart3w_benchmark.py    # 离线基准（严格不联网）：排序、正文抽取保真、页面质量门控 + 显式 --live 入口
├── smart3w_live_benchmark.py # 真实匿名测评：公开查询/页面、脱敏观测、延迟/成功率/质量与成本估算
├── smart3w_cache_metrics.py # 进程内缓存/回源事件计数、派生比率与持久指标汇总
├── smart3w_activity.py     # 轻量搜索活动轨迹：脱敏内存环形缓冲、只读快照与可选 JSONL 轮转归档
├── smart3w_fulltext.py     # 持久抓取缓存正文的只读 BM25 全文检索（中英文分词、AND 优先/ANY 回退、命中片段）
├── smart3w_discovery.py    # 站点链接发现 / 路径过滤 / CSS-XPath 结构化抽取
├── smart3w_content.py      # 正文相关性筛选：按查询词选段、控制上下文预算
├── smart3w_document.py     # PDF / DOCX / XLSX / PPTX → Markdown；DOCX 保真与可选 PDF OCR
├── smart3w_dates.py        # 页面发布时间元数据提取与 ISO 8601 归一化
├── smart3w_fetch_cache.py  # 可选共享持久缓存：跨进程文件锁、原子合并写、字节/条数/7 天清理、持久指标
├── smart3w_fetch_pipeline.py # MCP 进程内抓取管线：Python HTTP/curl、robots、质量门控浏览器升级、文档解析与压缩
├── smart3w_executors.py    # MCP 工具执行器：control/data 线程池隔离与 contextvars 透传
├── smart3w_page_quality.py # 标准库页面质量启发式：挑战页、空挂载点、内嵌 Loading 占位识别（供抓取门控）
├── smart3w_interact.py     # 真实浏览器交互：动作白名单 / Cookie / profile / SSRF 请求拦截
├── smart3w_fetch_utils.py  # 抓取治理：TTL 缓存 / robots / 限速
├── smart3w_url_utils.py    # 公共 URL 工具：规范化 / 追踪参数 / SSRF 检查
├── smart3w_rust.py         # Rust 后端桥接（子进程 + JSON 信封，失败回退纯 Python）
├── rust/                   # Rust sidecar 源码（HTML→Markdown / PDF / XLSX / CSV）
├── .github/workflows/      # CI（lint + 测试 + 打包）与 Docker 发布
├── eval/search_queries.json # 40 条搜索质量评估集
├── eval/benchmark_search.json     # 搜索排序离线夹具（查询、分级 qrels、模拟运行）
├── eval/benchmark_extraction.json # 正文抽取保真离线夹具
├── eval/benchmark_pages.json      # 页面质量门控离线夹具
├── eval/live_benchmark_manifest.json # 真实匿名评测配置（公开查询/URL、免费档费率口径）
├── eval/live_benchmark_report.json   # 2026-12-24 真实评测脱敏原始报告（v2.24.0 最终复测）
├── eval/live_benchmark_report.md     # 同一真实报告的可读版
├── eval/live_vs_offline.md           # 离线夹具与真实匿名结果对比及限制说明
├── tests/                  # 单元测试（pytest，1718 例通过 + 4 例环境跳过）
└── scripts/
    ├── fetch.sh            # CLI 统一入口（搜索 / 抓取 / Sitemap / doctor/兼容路径）；MCP 抓取默认走进程内管线
    ├── evidence_audit.py   # 离线证据审计 CLI（--report/--sources/--evidence-id/--fail-on-flagged）
    ├── document_extract.py # 文档解析 CLI（PDF / Office → Markdown，含 OCR 参数）
    ├── page_meta.py       # 页面元数据 CLI（发布时间 → JSON 侧车）
    ├── page_quality.py    # 页面质量检测 CLI（供 fetch.sh 质量门控调用）
    ├── smart3w_http.py     # 轻量 HTTP 抓取：Python httpx/curl 回退、逐跳 SSRF/robots + Accept Markdown + 代理
    ├── smart3w_scholar.py # 学术检索 CLI（search/work/citations/references/fulltext）
    ├── scrapling_extract.py # scrapling 浏览器抓取包装器（写出最终 URL 供抓后复检）
    └── smart3w_utils.py    # 共享 Python 逻辑（搜索 / Sitemap / 正文压缩）
```

---

## Rust 加速后端（可选）

HTML→Markdown 抽取、PDF 文本抽取、XLSX/CSV 表格渲染是少数 CPU 密集环节，仓库内置一个
独立 Rust sidecar 二进制 `smart3w-rs` 来加速它们；其余网络抓取仍由 Python 完成。

- **调用方式**：`smart3w_rust.py` 通过子进程 + JSON 信封调用二进制，**二进制缺失、超时或返回失败时自动回退纯 Python**，功能不退化、不报错。
- **覆盖范围**：`html2md`（readability / 微信正文）、`pdf2md`、`xlsx2md`、`csv2md`、`doctor`、`version`。DOCX/PPTX 仍走 Python。
- **环境变量**：
  - `SMART3W_RUST`：`auto`（默认，有二进制就用）/ `on` / `off`（强制纯 Python）。
  - `SMART3W_RS_BIN`：显式指定二进制路径（Docker 中已设为 `/usr/local/bin/smart3w-rs`）。
- **构建**（需要 Rust 工具链，`rustup` 安装）：

```bash
cd rust
cargo build --release
# 产物：rust/target/release/smart3w-rs（Windows 为 smart3w-rs.exe）
```

- **Docker**：`Dockerfile` 使用多阶段构建（`rust:1-slim-bookworm` 编译 → `python:3.12-slim-bookworm` 运行），最终镜像自动带上二进制。
- **自检**：`smart3w_doctor()` 的返回新增 `rust` 字段，显示后端是否可用、路径与版本信息。

---

## 开发

```bash
uv sync --extra dev
uv run pytest -q
uv run ruff check .
uv build
```

CI 会在 Python 3.10 / 3.11 / 3.12 上运行 lint、单元测试与 Rust sidecar 测试，并校验 wheel/sdist 内容与 tag/版本一致性。

版本号唯一来源为 `smart3w_version.py`；`pyproject.toml` 使用 setuptools 动态版本读取该模块，README badge、SKILL.md 与 User-Agent 由 `tests/test_version.py` 校验一致性。

架构上，MCP 工具层集中在 `smart3w_mcp_tools/` 包（search/fetch/map/crawl/extract/jobs/interact/sitemap/doctor/scholar/cache_search），共 11 个 MCP 工具；
`mcp_server.py` 保留运行时常量、抓取管线、任务管理与启动入口，并重新导出工具供注册与测试；
`smart3w_search` 经 `smart3w_core.search_web` 调用 provider 链（`smart3w_search_providers.py`），外部 provider 的故障分类、按 key/服务冷却、多 key 轮换与可选持久化由 `smart3w_provider_health.py` 负责（快照 + 追加日志与组提交压缩，单进程使用）；由
`smart3w_query.py` 解析查询操作符、`smart3w_search_quality.py` 做确定性查询相关性、内容质量与来源共识分析、`smart3w_rank.py` 完成重排/去重/多样性并透出质量因子与分解字段（纯本地规则，不调用在线模型）；`smart3w_sitemap` 也调用
`smart3w_core.py`，`smart3w_map` / `smart3w_crawl`（链接发现）与 `smart3w_extract`（字段抽取）复用
`smart3w_discovery.py`；页面抓取的逐跳 SSRF/robots/重定向/代理与 HTTP 实现由 `scripts/smart3w_http.py` 负责，MCP 抓取由 `smart3w_fetch_pipeline.py` 在进程内编排 HTTP、质量门控、文档与压缩，浏览器阶段派生 `scrapling_extract.py` 并支持取消/超时终止进程树与最终 URL 复检（`fetch.sh` 保留为 CLI、doctor 与兼容路径）；`smart3w_executors.py` 将注册的 MCP 工具异步隔离到 control（`smart3w_job`/`smart3w_doctor`，4 线程）与 data（其余工具，16 线程）线程池并透传 contextvars。`smart3w_interact` 使用 Playwright
驱动系统 Chrome 执行声明式动作，`smart3w_doctor` 仍需要 shell 环境检查。
`smart3w_runtime_settings.py` 负责运行期参数校验、持久化与按生效值变化分发细粒度回调；`mcp_server.py` 与工具模块通过动态 getter 读取，仅 `cache_max_entries` 变化清空内存搜索/抓取缓存并裁剪持久抓取缓存，搜索缓存键包含规范化路由与相关生效运行参数摘要，抓取 TTL 在读取时判定；`smart3w_provider_usage.py` 只对固定官方 HTTPS 只读端点发 GET，不访问用户输入 URL、不回显 key；`smart3w_quota_ledger.py` 在本地账本记录元宝、豆包、AnySearch 固定免费桶的成功调用，并按自然月/UTC 日汇总估算，结果不是官方余额。`smart3w_time_capabilities.py` 负责时间范围解析、能力矩阵、候选排序与 `time_filter` 元数据；`smart3w_fusion.py` 负责多源并发融合、URL 合并与置信度；`smart3w_page_quality.py` 用标准库启发式识别挑战页/JS 外壳，供进程内抓取管线与 `fetch.sh` 在压缩后的 `smart` 抓取中决定是否升级浏览器；搜索外部 provider 的 HTTP 客户端通过 ContextVar 截止时间共享融合/搜索总预算，并使用有界 LRU 连接池复用绝对 URL 客户端（按 proxy/目标/头部摘要隔离，退役客户端等待在途请求结束后关闭）；`smart3w_mcp_tools/search.py` 对同进程同键冷搜索做 singleflight 合并；`smart3w_fetch_cache.py` 提供可选跨进程共享的持久抓取缓存（文件锁、锁内合并原子写、字节/容量/7 天清理与追加日志持久指标，默认关闭），`smart3w_cache_metrics.py` 汇总进程内回源计数及持久指标，`mcp_server.py` 将两层缓存、ETag/Last-Modified 条件刷新、进程内同 URL 单飞与计数接入 `smart3w_fetch`，WebUI 与 doctor 只读展示；`smart3w_document.py` 负责 DOCX 保真（修订/嵌套表格/关系定位批注）与可选 PDF OCR/TSV 版面重建，Docker 运行镜像安装 tesseract 基础中英文包，包外/裸机缺失或单页失败安全降级；`smart3w_benchmark.py` 与 `smart3w_eval.py` 提供严格离线的搜索分级排序、抽取保真、页面门控基准及 JSON/Markdown 报告，`smart3w_live_benchmark.py` 仅在显式 `--live` 时对公开查询/页面做匿名真实评测并输出脱敏报告与成本估算。`smart3w_untrusted.py` 与 `smart3w_mcp_boundary.py` 负责不可信网页文本的边界包裹与工具输出适配；`smart3w_url_utils.url_policy_result` 与 `scripts/smart3w_http.py` 的 pinned transport 负责直连 DNS 固定。`smart3w_scholar` 独立于通用搜索 provider 链：OpenAlex/Crossref/arXiv/Europe PMC 元数据、主题路由、加权 RRF 合并、进程内缓存与源级冷却在 `smart3w_scholar.py`，开放全文候选（含 Europe PMC JATS XML 清洗）按开放获取位置筛选后交给 `smart3w_fetch` 抓取（逐候选复用 SSRF/robots/限速/缓存策略）。`smart3w_redact.py` 提供集中密钥/URL 凭据/错误文本脱敏，供抓取管线、MCP 工具与真实评测共用；浏览器/子进程环境由 `smart3w_fetch_pipeline.py` 的白名单构造，不继承 API Key、Token、Provider 配置文件等敏感变量。搜索响应通过 `smart3w_result_meta.py` 统一派生 `resultMeta`；`smart3w_search_providers.py` 按 provider 设置尝试级截止并限制单次尝试；`smart3w_url_utils.resolve_target_ips` 为原始 DNS 结果提供 30 秒 TTL 与并发 singleflight 缓存，`smart3w_rank.select_diverse` 按 eTLD+1 计数；`smart3w_diagnostics.py` 生成脱敏文本诊断，`smart3w_evidence_audit.py` 与 `scripts/evidence_audit.py` 提供离线确定性证据审计；`smart3w_activity.py` 记录轻量脱敏搜索活动并由 WebUI/doctor 只读展示；`smart3w_provider_meta.py` 统一 provider 展示/能力/密钥变量元数据；`smart3w_fulltext.py` 与 `smart3w_mcp_tools/cache_search.py` 提供持久缓存正文的只读 BM25 全文检索。

---

## 📝 更新日志

### 2.29.0

- **智能体搜索结果减负（P0）**：`smart3w_search` 新增 `response_mode=compact`（MCP 默认）/`full`/`debug` 与 `max_total_chars`（默认 20000、范围 200-1000000）。compact 每条仅留检索必需字段、≤300 字 snippet、重排分数及折叠数；`content` 只给 `read_top` 命中的前几条，不再重复 summary、空 content 或整段诊断字段。`title`/`snippet` 等数据字段不再内嵌 `<untrusted-web-content>`，改为独立 `trust: "untrusted"`；MCP 文本边界只在出口包裹一次。投影统一由 `smart3w_rank.to_public_result` / `to_public_response` 完成，发生在缓存、singleflight 和正文补全之后，响应模式不进入缓存键。compact 加总字符预算，超出按排名删除尾部整条并附 `truncated`/`has_more`，不静默丢结果。`full`/`debug` 保持旧字段；非法模式或预算在进入缓存前返回 `INVALID_ARGUMENT`。
- **结果质量与默认多源（P1）**：重排前去重改为固定事件簇成员，用规范化 URL（跟踪参数、fragment、移动/AMP 别名）和保守标题相似度归并同事件报道，`duplicates` 记录折叠数；重排后仍做正文近重复归并，最终保持每域上限（默认 2，不足才回填）。WebUI/配置未保存默认时不再落到 SearXNG 单源：`provider` 留空按 WebUI > `SMART3W_SEARCH_PROVIDER` > `multi`（balanced）解析。搜索响应同时回显 `provider_requested` 与实际 `provider`/`providers_succeeded`，单源成功也记录。标题中显式且日历有效的日期（如 `2026-05-29`、中文年月日）在 provider 未提供日期时补入 `published_at`，并标 `published_at_source="title"`；freshness 使用补齐后的日期，显式 provider/json-ld 日期优先。
- **固定评测（P2）**：新增 `eval/agent_search_cases.json`（压电风扇固定用例）与 `scripts/agent_search_eval.py`，验收 compact ≤12000 字符且 URL 数与顺序不变、同一融资事件只保留一条且 `duplicates=2`、强制 DeepSeek 覆盖瑞声/锐盟/xMEMS、默认多源实际融合并额外覆盖国内厂商。离线单测只使用夹具，真实运行需可用搜索凭据；实时结果受上游变化影响。
- **发布检查**：`ruff check .` 通过；`mypy` 60 个源文件通过；pytest 全量 1884 passed / 4 skipped（其中 shell 相关子集在 Git Bash 位于 PATH 首位时单独复跑 116 passed）。真实网络默认多源实跑成功：`provider=fusion`，`provider_requested=multi`，`providers_succeeded=["exa","anysearch"]`，10 条 compact 共 4950 字符；本机没有配置 DeepSeek 凭据，强制 DeepSeek 的真实覆盖与融资事件折叠验收未通过，需配置凭据后复跑。

### 2.28.0

- **XLSX 稀疏单元格 OOM（P1-1）**：Rust 文档转换不再信任工作表 `<dimension>` 声明，改为流式遍历实际非空单元格并按行列跨度预检；伪造小 dimension、远端超大坐标（如 `XFD1048576`）的极小 XLSX 在稠密分配前被拒绝，返回 `xlsx table too large`。
- **浏览器出站策略代理（P1-2 / P2-1 / P2-3）**：`smart3w_interact` 与 scrapling 浏览器抓取统一经本机随机端口策略代理出站，每个 CONNECT / 明文 HTTP 请求按同一次 URL 策略解析结果固定连接 IP，阻止校验后 DNS 重绑定；scrapling 同时在 context 级别拦截路由与 WebSocket 并禁用 Service Worker（弹窗同受约束），上游 HTTP 代理支持凭据认证且明文 HTTP 走绝对形式转发；Windows 用 Job Object、POSIX 用进程组回收浏览器孙进程。
- **抓取缓存租户隔离（P1-4）**：内存/持久抓取缓存键与条目增加 owner 与 `respect_robots`，`cache_search` 只检索当前 owner 的条目（旧条目仅 `local` 可见）；同步抓取、`crawl`/`extract`/`map`/`search` 读正文与后台任务线程均透传或恢复调用者 owner，防止跨 token 读取缓存正文或合并单飞。
- **搜索预算耗尽不再误冷却（P1-5）**：`SEARCH_BUDGET_EXCEEDED` 与单次 `PROVIDER_TIMEOUT` 仍记录失败事实，但不再写入 provider/key 冷却，避免外层共享总预算耗尽后把正常来源冷却 20 秒。
- **WebUI 管理员角色（P1-3）**：新增 `SMART3W_ADMIN_TOKEN` / `SMART3W_ADMIN_TOKENS` 与管理员/只读角色。此前任一有效 token 登录 `/ui` 即可修改全局配置、密钥与 SearXNG 地址；现在仅管理员 token 可写（写接口统一 403 `FORBIDDEN`），其余 token 只读且前端禁用写控件并显示只读提示。管理员判定优先级：显式管理员 token > `SMART3W_AUTH_TOKEN` > 单 token 自动管理员；多 token 未指定管理员时 fail-closed 全部只读；`SMART3W_ALLOW_INSECURE=1` 本地无 token 模式视为管理员。
- **SearXNG SSRF 防护（P1-3）**：SearXNG 搜索（含备用实例与回退）、连通性测试与 `doctor --check-search` 现在对每一跳目标执行 URL 策略校验：默认拒绝私网/回环/链路本地/云元数据地址，直连时固定本轮解析出的 IP 防止 DNS 重绑定，并限制响应大小与超时；确需内网 SearXNG 时用独立开关 `SMART3W_ALLOW_PRIVATE_SEARXNG=1` 显式放行，不影响抓取与其他搜索的私网拦截。
- **登录限流分桶（P2-6）**：无效 token 按来源 IP 计数（防爆破），有效 token 按 owner 计数；反向代理后匿名失败不再耗尽共享 IP 桶锁住管理员登录。
- **活动轨迹租户隔离（P2-4）**：`activity_snapshot` 新增 owner 过滤，recent/totals/storedCount/droppedCount 只统计该 owner；搜索调用记录真实 `current_owner()`，`smart3w_doctor` 与 WebUI `/api/state` 仅展示当前 token 可见的活动，跨租户无法读取其他 token 的查询摘要。
- **后台任务每租户配额（P2-5）**：每 owner 保留最近 `JOB_MAX_KEEP`（默认 50）条，并新增全局硬上限 `JOB_MAX_TOTAL`（默认 200）；满额时只淘汰该 owner 自己最早完成的任务（全局满额才跨 owner 淘汰已完成任务），启动加载同样按 owner 配额截断，单一 token 无法挤掉其他租户任务。
- **搜索缓存质量门控（P2-7 / P2-8）**：融合结果被查询条件过滤为空时返回 `success=false`、`low_confidence=true` 与 `search_quality` 而非缓存空结果；融合或单源顶层 `low_confidence=true` 与空结果均不写入搜索缓存。
- **融合超时取消记账（P2-9）**：新增 `smart3w_cancellation.py`（ContextVar 取消事件）；融合等待超时后标记各来源取消，迟到 worker 不再写本地额度账本、provider 健康/冷却或活动轨迹。
- **auto 回退标记（P2-10）**：`provider="auto"` 实际使用来源不是动态链首时 `fallback_used=true`，直接命中链首为 `false`。
- **证据审计引用式链接（P2-14）**：Markdown 引用式链接/图片/快捷引用及引用定义中的 URL 均纳入审计，未知 URL 不能再借 `[E1]: https://...` 引用定义绕过。
- **JATS 深嵌套（P2-16）**：JATS 节点剪枝与文本遍历改为显式栈迭代，深层嵌套 XML 不再触发 `RecursionError`。
- **Rust HTML 样式表隐藏（P2-18）**：Rust `html2md` 解析 `<style>` 顶层普通规则中 `display:none`/`visibility:hidden` 的 class/id/属性/后代选择器并剪除匹配节点；跳过 `@media` 等 at-rule，避免打印样式误删屏幕正文。
- **provider 配置损坏显式降级（P2-11）**：`load_provider_config(strict=False)` 在配置损坏、超限或不可读时不再静默当作有效空配置，而是返回带 `degraded=true` 与 `config_error` 的降级配置；搜索响应顶层附带 `config_degraded` / `config_error`，`resultMeta.degraded=true` 且 `quality.reasons` 含 `provider_config_degraded`；降级结果不写入搜索缓存，避免把配置故障期间的临时结果当作正常结果复用。`strict=True` 仍抛出 `ProviderConfigError`，写操作不会覆盖损坏文件。
- **环境变量越界夹取（P2-12）**：`SMART3W_TIMEOUT`（1-120）、请求/抓取/递归超时（10-600）、并发数（抓取 1-64、交互 1-16）、子进程/抓取输出与任务结果字节上限（最高 64 MiB）、`SMART3W_CACHE_TTL` 与搜索缓存 TTL（0-604800）、`SMART3W_CACHE_SIZE`（1-4096）等环境变量越界时夹取到规格边界；显式工具参数仍严格校验，越界返回 `INVALID_ARGUMENT`。
- **持久抓取缓存损坏保护（P2-13）**：读取持久缓存文件带硬字节上限（最大 256 MiB，或按配置总量/条目数推导的较小值），超限、不可读、非 UTF-8 或 JSON/版本/结构损坏时按未命中处理，并拒绝写入覆盖原文件，避免仅用新条目覆盖而丢失旧缓存；`store_rejections` 与 `corrupt_entries` 指标照常记录。
- **页面质量隐藏文本与截断（P2-15）**：页面质量门控识别 `hidden` 属性、`aria-hidden=true`、内联 `display:none` / `visibility:hidden|collapse` / `content-visibility:hidden` / `opacity:0` 及 `<style>` 顶层规则中的 class/id/标签隐藏，隐藏文本不计入可见正文；输入被 1 MiB 上限截断时不再仅凭正文缺席推断为 SPA 空壳，避免超长脚本页被误判低质并触发无谓浏览器升级。
- **JATS 清洗先于截断（P2-17）**：学术开放全文的 JATS XML 先完整抓取并清洗（去参考文献、脚注等非正文结构），再应用 `content_query` 筛选与 `max_chars`/`max_tokens` 窗口；截断不再切碎 XML 导致清洗失败或参考文献泄漏。
- **MCP 会话凭据绑定（P3-1）**：通过 Bearer 鉴权后，将 ASGI `scope['user']` 绑定到当前 token 对应的 `AuthenticatedUser`（仅使用 owner 标识，不保存原始 token），请求结束恢复原值；一个 token 建立的 MCP 会话不能由另一个 token 复用会话 ID，跨 token 请求按会话不存在处理。
- **诊断输出脱敏（P3-2）**：`smart3w_doctor` 对最终响应的字符串、映射、列表与元组递归脱敏；搜索健康检查异常、抓取错误、Rust 解析异常与 `resultMeta.failure_reason` 的各来源在截断前脱敏，保留 `error_code` 等诊断字段。
- **基准入口与真实抓取预检（P3-3 / P3-17）**：`python -m smart3w_live_benchmark` 委托给 `smart3w_benchmark.main` 并提供 `--help`；真实基准的每次抓取在启动 shell/子进程前以 `url_policy_error(url, allow_private=False)` 复核，拒绝或策略校验异常时 fail-closed 记录失败而不启动子进程。
- **类型检查清单（P3-4）**：`mypy` 文件清单补入 `smart3w_auth.py`、`smart3w_budget.py`、`smart3w_webui_page.py`。
- **后台任务持久化加固（P3-5 / P3-6 / P3-7）**：任务对外视图不再暴露 `owner`，落盘视图保留该字段用于重启恢复归属；加载严格校验版本、任务 ID/状态/时间/取消标记、所有者长度、错误与结果大小及 JSON 可序列化性，异常或超限条目拒绝加载，未完成任务标为 `failed`。任务文件、provider 配置、账本与持久缓存统一在原子替换后对父目录尽力 fsync（POSIX；Windows 跳过），避免提交弱于替换的持久化语义。
- **运行期设置按影响生效（P3-8）**：保存/恢复运行期设置时不再无条件清空全部租户缓存，回调只收到实际变化的设置名；仅 `cache_max_entries` 变化时清空内存搜索/抓取缓存并按新容量裁剪持久抓取缓存（保留容量和保留期内条目），抓取 TTL 在读取时判定，搜索相关设置通过缓存键摘要自然失效。
- **配额账本跨进程锁（P3-9）**：新增可复用跨进程文件锁（每路径线程锁 + POSIX `flock` / Windows `msvcrt` 排他锁、超时与异常释放）；`record_quota_usage` 在读改写期间持有同目录 `.provider_usage_ledger.lock`，多进程共享账本并发记录不再丢计数；锁获取失败降级为警告且不影响搜索。
- **搜索缓存键规范化（P3-10）**：搜索缓存键使用规范化 provider 与 fallback 链（如 `searx`/`searxng` 同键）、规范化路由签名和影响搜索结果的生效运行参数摘要；路由签名不再包含无关运行设置，`crawl_max_depth` 等变化不会误改搜索键。
- **robots 有界读取与预算（P3-11）**：robots.txt 读取上限 512 KiB，超限或读取失败按拒绝处理；robots 单飞等待与域名限速支持 `deadline` 和取消，取消抛专用等待取消异常，截止抛 `TimeoutError`，不再无界等待。
- **机器人策略贯穿抓取链路（P3-12）**：浏览器升级/启动前预检目标 URL，成功返回的最终 URL 与已检 URL 不同时复检；流水线 robots 等待传递截止与取消并映射为 `ROBOTS_BLOCKED` 等明确错误。
- **浏览器交互预算与最终 URL 复检（P3-13）**：`smart3w_interact` 启动浏览器前检查起始 URL 与全部 `goto` 目标；返回的最终 URL 未预检时再次检查 robots，deadline 超时返回 `INTERACTION_TIMEOUT`。
- **事件常量与锁测试治理（P3-14 / P3-15）**：抓取缓存模块删除与 `smart3w_cache_metrics` 重复的事件名常量，统一由后者提供；Windows 锁重试测试改用可控假时钟与假 sleep，精确断言两轮轮询间隔与超时，消除真实计时粒度造成的偶发失败。
- **WebUI 会话配额按租户隔离（P3-16）**：每个 owner 的会话上限为 `SMART3W_UI_MAX_SESSIONS`（默认 128），总量默认 8 倍且最多 65536；超限只淘汰当前 owner 最早到期会话，全表满时无自有可淘汰会话返回 HTTP 503 `SESSION_CAPACITY` 且不覆盖已有 cookie；会话仍只在创建时设定绝对过期。

- **工程化与验证**：全仓库 Python 源码与测试统一通过 ruff 格式化；`ruff format --check .`、`ruff check .`、`mypy`（60 个源文件）通过，完整测试 1868 passed、4 skipped。

### 2.27.2

- **根地址跳转管理台**：`GET/HEAD /` 现在返回 `307` 并跳转到 `/ui`，浏览器只访问根地址即可打开登录/控制台页面；仅公开根路径的只读跳转，`/mcp`、`/ui/api/*`、其他路径与 POST 等非 GET/HEAD 请求仍按原规则鉴权。跳转使用相对 `Location: /ui`，在 TLS 终止反向代理后不会降级为 HTTP。

### 2.27.1

- **WebUI 无尾斜杠入口修复**：`GET /ui`（及 `HEAD /ui`）现在直接返回与管理页相同的自包含登录/控制台页面（200），不再依赖 `Mount` 的 307 尾斜杠重定向；此前在 TLS 终止反向代理后该重定向可能降级为 `http://.../ui/` 并被中间层拦截，导致浏览器打不开登录页。`/ui/`、`/ui/api/*` 的鉴权与 CSRF 行为不变，未登录调用 API 仍返回 401，前端据此显示登录视图。新增回归测试覆盖 `/ui` 无重定向、登录页标记、`HEAD /ui` 与 API 401。

### 2.27.0

#### 第三批借鉴增强

- **轻量搜索活动轨迹与只读面板**：新增 `smart3w_activity.py`，在进程内有界缓冲（默认 256 条 / 128 KiB，环境变量可调）记录搜索调用与引擎尝试，包含状态、耗时、结果数、阶段、错误码/分类与缓存标记；查询只保留脱敏后的 ≤80 字符预览（短查询可能完整显示），不保存结果正文、片段、异常原文或密钥；快照按当前 owner 过滤，WebUI/doctor 只展示当前 token 可见的活动。缓存命中是独立叠加维度（`totals.byStatus.cached` 与 `ok`/`empty` 同时计数，不互斥）。WebUI 新增“搜索活动轨迹”只读面板（最近 20 条与统计）；`smart3w_doctor` JSON 增加 `activity` 摘要（最近 5 条）。可选 `SMART3W_ACTIVITY_LOG` 追加 JSONL 并轮转为 `.N.gz`，日志故障静默不影响搜索。
- **provider 元数据单一来源**：新增 `smart3w_provider_meta.py`（冻结 `ProviderMeta` 与 `PROVIDER_METAS`），统一 9 个来源的展示字段、匿名免 Key、访问档、时间能力、单/多 key 环境变量与显式启用标记；provider 配置、搜索 provider、健康分类、时间能力、官方用量查询与 WebUI 均从该处派生，保留原有导出与行为兼容。
- **已抓正文全文检索（第 11 个 MCP 工具）**：新增 `smart3w_fulltext.py` 与 `smart3w_cache_search(query, limit=5, max_snippet_chars=300)`，对已启用持久抓取缓存中的成功、未过期、非原始 HTML 正文做只读 BM25（k1=1.5、b=0.75）检索，NFKC+casefold、CJK unigram+bigram，AND 优先并在无命中时回退 ANY。结果仅返回 URL、标题、命中片段、分数、匹配词、年龄、正文长度与存储时间，不返回完整正文；不联网、不写缓存，未启用/不可读返回 `CACHE_UNAVAILABLE`，锁忙返回 `CACHE_BUSY`；不检索仅存在进程内的抓取缓存。
- **验证**：`ruff check .` 通过；`mypy` 54 个源文件通过；全量 Python 测试 1718 passed, 4 skipped；新增测试覆盖活动轨迹、只读活动面板与脱敏、provider 元数据一致性、持久缓存全文检索与边界、WebUI 页面钩子。

#### 第二批借鉴增强

- **确定性证据审计（非 MCP 工具）**：新增 `smart3w_evidence_audit.py` 与 `scripts/evidence_audit.py`，零 LLM、零网络、纯标准库。`audit_report(report_markdown, sources, evidence_ids=None)` 输出 `success` / `passRate` / `urlsChecked` / `sourceCount` / `verifiedClaims` / `flaggedClaims` / `unknownUrls` / `unfetchedUrls` / `unknownEvidenceIds` 及逐条 `claims`。核对 Markdown 链接、裸 URL 与 `[E1]`/`[E1, E2]` 证据引用，检查来源集合与正文是否已抓取；引号断言按空白折叠+大小写不敏感字面子串匹配，数字按完整 token 精确比较（`1,000` 与 `1000` 不同、`50` 不命中 `50%`），不做语义蕴含；代码块、行内代码与纯数字脚注不参与断言；无断言时 fail-closed 为 `0.0`。CLI 用法 `python scripts/evidence_audit.py --report answer.md --sources sources.json [--evidence-id E1 ...] [--fail-on-flagged]`，未通过退出码 1，输入错误退出码 2。
- **搜索 provider 尝试级超时**：`smart3w_search_providers.py` 支持按 provider 配置 `SMART3W_PROVIDER_TIMEOUT_<PROVIDER>`（默认 20 秒，上限 120 秒，非法值回退默认），单次尝试截止取 `min(本次预算, 外层总预算)`；超时返回 `PROVIDER_TIMEOUT`（可重试但不写入长冷却），外层总预算耗尽返回 `SEARCH_BUDGET_EXCEEDED`。单源搜索、串行回退与多源融合均受该尝试预算约束。
- **统一结果质量/降级元数据与脱敏诊断**：`smart3w_result_meta.py` 的 `attach_result_meta` 为 `smart3w_search`（core 与 MCP 两层）派生 `resultMeta`：`engineUsed`、`latencyMs`、`degraded`、`fallbackChain`、`failureReason`、`resultCount`、`quality{level,reasons}`、`uncertainty{level,reasons}`；浅拷贝不改原结果。`smart3w_doctor` 新增 `format="text"` 与 `check_search`，经 `smart3w_diagnostics.py` 输出脱敏文本诊断：用户目录替换为 `~`/`<data>`/`<config>`，API Key 仅显示是否配置与环境变量名，不输出明文密钥或完整环境。默认 `format="json"` 保持原结构。
- **DNS 缓存与 eTLD+1 域名多样性**：`smart3w_url_utils.resolve_target_ips` 新增 30 秒 TTL（`SMART3W_DNS_CACHE_TTL`，0 禁用）与并发 singleflight，只缓存原始地址、不缓存策略结论，每次策略逐地址重算；`smart3w_rank.py` 的 `registrable_domain` 聚合多级子域到注册域，`select_diverse` 的每域上限改按 eTLD+1 计数，不改变权威分层与排序规则。
- **验证**：`ruff check .` 通过；`mypy` 50 个源文件通过；全量 Python 测试 `1634 passed, 4 skipped`（1 条 Starlette/anyio、2 条 lxml 第三方弃用警告）；新增/更新测试覆盖证据审计、provider 尝试超时与冷却、resultMeta 与 doctor 脱敏诊断、DNS 缓存 singleflight 与 eTLD+1 多样性。

#### 第一批借鉴增强

- **集中脱敏与子进程最小环境**：新增 `smart3w_redact.py`，统一脱敏环境密钥（`*_API_KEY` / `*TOKEN` / `*SECRET` / `*BEARER`）、URL userinfo、`Authorization`/`Bearer`/`Cookie`、敏感 query 参数与常见 API key 形态；抓取管线子进程与浏览器环境改为白名单构造，过滤 API Key、Token、Secret、Password 与 `SMART3W_PROVIDER_CONFIG_FILE` 等，仅保留运行所需的 PATH、locale、Python、代理/SSL、允许列表等变量；MCP 抓取日志、后台任务错误、缓存读写失败与真实评测报告统一使用共享脱敏。
- **学术检索多源化**：`smart3w_scholar` 在 OpenAlex / Crossref 之外新增 arXiv 与 Europe PMC；`search` 的 `source=auto` 按主题路由多源，按 arXiv ID、DOI、标题±1 年与相似标题（≥0.92）合并，使用加权 RRF（k=60；OpenAlex 1.0 / Europe PMC 0.9 / arXiv 0.85 / Crossref 0.8）排序，输出 `sources` / `source_ranks` / `rrf_score` 与 `coverage{queried,failed,skipped,cached}`；进程内缓存 TTL 300 秒、最多 256 条，多源路由跳过失败冷却中的来源（显式单源不受影响）。`work` / `fulltext` 支持 DOI、OpenAlex Work ID、arXiv ID、PMID、PMCID 的标识符路由；全文候选新增 Europe PMC JATS XML（清洗 `ref-list`/`back` 等节点为纯文本）与 arXiv landing/PDF，最多 3 个候选，逐候选复用安全抓取并在失败后继续下一个。
- **融合选源感知冷却与预算内补跑**：融合选源跳过健康冷却中的来源并记录 `fusion.cooling_skipped`；低置信度时在共享预算内串行补跑未尝试的健康来源，每次补跑后重新合并并评估共识；初始批次已有超时来源时直接标记 `budget_exhausted` 不再补跑，避免超出共享墙钟预算。
- **单源低质量回退**：单源结果平均质量分低于 `SMART3W_SEARCH_LOW_QUALITY_THRESHOLD`（默认 0.5，有效范围 `(0, 1]`）或严重质量标志（空结果、模板、推广、关键词堆砌）占比≥0.5 时继续回退下一来源；全部来源低质时保留平均分最高（同分结果更多）的候选并标记 `fallback_selected`，最终输出 `search_quality{threshold,average_score,low_quality,low_confidence,flags,provider_attempts}` 与顶层 `low_confidence`。
- **验证**：`ruff check .` 通过；`mypy` 47 个源文件通过；全量 Python 测试 `1519 passed, 4 skipped`；新增/更新测试覆盖脱敏、子进程环境白名单、多源 scholar、融合冷却与补跑预算、单源低质量回退。真实公开网络冒烟：显式 `source=arxiv` 与 `source=europepmc` 检索各返回 3 条；`source=auto` 生物医学 `open_access_only` 查询由 Europe PMC + OpenAlex 合并返回；某次 OpenAlex 429 时自动回退 Crossref 并在 `source_failures` 保留诊断；进程内缓存二次命中 `cached=true`。

### 2.26.2

- **浏览器抓取与进程清理**：MCP 进程内抓取管线的浏览器阶段先让 scrapling 写原始 HTML 暂存文件，再统一执行正文压缩、元数据提取与文档识别；修复直接把 `.md` 交给 scrapling 导致 Markdown 被二次转换/转义、标题层级与列表异常及部分元数据丢失。POSIX 下取消或超时终止浏览器子进程树时，宽限期后升级为向整个进程组发送 `SIGKILL`，避免只结束组长而留下渲染子进程。缺失 scrapling 依赖改为普通失败退出码，触发正常重试，不再被误判为不可重试的 SSRF/策略拒绝；首跳策略拒绝仍返回退出码 2。
- **错误分类与解析边界**：HTTP 抓取器的 `BlockedURLError` 携带结构化 `reason`（策略、robots、重定向上限），抓取管线据此映射 `SSRF_BLOCKED` / `ROBOTS_BLOCKED`，主机名或错误文本含 `robots` 不会被误分类。CSV 解析器抛出的 `csv.Error` 转为 `DocumentError`；文档解析器意外异常在 MCP 管线上边界转为 `PipelineError`，只保留异常类型，避免解析器异常穿透与内部错误文本泄漏。
- **健康日志与密钥配置并发**：`ProviderHealthStore` 在日志 fsync 失败后封印追加日志，持续磁盘错误时不再无限增长，后续事件先尝试原子快照并在成功后恢复增量持久化。WebUI 添加 API Key 的判重和追加合入 provider 配置的同一把锁，修复并发重复添加导致同一 Key 被写入多次；仅一个请求成功，其余返回 HTTP 409 `KEY_DUPLICATE`。
- **验证**：全量 Python 测试 `1468 passed, 4 skipped`（1 条 Starlette/anyio、2 条 lxml 第三方弃用警告）；`ruff check .`、`mypy`（46 个源文件）、`compileall`、`uv lock --check`、`uv build` 与 `git diff --check` 通过。

### 2.26.1

- **回归测试修复**：`tests/test_fetch_pipeline.py::test_smart_browser_failure_restores_original_http_page` 原先断言压缩输出全文等于 `Loading...`，但无 Rust sidecar 的 CI Python 测试环境输出纯 Python 后端的 `Loading...`，有 Rust 时输出 `# [no-title]\n\nLoading...`，导致 v2.26.0 的 CI 在 Python 3.10/3.11/3.12 均失败。改为断言语义尾行保留 `Loading...` 且不含浏览器渲染内容，与 Markdown 后端无关。
- **验证**：该用例在默认 Rust 与 `SMART3W_RUST=off` 两种后端下均通过；版本/文档一致性、ruff、mypy 通过。

### 2.26.0

- **进程内抓取管线**：MCP `smart3w_fetch` 默认改由 `smart3w_fetch_pipeline.py` 编排，Python HTTP/逐跳 SSRF 与 robots（共享同一 RobotsChecker）/curl 回退/质量门控/浏览器升级/页面元数据/文档解析/压缩均在同一进程完成；仅 curl 回退与浏览器阶段启动外部进程。浏览器子进程独立进程组、stdout/stderr 落临时文件并有界读取，取消或超时会终止进程树，最终 URL 仍按 SSRF 策略复检；`fetch.sh` 保留为 CLI、doctor 与 monkeypatch/兼容路径。
- **MCP 执行器隔离与并发**：10 个 MCP 工具异步注册并通过 `smart3w_executors.py` 按 control（`smart3w_job`/`smart3w_doctor`，4 线程）与 data（其余工具，16 线程）线程池隔离，长抓取不会占满诊断/取消通道；contextvars 透传。`smart3w_crawl` 新增 `concurrency`（1-8，默认 3），递归 BFS 按层有界并行抓取并保持结果顺序，支持取消/超时/失败隔离与 `max_pages` 截断标记；显式 URL 列表同样支持并发参数。
- **搜索与提供方请求效率**：同进程内相同键的并发冷搜索/过期搜索使用 singleflight 合并（leader 不持锁执行；错误与低置信度不缓存；等待者受各自剩余预算、read_top 与内容上限约束并取得独立副本）。外部 provider HTTP 客户端使用有界 LRU 连接池，仅复用绝对 URL 请求并隔离代理/目标/头部摘要，非绝对 URL 保持一次性客户端，退役客户端等待在途请求结束后关闭。WebUI 状态修改与构建放入同一后台 worker 串行执行，避免阻塞事件循环。
- **稳定性和持久化写放大**：`smart3w_provider_health.py` 状态改为快照 + `<state>.journal` 追加日志，按 256 事件/64KB 压缩并组提交 fsync，仅保存 key 指纹/健康事件且单进程使用；`smart3w_fetch_cache.py` 持久指标改为快照 + `.metrics.json.journal` 追加日志、每 128 行/32KB 压缩、有界 fsync，掉电可能丢失短窗观测计数但不影响 entries；RobotsChecker 增加同源并发加载合并（单飞，异常不缓存，失败按失败 TTL 缓存）；Rust sidecar 输出按实际文件大小有界读取，避免大输出内存放大。
- **排序与抽取回归**：统一重排对近重复特征使用字符计数上界预筛，仅对合并后的条目重新重排并对其余条目复用结果，语义与全量重排一致；补充随机等价、真实基准、并发、取消、持久化日志恢复与跨实现回归测试。
- **验证**：全量 Python 测试 `1453 passed, 4 skipped`（1 条 Starlette/anyio 第三方弃用警告），`ruff check .`（含测试）、`mypy --no-incremental`（46 个源文件）、`compileall` 与 `git diff --check` 通过。

### 2.25.0

- **统一搜索额度面板**：WebUI 将原先分开的「免费额度本地估算」与「官方用量查询」合并为「搜索剩余额度」。每个来源至多一张卡片：官方接口成功返回数值的来源显示实际值（部分 key 成功时标为「实际 · 部分可查」且不合并数值）；仅本地账本覆盖、没有官方数值的来源显示测算剩余与估算已用进度；无 API、未配置和查询失败分别以灰色/红色说明区分。初始不自动请求官方接口；点击“刷新额度”先读取本地账本，再只读查询官方接口，查询失败时保留上次实际值，本地账本不可读时显示未知而不伪造数值。官方口径与逐 key 明文掩码明细收进默认折叠的详情，不输出密钥明文。
- **验证**：全量 Python 测试 `1355 passed, 4 skipped`（1 条第三方依赖弃用警告），`ruff check .`、`mypy`（44 个源文件）、`compileall` 与 `git diff --check` 通过。另以真实系统 Chrome 无头浏览器加载隔离的本地服务、用合成数据验证登录、手动刷新、实际/测算/不可用/错误样式、官方查询失败恢复、账本不可读提示，以及桌面与 390×844 移动布局无横向溢出；该浏览器探针为临时验收，不属于仓库自动化测试。

### 2.24.1

- **隐藏节点不再进入正文**：修复 v2.24.0 CI 暴露的 `display:none` 等隐藏占位符被压缩进正文的问题。Rust `html2md` 路径在选正文根和转换前剪除非渲染子树（`script`/`style`/`noscript`/`template`/`svg`/`canvas`/`iframe`/`object`/`embed`，以及 `hidden`/`inert`/`aria-hidden="true"`/内联 `display:none` 或 `visibility:hidden`），即使正文根不可用也只用已清洗的文档；Python readability 路径在样式被剥离前清洗原始 HTML，并与可见 DOM 兜底共用同一剪枝函数，避免隐藏文本在稀疏度审计中被选中。
- **Markdown 后端一致性**：Rust 将 `html2md` 对 `h1`/`h2` 产生的 Setext 标题统一为 ATX `#`/`##`，与 Python 候选和既有回归契约一致，不改动 `hr`。
- **验证**：全量 Python 测试 `1355 passed, 4 skipped`（含无 Rust 二进制的纯 Python 路径子集）；`cargo test --release --locked --manifest-path rust/Cargo.toml` 7 项通过，`ruff check .`、`mypy`（44 个源文件）、`git diff --check` 通过。

### 2.24.0

- **真实浏览器抓取修复**：`scripts/scrapling_extract.py` 将 Playwright 同步 API 的请求路由与 WebSocket 守卫回调改为同步函数（原 `async def` 回调在同步 Playwright 中不会被 await，导致请求挂起与导航超时），同步关闭被阻止的 WebSocket；策略检查与 DNS 固定仍逐 URL 生效。真实匿名评测显式 `fetch` 由修复前 0/2（约 49 秒导航超时）提升到 2/2 成功，`smart` 对 3 个 JS 类页面由 `get` 的 1/3 提升到 3/3，静态页不触发浏览器。
- **正文洁净与合法数据页保真**：`smart3w_core.py` 的隐藏脚本泄漏检测先剥离 JS 引号字符串与注释再抽取可执行标识符，避免把合法内联 JSON 的字符串值误判为脚本泄漏；发现真实隐藏脚本标识符时保留可见 DOM 兜底。真实 `quotes-scroll-js-shell` 输出去掉隐藏 Loading/脚本，三项质量 1.0；`quotes-js-data` 不再被误拒。另为 `test_hidden_script_leak.py`、`test_live_benchmark.py` 补充回归，真实报告动态 diagnostics 按门控升级次数/浏览器失败情况输出结论。
- **真实基准刷新**：最终 `eval/live_benchmark_report.json`/`.md` 为 2026-12-24 运行时 `2.24.0` 的匿名单轮小样本观测；`eval/live_vs_offline.md` 与上文记录搜索/抓取完整数据、修复前后对比与限制。搜索保持单源稳妥、多源可选，不因单轮观测改默认；不启用 stealthy/验证码绕过。
- **验证与边界**：全量 1354 例通过、4 例环境跳过（opt-in 真实 OCR 与本机环境依赖测试）；`ruff check .`、`mypy` 44 个源文件通过。真实报告仅 4 查询/7 预期成功页+1 对照，匿名 429/402 与排名波动明显，成本估算 `$0` 非账单或余额。

### 2.23.0

- **文档保真与 OCR 生产化**：DOCX 保留修订删除（`w:del` / `w:moveFrom` 的删除内容输出为删除线 Markdown）与可见插入，元数据记录 `revisions` / `deleted_chars`；递归展开嵌套表格（`nested_tables`），处理单元格换行与管道符转义；批注、脚注、尾注按 `document.xml.rels` 关系定位标准与非标准部件，拒绝外部关系与路径逃逸。PDF OCR 在普通识别后增加安全 TSV 第二遍，按词框几何重建段落、多栏与简单表格，默认 DPI 提至 300，失败保留 plain 文本并记 `ocr_layout_failed`；镜像安装 `tesseract-ocr`、`tesseract-ocr-eng`、`tesseract-ocr-chi-sim`。本机临时 tesseract 5.4 对 300 DPI 合成清晰单页做真实测试：英文 Arial 正文 CER 0.0000（0/433）、中文 SimHei 0.0000（0/169），表格输出 4.50 元与 $4.50；仅合成单页，不能外推到倾斜、低质量、手写或复杂版式，Docker 镜像构建未在本机实测。
- **抓取缓存工程化**：可选持久缓存新增跨进程共享：固定 lock 旁车上的文件锁（POSIX flock / Windows msvcrt）+ 进程内线程锁，锁内重读合并、裁剪、临时文件 + fsync + 原子替换；新增 `SMART3W_FETCH_CACHE_LOCK_TIMEOUT`（默认 5 秒）与 `SMART3W_FETCH_CACHE_MAX_BYTES`（默认 64 MiB）以及旁车持久指标。WebUI「抓取缓存与回源指标」及 `smart3w_doctor().cache` 展示命中/再验证/单飞共享/上游回源/304 计数与无损持久统计。内存缓存、304 过期正文与 single-flight 仍是进程内；多 worker 共享磁盘结果但不合并同时回源，默认关闭、Compose 仍仅 4 个基础设施变量。
- **搜索质量深化**：新增 `smart3w_search_quality.py` 的确定性查询/意图/短语/邻近度/轻量词干与概念词表、内容质量（空/模板/强推广/堆砌）与去重来源加权共识；`smart3w_rank.py` 在相关性 .45 / 权威 .25 / 时效 .15 / 共识 .15 的基础上乘内容质量因子 `0.55 + 0.45 × quality`，细化文档路径权威、修正重复来源合并，结果附带 `search_quality` / `quality_factor` / `rank_breakdown` / `rank_reason`。可选库函数 `recommend_search_strategy` 给出 free/multi/单源建议，未自动接入运行策略；离线夹具 optimized 与 fusion 均达 nDCG@5 `0.9790`、MRR@5 `1.0000`、Hit@5 `1.0000`（baseline `0.4952 / 0.3666 / 1.0000`），二者同分饱和不代表真实网络融合更优。
- **真实基准与页面门控**：新增 `smart3w_live_benchmark.py` 与显式 `--live` / `--allow-live` 入口、脱敏观测及 `eval/live_benchmark_*` 报告，默认离线严格不联网；真实匿名免费档表现见上文（例如 Exa nDCG@10 0.7232，Tavily 全 429，AnySearch 2/4 成功，融合未优于最佳单源且延迟更高），样本小且会波动，不改变出厂默认策略。`smart3w_page_quality.py` 扩展 SPA 空挂载点与短页面内嵌 Loading 占位识别，用 TodoMVC React 与 Quotes Scroll 真实外壳快照做回归，这两个页面在此前真实抓取中被旧规则放行；报告保留修复前观测，修复后尚未重新联网量化。本机显式 fetch 浏览器仍在导航阶段等待失败，未绕过反爬或使用 stealthy。
- **验证与边界**：全量 1340 例通过、4 例环境跳过（跳过项为未设置 opt-in 的真实 OCR 与本机环境依赖测试）；`ruff check .` 通过，`mypy` 44 个源文件通过；离线基准、真实匿名评测、脱敏扫描、共享缓存、缓存指标、WebUI 及隔离进程冒烟均有回归；未使用任何真实 API Key 或付费搜索档位，真实 OCR 仅在临时便携 tesseract 上验证合成样张，未构建 Docker 镜像，未执行远端部署核验。

### 2.22.0

- **文档抽取保真与可选 OCR**：DOCX 新增外链/内链 Markdown 链接（文字不重复）、样式/编号列表与嵌套缩进、代码样式围栏块、多节页眉页脚去重、批注/脚注/尾注引用与定义、合并单元格保真（水平文本一次、垂直续行 `↑`）及对应 `document` 元数据。PDF 低文字/扫描页可按页调用环境提供的 tesseract OCR（默认仅处理可见字符低于 20 的页、最多 20 页、单页 30 秒、200 DPI，均可用底层环境变量调整）；已有文本优先并按页序补回，单页失败/超时不阻断其他页，临时图片清理，不经 shell；未安装引擎或关闭开关时安全跳过，混合文档保留原文本，纯扫描件仍明确报错。镜像不自动安装 tesseract。
- **抓取缓存、条件请求、单飞与重试弹性**：`smart3w_fetch` 对成功响应记录 ETag/Last-Modified；过期缓存或 `max_age_seconds=0` 时携带条件头发首跳请求，304 复用旧成功正文并返回 `revalidated=true`/`cached=true`，无可复用正文时明确报 `FETCH_FAILED`；校验头拒绝 CR/LF。新增同 worker 相同缓存键的并发单飞，共享结果带 `coalesced=true`，leader 取消时等待者重选 leader。新增默认关闭的可选持久化缓存 `SMART3W_FETCH_CACHE_FILE`（成功且正文 ≤2,000,000 字符、7 天/条目上限、临时文件+fsync+rename、尽量 `0600`、损坏/不可写 fail-open，明文正文/URL 不存 Key，仅单 worker）。HTTP/浏览器抓取重试改为指数退避加半区间抖动并支持 `Retry-After` 封顶；安全拒绝、304 与最终 URL 复检失败不重试，总时长仍受预算约束。
- **离线对标基准**：新增 `python -m smart3w_benchmark` 与三套受控夹具 `eval/benchmark_search.json`、`eval/benchmark_extraction.json`、`eval/benchmark_pages.json`。搜索按分级 nDCG@k/MRR/Hit@k 对照 baseline 0.4952/0.3666/1.0000、optimized 0.7231/0.8667/1.0000、fusion 0.7584/0.9000/1.0000；正文抽取优化版召回/清洁度/结构保持均为 1.0000（基线综合分 0.5121）；页面门控真实质量模块检出率/准确率均为 1.0000、误报率 0（朴素启发式误报率 0.8000）。夹具完全离线、无 `--live`，不代表实时公网搜索或任意真实网站。
- **验证与边界**：全量 1212 例通过、2 例环境跳过；`ruff check .` 通过，`mypy` 41 个源文件通过；隔离真实 MCP 进程冒烟中 `/healthz` 返回 `status=ok` / `version=2.22.0`、`/ui/` 返回 200、未认证 `/mcp` 返回 401；未进行远端部署核验。HTTPS/ETag/304/Retry-After、条件头与 `fetch.sh` 使用本地 HTTP 服务测试；OCR 用环境变量指定的伪可执行脚本验证调度/失败隔离，本机没有真实 tesseract，识别精度与语言包未实测；离线基准夹具由仓库手工标注，不调用真实第三方搜索 API。WebUI 未新增改变量入口，持久缓存/OCR/重试 env 均未加入 Compose。

### 2.21.0

- **WebSearch 多源优化**：融合等待预算现在同时贯穿各来源的 HTTP 请求与流式响应读取，并与外层搜索总预算取更早截止，超时返回 `SEARCH_BUDGET_EXCEEDED`、不重试，避免只停止等待而后台请求继续占用额度；融合不再在 `query` 过滤前按 `count*2` 提前裁掉候选，改为覆盖全部来源预期行数的上限，最终统一重排/过滤/截取。同一 URL 合并时，`title`/`snippet`/`summary`/`content` 从贡献行中选择信息更丰富的文本，相近时保持主来源；其余空字段仍按来源顺序补齐。
- **Fetch 页面质量门控与浏览器升级**：压缩启用的 `smart` 抓取会对 HTTP 200 页面检查正文质量；疑似 Cloudflare 等挑战页、要求 JavaScript 的空壳/挂载页时，自动尝试 `scrapling fetch` → `stealthy`，只有质量不再可疑的渲染结果才替换原结果，浏览器全部失败或仍可疑时保留原 HTTP 结果并告警；`--no-compress` 可关闭，质量脚本不可用时 fail-open，最终 URL 安全复检与 SSRF/robots 拒绝仍优先。新增 `scripts/page_quality.py` / `smart3w_page_quality.py` 供诊断复用。
- **Markdown 图片链接**：纯 Python 提取结果保留图片 `alt` 与 `title` 并转义（`![alt](URL "title")`），按图片 URL 去重，不再因 alt/title 不同重复输出；Rust 懒加载图片缺失时仍回退 Python 保留原图。
- **验证**：全量 1136 例通过、2 例环境跳过；`ruff check .` 与 `mypy`（39 个源文件）通过；新增页面质量判定/CLI、`fetch.sh` 质量门控升级与保留/安全拒绝/禁用行为、融合共享预算与防预截断、Markdown 图片保留回归测试。未调用真实第三方搜索 API。

### 2.20.0

- **搜索（单源 / 多源可选）**：WebUI 默认策略新增 `multi`（均衡多源，最多 3 个来源）与 `deep`（深度多源，最多 6 个来源），同时保留 `free` / `priority` / `auto` / 仅优先单个 provider 等单源策略以及“跟随环境变量”。未保存覆盖时行为不变，仍跟随 `SMART3W_SEARCH_PROVIDER`（缺省 SearXNG 单源），不会静默启用多源。选择多源后，MCP 未显式传 `provider` 的调用按优先级链并发融合；`multi` 默认 `fusion_mode=balanced`，`deep` 强制深度档，`fusion_mode` 仍可覆盖 `multi` 的档位。显式 `provider` 参数始终优先，可选择单源绕开 WebUI 多源默认。多源可能使用已配置 Key 的认证档并消耗额度，免费优先仍由单源 `free` 或显式 `provider="free"` 控制。默认策略变化会改变路由缓存签名，避免复用旧单源/多源缓存。
- **验证**：全量 1102 例通过、2 例环境跳过；`ruff check .` 与 `mypy`（38 个源文件）通过；新增 WebUI 单源/多源选项与保存校验、真实融合路由（balanced 3 个来源 / deep 6 个来源上限内的全部可用来源）、切回单源以及显式单源覆盖多源默认的回归测试。未调用真实第三方搜索 API。

### 2.19.0

- **匿名免 Key 档**：Tavily、Exa、Firecrawl、AnySearch 支持匿名免 Key 档（`KEYLESS_PROVIDERS`）。未配置 key 时自动匿名；配置了 key 时默认认证档，`provider="free"` 或内部 `prefer_keyless=true` 只使用匿名档、不借用真实 key。匿名档与认证档严格隔离，冷却与健康分别记录（匿名档使用 provider 匿名指纹，不写入真实 key 指纹），互不跨档回退；结果与顶层带 `access_mode`。Exa 匿名档走公共 MCP，无日期参数，时间过滤仅对返回发布时间做客户端近似筛选；上游限流与实际可用性由上游决定。WebUI 支持只读密钥之外的“测试匿名免 Key 档”（真实调用并记录匿名健康，可能耗费上游匿名额度）。
- **时间范围能力矩阵**：`time_range` 支持 `day`/`week`/`month`/`year` 及任意 `<数字><h|d|w|mo|y>`（h 小时、d 天、w 7 天、mo 30 天、y 365 天；不接受 `m` 或 0）。显式 `after:`/`before:` 边界优先于相对 `time_range`。当存在有效时间窗且调用外部 provider 时，搜索输出附 `time_filter`（`time_range`、`window{after,before,kind,canonical}`、`mode`/`supports`/`degraded`、`provider`/`access_mode`、`fields`/`notes` 以及逐来源 `providers` 明细），各来源映射为原生精确过滤、近似固定桶/换算日期/客户端后过滤或不支持（例如 AnySearch 不支持，SearXNG/Brave/元宝按固定桶，Exa 认证档日期边界、匿名档客户端过滤）。`degraded=true` 时不应把结果当作严格过滤；`auto`/`free` 在有效时间窗下按实际档位能力排序候选。
- **多源融合**：`smart3w_search` 接受 `provider=multi`/`fusion`（或简写 `balanced`/`deep`）及 `fusion_mode`（`balanced` 默认最多 3 个来源，`deep` 最多 6 个来源），按优先级链并发查询并共享墙钟预算；新增第 14 项运行期设置 `fusion_search_budget_seconds`（2-120 秒，默认 30，无环境变量，保存即生效）。结果按规范化 URL 合并并标注 `provider`/`engine`/`providers`/`seenIn`/`agreement_count`/`confidence`（≥3 来源 high、2 medium、1 low）与 `uncertain`；顶层提供 `providers_tried`/`providers_succeeded`/`fusion{...}`、单来源失败 `provider_failures` 与 `fusion.timed_out`。多来源结果不足或无共同命中时 `low_confidence=true` 且不写入搜索缓存；全失败才报错。
- **安全加固**：直连 httpx 默认启用 DNS 固定（`SMART3W_DNS_PIN=1`），固定已校验 IP 并保留 Host/SNI 证书校验，解析或固定失败 fail-closed 报 `OutboundPinningError`；显式代理路径不固定，`0` 可关闭（不建议）。MCP 返回的网页文本字段与 `extract.data` 字符串递归包裹 `<untrusted-web-content>` 边界并中和伪造边界标签；这是提示注入缓解，不是访问控制。
- **本地免费额度估算**：新增 `provider_usage_ledger.json` 本地账本（与 provider 配置同目录，不增加 Compose/环境变量）和 WebUI“免费额度本地估算”面板，始终标注为非官方估算。固定三桶：腾讯元宝 2,000 次/自然月（北京时间每月 1 日重置）、豆包搜索与豆包搜索 Fetch 共享 500 次/自然月（北京时间每月 1 日重置，当前只能计入本服务豆包搜索成功响应）、AnySearch 2,000 次/天（UTC 00:00 重置，匿名/认证共用、多 key 汇总）。上游返回可解析成功响应时计 1 次（空结果也计，真实连通性测试同样计）；失败/异常响应、参数拒绝、MISSING_KEY 与 MCP 搜索缓存命中不重复计数。
- **验证**：全量 1100 例通过、2 例环境跳过，`ruff check .` 与 `mypy`（38 个源文件）通过；新增匿名免 Key 档与跨档隔离、时间能力/近似过滤、多源融合与低置信缓存、DNS 固定出站、MCP 不可信输出边界、免费额度账本跨月/跨日重置与损坏保护、三家成功调用/失败不计/匿名与多 key 共桶、缓存命中不重复计数、WebUI 本地估算面板等回归测试。真实上游匿名/认证端点与真实搜索 API 密钥未用于本轮验证，也未进行真实网络多源融合耗时压测；另以隔离本地真实进程与系统 Chrome 无头浏览器验证登录、本地估算三桶初始为 0、刷新后读取跨进程写入的已用/估算剩余（元宝 1/1,999、豆包 5/495、AnySearch 4/1,996）且再次读取不累加、非官方徽标，以及无 JS 异常和零 CSP 违规；本轮发现并修复进度条内联 style 被 CSP 拦截的问题，已改用原生 progress。

### 2.18.0

- **搜索扩展**：新增 `doubao`（火山引擎豆包 `web_search`，Bearer 服务 API Key，支持站点、日期与 `one_day`–`one_year` 时间映射、`need_content`、最多 50 条，按统一规则进行错误分类/冷却/多 key 轮换）与 `anysearch`（AnySearch v1，Bearer key，仅发送清洗后的查询词与 `max_results`≤10，不转发站点/日期/语言/时间过滤，仅返回标题/链接/摘要，可通过 `read_top` 补正文）。外部 provider 顺序扩展为 DeepSeek、Tavily、Brave、Exa、Firecrawl、元宝、豆包、AnySearch，接入 WebUI 排序/启停/免费清单/连通性测试与 `auto`/`free`/`priority` 策略；默认免费清单仍只含 `searxng`，不自动探测额度或免费资格。
- **WebUI 运行期设置**：`/ui/` 新增 13 项可保存的运行参数（默认检索数量、即读条数与超时、搜索/时效搜索/抓取缓存 TTL 与最大条目数、单请求/单次抓取/递归抓取超时与请求总预算、递归深度与页数）。严格整型与范围校验，WebUI 覆盖优先于对应环境变量与内置默认（`search_cache_ttl` 未单设且无环境变量时继承生效抓取 `cache_ttl`），显式工具参数仍优先；保存/清除覆盖后服务端立即清空搜索与抓取缓存并同步容量，下一次调用生效。运行设置与 provider 配置同文件持久化，`docker-compose.yml` 仍只传 4 个基础设施变量。
- **官方额度与用量面板**：WebUI 新增只读“搜索额度”面板与 `POST /api/provider-usage/query`（登录 + CSRF 保护，不写盘、不发起搜索）。Tavily、Firecrawl、DeepSeek 分别查询官方只读用量/余额接口（Bearer；部分失败保留 `partial`/`error`；多 key 仅同单位汇总），Brave/Exa 标明需更高权限凭据，腾讯元宝/豆包/AnySearch/SearXNG 标明无普通搜索 Key 实时额度接口或以官方文档规则说明；不返回明文 key/上游正文，不伪造余额。
- **验证**：全量 845 例通过、1 例环境跳过，`ruff check .` 与 `mypy`（33 个源文件）通过；新增豆包/AnySearch 请求映射与错误分类、运行期设置校验/优先级/缓存清理/回归保护、官方用量聚合与安全回归、WebUI 运行设置与额度接口测试。官方用量与各新 provider 的真实上游调用未使用真实密钥验证。另以隔离本地真实进程与系统 Chrome 无头浏览器验证登录、运行期设置分区/保存/非法值前端拦截/重载持久化/清除覆盖/退出及额度面板（无密钥时不发外部请求，展示 9 个来源的缺少密钥或无实时接口状态；登录前 `/api/state` 的预期 401 已过滤）。

### 2.17.0

- **部署（Compose 极简）**：仓库 `docker-compose.yml` 只向容器传入 `SMART3W_AUTH_TOKEN`、`SMART3W_HOST`、`SMART3W_PORT` 与可选的 `SMART3W_PROXY_URL` 四项基础设施变量，其余搜索设置全部在 `/ui/` 完成。挂载 `./smart3w_data:/data/jobs` 后，WebUI 保存的 SearXNG 主实例地址、provider 顺序、启停、免费清单、默认策略与 API Key 随镜像默认的 `/data/jobs/provider_config.json` 持久化；显式环境变量仍可作为高级覆盖。新增回归测试校验 Compose 环境键集合与 Dockerfile 内置路径。
- **WebUI（SearXNG 地址编辑器）**：SearXNG 卡片可保存、修改或恢复主实例地址，仅接受 `http`/`https`，拒绝 userinfo、query/fragment 与非法端口，保存时去除首尾空白与尾部 `/`；状态区显示生效值与来源。生效优先级固定为调用方显式传入的实例地址 > WebUI 保存值 > `SEARXNG_INSTANCE` > 内置默认占位地址，“恢复”只清除 WebUI 覆盖。保存/恢复会更新路由缓存签名，对下一次搜索、连通性测试与 `doctor --check-search` 立即生效；备用 `SEARXNG_INSTANCES` 仍仅由环境变量提供。
- **代理（搜索与抓取统一遵循）**：`SMART3W_PROXY_URL` 现在同时作用于外部/学术搜索 provider、SearXNG 搜索与回退、Sitemap、robots.txt 与全部抓取路径；未配置显式代理时，抓取与上述请求统一回退到标准 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`。显式代理优先、`NO_PROXY` 目标直连（含带方括号的 IPv6 与后缀域）；httpx 请求改由统一选择器决定代理并关闭 `trust_env`，避免重复解析方括号 IPv6 `NO_PROXY` 触发 `InvalidURL`，同时保留 `socks5h` 规范化。
- **验证**：全量 637 例通过、1 例环境跳过，`ruff check .` 与 `mypy`（29 个源文件）通过；新增代理优先级/回退/直连、外部 provider 客户端参数、SearXNG/Sitemap opener 与 robots handler 回归，及 SearXNG 地址保存/恢复/缓存隔离/MCP 路由测试。另以隔离的本地真实进程、fake SearXNG 与 Chrome 无头端到端验证登录、地址保存/恢复、连通性测试、修改后下一次 MCP 搜索生效与页面重载持久化，未调用真实第三方搜索 API。

### 2.16.2

- **部署（Compose 精简）**：仓库自带 `docker-compose.yml` 不再显式透传 `SMART3W_PROVIDER_CONFIG_FILE`，直接使用镜像内置默认值 `/data/jobs/provider_config.json`。Compose 只需保留 `./smart3w_data:/data/jobs` 挂载；需要自定义路径的用户仍可自行添加该环境变量。新增回归测试防止示例 Compose 再次引入冗余透传。
- **验证**：全量 596 例通过、1 例环境跳过，`ruff check .` 与 `mypy`（29 个源文件）通过。仅调整 Compose 示例与文档/版本，不改变搜索、WebUI 或镜像默认路径逻辑。

### 2.16.1

- **部署（WebUI 配置默认路径）**：Docker 镜像默认设置 `SMART3W_PROVIDER_CONFIG_FILE=/data/jobs/provider_config.json`，WebUI 保存的策略、排序与 API Key 会直接写入已挂载的 `/data/jobs` 数据卷；Compose 不再需要显式传入该路径变量。显式环境变量仍可覆盖默认路径，镜像内 `/data/jobs` 已创建并由运行用户 `smart3w`（UID 10001）拥有。非 Docker 运行方式沿用原有默认路径；仅更新镜像默认值，不改变已保存配置的格式、搜索策略或密钥行为。新增镜像默认值与显式覆盖回归测试，README / SKILL.md 同步。
- **验证**：全量 595 例通过、1 例环境跳过，`ruff check .` 与 `mypy`（29 个源文件）通过。未改动搜索与 WebUI 请求逻辑。

### 2.16.0

- **搜索（新增 provider）**：新增 Exa Search（`exa`）、Firecrawl v2 Search（`firecrawl`）与腾讯云元宝搜索 SearchPro（`yuanbao`，服务 API KEY Bearer 模式）。三家均接入统一结果字段、本地重排、查询操作符与 provider 健康冷却，支持单 key / 多 key 环境变量；`need_content` 时向上游请求正文（元宝需当前套餐支持 `NeedContent`），无 key 时自动跳过。
- **搜索（免费优先）**：新增 `provider="free"`（或 `SMART3W_SEARCH_PROVIDER=free`）。按 `SMART3W_SEARCH_FREE_PROVIDERS`（逗号分隔，默认仅 `searxng`）、`fallback` / `SMART3W_SEARCH_FALLBACKS` 的顺序优先尝试，再回退到其余已配置 provider；免费清单由用户声明，不自动探测计费或剩余额度。落到免费清单外 provider 时 `fallback_used=true`；`auto` 不保证免费优先。Docker Compose 透传新增的 provider key 与免费顺序配置，README / SKILL.md / MCP 工具文档同步。
- **WebUI（搜索 API 控制台，仅 HTTP 模式）**：新增 `/ui/` 自包含管理页与后端 API，复用 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` 登录，使用内存会话 Cookie（`HttpOnly`、`SameSite=Strict`、`Path=/ui`，HTTPS 下 `Secure`）与 `X-Smart3W-UI: 1` CSRF 头，登录限流按无效 token 来源 IP / 有效 token owner 分桶；外层 Bearer 中间件只把 `/ui` 交给其内部鉴权，`/mcp` 仍强制 Bearer。页面可拖拽/按钮重排全部 7 个来源、启停、设置默认策略（含 `priority` 严格按顺序、`free` 免费优先）、声明免费来源、设置/删除 WebUI 密钥（环境变量密钥只读、页面只显示掩码/指纹）、真实测试各来源或单把密钥的连通性与时延。配置校验后原子写入 `SMART3W_PROVIDER_CONFIG_FILE`（或在现有状态目录下的 `provider_config.json`），下一次搜索即生效；MCP 缓存键加入路由配置签名，避免改序/策略/密钥后命中旧缓存。`priority` 落到后续来源才标 `fallback_used=true`；`free` 的 WebUI 清单（含显式空清单）优先于环境变量。Compose 透传新增 provider key、免费清单与 WebUI 环境变量，README / SKILL.md / MCP 工具说明同步。
- **验证**：新增 Exa / Firecrawl / 元宝请求与响应映射、错误分类、免费链顺序与 MCP 回退标记、WebUI 会话/CSRF/配置/真实测试接口及路由缓存隔离回归；全量 593 例通过、1 例环境跳过，`ruff check .` 与 `mypy`（29 个源文件）通过。另以隔离的真实本地进程 + Chrome 无头端到端验证登录、排序、策略切换、启停、免费标记、密钥掩码/删除、调用测试、退出及页面重载后的配置持久化（上游为本地临时 fake SearXNG，未消耗真实 API 额度）。

### 2.15.1

- **安全（HTTP 鉴权 fail-closed，P0）**：未配置 `SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` 时，Streamable HTTP 模式直接拒绝启动（`SystemExit`），不再对公网匿名开放；空 token 注册表的中间件对除 `/healthz` 外的请求一律返回 401，不设置 owner 也不绕过限流。仅显式设置 `SMART3W_ALLOW_INSECURE=1` 时允许无 token 启动并匿名放行（仍按 `local` 限流），仅限本机开发。Docker 镜像与 Compose 默认监听地址改为 `127.0.0.1`；bridge 映射或对外监听必须显式设 `SMART3W_HOST=0.0.0.0` 并配置 token。
- **安全（依赖升级，P1）**：`certifi` 由 `2026.7.22` 升级至 `2026.11.20`（`requirements.txt` / `requirements-dev.txt` / `uv.lock` 同步），修复证书信任链漏洞 CVE-2026-144304（需 >= `2026.10.19`）。
- **可靠性（浏览器 WebSocket 守卫，P1）**：`smart3w_interact` 的 WebSocket 路由守卫改为同步回调；被策略拦截的连接通过调度底层异步 close 关闭，避免在 Playwright 同步事件循环回调中自锁挂死，允许的连接直接连到上游；路由注册失败仅告警，不再拖垮整个交互。
- **可靠性（seed 递归抓取总预算，P1）**：`smart3w_crawl` 的 seed 递归模式将同一总 deadline 传入每一页的子抓取，预算耗尽立即以 `deadline_exceeded` / `truncated` 停止，不再每页重置 110 秒预算。
- **可靠性（浏览器交互预算与并发，P1）**：`smart3w_interact` 从启动、`goto`、初始等待、动作与额外等待到内容提取均受剩余预算约束并返回 `INTERACTION_TIMEOUT`；新增 `SMART3W_MAX_CONCURRENT_INTERACTS`（默认 2），满额在剩余预算内等待许可，超时返回 `INTERACT_BUSY`。
- **测试与文档**：新增鉴权、打包、WebSocket、crawl deadline、interact 预算/并发回归，含真实 Chrome 与本地 WebSocket echo 集成测试；全量 498 例通过，README / SKILL.md 同步。

### 2.15.0

- **搜索（provider 可靠性）**：DeepSeek / Tavily / Brave 失败按鉴权、配额、限流、bot 风控、服务端错误、超时、网络与无效响应分类；限流/配额/鉴权/风控按 key 冷却并自动轮换到其它 key，其余按服务冷却。尊重上游 `Retry-After` 并限制最大冷却时长；配置 `SMART3W_PROVIDER_HEALTH_FILE` 时以原子写入跨重启复用，默认仅内存。状态与 `provider_failures` 只输出指纹、类别、冷却剩余秒数与必要错误码，不输出 key 明文或上游原始错误体。
- **搜索（诊断与多 key）**：三个外部 provider 新增复数的 `*_API_KEYS` 变量（逗号/分号/换行分隔），`smart3w_doctor` 的 `providers` 返回只读健康快照；配额不足、鉴权失败和 bot 风控不再直接终止 fallback 链。
- **搜索即读（超时隔离）**：新增 `SMART3W_READ_TOP_TIMEOUT`（默认 8 秒）限制每条 `read_top` 正文抓取预算，并行读取的慢页只记该条失败，不拖垮整次搜索；Python HTTP 流式响应体同时受总墙钟截止时间约束。
- **学术检索（新增 smart3w_scholar）**：新增第 10 个 MCP 工具与 `fetch.sh scholar` CLI，提供 `search` / `work` / `citations` / `references` / `fulltext`。`source=auto` 先查询 OpenAlex，失败后回退 Crossref 并在成功结果中附带 `source_failures`；引用/参考文献与开放获取筛选仅走 OpenAlex。作品字段按白名单清洗，摘要最长 4000 字符，不输出原始上游错误体或 API key；可选 `SMART3W_OPENALEX_API_KEY`。
- **开放全文**：`fulltext` 在默认/OpenAlex 下只选择开放获取候选（最多 3 个，避免把付费出版社落地页当开放全文）；显式 `source=crossref` 时才尝试其记录的出版社 PDF/落地页（不保证开放或可读）。逐候选通过 `smart3w_fetch` 复用 SSRF/robots/限速/缓存策略，失败后回退下一个候选；支持正文长度、段落相关性与 token 预算参数；错误码区分 `NO_OPEN_ACCESS`、`FULLTEXT_FETCH_FAILED` 与 `SCHOLAR_PROVIDER_ERROR`。
- **测试与文档**：新增 48 条 provider 健康/轮换/持久化/诊断用例与 72 条学术检索/全文/MCP 接线/CLI 用例，连同搜索即读与流式超时回归，全量 480 例通过；README、SKILL.md、Docker Compose 透传与打包配置同步。

### 2.14.0

- **搜索（结果字段透传）**：SearXNG 每条结果新增 `category`、主引擎 `engine`、`engine_positions`（引擎→原始位置），以及按白名单集中放入 `extra` 的通用/分类字段：通用 `author` / `source`；`images` 的 `img_src` / `thumbnail_src` / `resolution` / `img_format`；`science` 的 `doi` / `pdf_url` / `html_url` / `journal` / `publisher` / `authors` / `date_of_publication` / `issn` / `isbn`；`it` 的 `package_name` / `homepage` / `source_code_url` / `license_name` / `license_url` / `maintainer` / `tags` / `popularity`。仅保留非空标量或标量列表，`published_at` 解析失败时保留 `published_raw`。
- **搜索（翻页可见）**：顶层新增 `pages_fetched` 与保守的 `has_more`；实例提供 `number_of_results` 时输出 `total_results`。仅有 `answers` / `infoboxes` 而 results 为空的响应不再判失败。
- **搜索（原始对象开关）**：MCP `smart3w_search(include_raw=true)` 与 CLI `search --include-raw` 可按需附带每条结果的原始 `raw`；开关纳入缓存键，默认关闭，外部 provider 不受影响。
- **测试**：新增 9 条透传/翻页/原始对象/合并/缓存隔离用例，共 358 例通过（shell 测试默认使用当前解释器）。

### 2.13.3

- **搜索（引擎故障可见）**：透传 SearXNG 的 `unresponsive_engines`；指定 `engines` 且全部不可用时返回 `SEARCH_ENGINES_UNAVAILABLE` 并附具体原因（如 `Suspended: CAPTCHA`），不再只报笼统的“无结果”。
- **搜索（实例兜底）**：主实例返回 0 条时继续尝试 `SEARXNG_INSTANCES` 中的备用实例，不再直接采用空结果；日志保留每个实例的尝试结果。
- **搜索（翻页）**：首页条数不足一页假设值时不再每次空翻一页；有 `number_of_results` 时以其为准，实例页大小非 10 时可用 `SMART3W_SEARXNG_PAGE_SIZE` 显式指定。
- **搜索（语言默认）**：`language` 默认改为不发送（MCP 与 CLI 一致），由 SearXNG 按引擎/站点默认决定；中文检索需显式传 `language="zh-CN"`。
- **搜索（超时预算）**：搜索总预算与 MCP 请求预算（110s）闭合，逐页请求使用剩余预算；deadline 耗尽时立即返回而不是继续请求直到超时。
- **搜索（排序/缓存）**：SearXNG `score` 与 `positions` 作为同分 tiebreak；`safesearch=0` 显式发送；搜索缓存支持 `SMART3W_SEARCH_CACHE_TTL`（默认取全局 TTL）与时效查询专用 `SMART3W_SEARCH_RECENT_CACHE_TTL`（默认 60s），命中回填 `cache_age_seconds`。
- **doctor**：`check_search=true` 返回结构化 `search` 摘要（ok/degraded/error、结果数、不可用引擎）；CLI 自检输出真实 JSON 摘要而非仅连通性。
- **测试**：新增 SearXNG 韧性（引擎故障、实例兜底、自适应翻页、超时预算、排序 tiebreak、doctor 降级）与 per-key TTL 用例，共 349 例通过。

### 2.13.2

- **修复（镜像启动崩溃）**：pyproject.toml 的 setuptools py-modules 未声明 2.13.0 新增的 smart3w_auth / smart3w_budget，wheel 与 Docker 镜像内缺少这两个模块，smart3w-mcp 启动即报 ModuleNotFoundError: No module named smart3w_auth。已补齐声明，并在 CI 的发行包内容校验中逐个断言 py-modules 声明的模块都出现在 wheel 中，新增 tests/test_packaging.py 防止再犯。
- **加固（Docker）**：镜像构建阶段安装后执行 python -c "import mcp_server"，模块缺失时构建直接失败，而不是等容器启动才暴露。

### 2.13.1

- **鉴权改为可选**：不设置 `SMART3W_AUTH_TOKEN` 时服务不鉴权、直接开放（便于内网/自用部署），设置后仍启用 Bearer 校验与按 token 限流；移除了 2.13.0 的 fail-closed 启动限制与 `SMART3W_ALLOW_PUBLIC` 开关。
- 监听非回环地址且未配置 token 时，启动仅打印一条告警，不再拒绝启动；`docker compose` 中 `SMART3W_AUTH_TOKEN` 改为可选。
- 未启用 token 时，后台任务与 profile 归属统一为 `local`（不做多租户隔离）。

### 2.13.0

- **安全（P0）**：MCP HTTP 服务内置静态 Bearer 鉴权与按 token 限流（`SMART3W_AUTH_TOKEN` / `SMART3W_AUTH_TOKENS` / `SMART3W_AUTH_RATE_LIMIT`）；默认监听地址改为 `127.0.0.1`，绑定非回环地址而无 token 时 fail-closed 拒绝启动；`/healthz` 免鉴权探活。鉴权 token 不再下发给 fetch.sh/curl/浏览器子进程。
- **隔离（P0）**：后台任务（`smart3w_job`）与浏览器 profile 按 token owner 隔离，跨 owner 查询/取消返回 `JOB_NOT_FOUND`，不再泄露任务是否存在。
- **资源预算（P0/P1）**：新增请求级总预算 `SMART3W_REQUEST_BUDGET_SECONDS` 与并发闸门 `SMART3W_MAX_CONCURRENT_FETCHES`；`smart3w_crawl` / `smart3w_extract` / 搜索即读按总字节预算 `SMART3W_MAX_FETCH_OUTPUT_BYTES` 截断并返回 `truncated_by_budget`；`smart3w_extract` 补齐全局 deadline。
- **解析（P1）**：DOCX/PPTX 表格渲染增加行/列/单元格/文本上限，避免小文档放大成超大输出；Sitemap 工具返回结构化 `urls`/`count`/`truncated`/`errors`，同时保留 `output` 文本。
- **可见性（P1）**：Chrome/Playwright 渲染失败时把子进程 stderr 尾部带回日志；profile 保存失败不再静默吞掉，返回 `profile_saved=false` 与 `PROFILE_SAVE_FAILED`。
- **可靠性（P1/P2）**：provider 返回 401/403 视为配置错误并跳过（继续 fallback 且记录 `provider_skipped`）；provider 请求不再跟随重定向，避免鉴权头被转发到其他主机；DNS 解析失败默认拒绝（`SMART3W_ALLOW_UNRESOLVED=1` 可放行）；`fetch.sh` 使用私有临时目录并在 EXIT 时清理。

### 2.12.0

- **搜索（DeepSeek Search 契约对齐）**：`intent` 作为 `ori_question` 发送（截断 128 字符）；`snippet` / `summary` / `content` 三层文本分别保留；`language` / `time_range` 映射为 `lang:` / `after:YYYY-MM-DD` 操作符，语言取主代码（`zh-CN`→`zh`、`en-US`→`en`）；`authority=-1` 或越界值视为未知并回退域名规则，合法值 `0` 保留；查询总长裁剪到 128 字符，空查询返回 `INVALID_QUERY`。
- **搜索（provider 信号）**：DeepSeek / Tavily 结果新增 `provider_score`、`provider_signal`（0-1）与 `quality`（high/medium/low），仅作为同分 tiebreaker；原有相关性、权威、时效、共识权重不变。
- **测试与文档**：新增 provider 契约、语言/时间映射、空查询、authority 边界与同分排序测试，共 303 例通过；README、SKILL.md 与 MCP 工具说明同步更新。

### 2.11.5

- **修复（Docker 镜像构建）**：Dockerfile 的顶层模块 COPY 列表未包含 2.11.4 新增的 `smart3w_query.py`、`smart3w_rank.py`、`smart3w_search_providers.py`、`smart3w_eval.py` 与 `eval/` 目录，导致镜像内 `pip install --no-deps .` 报 `package directory 'eval' does not exist` 并构建失败。改为通配符复制所有 `smart3w_*.py` 并复制 `eval/`，后续新增模块不再需要改 Dockerfile。
- **说明**：2.11.4 的源码与 wheel/sdist 不受影响；仅 Docker 镜像构建失败，请使用 2.11.5 镜像。

### 2.11.4

- **搜索（P0 统一契约与重排）**：新增查询操作符解析（`site:` / `-site:` / `lang:` / `after:` / `before:` / `"phrase"` / `-term`）；搜索结果统一输出 `rerank_score`（0-3）、`authority`、`summary`、`published_at`、`site_name`、`provider`，按相关性 0.45、域名权威 0.25、时效性 0.15、引擎共识 0.15 重排，并做近重复合并与同域来源多样性限制。
- **搜索（P1 正文复用与评估）**：`need_content=true` 或 `read_top>0` 时复用 provider 已返回正文（`read_reused`），避免二次抓取；`read_top` 仍并行抓取且默认遵守 robots。新增 40 条真实查询评估集 `eval/search_queries.json` 与 `scripts/search_eval.py`，可计算 Hit@K、MRR、域名/术语命中率并用 `--fail-under` 做门禁。
- **搜索（P2 provider 抽象）**：新增 `smart3w_search_providers.py`，支持 SearXNG、DeepSeek Search、Tavily、Brave；环境变量 `SMART3W_SEARCH_PROVIDER` / `SMART3W_SEARCH_FALLBACKS` 控制默认与降级，单次调用可传 `provider` / `fallback` / `intent`；无 key 的 provider 自动跳过，仅对 408/409/425/429/5xx/超时等可重试错误降级。
- **打包与测试**：新增模块与评估集纳入 wheel/sdist；补齐查询解析、重排、provider 映射、MCP 接线、核心 fallback、评估器测试，共 293 例 Python 测试通过。

### 2.11.3

- **新增（发布时间）**：搜索与抓取结果新增 `published_at` / `published_at_source`。搜索侧透传 SearXNG 的 `publishedDate` 等字段；抓取侧从 JSON-LD（`datePublished` / `dateCreated` / `uploadDate`）、OpenGraph/meta（`article:published_time`、`pubdate`、`date`、`dc.date.issued` 等）和 `<time datetime>` 提取，统一为 ISO 8601；无可靠声明时省略字段，不猜测。
- **传播范围**：`smart3w_fetch`、`smart3w_search(read_top)`、`smart3w_extract` 与 `smart3w_crawl` 结果均可携带发布时间；CLI `fetch.sh` 新增 `--meta-out` 侧车输出，供 MCP 层读取。
- **测试**：新增发布时间归一化、元数据优先级、JSON-LD `@graph`、`time` 回退、SearXNG 透传、侧车清理与抓取传播测试，共 260 例 Python 测试通过。

### 2.11.2

- **安全（浏览器抓取 SSRF/WebSocket）**：`scrapling_extract.py` 在浏览器导航前安装 Playwright `page.route`，`smart3w_interact.py` 同时拦截 HTTP(S)、WebSocket 与非 http(s) 协议（仅放行 `data/blob/about`）；初始 URL 先过 URL 策略，阻断重定向/页面内请求跳到内网。
- **安全（文档解压炸弹）**：ZIP 条目数与解压总量检查提前到 `namelist()` 之前；PDF/XLSX/CSV/PPTX 增加输出文本、行列、单元格上限（`SMART3W_MAX_DOCUMENT_TEXT_BYTES` 默认 10MB 等），Rust sidecar 与 Python 回退保持一致。
- **安全（DNS rebinding）**：Python HTTP 与 curl 抓取默认固定首次解析到的公网 IP（`SMART3W_DNS_PIN=0` 可关闭），并在 curl 下载完成后再次校验文件大小；代理模式按设计跳过本地 DNS。
- **修复（Rust sidecar）**：升级 `pdf-extract 0.12` / `calamine 0.38` / `lopdf 0.42+`，PDF 不再二次全量解析；XLSX 读取 `<dimension>` 预检稀疏超大表；Excel 日期输出统一为 `YYYY-MM-DD HH:MM:SS`；HTML 快路径提升懒加载图片 `data-src`；`smart3w_rust.doctor()` 改为真实执行探测。
- **修复（参数与任务）**：`smart3w_search` 的 `read_top` 改为并行抓取并默认遵守 robots；`smart3w_crawl` 增加总 deadline（`SMART3W_MAX_CRAWL_SECONDS`）；后台任务按结果 `success` 标记完成/失败，落盘结果过大时截断；curl 引擎补硬字节上限。
- **修复（其他）**：CSV 编码探测限定候选集并支持 Big5/Shift-JIS/CP1252/UTF-16；`same_site` 比较端口；`fetch.sh` 用 ZIP 内容识别 OOXML；健康检查统一端口归一化；发布 workflow 改为先 load+smoke 再 push，并校验 tag 与版本一致；新增 PR CI（3.10/3.11/3.12 + Rust 测试）。
- **测试**：新增文档上限、稀疏 XLSX、Big5 CSV、DNS pin、crawl deadline、任务持久化、Rust 单元测试等，共 250 例 Python 测试 + 3 例 Rust 测试通过。

### 2.11.1

- **修复（crawl 错误码）**：`smart3w_mcp_tools/crawl.py` 使用 `srv.is_rate_limited` 但主服务未导入，失败路径会抛 `AttributeError` 并把原始 `FETCH_FAILED` 误报为 `INTERNAL_ERROR`；补齐导入并加回归测试。
- **安全（SSRF fail-closed）**：代理模式下 DNS 解析失败不再放行，改为拒绝；显式 `SMART3W_ALLOWED_HOSTS` 命中的主机保持放行，避免 DNS 故障时绕过 SSRF 检查。
- **安全（ZIP 解压炸弹）**：Office/文档解析新增解压后总大小与条目数上限，默认 `SMART3W_MAX_UNCOMPRESSED_DOCUMENT_BYTES=200MB`、最多 10000 个条目，超限返回明确错误。
- **测试**：新增 crawl 错误码、代理 DNS fail-closed、ZIP 炸弹拒绝回归测试；共 235 例通过。

### 2.11.0

- **架构（拆分 MCP 工具层）**：把原 1800 行的 `mcp_server.py` 拆为 `smart3w_mcp_tools/` 包（search/fetch/map/crawl/extract/jobs/interact/sitemap/doctor），`mcp_server.py` 保留运行时常量、抓取管线、任务管理与启动入口，并保持原有可 patch 名称与工具注册，外部行为不变。
- **可靠性（异步任务持久化）**：后台任务状态写入 `SMART3W_JOB_STATE`（默认 `~/.smart3w/jobs.json`），重启后把未完成的 `queued`/`running` 任务标记为 `failed`，避免永久占用与假 running；`cancel_event` 等运行期对象不落盘。
- **重构（抓取实现收敛）**：SSRF/robots/重定向/代理/下载上限等逻辑统一收敛到 `scripts/smart3w_http.py`，新增 `--engine curl`；`fetch.sh` 的 curl 策略改为薄封装，不再维护第二套逐跳安全策略。
- **质量（类型检查）**：接入 `mypy`，覆盖主服务与工具包；CI 增加 `uv run mypy`。
- **测试（真实浏览器）**：新增 Playwright 真实浏览器集成测试，覆盖点击/填写/跳转与 SSRF 守卫；无 Chrome 环境自动跳过。
- **CI（Rust 门禁）**：CI 增加 `cargo build --release --locked` 与 `cargo test --release --locked`，防止 Rust sidecar 编译回归。
- **部署**：`docker-compose.yml` 增加 `SMART3W_JOB_STATE` 与任务状态持久卷 `./smart3w_data:/data/jobs`。

### 2.10.0

- **安全（浏览器请求守卫）**：`smart3w_interact` 改为 `context.route` 统一拦截初始页面、点击打开的新页面与弹窗；默认阻断 Service Worker（`SMART3W_ALLOW_SERVICE_WORKERS=1` 可放开），避免绕过 SSRF/allowlist 校验；新增 `SMART3W_INTERACT_MAX_SECONDS`（默认 300s）限制单次交互总时长。
- **安全（容器）**：Docker 镜像改为非 root 用户运行（默认 uid/gid 10001），Chrome 不再因 root 自动加 `--no-sandbox`；`/data/profiles` 预先创建并授权，健康检查按 `SMART3W_HOST` 动态选择探测地址；`docker-compose.yml` 同步并补充宿主机目录属主说明。
- **安全（robots）**：`fetch.sh` 在进入任何抓取策略前统一检查入口 URL 的 robots.txt；Python HTTP 抓取按 `MAX_ATTEMPTS` 重试；移除按 `PK` 魔数误判任意 zip 为 Office 文档的逻辑。
- **健壮性（抓取上限）**：新增 `SMART3W_MAX_FETCH_SECONDS`、`SMART3W_MAX_SUBPROCESS_OUTPUT_BYTES` 与 `SMART3W_MAX_DOCUMENT_BYTES`；子进程输出写临时文件并限量读取；递归爬取队列改为 `deque` 并设上限，超限标记 `truncated`。
- **健壮性（解析）**：PDF 解析 pypdf 失败时回退 pdfplumber；CSV/Office 文档增加输入大小检查；HTML 段落保留换行、表格展开 rowspan/colspan、charset 探测范围扩大到 1MB；DNS 解析增加超时与线程隔离。
- **修复（缓存语义）**：抓取缓存 TTL 提升到与 `max_age_seconds` 承诺一致的 7 天；`SMART3W_TIMEOUT` 统一为 `fetch` / `crawl` / `extract` 默认超时。
- **依赖**：显式声明 `lxml` 与 `markdownify`，避免依赖传递带来的隐式缺失。

### 2.9.2

- **版本号单一来源**：新增 `smart3w_version.py`，运行时、`pyproject.toml` 动态版本、User-Agent 与文档副本统一以该模块为准；README badge、SKILL.md 与版本号一致性由 `tests/test_version.py` 校验。
- **启动日志**：MCP 服务启动时向 stderr 打印一行 INFO 日志，包含 `version`、`commit`、`build_time`、`transport`、`endpoint`、`python`；未注入构建信息时显示 `unknown`，不阻塞启动。
- **镜像构建信息**：Dockerfile 支持 `SMART3W_BUILD_COMMIT` / `SMART3W_BUILD_TIME` 构建参数；CI 在 tag 构建时自动注入，并为镜像写入 OCI revision/created 标签。
- **CI 校验**：容器冒烟测试新增断言，镜像内 `_build_info()['commit']` 不得为 `unknown`。
- **部署配置**：`docker-compose.yml` 镜像 tag 支持 `SMART3W_IMAGE_TAG`，默认 `latest`，生产环境可固定版本。
- **文档**：README 补充启动日志、构建信息注入、镜像 tag 固定与版本号单一来源说明。
- **测试**：新增启动日志、构建信息与版本一致性测试，共 221 例通过。

### 2.9.1

- **安全（scrapling 最终 URL 复检）**：`fetch` / `stealthy` 改走内置 `scripts/scrapling_extract.py` 包装器，抓取完成后把最终 URL 写入侧车并由 `fetch.sh` 按同一套 allowlist/SSRF 策略复检；命中私网或非法目标时删除结果并返回安全拒绝（`SSRF_BLOCKED`），不再把重定向后的内网地址当普通抓取结果返回。仍无法阻止已经发出的请求，公网部署必须同时配置出站网络策略。
- **安全（SearXNG 实例地址）**：搜索实例地址和重定向目标改为统一的 URL 形状/协议校验（长度、控制字符、端口、userinfo、scheme），不拦私网实例；非法形状或重定向直接拒绝。
- **站点发现（`smart3w_map` 成功语义固定）**：`success` 统一为 `count > 0`；新增 `complete` / `partial`，来源错误或截断时 `partial=true`、`complete=false`；无任何 URL 时 `success=false`、`error_code=MAP_FAILED`；搜索错误从 `sitemap_errors` 拆到独立 `search_error`。
- **修复（Windows/MSYS 侧车路径）**：MSYS/Cygwin 下不再使用原生 `timeout.exe` 包裹浏览器抓取，避免 `/tmp/...` 被重解析为 `D:\tmp\...` 导致最终 URL 侧车丢失；改由 scrapling 自身 `--timeout-ms` 控制。
- **文档**：新增反向代理 + API Key 部署示例；同步更新 `SKILL.md` 的 fetch/stealthy 与 map 语义说明。
- **测试**：新增 scrapling 包装器侧车、搜索重定向形状、map success/partial/complete 回归测试，共 213 例通过。

### 2.9.0

- **新增（Rust 加速后端）**：内置独立 Rust sidecar 二进制 `smart3w-rs`，用于 CPU 密集环节：
  - `html2md` / `wechat2md`：scraper 选主内容容器 + html2md 渲染，替代纯 Python readability 路径
  - `pdf2md`：pdf-extract 抽取文本 + lopdf 统计页数
  - `xlsx2md` / `csv2md`：calamine 读表格、csv 解析，统一渲染 Markdown 表格
- **零风险降级**：新增 `smart3w_rust.py` 桥接层（子进程 + JSON 信封），二进制缺失/超时/失败时自动回退纯 Python；`SMART3W_RUST=auto|on|off` 与 `SMART3W_RS_BIN` 控制
- **CSV 支持**：`smart3w_document` 新增 CSV 识别与解析（`text/csv`、`application/csv`、`.csv`），`fetch.sh` 文档路径同步支持
- **Docker**：`Dockerfile` 改为多阶段构建（Rust 编译阶段 → Python 运行阶段），镜像自带二进制
- **自检**：`smart3w_doctor` 返回新增 `rust` 字段（可用性 / 路径 / 版本）
- **测试**：新增 `tests/test_smart3w_rust.py` 与 `tests/test_document_csv.py`

### 2.8.1

- **安全（curl 重定向）**：curl 回退移除 `-L`，改为手动逐跳读取 `Location` 并在每一跳重新执行 allowlist/SSRF 校验；策略拒绝不再被降级为普通抓取失败
- **安全（URL 形状）**：新增 `url_shape_error`，对每个 URL 校验长度、控制字符、端口、userinfo 与协议；`smart3w_map` 与 `smart3w_interact` 的同 origin 策略缓存不再跳过这些检查
- **安全（下载上限）**：新增 `SMART3W_MAX_DOWNLOAD_BYTES`（默认 50MB），Python HTTP 检查 `Content-Length` 并流式限流，curl 使用 `--max-filesize`；超限返回明确错误
- **修复（参数校验）**：fetch/map/crawl/extract/job/interact/sitemap 的布尔参数统一校验，字符串 `"false"` 不再被当作真值；`smart3w_map` 在三个来源全部关闭时返回 `INVALID_ARGUMENT`
- **修复（错误码）**：递归 crawl 未取得任何页面时补 `CRAWL_FAILED`；crawl 早期参数校验（`max_depth`/`max_pages`/`timeout`/`max_length`/`concurrency` 等）与 sitemap 非法 `max_urls` 统一补 `INVALID_ARGUMENT`
- **修复（启动参数）**：`MCP_TRANSPORT` 非法值直接报错，`MCP_PATH` 为空时回退 `/mcp`
- **修复（文档解析）**：加密 PDF 空密码解密失败时返回“PDF 已加密”，不再误报扫描件；`document_extract` 写输出失败返回 1 而非 traceback
- **测试/模块**：新增 URL 形状、策略缓存、curl 逐跳、下载上限、布尔参数、加密 PDF 等回归测试，共 193 例通过

### 2.8.0

- **平台升级**：MCP Python SDK 从 1.x 升级到 2.3，服务端从 `FastMCP` 迁移到 `MCPServer`（`from mcp.server import MCPServer`）；9 个工具的名称、参数与返回结构保持不变
- **启动参数**：`host` / `port` / `streamable_http_path` 从构造函数移到 `mcp.run(transport="streamable-http", ...)`；stdio 模式行为不变
- **依赖**：`mcp>=2.3.0,<3`（撤销 2.7.3 的 `<2` 上限），`uv.lock` 与 `requirements*.txt` 同步更新；新增 3 个迁移回归测试，共 167 例通过

### 2.7.3

- **安全（SSRF）**：`smart3w_map` 与 `smart3w_interact` 的逐跳策略缓存从 hostname 改为 `(scheme, netloc)`，并在缓存前完整校验端口、userinfo 与协议，避免同一主机上的非法 URL 复用已通过的校验结果
- **安全（重定向）**：robots.txt 加载改用 `PolicyRedirectHandler`，每次重定向先做 SSRF/主机白名单校验；Sitemap 重定向处理复用同一基类
- **修复（crawl/extract）**：先 `strip()` 再校验 URL，避免带首尾空格的合法 URL 被误判为非法；重复计数只统计有效 URL
- **修复（任务状态）**：`FetchCancelledError` 现在记为 `cancelled` 而不是 `failed`；任务表增加上限（保留 50 个），超出返回 `JOB_LIMIT`
- **修复（内容协商）**：`compress=false`、链接发现与结构化抽取请求 HTML，避免站点返回 Markdown 导致选择器失效；`compress=true` 仍允许 Markdown
- **修复（文档识别）**：HTML 响应不再因 Content-Type/扩展名被误判为 PDF
- **修复（交互）**：macOS 滚动改用 `Meta+ArrowUp/Down`；移除 `_require_text` 冗余返回
- **修复（参数/错误码）**：`sitemap(recursive)` 与 `doctor(check_search)` 增加布尔校验；crawl/extract 全部失败时返回 `CRAWL_FAILED` / `EXTRACT_FAILED`
- **测试/模块**：新增 13 个回归测试，共 164 例通过

### 2.7.2

- **后台任务**：修复 `smart3w_crawl(run_async=true)` 取消不及时的问题；取消信号现在会中断正在进行的单页抓取，并终止抓取子进程树（POSIX 进程组 / Windows `taskkill /T /F`）
- **测试/模块**：新增真实子进程取消与异步 crawl 取消测试，共 151 例通过

### 2.7.1

- **隐私**：将 README、Dockerfile、compose 与默认配置中的私有部署域名替换为 `example.com` 占位；`.env` 加入 `.gitignore`
- **部署**：默认 `SEARXNG_INSTANCE` 改为占位值，部署时请通过 `.env` 或环境变量设置真实地址

### 2.7.0

- **浏览器交互（P2）**：新增 `smart3w_interact`，使用真实 Chrome 执行 goto / click / click_text / fill / press / select / check / uncheck / wait / wait_for_load / scroll 声明式动作，不执行任意 JavaScript
- **登录状态**：支持 `profile` 持久化 Cookie/localStorage、`cookies` 注入与 `return_cookies` 导出，可完成登录后继续抓取
- **安全**：每个浏览器请求逐跳复用 SSRF/主机白名单检查，`goto` 预检，robots 可选；未知动作、超长选择器与非法 profile 直接拒绝
- **测试/模块**：新增 `smart3w_interact.py` 与 11 个测试，共 149 例通过

### 2.6.1

- **站点发现修复**：`smart3w_map` 始终把站点根 URL 计入结果，避免没有 sitemap/站内链接的站点返回空结果

### 2.6.0

- **正文筛选（P2）**：`smart3w_fetch` 新增 `query` 与 `max_tokens`，按查询词对正文段落打分筛选，返回 `filter` 统计与 `original_length`，避免把整篇长文塞入上下文
- **缓存新鲜度（P2）**：`smart3w_fetch` 新增 `max_age_seconds`，`0` 强制跳过缓存、`>0` 限制缓存年龄；命中缓存时返回 `cache_age`
- **测试/模块**：新增 `smart3w_content.py` 与 10 个测试，共 138 例通过

### 2.5.0

- **站点发现（P1）**：新增 `smart3w_map`，合并 robots.txt/sitemap、首页链接与可选搜索结果，支持同站过滤、路径包含/排除与来源统计
- **递归抓取（P1）**：`smart3w_crawl` 新增 `seed_url` + `max_depth`/`max_pages` BFS 站点抓取，保留原显式 URL 列表模式；所有发现链接均复用 `url_policy_error` 做 SSRF/allowlist 校验
- **结构化抽取（P1）**：新增 `smart3w_extract`，按 CSS / XPath schema 并发抽取字段，返回 `data` / `missing`
- **异步任务（P1）**：`smart3w_crawl(run_async=true)` 返回 `job_id`；新增 `smart3w_job` 查询进度、结果与取消（进程内任务，重启丢失）
- **测试/模块**：新增 `smart3w_discovery.py` 与 14 个测试，共 128 例通过

### 2.4.0

- **搜索读正文**：`smart3w_search` 新增 `read_top`（0-5）与 `content_max_chars`（0-200000），可直接读取前 N 条搜索结果正文，返回 `content` / `content_truncated` / `content_total_length` / `effective_url` / `read_error` / `read_error_code`，顶层 `read_top` / `read_succeeded` / `read_failed`，避免 Agent 多次往返抓取；基础搜索结果缓存仍只存无正文版本
- **文档解析**：`smart3w_fetch` 自动识别并解析 PDF / DOCX / XLSX / PPTX 为 Markdown，返回 `format` / `pages` / `sheets` / `slides` / `paragraphs` / `tables` / `chars` / `document`；旧版 `.doc/.xls/.ppt` 明确报错，扫描件提示需要 OCR
- **Windows 兼容**：MCP 调用 bash 时显式解析 Git/MSYS2 bash，避免命中 System32 WSL；修复 MSYS bash 数组吞 Windows 路径反斜杠
- **依赖/自检**：新增 pypdf、python-docx、openpyxl、python-pptx 依赖；doctor 增加文档解析模块检查

### 2.3.2

- **代理出口**：新增 `SMART3W_PROXY_URL`，Python HTTP、curl、scrapling 统一使用显式代理
- **代理侧 DNS**：新增 `SMART3W_TRUST_PROXY_DNS=1`，在配置可信代理时跳过主机名本地 DNS 检查；直接 IP 与 localhost 仍拦截
- **SOCKS 支持**：`httpx[socks]` 依赖，支持 SOCKS 代理；`socks5h` 在 Python 路径规范为 `socks5`
- **NO_PROXY**：命中 `NO_PROXY` 的目标仍执行严格本地 SSRF 检查
- **Compose**：增加代理变量、`NO_PROXY` 与 `host.docker.internal` 示例

### 2.3.1（开发中）

- **SSRF 地址分类**：对齐官方 fetch，补充 `::/96`（IPv4-compatible IPv6）、`64:ff9b:1::/48`（NAT64 本地前缀）、`2001::/23` 与 IANA 公共例外
- **NAT64 处理**：well-known `64:ff9b::/96` 按嵌入 IPv4 判断，避免误拦公网 NAT64 地址
- **集成文档**：补充 MCP 客户端与 DSH 的 Streamable HTTP 配置；DSH 必须显式设置 `transport: streamable-http`

### 2.3.0（开发中）

- **抓取安全**：`get` / `smart` 默认改用 Python HTTP 抓取器，逐跳检查重定向的 SSRF 与 robots.txt；失败时回退 curl
- **Sitemap 安全**：Sitemap 下载增加逐跳重定向校验，避免先请求内网再拦截
- **主机白名单**：新增 `SMART3W_ALLOWED_HOSTS`，支持精确域名、IP 与 `*.example.com`
- **内容协商**：请求优先发送 `Accept: text/markdown`，站点直接返回 Markdown 时跳过 HTML 压缩
- **代理兼容**：Python 抓取器读取标准 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY`，并规范 `socks://` 为 `socks5://`
- **robots 语义**：401/403/5xx 视为完全禁止，其他 4xx 视为无规则

### 2.2.9 (2026-11-05)

- **安全（P0）**：修复 IPv4-mapped IPv6（`::ffff:127.0.0.1`）与 NAT64（`64:ff9b::/96`）地址绕过 SSRF 拦截；补齐 6to4 / Teredo / site-local 等特殊地址段
- **修复（P1）**：Sitemap Index 的类型标签错位（子 sitemap 被误标为 `[index]`），并兼容无 namespace 的 sitemap
- **修复（P1）**：正文压缩对 `<li><p>`、`<td><p>` 与嵌套列表重复输出；重写为递归渲染，嵌套列表正确缩进
- **修复（P1）**：MCP 子进程超时 / 缺少 bash 时抛出未捕获异常；现在返回结构化 `FETCH_TIMEOUT` / `FETCH_UNAVAILABLE`
- **修复（P1）**：批量抓取把非法 URL 计入“重复”，且结果顺序不稳定；新增 `invalid` / `invalid_count`，结果保持输入顺序
- **修复（P1）**：curl 仅按输出文件非空判定成功，可能把半截内容当成成功；改为同时校验 curl 退出码
- **修复（P1）**：输出目录不存在时 `mv` 失败仍返回成功；现在自动创建目录并在写入失败时返回非零
- **修复（P1）**：Windows/venv 下硬编码 `python3` 导致压缩/搜索不可用；新增 `SMART3W_PYTHON`，MCP 自动传入当前解释器
- **修复（P2）**：robots.txt 检查在持有锁时发起网络请求，慢站点会阻塞其他域名；改为锁外加载 + 失败短 TTL 缓存
- **修复（P2）**：`normalize_url` 丢失 IPv6 方括号；`ssrf_blocked` 处理 zone id / 控制字符 / 非法端口
- **架构（P1）**：新增 `smart3w_core.py`，MCP 的 `smart3w_search` / `smart3w_sitemap` 改为直接调用核心模块，去掉“MCP → bash → Python”双重子进程；`fetch.sh` 仅保留抓取策略
- **功能（P1）**：Sitemap 支持 `--recursive` / `recursive=true` 递归展开 Index（最多 2 层）；搜索支持 `pageno` 自动翻页（最多 10 页）
- **健壮性（P2）**：限速器域名表增加容量上限；robots UA 支持 `SMART3W_ROBOTS_UA` 覆盖；`--attempts` 作为 `--retry` 同义参数
- **健壮性（P2）**：核心函数增加非字符串/非整数入参保护；修复混合类型 `engines` 排序崩溃；CLI `search` 失败返回非零退出码；Sitemap 子项失败改为跳过并提示；doctor 在解释器缺失时给出明确提示
- **构建**：修复 buildx 同时设置 `push` 与 `load` 导致的 CI 失败；新增 CI（lint + 测试 + 打包校验）；wheel 现在包含 `scripts/`，新增 `smart3w-mcp` 入口
- **文档**：补齐 MCP 工具表、开发流程、环境变量与安全边界说明

### 2.2.8 (2026-09-07)

- **安全（P0）**：修复 SSRF 重定向绕过——curl 抓取限制最大重定向数（10）并捕获最终 URL，`smart3w_fetch` 对重定向目标做二次 SSRF 校验，命中内网/保留地址时**不返回任何内容**（`error_code: SSRF_BLOCKED`）；`smart3w_sitemap` 同样校验重定向后的最终 URL
- **架构（P1）**：抽取公共 `smart3w_url_utils.py`，统一 URL 规范化、追踪参数过滤与 SSRF 检查，消除 `smart3w_fetch_utils.py` 与 `scripts/smart3w_utils.py` 的重复实现
- **可观测性**：`smart3w_fetch` 成功结果新增 `effective_url` 字段（跟随重定向后的最终 URL）
- **测试**：新增重定向 SSRF 拦截、最终 URL 捕获与公共模块复用测试

### 2.2.7 (2026-09-07)

- **安全（P0）**：新增 SSRF 防护，`smart3w_fetch` / `smart3w_crawl` / `smart3w_sitemap` 默认拦截解析到内网/保留/特殊用途地址的目标（`SMART3W_ALLOW_PRIVATE_IPS=1` 可关闭，仅限内网可信环境）
- **MCP 结构化输出（P1）**：全部工具返回值从 JSON 字符串改为结构化 `dict`，MCP Schema 自动生成真实 JSON 字段定义，LLM 调用更可靠
- **搜索缓存（P1）**：`smart3w_search` 新增 TTL 结果缓存，相同查询/参数组合 300 秒内秒回（命中时带 `cached: true`）
- **搜索元数据（P1）**：透传 SearXNG 的 `answers` / `corrections` / `suggestions` / `infoboxes`，仅在存在时附加
- **Sitemap 错误语义**：`cmd_sitemap` 解析失败时错误走 stderr 并以非零退出码返回，MCP 层可正确返回结构化错误

### 2.2.6 (2026-09-06)

- **修复**：Docker 镜像漏复制 `smart3w_fetch_utils.py` 导致容器启动报 `ModuleNotFoundError`，现已修复
- **CI 增强**：Docker 构建后新增容器启动 smoke test（`import mcp_server`），防止此类"构建通过但启动失败"的问题再次漏网

### 2.2.5 (2026-09-06)

- **搜索增强**：`smart3w_search` 新增 `language/time_range/categories/safesearch/engines` 参数；支持 `SEARXNG_INSTANCES` 多实例故障转移；结果按 URL 去重并补充 `score/engines/positions` 字段
- **批量抓取**：新增 `smart3w_crawl` 工具，支持并发、URL 去重、robots.txt 检查、按域名限速、429 指数退避
- **抓取治理**：`smart3w_fetch` 新增 TTL 去重缓存（`use_cache`）与 robots 选项（`respect_robots`），URL 规范化自动去除追踪参数
- **依赖锁定**：新增 `pyproject.toml` + `uv.lock`，`requirements*.txt` 由锁文件导出（钉死版本），杜绝 mcp 2.x 类事故重演；CI 增加 `uv lock --check` 与 `ruff` 静态检查
- **运维**：Dockerfile / docker-compose 增加 HEALTHCHECK 健康检查
- **测试**：新增抓取治理与搜索增强单元测试（共 23 例）

### 2.2.4 (2026-09-05)

- **MCP 结构化输出**：`smart3w_fetch` 返回 JSON（`success/url/mode/method/content/total_length/chars_returned/truncated/log`），新增 `max_length`、`start_index` 参数
- **内容保真**：正文压缩保留链接 `[text](href)`、列表、表格、代码块与行内格式
- **质量保障**：新增 `tests/` 单元测试（压缩、搜索、SSL 上下文），CI 构建前自动运行

### 2.2.3 (2026-09-05)

- **修复**：锁定 `mcp>=1.6.0,<2`，避免 pip 安装 mcp 2.x 导致 `mcp.server.fastmcp` 缺失、MCP 服务启动崩溃

### 2.2.2 (2026-09-05)

- **修复**：抓取全部失败时不再误报成功，正确返回失败退出码
- **修复**：MCP 子进程超时与 smart 降级链路时长匹配（重试/降级不再被提前杀死）
- **修复**：日志改走 stderr，`search` 输出恢复为纯 JSON
- **安全**：默认恢复 TLS 证书校验（`SMART3W_SSL_VERIFY=0` 可关闭）；curl 增加 `-f` 校验 HTTP 状态码
- **重构**：搜索 / Sitemap / 正文压缩逻辑抽离为 `scripts/smart3w_utils.py`，修复微信正文段落重复输出
- **工程**：MCP 层增加 URL 与参数校验；修复 Docker 中 Chrome 符号链接环；CI 仅 tag push 时更新 `latest`

### 2.2.1 (2026-06-08)

- **MCP 传输修复**：从 SSE 切换为 Streamable HTTP，修复远程部署下 session 丢失问题
- **端点更新**：Hermes 通过 `/mcp` 端点接入
- **Compose 更新**：默认使用 `kid941005/smart3w-mcp:latest`

### 2.2.0 (2026-06-08)

- **Docker + MCP 封装**：新增 `Dockerfile`、`mcp_server.py`、`requirements.txt`
- **暴露 5 个 MCP 工具**：`smart3w_search`、`smart3w_fetch`、`smart3w_crawl`、`smart3w_sitemap`、`smart3w_doctor`
- **Hermes 可直接调用**：通过 Streamable HTTP `/mcp` 端点暴露，配置 `mcp_servers.smart3w` 即可接入
- 镜像推送至 `kid941005/smart3w-mcp` 和 `ghcr.io/kid941005/smart3w-mcp`

---

## 许可证

MIT License
