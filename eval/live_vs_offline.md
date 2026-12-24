# Smart3W 真实基准 vs 离线夹具对比与结论（v2.24.0）

> 数据来源：`eval/live_benchmark_report.json` / `.md`，`generated_at=2026-12-24T03:27:35+00:00`，运行时 Smart3W `2.24.0`，manifest `smart3w-live-benchmark-v1`。离线数字来自仓库同一版本的确定性夹具。真实评测是显式 `--live` 的小样本单轮观测，不构成任意站点或长期质量的保证。
> 范围：仅匿名免 Key 档，不读取任何 `.env`、profile 或 API Key，不调用付费档；所有指标来自本次实际运行。

## 1. 结论摘要

- **智能抓取路线已在真实页面验证**：本轮 `smart` 7/7 成功（Recall/Accuracy/Structure 均 1.0），其中 3 个 JS 类样本 3/3，显式 `fetch` 2/2。`get` 为 5/7，JS 类仅 1/3。相比本会话早期 v2.22 观测（`smart` 5/7、显式 `fetch` 0/2），提升来自三处修复：页面质量门控识别 SPA 空挂载点/内嵌 Loading；Scrapling 路由回调改为同步，不再导航挂死；压缩不再输出隐藏脚本或隐藏 Loading。
- **收益伴随延迟**：`smart` 在 JS 类样本平均 9177ms、P95 18219ms，`get` 平均 3000ms；最慢的滚动加载页需真实浏览器升级。因此继续 HTTP-only 优先、按质量门控按需升级，不全局启用浏览器，不把 stealthy/验证码绕过作为默认。
- **搜索保持单源稳妥、多源可选**：`exa` 匿名档 nDCG@10 0.7232、MRR 0.75、成功率 4/4、平均 824ms；`fusion balanced` 0.6919、MRR 0.75、成功率 4/4、平均 1062ms、12 次上游调用且 2 条低置信。融合 nDCG 低 0.0313、延迟约 +28.9%、调用为 3 倍，当前证据不支持改为默认；Tavily 匿名 0/4 全 HTTP 429、AnySearch 0/4 全 HTTP 402，说明“匿名免费”不是无限或稳定可用。
- **离线与真实分布仍有差距**：离线 optimized 搜索 nDCG@5 0.9790、抽取综合 1.0、页面门控检测率 1.0；真实最佳单源 Exa nDCG@10 0.7232，`get` 则只恢复部分 JS 内容。离线夹具适合回归，不能替代真实站点、匿名限流和浏览器延迟观测。

## 2. 搜索：离线 vs 真实

| 套件 | 数据与设置 | 基线 | 优化/单源最佳 | 融合 |
|---|---|---|---|---|
| 离线搜索 | 5 条固定查询，k=5，固定候选 | nDCG@5 0.4952，MRR 0.3666，Hit@5 1.0 | optimized nDCG@5 0.9790，MRR 1.0 | nDCG@5 0.9790，MRR 1.0（同一确定性重排饱和） |
| 真实搜索 | 4 条公开查询、人工分级 qrels、k=10、匿名档 | Tavily/AnySearch 0/4 | Exa nDCG@10 0.7232，MRR 0.75，成功率 4/4 | nDCG@10 0.6919，MRR 0.75，成功率 4/4 |

离线与真实的查询、k、provider 与候选不同，不能直接相减当作提升效应量。离线优化版与融合同分来自同一小样本规则饱和；真实网络没有这种确定性。

### 2.1 真实搜索逐模式（2026-12-24 最新报告）

| 模式 | 成功/查询 | nDCG@10 | MRR@10 | Hit@10 | 平均 ms | P95 ms | 尝试调用 | 低置信 |
|---|---|---|---|---|---|---|---|---|
| tavily | 0/4 | 0.0 | 0.0 | 0.0 | 539 | 765 | 4 | — |
| exa | 4/4 | 0.7232 | 0.75 | 0.75 | 824 | 859 | 4 | — |
| firecrawl | 4/4 | 0.1863 | 0.25 | 0.25 | 996 | 1359 | 4 | — |
| anysearch | 0/4 | 0.0 | 0.0 | 0.0 | 465 | 625 | 4 | — |
| fusion（balanced） | 4/4 | 0.6919 | 0.75 | 0.75 | 1062 | 1375 | 12 | 2 |

