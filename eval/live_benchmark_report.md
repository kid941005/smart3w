# Smart3W 真实公网基准报告（脱敏）

> 本报告来自显式启用的真实公网小样本实测，结果会随网站、地区、时间、匿名额度与网络环境变化；不构成对任意查询/网站的质量保证。所有指标均为该次样本的观测值，不含任何 API key、Cookie 或请求头。

- Smart3W 版本：2.24.0
- 生成时间（UTC）：2026-12-24T03:27:35+00:00
- manifest：smart3w-live-benchmark-v1
- 运行模式：live（offline=False, network_used=True, allow_live=True）
- 隐私：报告不包含页面正文、Cookie、请求头或 token；仅含公开 URL、内容 SHA256、UTF-8 字节数、指标、方法、延迟与脱敏错误摘要。fixture 仅保存公开页面脱敏截断摘录。

## 搜索：单源与融合（真实匿名免费档）

- providers：tavily, exa, firecrawl, anysearch；融合 providers：exa, firecrawl, anysearch；融合模式：balanced，预算 35.0s，k=10
- qrels：人工指定的公开官方/参考 URL 分级相关性；查询数 4。

### 逐模式汇总

| 模式/provider | 成功率 | nDCG@10 | MRR@10 | Hit@10 | 期望域名命中率 | 平均延迟 ms | P95 延迟 ms | 估算调用次数 | 估算直接成本 | 低置信查询 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| tavily | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 539 | 765 | 4 | USD 0.000000（估算） | — |
| exa | 1.0000 | 0.7232 | 0.7500 | 0.7500 | 0.7500 | 824 | 859 | 4 | USD 0.000000（估算） | — |
| firecrawl | 1.0000 | 0.1863 | 0.2500 | 0.2500 | 0.2500 | 996 | 1359 | 4 | USD 0.000000（估算） | — |
| anysearch | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 465 | 625 | 4 | USD 0.000000（估算） | — |
| fusion | 1.0000 | 0.6919 | 0.7500 | 0.7500 | 0.7500 | 1062 | 1375 | 12 | USD 0.000000（估算） | 2 |

### 逐查询结果

| 模式 | 查询 | 成功 | nDCG | MRR | Hit | 延迟 ms | 结果数 | 错误摘要（脱敏） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| tavily | python-asyncio-docs | 否 | 0.0000 | 0.0000 | 否 | 765 | 0 | ProviderError: api.tavily.com 返回 HTTP 429 |
| exa | python-asyncio-docs | 是 | 0.9461 | 1.0000 | 是 | 797 | 10 |  |
| firecrawl | python-asyncio-docs | 是 | 0.7453 | 1.0000 | 是 | 1359 | 10 |  |
| anysearch | python-asyncio-docs | 否 | 0.0000 | 0.0000 | 否 | 438 | 0 | ProviderError: api.anysearch.com 返回 HTTP 402 |
| fusion | python-asyncio-docs | 是 | 0.9164 | 1.0000 | 是 | 1375 | 10 |  |
| tavily | mdn-http-caching | 否 | 0.0000 | 0.0000 | 否 | 484 | 0 | ProviderError: api.tavily.com 返回 HTTP 429 |
| exa | mdn-http-caching | 是 | 1.0000 | 1.0000 | 是 | 844 | 10 |  |
| firecrawl | mdn-http-caching | 是 | 0.0000 | 0.0000 | 否 | 922 | 10 |  |
| anysearch | mdn-http-caching | 否 | 0.0000 | 0.0000 | 否 | 625 | 0 | ProviderError: api.anysearch.com 返回 HTTP 402 |
| fusion | mdn-http-caching | 是 | 0.9461 | 1.0000 | 是 | 1172 | 10 |  |
| tavily | wikipedia-web-scraping | 否 | 0.0000 | 0.0000 | 否 | 469 | 0 | ProviderError: api.tavily.com 返回 HTTP 429 |
| exa | wikipedia-web-scraping | 是 | 0.0000 | 0.0000 | 否 | 796 | 10 |  |
| firecrawl | wikipedia-web-scraping | 是 | 0.0000 | 0.0000 | 否 | 829 | 10 |  |
| anysearch | wikipedia-web-scraping | 否 | 0.0000 | 0.0000 | 否 | 406 | 0 | ProviderError: api.anysearch.com 返回 HTTP 402 |
| fusion | wikipedia-web-scraping | 是 | 0.0000 | 0.0000 | 否 | 859 | 10 |  |
| tavily | react-useeffect-docs | 否 | 0.0000 | 0.0000 | 否 | 438 | 0 | ProviderError: api.tavily.com 返回 HTTP 429 |
| exa | react-useeffect-docs | 是 | 0.9468 | 1.0000 | 是 | 859 | 10 |  |
| firecrawl | react-useeffect-docs | 是 | 0.0000 | 0.0000 | 否 | 875 | 10 |  |
| anysearch | react-useeffect-docs | 否 | 0.0000 | 0.0000 | 否 | 391 | 0 | ProviderError: api.anysearch.com 返回 HTTP 402 |
| fusion | react-useeffect-docs | 是 | 0.9049 | 1.0000 | 是 | 843 | 10 |  |