- Tavily 4 条均 `HTTP 429`；AnySearch 4 条均 `HTTP 402`，对应成功/空结果按 0，失败仍计一次尝试。
- Exa 逐查询：`python-asyncio-docs` 0.9461、`mdn-http-caching` 1.0、`wikipedia-web-scraping` 0、`react-useeffect-docs` 0.9468；Firecrawl 仅 `python-asyncio-docs` 有命中 0.7453；AnySearch 全部失败。
- Fusion 参与来源 `exa + firecrawl + anysearch`，每条查询各尝试 3 个来源。逐查询 nDCG：`python-asyncio-docs` 0.9164、`mdn-http-caching` 0.9461、`wikipedia-web-scraping` 0、`react-useeffect-docs` 0.9049。Exa 在同一集合上 0.7232，因此融合仍低于最佳单源 0.0313；平均延迟 1062ms 对 824ms（+238ms，约 +28.9%），调用 4 对 12（3 倍）。
- 同日多次匿名运行中，Tavily 多次均被 429 限流、AnySearch 曾 2/4 成功随后 0/4（402）；Exa 的最佳单源表现较稳定但曾出现 3/4。融合结果也随上游可用性变化（本会话曾观测到 0.4553 至 0.6919 的不同 nDCG）。这些是重复观测到的波动证据，不是置信区间；不能据单轮确定长期最优 provider。
- 成本估算：manifest 对匿名档显式设 0 USD/次，4 次单源/12 次融合均估 $0。**不是供应商账单，也不是免费剩余额度**；Tavily 的 429、AnySearch 的 402 正说明匿名档有独立的限流/可用性约束。未使用付费档，未知费率应保持 null。

## 3. 抓取：离线 vs 真实

### 3.1 最新真实抓取汇总（仅预期成功样本；403 对照另计）

| 模式 | 成功/尝试 | 成功率 | 平均 Recall | 平均 Accuracy | 平均 Structure | 平均 ms | P95 ms | 浏览器尝试 | 浏览器失败 | 回退 |
|---|---|---|---|---|---|---|---|---|---|---|
| get（HTTP-only） | 5/7 | 0.7143 | 0.8214 | 0.9524 | 1.0 | 2545 | 3156 | 0 | 0 | 0 |
| smart | 7/7 | 1.0 | 1.0 | 1.0 | 1.0 | 4937 | 18219 | 2 | 0 | 0 |
| fetch（显式浏览器） | 2/2 | 1.0 | 1.0 | 1.0 | 1.0 | 6664 | 8812 | 2 | 0 | 0 |

通过需三项质量分均达到 manifest 阈值 0.8。Recall 为预期要点组恢复比例；Accuracy 惩罚禁止词（例如外壳脚本/隐藏 Loading）；Structure 检查标题、链接等结构期望。

| 子集 | get | smart | 显式 fetch |
|---|---|---|---|
| 静态 4 页（example、Python JSON docs、Wikipedia、MDN） | 4/4，三项质量 1.0，平均 2203ms | 4/4，三项质量 1.0，平均 1758ms，未用浏览器 | 未运行 |
| JS 类 3 页（quotes-js-data、quotes-scroll、TodoMVC React） | 1/3，Recall 0.5833、Accuracy 0.8889、平均 3000ms | 3/3，三项质量 1.0，平均 9177ms，浏览器 2 次均无失败 | 2/2，三项质量 1.0，平均 6664ms，浏览器 2 次均无失败 |

逐样本要点：

- `quotes-js-data`：原始 HTML 内嵌 JSON，get 与 smart 均经 `python-http` 恢复（3156ms / 2141ms，输出 3362 字节），无需浏览器。
- `quotes-scroll-js-shell`：get 只得到 HTTP 200 外壳并对 `Loading...` 扣分（Recall 0、Accuracy 0.6667，失败）；smart 经门控识别可疑并升级 `scrapling-http`，18219ms 得 1652 字节，三项 1.0；显式 fetch 8812ms 同样成功。
- `todomvc-react-spa`：get 缺少 rendered main heading（Recall 0.75，失败）；smart 升级 `scrapling-http` 7171ms 成功，显式 fetch 4516ms 成功。
- `http-403-failure-control`：get 按预期失败，HTTP 403、不产出正文（3625ms）；不计入期望成功质量均值。

### 3.2 v2.24.0 修复与量化变化