### 融合参与与降级证据

| 查询 | 尝试来源 | 成功来源 | 低置信 | 来源失败（脱敏） |
| --- | --- | --- | --- | --- |
| python-asyncio-docs | exa, firecrawl, anysearch | exa, firecrawl | 否 | anysearch: api.anysearch.com 返回 HTTP 402 |
| mdn-http-caching | exa, firecrawl, anysearch | exa, firecrawl | 是 | anysearch: api.anysearch.com 返回 HTTP 402 |
| wikipedia-web-scraping | exa, firecrawl, anysearch | exa, firecrawl | 否 | anysearch: api.anysearch.com 返回 HTTP 402 |
| react-useeffect-docs | exa, firecrawl, anysearch | exa, firecrawl | 是 | anysearch: api.anysearch.com 返回 HTTP 402 |

注：nDCG/MRR/Hit 基于本集合人工 qrels，仅用于同一轮各模式横向比较；“低置信”按 fusion 的少成功来源/无共识判定；空结果与异常均按失败记录。

## 抓取：正文召回、结构保真与 JS 成功率

- 超时 15.0s，重试 1 次。
- 期望成功样本阈值：Recall≥0.8，Accuracy≥0.8，Structure≥0.8。
- smart 策略：get（HTTP-only）→ page_quality 门控 → 仅在失败或疑似 JS 外壳/挑战页时调用显式非 stealthy fetch；若浏览器失败则回退并保留 HTTP 结果；不调用 stealthy，不解验证码、不绕过反爬。

### 全部期望成功样本：按模式

| 模式 | 成功 | 尝试 | 成功率 | 平均正文 Recall | 平均 Accuracy | 平均结构保真 | 平均延迟 ms | P95 延迟 ms | 浏览器尝试 | 浏览器失败 | 回退次数 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| get | 5 | 7 | 0.7143 | 0.8214 | 0.9524 | 1.0000 | 2545 | 3156 | 0 | 0 | 0 |
| smart | 7 | 7 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 4937 | 18219 | 2 | 0 | 0 |
| fetch | 2 | 2 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 6664 | 8812 | 2 | 0 | 0 |

### JS 样本：HTTP-only vs 智能渲染 vs 显式浏览器

| 模式 | 成功 | 尝试 | 成功率 | 平均正文 Recall | 平均 Accuracy | 平均结构保真 | 平均延迟 ms | P95 延迟 ms | 浏览器尝试 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| get | 1 | 3 | 0.3333 | 0.5833 | 0.8889 | 1.0000 | 3000 | 3156 | 0 |
| smart | 3 | 3 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 9177 | 18219 | 2 |
| fetch | 2 | 2 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 6664 | 8812 | 2 |

### 静态样本：按模式

| 模式 | 成功 | 尝试 | 成功率 | 平均正文 Recall | 平均 Accuracy | 平均结构保真 | 平均延迟 ms | P95 延迟 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| get | 4 | 4 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 2203 | 2593 |
| smart | 4 | 4 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1758 | 2000 |

### 逐样本逐模式明细

| 样本 | 类型 | 模式 | 期望成功 | 实际符合 | HTTP | 方法 | Recall | Accuracy | Structure | 延迟 ms | 浏览器尝试 | 回退 | 失败/错误摘要（脱敏） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| example-static | static | get | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 1938 | 否 | 否 |  |
| example-static | static | smart | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 1406 | 否 | 否 |  |
| python-json-docs | static | get | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 1813 | 否 | 否 |  |
| python-json-docs | static | smart | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 1953 | 否 | 否 |  |
| wikipedia-web-scraping | static | get | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 2469 | 否 | 否 |  |
| wikipedia-web-scraping | static | smart | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 1672 | 否 | 否 |  |
| mdn-http-caching | static | get | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 2593 | 否 | 否 |  |
| mdn-http-caching | static | smart | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 2000 | 否 | 否 |  |
| quotes-js-data | js | get | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 3156 | 否 | 否 |  |
| quotes-js-data | js | smart | 是 | 是 | 200 | python-http | 1.0000 | 1.0000 | 1.0000 | 2141 | 否 | 否 |  |
| quotes-scroll-js-shell | js | get | 是 | 否 | 200 | python-http | 0.0000 | 0.6667 | 1.0000 | 2937 | 否 | 否 | recall_below_threshold, accuracy_below_threshold |
| quotes-scroll-js-shell | js | smart | 是 | 是 | 200 | scrapling-http | 1.0000 | 1.0000 | 1.0000 | 18219 | 是 | 否 |  |
| quotes-scroll-js-shell | js | fetch | 是 | 是 | — | scrapling-http | 1.0000 | 1.0000 | 1.0000 | 8812 | 是 | 否 |  |
| todomvc-react-spa | js | get | 是 | 否 | 200 | python-http | 0.7500 | 1.0000 | 1.0000 | 2907 | 否 | 否 | recall_below_threshold |
| todomvc-react-spa | js | smart | 是 | 是 | 200 | scrapling-http | 1.0000 | 1.0000 | 1.0000 | 7171 | 是 | 否 |  |
| todomvc-react-spa | js | fetch | 是 | 是 | — | scrapling-http | 1.0000 | 1.0000 | 1.0000 | 4516 | 是 | 否 |  |
| http-403-failure-control | failure_control | get | 否 | 是 | 403 | — | — | 0.0000 | — | 3625 | 否 | 否 | [11:28:57] 开始抓取[get]: https://httpbin.org/status/403 ℹ️ 策略1: Python HTTP 抓取... HTTP 抓取失败: Client error '403 Forbidden' for url 'https://httpbin.org/status/403' For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/403 ℹ️ 策略1b: curl 引擎抓取... 抓取失败: cu… |

### 失败控制样本（预期失败，不应产出内容）

| 样本 | 公开 URL | 模式 | 按预期判失败 | 误产出内容 | HTTP | 延迟 ms | 错误摘要（脱敏） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| http-403-failure-control | https://httpbin.org/status/403 | get | 是 | 否 | 403 | 3625 | [11:28:57] 开始抓取[get]: https://httpbin.org/status/403 ℹ️ 策略1: Python HTTP 抓取... HTTP 抓取失败: Client error '403 Forbidden' for url 'https://httpbin.org/status/403' For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/403 ℹ️ 策略1b: curl 引擎抓取... 抓取失败: cu… |

## 第三方 API 成本估算（非账单）

- 计费档位标签：anonymous_free；币种：USD。
| provider | manifest 显式配置的单次费率 |
| --- | --- |
| tavily | USD 0.000000 / 次 |
| exa | USD 0.000000 / 次 |
| firecrawl | USD 0.000000 / 次 |
| anysearch | USD 0.000000 / 次 |

| 模式 | 估算调用次数 | 估算直接成本 | 逐 provider 调用次数 |
| --- | --- | --- | --- |
| tavily | 4 | USD 0.000000（估算） | tavily: 4, exa: 0, firecrawl: 0, anysearch: 0 |
| exa | 4 | USD 0.000000（估算） | tavily: 0, exa: 4, firecrawl: 0, anysearch: 0 |
| firecrawl | 4 | USD 0.000000（估算） | tavily: 0, exa: 0, firecrawl: 4, anysearch: 0 |
| anysearch | 4 | USD 0.000000（估算） | tavily: 0, exa: 0, firecrawl: 0, anysearch: 4 |
| fusion | 12 | USD 0.000000（估算） | exa: 4, firecrawl: 4, anysearch: 4 |