1. **同步 Playwright 守卫**：`scripts/scrapling_extract.py` 原将 `page.route`/`route_web_socket` 回调写为 async 函数，而同步 Playwright 不会 await，导致 HTTP 路由永不继续、导航超时（旧显式 fetch 0/2 各约 49 秒）。改为同步回调，并安全调度 WebSocket close、逐 URL 检查策略、按映射后 origin 缓存 DNS。修复后显式 fetch 2/2、浏览器尝试 2 次无失败。
2. **质量门控**：v2.23 空 SPA 挂载点/短页 Loading 规则对本轮两个真实外壳均生效。纯静态页仍由 `python-http` 返回，仅 JS 外壳触发 2 次升级；升级成功率 2/2，故 JS 类 smart 成功率由 get 的 1/3 提升到 3/3。
3. **可见 DOM 兜底和隐藏脚本过滤**：Rust/Readability 稀疏输出时保留可见 header/footer/footer 文案；检测到候选输出泄漏原始 script 的可执行标识符时改用仅可见 DOM 的 Markdown。滚动页最终输出去掉 appendQuotes/updatePage/Loading 等隐藏内容，Accuracy 由旧观测 0 提升到 1.0。检测器先剥离 JS 引号字符串/注释再统计标识符，避免误拒合法内联 JSON 数据页；`quotes-js-data` 与统一测试覆盖该非回归。

### 3.3 离线夹具对比

| 套件 | 离线 baseline | 离线 optimized | 最新真实观测 |
|---|---|---|---|
| 搜索排序 | nDCG@5 0.4952，MRR 0.3666 | nDCG@5 0.9790，MRR 1.0 | 最佳单源 Exa nDCG@10 0.7232，MRR 0.75；融合 0.6919 |
| 正文抽取（3 样本） | overall 0.5121，Cleanliness 0，Structure 0.0486 | overall 1.0，全维度 1.0 | 静态 4 页 get/smart 均三项 1.0；JS get 仅 1/3、smart 3/3、显式 fetch 2/2 |
| 页面质量（8 样本） | 检出率 0.6667，误报率 0.8，准确率 0.375 | 检出率 1.0、误报率 0、准确率 1.0 | 两个真实 JS 外壳均触发门控升级并经浏览器成功恢复；静态页无升级 |

离线正文优化版声明 Recall/Cleanliness/Structure 均 1.0；压缩比仅作描述，真实延迟与网络/匿名限流不包含在离线数字中。三类离线样本都由仓库手工标注，只适合回归与消融。

## 4. 优化结论与保留限制

1. **已落地并有效**：同步 Playwright 请求/WS 守卫；可见 DOM 兜底与隐藏脚本泄漏过滤（且不误伤内联 JSON）；门控升级。真实从 `smart` 5/7、显式 fetch 0/2 到 `smart` 7/7、显式 fetch 2/2。
2. **延迟是主要代价**：`smart` 全期望成功平均 4937ms、P95 18219ms，对 get 平均 2545ms、P95 3156ms；JS 类 smart 平均 9177ms。保持 HTTP-only 优先、按门控升级合理，不建议全局浏览器或默认 stealthy；后续可优化渲染等待条件（避免固定 load 等待）和滚动站点首屏/外层超时，但需保持公平评测、不绕过反爬。
3. **搜索继续可配置多源**：融合成功率可补足单源失败，但本轮 nDCG 未超过 Exa 且延迟、调用更高。保留单源 free/priority/auto 与显式 multi/deep 可选；扩大公开查询集到至少 20–30 条、每 provider 多轮重复，按质量、延迟、匿名额度可用性评估后再考虑默认。
4. **统计限制**：最新真实报告只有 4 条搜索、7 个期望成功页面+1 失败对照；单轮时点、无置信区间、无结果池化人工标注、无登录/滚动交互/Cookie。站点结构、匿名限流/额度、地区与代理会变化；`smart` 基准是 get + 质量门控 + 非 stealthy 显式浏览器路径，不证明所有真实站点或付费档。直接成本 $0 不是账单或剩余额度。
5. **离线夹具边界**：优化搜索 0.9790 与融合同分饱和，不代表真实网络融合更优；OCR/缓存/共享锁等其它 v2.23 生产化能力不在本轮 live 采样范围内，依赖各自自动测试/既有验证。

## 5. 复现

```powershell
$env:PATH='C:\Program Files\Git\bin;'+$env:PATH
$env:SMART3W_PYTHON=(Resolve-Path '.venv\Scripts\python.exe').Path
# 严格离线，不联网
.venv\Scripts\python.exe -m smart3w_benchmark
# 显式真实匿名小样本；会联网并可能消耗匿名免费额度，结果会波动
.venv\Scripts\python.exe -m smart3w_benchmark --live --write-report eval/live_benchmark_report.json
```

报告不含真实 Key、Cookie、请求头或完整正文；`--write-report` 同时输出 JSON 与同名 Markdown。真实数字以磁盘报告为准。