> 以上为按 manifest 显式费率与实际尝试调用次数估算，不是供应商账单，也不代表账户余额或剩余免费额度。匿名免费档的 0 仅指直接价格；失败/限流/超时的调用仍可能消耗免费额度或触发冷却。
> manifest 费率说明：Keyless/anonymous public tiers declared here have 0 direct API charge; each attempted call still consumes free quota. This is a configurable estimate, not a bill or remaining-quota claim.

## 观察

- 搜索单源/融合：tavily: 成功率 0.0, nDCG@10 0.0, Hit@10 0.0, 平均 539ms, 调用 4 次；exa: 成功率 1.0, nDCG@10 0.7232, Hit@10 0.75, 平均 824ms, 调用 4 次；firecrawl: 成功率 1.0, nDCG@10 0.1863, Hit@10 0.25, 平均 996ms, 调用 4 次；anysearch: 成功率 0.0, nDCG@10 0.0, Hit@10 0.0, 平均 465ms, 调用 4 次；fusion: 成功率 1.0, nDCG@10 0.6919, Hit@10 0.75, 平均 1062ms, 调用 12 次。
- 融合（['exa', 'firecrawl', 'anysearch'], balanced）nDCG 0.6919 vs 最佳单源 0.7232；成功率 1.0 vs 最佳单源 1.0；低置信查询 2 条。
- JS 样本成功率：get: 1/3 (成功率 0.3333, 平均 3000ms)；smart: 3/3 (成功率 1.0, 平均 9177ms)；fetch: 2/2 (成功率 1.0, 平均 6664ms)。
- 智能路由在 JS 样本上触发浏览器渲染升级 2 次，成功数 3 vs HTTP-only 1（+2），质量门控升级路径已在本轮真实页面生效。
- 全部期望成功的抓取样本：get: 5/7, Recall 0.8214, Accuracy 0.9524, Structure 1.0, 平均 2545ms, P95 3156ms；smart: 7/7, Recall 1.0, Accuracy 1.0, Structure 1.0, 平均 4937ms, P95 18219ms；fetch: 2/2, Recall 1.0, Accuracy 1.0, Structure 1.0, 平均 6664ms, P95 8812ms。
- 失败控制样本（403）：1/1 按预期被识别为失败并返回空内容。

## 建议

- 暂不建议仅凭本小样本把多源融合改为默认：保持按需/可配置启用，先扩大查询集、重复采样并评估延迟与匿名额度稳定性。
- 保持 HTTP-only 优先、仅对疑似外壳按质量门控升级浏览器；智能升级的延迟高于纯 HTTP，应继续用真实页面衡量收益，不全局启用浏览器。
- 抓取默认继续保持 HTTP-only 优先、按需浏览器升级；不要全局启用浏览器（延迟与运行环境成本高）。
- 本轮显式浏览器导航/执行未见失败（尝试 4 次），剩余失败或低分应优先从正文抽取洁净度、禁词残留与指标阈值定位，而不是退回反爬绕过；不建议把 stealthy、解验证码或绕过反爬作为默认或 Benchmark 路径。

## 局限

- 小样本：4 条公开查询、8 个抓取样本；qrels 由公开官方/参考 URL 人工指定，未做大规模池化标注，nDCG 只反映本集合。
- 匿名免费档受限流、冷却、地区和供应商策略影响；直接费用为 0 不代表无限额度，失败调用也可能消耗免费额度。
- 抓取 smart 模式是基准内的安全复现（get + 页面质量门控 + 显式非 stealthy fetch）；未验证生产 smart 的 stealthy 反爬路径。
- 显式浏览器 fetch 依赖本机 Chrome、Playwright 与可用代理；浏览器启动/导航失败记为该环境下的真实失败。
- 样本不登录、不携带 cookie、不做滚动/点击交互；页面内容和结构可能随时间变化。

---
> 说明：本报告为显式启用 live 模式后对公开样本的单轮实测，非离线夹具、非供应商账单；不同时间、网络与匿名额度下结果可能变化。报告不含页面完整正文、Cookie、请求头或凭据。
