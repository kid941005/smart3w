"""确定性、可解释的搜索质量评分（纯本地规则，不访问网络）。

本模块刻意不使用神经 embedding、在线 LLM 或任何外部服务，只依赖字符串与
人工整理的小型词表，因此结果可复现、可审计、可离线测试：

- 相关性：拉丁词边界/轻量词干、中文停用短语过滤 + 二元组 + 少量词典概念映射、
  标题/摘要/正文位置权重、引用短语精确匹配、查询词窗口邻近度；
- 轻量语义：内置人工同义词与中英概念表（例如 异步↔async、运行时↔runtime、
  多阶段↔multi-stage），仅做词面归一，不是语义模型；
- 内容质量：推广话术、模板占位、空内容、关键词堆砌/重复、过短正文识别；
- 来源共识：去重后的 provider 数为主、engine 数为辅，再乘权威、证据相关性与
  内容质量因子；
- 策略建议：recommend_search_strategy 只依据入参 metrics 做保守阈值判断，
  不读取环境变量、不改变 WebUI/服务端默认行为。
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Iterable, Mapping

# ---------------------------------------------------------------------------
# 文本归一化与分词
# ---------------------------------------------------------------------------

_LATIN_RE = re.compile(r"[a-z0-9]+[+#]*")
_LATIN_RAW_RE = re.compile(r"[A-Za-z0-9]+[+#]*")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_ATOM_RE = re.compile(r"[a-z0-9]+[+#]*|[\u3400-\u4dbf\u4e00-\u9fff]")
_PHRASE_STRIP_RE = re.compile(r"[^0-9a-z\u3400-\u4dbf\u4e00-\u9fff+#]+")
_WS_RE = re.compile(r"\s+")
_QUOTE_RE = re.compile(r'"([^"]+)"')
_OPERATOR_RE = re.compile(r'(?i)(?<!\S)(?:site|lang|after|before):(?:[^\s"]+|"[^"]*")')
_NEGATED_RE = re.compile(r'(?<!\S)-(?:[^\s"]+|"[^"]*")')

_STOPWORDS_EN = frozenset(
    """
    a an the of to in on for and or with without from by at as is are was were
    be been being this that these those it its it's their his her our your my
    we you they he she i me him them us do does did done have has had having
    will would can could should shall may might must not no but if then than so
    such into onto about over under between through during before after above
    below up down out off again more most other some any each every both few
    many much very too also just only own same how what which who whom whose
    when where why whether while because until unless although though since via
    per please
    """.split()
)

# 中文问句/虚词短语，在查询侧直接剔除，避免稀释关键词。
_CJK_STOP_PHRASES = tuple(
    sorted(
        {
            "为什么",
            "怎么样",
            "怎么",
            "怎样",
            "如何",
            "什么",
            "哪些",
            "哪个",
            "是否",
            "可以",
            "能否",
            "请问",
            "帮我",
            "我想",
            "想要",
            "关于",
            "以及",
            "或者",
            "还是",
            "这个",
            "那个",
            "这些",
            "那些",
            "我们",
            "你们",
            "他们",
            "它们",
            "一下",
            "进行",
            "因为",
            "所以",
            "但是",
            "不过",
            "如果",
            "那么",
            "已经",
            "正在",
            "一个",
            "一种",
            "需要",
            "有没有",
            "有哪些",
            "是多少",
            "这么",
            "多大",
            "多小",
            "到底",
        },
        key=len,
        reverse=True,
    )
)
_CJK_STOP_CHARS = frozenset(
    "的了和与及或在是为把被就也都而之于以等吗呢吧啊呀哦嘛着过得地并且但则所由让给向从到至请么用做看个些"
)


def _nfkc_casefold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _contains_cjk(text: str) -> bool:
    return bool(_CJK_CHAR_RE.search(text))


def tokenize_latin(text: str) -> list[str]:
    """NFKC + casefold 后按拉丁词边界切词，下划线/点/连字符自然拆分。"""
    return _LATIN_RE.findall(_nfkc_casefold(str(text or "")))


def _phrase_normalize(text: str) -> str:
    """短语/正文归一：保留拉丁词与中文，把标点与连字符折叠为空格。"""
    value = _PHRASE_STRIP_RE.sub(" ", _nfkc_casefold(str(text or "")))
    return _WS_RE.sub(" ", value).strip()


def _stem_token(token: str) -> str:
    """轻量英文词干：仅处理常见复数、-ing、-ed，不依赖外部词典。"""
    word = token
    if len(word) <= 3 or not word.isalnum():
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("sses"):
        return word[:-2]
    if word.endswith(("ches", "shes", "xes", "zes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if word.endswith("ing") and len(word) > 5:
        base = word[:-3]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if word.endswith("ed") and len(word) > 4:
        base = word[:-2]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    return word


# 人工概念表：每个概念列出英文词形（单词或多词）与中文词形。
# 只用于轻量词面归一，不代表神经语义理解。
_CONCEPTS: dict[str, tuple[str, ...]] = {
    "docs": ("doc", "docs", "document", "documents", "documentation", "文档", "官方文档"),
    "tutorial": ("tutorial", "tutorials", "guide", "guides", "walkthrough", "howto", "教程", "指南", "入门"),
    "spec": ("spec", "specs", "specification", "specifications", "standard", "standards", "规范", "规格", "标准"),
    "config": (
        "config",
        "configs",
        "configuration",
        "configurations",
        "configure",
        "configured",
        "configuring",
        "setting",
        "settings",
        "配置",
        "设置",
    ),
    "install": ("install", "installs", "installed", "installing", "installation", "installer", "setup", "安装"),
    "deploy": ("deploy", "deploys", "deployed", "deploying", "deployment", "deployments", "部署", "上线"),
    "image": ("image", "images", "镜像", "图片", "图像"),
    "container": ("container", "containers", "容器"),
    "build": ("build", "builds", "building", "built", "构建", "编译", "打包"),
    "search": ("search", "searches", "searching", "searched", "搜索", "检索"),
    "query": ("query", "queries", "queried", "查询"),
    "api": ("api", "apis", "接口"),
    "protocol": ("protocol", "protocols", "协议"),
    "transport": ("transport", "transports", "传输"),
    "async": ("async", "asynchronous", "异步"),
    "runtime": ("runtime", "runtimes", "运行时"),
    "stage": ("stage", "stages", "阶段"),
    "multistage": ("multistage", "multi-stage", "multi stage", "多阶段"),
    "multithread": (
        "multithread",
        "multithreaded",
        "multithreading",
        "multi-thread",
        "multi-threaded",
        "multi thread",
        "multi threading",
        "多线程",
    ),
    "thread": ("thread", "threads", "threaded", "threading", "线程"),
    "event": ("event", "events", "事件"),
    "loop": ("loop", "loops", "looping", "循环"),
    "eventloop": ("eventloop", "event loop", "event-loop", "事件循环"),
    "run": ("run", "runs", "running", "ran", "运行", "执行"),
    "complete": ("complete", "completes", "completed", "completion", "完整", "完成"),
    "format": ("format", "formats", "formatted", "formatting", "格式"),
    "json": ("json",),
    "yml": ("yml", "yaml"),
    "output": ("output", "outputs", "输出"),
    "input": ("input", "inputs", "输入"),
    "enable": ("enable", "enables", "enabled", "enabling", "开启", "启用"),
    "default": ("default", "defaults", "默认", "默认值"),
    "cache": ("cache", "caches", "cached", "caching", "缓存"),
    "server": ("server", "servers", "服务器", "服务端"),
    "client": ("client", "clients", "客户端"),
    "database": ("database", "databases", "db", "数据库"),
    "proxy": ("proxy", "proxies", "反向代理", "代理"),
    "error": ("error", "errors", "exception", "exceptions", "错误", "异常"),
    "performance": ("performance", "fast", "faster", "fastest", "speed", "性能", "速度"),
    "optimize": ("optimize", "optimizes", "optimized", "optimizing", "optimization", "optimizations", "优化"),
    "example": ("example", "examples", "sample", "samples", "demo", "demos", "示例", "例子", "样例"),
    "project": ("project", "projects", "repo", "repos", "repository", "repositories", "项目", "仓库"),
    "source": ("source", "sources", "源码", "源代码"),
    "code": ("code", "codes", "代码"),
    "release": ("release", "releases", "released", "发布"),
    "version": ("version", "versions", "版本"),
    "security": ("security", "secure", "安全"),
    "test": ("test", "tests", "testing", "tested", "测试"),
    "plugin": ("plugin", "plugins", "插件", "扩展"),
    "file": ("file", "files", "文件"),
    "command": ("command", "commands", "命令", "指令"),
    "beginner": ("beginner", "beginners", "新手"),
    "reference": ("reference", "references", "参考"),
    "official": ("official", "officially", "官方"),
    "download": ("download", "downloads", "downloading", "下载"),
    "update": ("update", "updates", "updated", "updating", "upgrade", "upgrades", "upgraded", "更新", "升级"),
    "fix": ("fix", "fixes", "fixed", "fixing", "修复"),
    "support": ("support", "supports", "supported", "supporting", "支持"),
    "usage": ("usage", "use", "uses", "used", "using", "用法", "使用"),
    "free": ("free", "freely", "免费"),
}


def _build_concept_indices() -> tuple[
    dict[str, tuple[str, ...]],
    dict[str, tuple[str, ...]],
    dict[str, tuple[str, ...]],
    frozenset[tuple[str, str]],
]:
    term_concepts: dict[str, set[str]] = {}
    cjk_bigrams: dict[str, set[str]] = {}
    cjk_long: dict[str, set[str]] = {}
    phrase_concepts: set[tuple[str, str]] = set()
    for concept, variants in _CONCEPTS.items():
        for variant in variants:
            if _contains_cjk(variant):
                if len(variant) == 2:
                    cjk_bigrams.setdefault(variant, set()).add(concept)
                elif len(variant) >= 3:
                    cjk_long.setdefault(variant, set()).add(concept)
                continue
            parts = _LATIN_RE.findall(variant.casefold())
            if not parts:
                continue
            if len(parts) == 1:
                token = parts[0]
                term_concepts.setdefault(token, set()).add(concept)
                term_concepts.setdefault(_stem_token(token), set()).add(concept)
            else:
                phrase_concepts.add((" ".join(parts), concept))
    return (
        {key: tuple(sorted(value)) for key, value in term_concepts.items()},
        {key: tuple(sorted(value)) for key, value in cjk_bigrams.items()},
        {key: tuple(sorted(value)) for key, value in cjk_long.items()},
        frozenset(phrase_concepts),
    )


_TERM_CONCEPTS, _CJK_BIGRAM_CONCEPTS, _CJK_LONG_WORDS, _PHRASE_CONCEPTS = _build_concept_indices()
_CJK_LONG_LENGTHS = tuple(sorted({len(word) for word in _CJK_LONG_WORDS}, reverse=True))


def _concepts_for_token(token: str) -> tuple[str, ...]:
    found: set[str] = set(_TERM_CONCEPTS.get(token, ()))
    stem = _stem_token(token)
    if stem != token:
        found.update(_TERM_CONCEPTS.get(stem, ()))
    return tuple(sorted(found))


def _is_cjk_stop_gram(bigram: str) -> bool:
    return len(bigram) == 2 and bigram[0] in _CJK_STOP_CHARS and bigram[1] in _CJK_STOP_CHARS


# ---------------------------------------------------------------------------
# 查询分析
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QueryUnit:
    """查询最小匹配单元：拉丁词、中文二元组、词典概念或引用短语。"""

    key: str
    kind: str  # latin | cjk | concept | phrase
    weight: float
    concepts: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueryModel:
    text: str
    terms: tuple[QueryUnit, ...]
    phrases: tuple[str, ...]
    latin_compact: str
    latin_count: int


def _extract_phrases_and_text(query: str) -> tuple[str, tuple[str, ...]]:
    raw = query if isinstance(query, str) else str(query or "")
    phrases: list[str] = []
    for match in _QUOTE_RE.finditer(raw):
        normalized = _phrase_normalize(match.group(1))
        if normalized and normalized not in phrases:
            phrases.append(normalized)
    cleaned = _OPERATOR_RE.sub(" ", raw)
    cleaned = _NEGATED_RE.sub(" ", cleaned)
    cleaned = cleaned.replace('"', " ")
    return cleaned, tuple(phrases)


def analyze_query(query: str) -> QueryModel:
    """把查询解析为确定性匹配单元；支持 site:/lang:/after:/before:/负号与引号短语。"""
    return _analyze_query_cached(str(query or ""))


@lru_cache(maxsize=512)
def _analyze_query_cached(query: str) -> QueryModel:
    cleaned, phrases = _extract_phrases_and_text(query)
    raw_norm = unicodedata.normalize("NFKC", cleaned)
    units: dict[tuple[str, str], QueryUnit] = {}

    def add_unit(unit: QueryUnit) -> None:
        slot = units.get((unit.kind, unit.key))
        if slot is None:
            units[(unit.kind, unit.key)] = unit
            return
        if unit.weight > slot.weight or len(unit.concepts) > len(slot.concepts):
            merged = tuple(sorted(set(slot.concepts) | set(unit.concepts)))
            units[(unit.kind, unit.key)] = QueryUnit(
                key=slot.key, kind=slot.kind, weight=max(slot.weight, unit.weight), concepts=merged
            )

    latin_units: list[QueryUnit] = []
    for match in _LATIN_RAW_RE.finditer(raw_norm):
        raw_token = match.group(0)
        token = raw_token.casefold()
        if token in _STOPWORDS_EN:
            continue
        weight = 0.75 if len(token) <= 2 else 1.0
        if raw_token.isalpha() and raw_token.isupper() and len(raw_token) >= 2:
            weight = max(weight, 1.15)
        if len(token) >= 10:
            weight = max(weight, 1.05)
        unit = QueryUnit(key=token, kind="latin", weight=weight, concepts=_concepts_for_token(token))
        latin_units.append(unit)
        add_unit(unit)

    cjk_text = raw_norm.casefold()
    for stop_phrase in _CJK_STOP_PHRASES:
        cjk_text = cjk_text.replace(stop_phrase, " ")
    for match in _CJK_RUN_RE.finditer(cjk_text):
        run = match.group(0)
        covered = [False] * len(run)
        index = 0
        while index < len(run):
            matched = False
            for length in _CJK_LONG_LENGTHS:
                word = run[index : index + length]
                if len(word) == length and word in _CJK_LONG_WORDS:
                    for concept in _CJK_LONG_WORDS[word]:
                        add_unit(QueryUnit(key=concept, kind="concept", weight=1.0, concepts=(concept,)))
                    for pos in range(index, index + length):
                        covered[pos] = True
                    index += length
                    matched = True
                    break
            if not matched:
                index += 1
        if len(run) == 1:
            if run not in _CJK_STOP_CHARS:
                add_unit(QueryUnit(key=run, kind="cjk", weight=0.75))
            continue
        for index in range(len(run) - 1):
            if covered[index] or covered[index + 1]:
                continue
            bigram = run[index : index + 2]
            if _is_cjk_stop_gram(bigram):
                continue
            weight = 0.45 if (bigram[0] in _CJK_STOP_CHARS or bigram[1] in _CJK_STOP_CHARS) else 1.0
            add_unit(
                QueryUnit(
                    key=bigram,
                    kind="cjk",
                    weight=weight,
                    concepts=_CJK_BIGRAM_CONCEPTS.get(bigram, ()),
                )
            )

    for phrase in phrases:
        add_unit(QueryUnit(key=phrase, kind="phrase", weight=1.2))

    ordered_units = tuple(units.values())
    latin_compact = "".join(unit.key for unit in latin_units)
    return QueryModel(
        text=query,
        terms=ordered_units,
        phrases=phrases,
        latin_compact=latin_compact,
        latin_count=len(latin_units),
    )


# ---------------------------------------------------------------------------
# 字段上下文与匹配
# ---------------------------------------------------------------------------

_FIELD_BASE = {"title": 1.0, "summary": 0.92, "snippet": 0.88, "content": 0.78}
_FIELD_EARLY = {"title": 0.0, "summary": 0.02, "snippet": 0.04, "content": 0.03}
_FIELD_ORDER = ("title", "snippet", "summary", "content")
_FIELD_DISPLAY = ("title", "summary", "snippet", "content")

_PROXIMITY_TOLERANCE = 8.0
_PROXIMITY_WEIGHTS = {"title": 1.0, "summary": 0.95, "snippet": 0.92, "content": 0.85}


@dataclass
class _FieldContext:
    name: str
    normalized: str
    tokens: tuple[str, ...]
    token_set: frozenset[str]
    stem_set: frozenset[str]
    joint_tokens: frozenset[str]
    cjk_bigrams: frozenset[str]
    cjk_chars: frozenset[str]
    phrase_text: str
    atoms: tuple[str, ...]
    fuzzy_tokens: tuple[str, ...]
    concept_cache: dict[str, bool] = field(default_factory=dict)


def _build_context(name: str, raw: str) -> _FieldContext:
    normalized = _nfkc_casefold(raw)
    tokens = tuple(_LATIN_RE.findall(normalized))
    stem_set = frozenset(_stem_token(token) for token in tokens)
    joint_tokens: set[str] = set()
    for index in range(len(tokens) - 1):
        joint_tokens.add(tokens[index] + tokens[index + 1])
    cjk_bigrams: set[str] = set()
    cjk_chars: set[str] = set()
    for run in _CJK_RUN_RE.findall(normalized):
        cjk_chars.update(run)
        if len(run) == 1:
            cjk_bigrams.add(run)
        else:
            cjk_bigrams.update(run[i : i + 2] for i in range(len(run) - 1))
    atoms = tuple(match.group(0) for match in _ATOM_RE.finditer(normalized))
    fuzzy_tokens = tuple(sorted({token for token in tokens if len(token) >= 4 and token not in _STOPWORDS_EN}))
    return _FieldContext(
        name=name,
        normalized=normalized,
        tokens=tokens,
        token_set=frozenset(tokens),
        stem_set=stem_set,
        joint_tokens=frozenset(joint_tokens),
        cjk_bigrams=frozenset(cjk_bigrams),
        cjk_chars=frozenset(cjk_chars),
        phrase_text=_phrase_normalize(raw),
        atoms=atoms,
        fuzzy_tokens=fuzzy_tokens,
    )


def _build_contexts(result: Mapping[str, Any]) -> dict[str, _FieldContext]:
    """按 title > snippet > summary > content 去重相同文本，保证重排幂等。"""
    contexts: dict[str, _FieldContext] = {}
    seen_text: set[str] = set()
    for name in _FIELD_ORDER:
        raw = _clean_text(result.get(name))
        if not raw:
            continue
        normalized = _nfkc_casefold(raw)
        if normalized in seen_text:
            continue
        seen_text.add(normalized)
        contexts[name] = _build_context(name, raw)
    return contexts


def _concept_in_context(concept: str, ctx: _FieldContext) -> bool:
    cached = ctx.concept_cache.get(concept)
    if cached is not None:
        return cached
    matched = False
    for variant in _CONCEPTS.get(concept, ()):
        if _contains_cjk(variant):
            if variant in ctx.normalized:
                matched = True
                break
            continue
        parts = _LATIN_RE.findall(variant)
        if not parts:
            continue
        if len(parts) == 1:
            part = parts[0]
            if part in ctx.token_set or _stem_token(part) in ctx.stem_set or part in ctx.joint_tokens:
                matched = True
                break
        else:
            joined = "".join(parts)
            if joined in ctx.joint_tokens or joined in ctx.token_set:
                matched = True
                break
            if all(part in ctx.token_set or _stem_token(part) in ctx.stem_set for part in parts):
                matched = True
                break
    ctx.concept_cache[concept] = matched
    return matched


def char_ngram_similarity(left: str, right: str, n: int = 2) -> float:
    """字符 n-gram Dice 相似度（0-1）；不是神经 embedding。"""
    a = left.strip()
    b = right.strip()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) < n or len(b) < n:
        return SequenceMatcher(None, a, b).ratio()
    left_grams = Counter(a[i : i + n] for i in range(len(a) - n + 1))
    right_grams = Counter(b[i : i + n] for i in range(len(b) - n + 1))
    overlap = sum((left_grams & right_grams).values())
    return 2.0 * overlap / (sum(left_grams.values()) + sum(right_grams.values()))


def _fuzzy_similarity(left: str, right: str) -> float:
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    bigram = char_ngram_similarity(left, right, 2)
    unigram_left = Counter(left)
    unigram_right = Counter(right)
    unigram_overlap = sum((unigram_left & unigram_right).values())
    unigram = 2.0 * unigram_overlap / (len(left) + len(right))
    if len(left) >= 5 and len(left) == len(right):
        # 允许相邻字母换位这类拼写错误（如 pyhton→python），但打 0.92 折扣。
        bigram = max(bigram, unigram * 0.92)
    return bigram


def _match_unit(unit: QueryUnit, ctx: _FieldContext) -> tuple[float, str]:
    if unit.kind == "phrase":
        if _contains_cjk(unit.key):
            if unit.key in ctx.phrase_text:
                return 1.0, "phrase"
            return 0.0, ""
        if f" {unit.key} " in f" {ctx.phrase_text} ":
            return 1.0, "phrase"
        return 0.0, ""
    if unit.kind == "latin":
        token = unit.key
        if token in ctx.token_set:
            return 1.0, "exact"
        if token in ctx.joint_tokens:
            return 0.96, "joined"
        if _stem_token(token) in ctx.stem_set:
            return 0.95, "lemma"
        if any(_concept_in_context(concept, ctx) for concept in unit.concepts):
            return 0.88, "synonym"
        if len(token) >= 5:
            threshold = 0.88 if len(token) == 5 else 0.85 if len(token) == 6 else 0.82
            best_sim = 0.0
            for candidate in ctx.fuzzy_tokens:
                similarity = _fuzzy_similarity(token, candidate)
                if similarity > best_sim:
                    best_sim = similarity
            if best_sim >= threshold:
                return 0.6 * best_sim, "fuzzy"
        return 0.0, ""
    if unit.kind == "cjk":
        if len(unit.key) == 1:
            if unit.key in ctx.cjk_chars:
                return 0.85, "exact"
        elif unit.key in ctx.normalized:
            return 1.0, "exact"
        if any(_concept_in_context(concept, ctx) for concept in unit.concepts):
            return 0.88, "synonym"
        return 0.0, ""
    if unit.kind == "concept":
        if any(_concept_in_context(concept, ctx) for concept in unit.concepts):
            return 0.90, "concept"
        return 0.0, ""
    return 0.0, ""


def _position_ratio(unit: QueryUnit, ctx: _FieldContext, match_type: str) -> float:
    tokens = ctx.tokens
    if unit.kind == "latin" and match_type == "exact":
        try:
            index = tokens.index(unit.key)
        except ValueError:
            return 0.5
        return index / max(1, len(tokens) - 1)
    if unit.kind == "latin" and match_type == "lemma":
        target = _stem_token(unit.key)
        for index, token in enumerate(tokens):
            if _stem_token(token) == target:
                return index / max(1, len(tokens) - 1)
        return 0.5
    if unit.kind == "latin" and match_type == "joined":
        for index in range(len(tokens) - 1):
            if tokens[index] + tokens[index + 1] == unit.key:
                return index / max(1, len(tokens) - 1)
        return 0.5
    if unit.kind == "phrase":
        position = ctx.phrase_text.find(unit.key)
        if position >= 0:
            return position / max(1, len(ctx.phrase_text) - 1)
        return 0.5
    if unit.kind == "cjk" and match_type == "exact":
        position = ctx.normalized.find(unit.key)
        if position >= 0:
            return position / max(1, len(ctx.normalized) - 1)
        return 0.5
    return 0.5


def _unit_atom_spans(unit: QueryUnit, ctx: _FieldContext) -> list[tuple[int, int]]:
    """返回单元在字段原子序列中的原始出现区间（仅用于邻近度，不做同义扩展）。"""
    spans: list[tuple[int, int]] = []
    atoms = ctx.atoms
    if unit.kind == "latin":
        token = unit.key
        stem = _stem_token(token)
        for index, atom in enumerate(atoms):
            if atom == token or (_CJK_CHAR_RE.fullmatch(atom) is None and _stem_token(atom) == stem):
                spans.append((index, index))
            if index + 1 < len(atoms) and atom.isalnum() and atoms[index + 1].isalnum():
                if atom + atoms[index + 1] == token:
                    spans.append((index, index + 1))
    elif unit.kind == "cjk":
        if len(unit.key) == 1:
            for index, atom in enumerate(atoms):
                if atom == unit.key:
                    spans.append((index, index))
        else:
            for index in range(len(atoms) - 1):
                if atoms[index] + atoms[index + 1] == unit.key:
                    spans.append((index, index + 1))
    return spans


def _window_proximity(occurrences: Mapping[int, list[tuple[int, int]]]) -> float | None:
    distinct_units = len(occurrences)
    if distinct_units < 2:
        return None
    events: list[tuple[int, int, int]] = []
    for unit_index, spans in occurrences.items():
        for start, end in spans:
            events.append((start, end, unit_index))
    if len(events) < 2:
        return None
    events.sort()
    best = 0.0
    for left in range(len(events)):
        counts: Counter[int] = Counter()
        distinct = 0
        for right in range(left, len(events)):
            _, _, unit_index = events[right]
            if counts[unit_index] == 0:
                distinct += 1
            counts[unit_index] += 1
            if distinct >= 2:
                span = events[right][1] - events[left][0] + 1
                extra = max(0, span - distinct)
                coverage = max(0.0, 1.0 - extra / _PROXIMITY_TOLERANCE)
                candidate = coverage * (distinct / distinct_units)
                if candidate > best:
                    best = candidate
    return best


def _field_proximity(units: Iterable[QueryUnit], ctx: _FieldContext) -> float | None:
    occurrences: dict[int, list[tuple[int, int]]] = {}
    for index, unit in enumerate(units):
        spans = _unit_atom_spans(unit, ctx)
        if spans:
            occurrences[index] = spans
    return _window_proximity(occurrences)


def _score_units(units: tuple[QueryUnit, ...], contexts: Mapping[str, _FieldContext]) -> dict[str, Any]:
    if not units:
        return {
            "score": 0.0,
            "title_coverage": 0.0,
            "summary_coverage": 0.0,
            "snippet_coverage": 0.0,
            "content_coverage": 0.0,
            "title_share": 0.0,
            "phrase_coverage": 0.0,
            "phrases_total": 0,
            "proximity": None,
            "matched_terms": [],
            "synonym_terms": [],
            "fuzzy_terms": [],
            "unmatched_terms": [],
            "match_details": {},
        }
    total_weight = sum(unit.weight for unit in units) or 1.0
    field_weighted: dict[str, float] = {name: 0.0 for name in _FIELD_DISPLAY}
    weighted_best = 0.0
    matched_weight = 0.0
    title_matched_weight = 0.0
    matched_terms: list[str] = []
    synonym_terms: list[str] = []
    fuzzy_terms: list[str] = []
    unmatched_terms: list[str] = []
    match_details: dict[str, dict[str, Any]] = {}
    matched_any_weight = 0.0
    phrase_total_weight = 0.0
    phrase_matched_weight = 0.0
    for unit in units:
        if unit.kind == "phrase":
            phrase_total_weight += unit.weight
        field_quality: dict[str, tuple[float, str]] = {}
        for name in _FIELD_DISPLAY:
            ctx = contexts.get(name)
            if ctx is None:
                continue
            quality, match_type = _match_unit(unit, ctx)
            if quality > 0.0:
                field_quality[name] = (quality, match_type)
                field_weighted[name] += unit.weight * quality
        best_value = 0.0
        best_quality = 0.0
        best_type = ""
        best_field = ""
        for name in _FIELD_DISPLAY:
            matched = field_quality.get(name)
            if matched is None:
                continue
            quality, match_type = matched
            ctx = contexts[name]
            ratio = _position_ratio(unit, ctx, match_type)
            early = 1.0 - _clamp(ratio)
            factor = min(1.0, _FIELD_BASE[name] + _FIELD_EARLY[name] * early)
            value = quality * factor
            if value > best_value + 1e-12:
                best_value = value
                best_quality = quality
                best_type = match_type
                best_field = name
        weighted_best += unit.weight * best_value
        if best_value > 0.0:
            matched_terms.append(unit.key)
            matched_weight += unit.weight * best_quality
            matched_any_weight += unit.weight
            if best_field == "title":
                title_matched_weight += unit.weight * best_quality
            if best_type in ("synonym", "concept"):
                synonym_terms.append(unit.key)
            if best_type == "fuzzy":
                fuzzy_terms.append(unit.key)
            if unit.kind == "phrase":
                phrase_matched_weight += unit.weight
            match_details[unit.key] = {
                "kind": unit.kind,
                "match": best_type,
                "field": best_field,
                "quality": round(best_quality, 4),
            }
        else:
            unmatched_terms.append(unit.key)
            match_details[unit.key] = {"kind": unit.kind, "match": "", "field": "", "quality": 0.0}
    score = weighted_best / total_weight
    # 邻近度：标题/摘要/片段中匹配查询单元的最小窗口覆盖。
    proximity_scores: list[float] = []
    for name, weight in _PROXIMITY_WEIGHTS.items():
        ctx = contexts.get(name)
        if ctx is None:
            continue
        field_prox = _field_proximity(units, ctx)
        if field_prox is not None:
            proximity_scores.append(field_prox * weight)
    proximity = max(proximity_scores) if proximity_scores else None
    if proximity is not None and matched_terms:
        score = _clamp(score + 0.04 * (proximity - 0.5))
    return {
        "score": round(score, 4),
        "title_coverage": round(field_weighted["title"] / total_weight, 4),
        "summary_coverage": round(field_weighted["summary"] / total_weight, 4),
        "snippet_coverage": round(field_weighted["snippet"] / total_weight, 4),
        "content_coverage": round(field_weighted["content"] / total_weight, 4),
        "title_share": round(title_matched_weight / matched_weight, 4) if matched_weight > 0 else 0.0,
        "phrase_coverage": round(phrase_matched_weight / phrase_total_weight, 4) if phrase_total_weight > 0 else 0.0,
        "phrases_total": sum(1 for unit in units if unit.kind == "phrase"),
        "proximity": round(proximity, 4) if proximity is not None else None,
        "matched_terms": matched_terms,
        "synonym_terms": synonym_terms,
        "fuzzy_terms": fuzzy_terms,
        "unmatched_terms": unmatched_terms,
        "match_details": match_details,
    }


def analyze_relevance(query: str, result: Mapping[str, Any], intent: str = "") -> dict[str, Any]:
    """返回相关性 0-1 与可解释 breakdown；不修改输入 result。"""
    query_model = analyze_query(query)
    intent_model = analyze_query(intent) if intent else None
    contexts = _build_contexts(result)
    query_eval = _score_units(query_model.terms, contexts)
    query_score = float(query_eval["score"])
    if intent_model is not None and intent_model.terms:
        intent_eval = _score_units(intent_model.terms, contexts)
        intent_score = float(intent_eval["score"])
        intent_applied = True
        if query_model.terms:
            # intent 只做增益，不因意图词未命中而惩罚已命中的查询词。
            score = max(query_score, 0.8 * query_score + 0.2 * intent_score)
        else:
            score = 0.2 * intent_score
    else:
        intent_score = 0.0
        intent_applied = False
        score = query_score
    score = round(_clamp(score), 4)
    return {
        "score": score,
        "query_score": query_score,
        "intent_score": intent_score,
        "intent_applied": intent_applied,
        "title_coverage": query_eval["title_coverage"],
        "summary_coverage": query_eval["summary_coverage"],
        "snippet_coverage": query_eval["snippet_coverage"],
        "content_coverage": query_eval["content_coverage"],
        "title_share": query_eval["title_share"],
        "phrase_coverage": query_eval["phrase_coverage"],
        "phrases_total": query_eval["phrases_total"],
        "proximity": query_eval["proximity"],
        "matched_terms": query_eval["matched_terms"],
        "synonym_terms": query_eval["synonym_terms"],
        "fuzzy_terms": query_eval["fuzzy_terms"],
        "unmatched_terms": query_eval["unmatched_terms"],
        "total_terms": len(query_model.terms),
        "match_details": query_eval["match_details"],
    }


# ---------------------------------------------------------------------------
# 内容质量：推广、模板、空内容、关键词堆砌
# ---------------------------------------------------------------------------

_PROMO_CN: dict[str, float] = {
    # 强推广/引流
    "限时免费领取": 0.6,
    "限时免费": 0.45,
    "免费领取": 0.5,
    "立即领取": 0.5,
    "点击领取": 0.5,
    "领取福利": 0.5,
    "私信领取": 0.55,
    "扫码领取": 0.55,
    "扫码关注": 0.55,
    "扫码加微信": 0.6,
    "加微信": 0.55,
    "加我微信": 0.55,
    "加群交流": 0.5,
    "扫码加群": 0.5,
    "一键复制": 0.5,
    "一键脚本": 0.5,
    "一键领取": 0.55,
    "收藏即用": 0.45,
    "收藏备用": 0.4,
    "包教包会": 0.5,
    "包学包会": 0.5,
    "零基础入门": 0.45,
    "零基础学": 0.45,
    "面试题大全": 0.5,
    "面试题及答案": 0.55,
    "面试必背": 0.45,
    "面试宝典": 0.5,
    "附带课程": 0.45,
    "营销课程": 0.5,
    "课程推荐": 0.45,
    "付费课程": 0.45,
    "广告推广": 0.55,
    "广告合作": 0.55,
    "商务合作": 0.5,
    "付费推广": 0.55,
    "软文推广": 0.55,
    "完整命令合集": 0.5,
    "命令合集": 0.45,
    "资源合集": 0.45,
    "最全合集": 0.5,
    "全网最全": 0.45,
    "优惠券": 0.5,
    "优惠码": 0.5,
    "立即购买": 0.55,
    "点击购买": 0.55,
    "立即抢购": 0.5,
    "马上购买": 0.55,
    "立减": 0.4,
    "满减": 0.4,
    "限时优惠": 0.5,
    "特价": 0.3,
    "公众号": 0.35,
    "咨询客服": 0.45,
    "在线客服": 0.35,
    "扫码": 0.35,
    "广告": 0.35,
    "推广": 0.3,
    "课程": 0.2,
    "教程": 0.15,
    # 中等：常见标题党/SEO 套话，权重低，单独出现不会重罚。
    "终极指南": 0.2,
    "保姆级": 0.2,
    "保姆级教程": 0.25,
    "万字长文": 0.2,
    "全网首发": 0.35,
    "从入门到精通": 0.3,
    "小白也能": 0.25,
    "手把手": 0.2,
    "干货": 0.2,
    "速查": 0.15,
    "最佳实践": 0.12,
    "一文读懂": 0.2,
    "深度好文": 0.2,
    "建议收藏": 0.3,
}

_PROMO_EN: dict[str, float] = {
    "buy now": 0.55,
    "order now": 0.55,
    "click here to buy": 0.55,
    "click here": 0.25,
    "limited time offer": 0.55,
    "act now": 0.45,
    "get rich quick": 0.6,
    "make money online": 0.55,
    "work from home": 0.45,
    "casino bonus": 0.6,
    "free spins": 0.6,
    "crypto giveaway": 0.6,
    "telegram channel": 0.5,
    "whatsapp group": 0.5,
    "subscribe now": 0.45,
    "download now": 0.4,
    "special offer": 0.45,
    "flash sale": 0.5,
    "promo code": 0.5,
    "coupon code": 0.5,
    "discount code": 0.5,
    "sign up bonus": 0.55,
    "100% free": 0.5,
    "risk free": 0.45,
    "risk-free": 0.45,
    "money back guarantee": 0.55,
    "money-back guarantee": 0.55,
    "best price": 0.5,
    "lowest price": 0.5,
    "don't miss out": 0.45,
    "dont miss out": 0.45,
    "don’t miss out": 0.45,
    "limited time": 0.3,
    "free trial": 0.25,
    "free download": 0.25,
    "best deal": 0.35,
    "cheap price": 0.4,
    "order today": 0.4,
    "buy today": 0.4,
    "sign up now": 0.35,
    "join now": 0.3,
    "ultimate guide": 0.18,
    "complete guide": 0.18,
    "things you should know": 0.15,
    "top 10": 0.12,
    "seo services": 0.4,
    "backlink": 0.25,
    "guest post": 0.3,
}

_PROMO_PATTERNS: tuple[tuple[re.Pattern[str], float, str], ...] = tuple(
    [(re.compile(re.escape(phrase)), weight, phrase) for phrase, weight in _PROMO_CN.items()]
    + [
        (
            re.compile(r"(?<![a-z0-9])" + r"\s+".join(re.escape(part) for part in phrase.split()) + r"(?![a-z0-9])"),
            weight,
            phrase,
        )
        for phrase, weight in _PROMO_EN.items()
    ]
)

_TEMPLATE_KEYS = frozenset(
    {
        "just a moment",
        "enable javascript",
        "enable javascript and cookies to continue",
        "please enable javascript",
        "please enable javascript to continue",
        "javascript is required",
        "checking your browser",
        "checking your browser before accessing",
        "attention required cloudflare",
        "ddos protection by cloudflare",
        "no description available",
        "no description",
        "no snippet",
        "no summary",
        "no content",
        "description not available",
        "content not available",
        "loading",
        "loading please wait",
        "n a",
        "none",
        "null",
        "undefined",
        "not found",
        "404 not found",
        "404",
        "403 forbidden",
        "access denied",
        "forbidden",
        "page not found",
        "暂无描述",
        "暂无简介",
        "暂无内容",
        "内容为空",
        "无描述",
        "无摘要",
        "登录后查看",
        "请登录",
        "请先登录",
        "访问受限",
        "验证码",
        "正在验证",
        "页面不存在",
        "请开启 javascript",
        "请启用 javascript",
        "安全检查",
        "人机验证",
        "访问被拒绝",
    }
)


def _template_key(text: str) -> str:
    return re.sub(r"[^0-9a-z\u3400-\u4dbf\u4e00-\u9fff]+", " ", _nfkc_casefold(text)).strip()


def _is_template_placeholder(text: str) -> bool:
    if not text:
        return False
    return _template_key(text) in _TEMPLATE_KEYS


def _display_promo_text(text: str) -> str:
    value = _nfkc_casefold(text).replace("’", "'")
    return _WS_RE.sub(" ", value)


def _detect_promo(display_text: str) -> tuple[float, list[tuple[str, float]]]:
    normalized = _display_promo_text(display_text)
    if not normalized:
        return 0.0, []
    hits: list[tuple[str, float]] = []
    seen: set[str] = set()
    for pattern, weight, phrase in _PROMO_PATTERNS:
        if phrase in seen:
            continue
        if pattern.search(normalized):
            seen.add(phrase)
            hits.append((phrase, weight))
    # 弱信号（教程/指南/课程等）单独出现常是正常技术文章，只能作为辅助证据：
    # 强话术按全额计，弱话术折半计入；总分仍低于 promo 惩罚门槛时不扣分。
    strong = sum(weight for _, weight in hits if weight >= _PROMO_STRONG_MIN_WEIGHT)
    weak = sum(weight for _, weight in hits if weight < _PROMO_STRONG_MIN_WEIGHT)
    score = min(1.0, strong + _PROMO_WEAK_FACTOR * weak)
    hits.sort(key=lambda item: (-item[1], item[0]))
    return round(score, 4), hits


_PROMO_STRONG_MIN_WEIGHT = 0.30
_PROMO_WEAK_FACTOR = 0.5
_PROMO_PENALTY_THRESHOLD = 0.20
_CJK_REPEAT_RE = re.compile(r"([\u4e00-\u9fff]{2,4})\1{2,}")


def _stuffing_tokens(text: str) -> list[str]:
    normalized = _nfkc_casefold(text)
    tokens = [token for token in _LATIN_RE.findall(normalized) if len(token) >= 2 and token not in _STOPWORDS_EN]
    for run in _CJK_RUN_RE.findall(normalized):
        # 中文按不重叠二元组计数，避免重叠窗口人为放大重复率。
        for index in range(0, len(run) - 1, 2):
            tokens.append(run[index : index + 2])
    return tokens


def _latin_compact(text: str) -> str:
    return "".join(token for token in _LATIN_RE.findall(_nfkc_casefold(text)) if token not in _STOPWORDS_EN)


def _detect_stuffing(query_model: QueryModel, title: str, body: str) -> tuple[float, list[tuple[str, float]]]:
    combined_tokens = _stuffing_tokens(title) + _stuffing_tokens(body)
    total = len(combined_tokens)
    if total == 0:
        return 0.0, []
    score = 0.0
    hits: list[tuple[str, float]] = []
    query_compact = query_model.latin_compact
    if (
        len(query_model.latin_compact) >= 8
        and query_model.latin_count >= 3
        and total <= 32
        and query_compact in _latin_compact(title)
        and query_compact in _latin_compact(body)
    ):
        score += 0.35
        hits.append(("完整查询原样重复出现在标题与摘要", 0.35))
    counts: Counter[str] = Counter(combined_tokens)
    repeat_ratio = 1.0 - len(counts) / total
    # 短摘要里复述同一主题词是常见且合理的；只有接近词表半数都是重复时才判为堆砌。
    if 8 <= total <= 24:
        if repeat_ratio >= 0.45:
            score += 0.25
            hits.append((f"短文本重复率高({repeat_ratio:.2f})", 0.25))
        elif repeat_ratio >= 0.40:
            score += 0.12
            hits.append((f"短文本重复率偏高({repeat_ratio:.2f})", 0.12))
    top_token, top_count = counts.most_common(1)[0]
    # 只有单个词/二元组占据高比例、且反复出现多次时才视为机械堆砌；
    # 正常文档中出现 2-3 次主题词（如 loop/runtime）不再扣分。
    if total >= 8 and top_count >= 5 and top_count / total >= 0.40:
        score += 0.20
        hits.append((f"单词/二元组高频堆砌({top_token}×{top_count})", 0.20))
    # 中文连续重复同一短语（如“异步异步异步”“免费领取免费领取”）是明显堆砌。
    repeated_cjk = _CJK_REPEAT_RE.search(_nfkc_casefold(f"{title} {body}"))
    if repeated_cjk is not None:
        score += 0.25
        hits.append((f"中文短语连续重复({repeated_cjk.group(1)})", 0.25))
    capped = round(min(1.0, score), 4)
    hits.sort(key=lambda item: (-item[1], item[0]))
    return capped, hits


def _info_char_count(text: str) -> int:
    return sum(1 for char in text if char.isalnum() or bool(_CJK_CHAR_RE.match(char)))


def assess_content_quality(result: Mapping[str, Any], query: str = "") -> dict[str, Any]:
    """识别低质量摘要/垃圾/模板/空内容/关键词堆砌，返回 0.05-1 质量分与原因。"""
    title = _clean_text(result.get("title"))
    snippet = _clean_text(result.get("snippet"))
    summary = _clean_text(result.get("summary"))
    content = _clean_text(result.get("content"))
    body = snippet or summary or content[:800]
    query_model = analyze_query(query)

    display_parts: list[str] = []
    for value in (title, snippet, summary):
        if value:
            display_parts.append(value)
    if not snippet and not summary and content:
        display_parts.append(content[:600])
    display_text = "\n".join(display_parts)
    promo_score, promo_hits = _detect_promo(display_text)

    template = any(_is_template_placeholder(value) for value in (title, snippet, summary) if value)
    body_template = _is_template_placeholder(body)
    template = template or body_template

    empty = not (title or snippet or summary or content)
    missing_title = bool(not title and not empty)
    empty_body = bool(not snippet and not summary and not content and not empty)

    low_info = False
    if body and query_model.terms and _info_char_count(body) < 8:
        body_ctx = _build_context("body", body)
        if not any(_match_unit(unit, body_ctx)[0] > 0 for unit in query_model.terms):
            low_info = True

    stuffing_score, stuffing_hits = _detect_stuffing(query_model, title, body)

    penalties = 0.0
    reasons: list[str] = []
    flags: list[str] = []
    if empty:
        penalties += 0.90
        flags.append("empty")
        reasons.append("标题、摘要、正文全部为空")
    if missing_title:
        penalties += 0.25
        flags.append("missing_title")
        reasons.append("缺少标题")
    if empty_body and not empty:
        penalties += 0.08
        flags.append("empty_body")
        reasons.append("缺少摘要/正文")
    if template:
        penalties += 0.55
        flags.append("template")
        reasons.append("模板占位或访问拦截页文本")
    if promo_score >= _PROMO_PENALTY_THRESHOLD:
        penalty = 0.60 * promo_score
        penalties += penalty
        flags.append("promotional")
        top = "、".join(f"{phrase}(+{weight:.2f})" for phrase, weight in promo_hits[:4])
        reasons.append(f"推广/引流话术: {top}；权重 {promo_score:.2f}")
    if stuffing_score > 0:
        penalty = 0.35 * stuffing_score
        penalties += penalty
        flags.append("keyword_stuffing")
        top = "；".join(f"{label}(+{weight:.2f})" for label, weight in stuffing_hits[:4])
        reasons.append(f"关键词堆砌: {top}；权重 {stuffing_score:.2f}")
    if low_info:
        penalties += 0.06
        flags.append("low_info")
        reasons.append("正文过短且未覆盖任何查询词")
    quality = 0.05 if empty else _clamp(1.0 - penalties, 0.05, 1.0)
    return {
        "score": round(quality, 4),
        "flags": flags,
        "template": template,
        "empty": empty,
        "promo_score": promo_score,
        "promo_hits": [{"phrase": phrase, "weight": weight} for phrase, weight in promo_hits],
        "stuffing_score": stuffing_score,
        "stuffing_hits": [{"signal": label, "weight": weight} for label, weight in stuffing_hits],
        "reasons": reasons,
    }


# ---------------------------------------------------------------------------
# 来源共识
# ---------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _collect_names(result: Mapping[str, Any], keys: Iterable[str], exclude: frozenset[str] = frozenset()) -> list[str]:
    names: set[str] = set()
    for key in keys:
        raw = result.get(key)
        values: list[Any]
        if isinstance(raw, str):
            values = [raw]
        elif isinstance(raw, (list, tuple, set, frozenset)):
            values = list(raw)
        else:
            continue
        for value in values:
            if not isinstance(value, str):
                continue
            name = value.strip().casefold()
            if name and name not in exclude:
                names.add(name)
    return sorted(names)


def analyze_consensus(
    result: Mapping[str, Any],
    relevance: float | None = None,
    authority: int | None = None,
    content_quality: float | None = None,
) -> dict[str, Any]:
    """来源共识：去重 provider 数为主、engine 数为辅，并乘权威/证据/质量因子。"""
    providers = _collect_names(result, ("providers", "seenIn", "provider"), exclude=frozenset({"fusion"}))
    engines = _collect_names(result, ("engines",), exclude=frozenset({"fusion"}))
    provider_count = len(providers)
    engine_count = len(engines)
    effective_providers = provider_count if provider_count > 0 else (1 if engine_count > 0 else 0)
    effective_engines = engine_count if engine_count > 0 else effective_providers
    provider_factor = min(1.0, effective_providers / 3.0) if effective_providers else 0.0
    engine_factor = min(1.0, effective_engines / 3.0) if effective_engines else 0.0
    base = 0.6 * provider_factor + 0.4 * engine_factor

    auth_value: Any = authority if authority is not None else result.get("authority")
    auth_number = _as_float(auth_value)
    tier = _clamp(auth_number, 1.0, 4.0) if auth_number is not None else None
    # 缺失权威/证据/质量时不惩罚，保持中性；由 rank_result 传入完整指标。
    authority_factor = 0.72 + 0.28 * (tier / 4.0) if tier is not None else 1.0

    rel_value: Any = relevance if relevance is not None else result.get("relevance")
    rel_number = _as_float(rel_value)
    relevance_used = _clamp(rel_number) if rel_number is not None else None
    evidence_factor = 1.0 if relevance_used is None else (0.65 + 0.35 * relevance_used)

    quality_number = _as_float(content_quality)
    if quality_number is None:
        quality_meta = result.get("search_quality")
        if isinstance(quality_meta, Mapping):
            quality_number = _as_float(quality_meta.get("score"))
    quality_used = _clamp(quality_number) if quality_number is not None else None
    quality_factor = 1.0 if quality_used is None else (0.7 + 0.3 * quality_used)

    score = _clamp(base * authority_factor * evidence_factor * quality_factor)
    return {
        "score": round(score, 4),
        "provider_count": provider_count,
        "providers": providers,
        "engine_count": engine_count,
        "engines": engines,
        "effective_providers": effective_providers,
        "effective_engines": effective_engines,
        "provider_factor": round(provider_factor, 4),
        "engine_factor": round(engine_factor, 4),
        "base": round(base, 4),
        "authority_tier": round(tier, 4) if tier is not None else None,
        "authority_factor": round(authority_factor, 4),
        "relevance": round(relevance_used, 4) if relevance_used is not None else None,
        "evidence_factor": round(evidence_factor, 4),
        "content_quality": round(quality_used, 4) if quality_used is not None else None,
        "quality_factor": round(quality_factor, 4),
    }


# ---------------------------------------------------------------------------
# 默认融合策略建议（保守阈值，不修改默认行为）
# ---------------------------------------------------------------------------

_STRATEGY_DEFAULTS: dict[str, float] = {
    "min_free_success_rate": 0.95,
    "min_paid_success_rate": 0.95,
    "min_paid_quota_remaining": 50.0,
    "min_quality_gain": 0.01,
    "latency_budget_ms": 6000.0,
    "fusion_overhead_ms": 1500.0,
}

_RESERVED_PAID_NAMES = frozenset(
    {"free", "multi", "fusion", "keep_default", "keep-default", "auto", "deep", "priority", "default"}
)


def _first_number(metrics: Mapping[str, Any], keys: Iterable[str]) -> float | None:
    for key in keys:
        if key in metrics:
            value = _as_float(metrics.get(key))
            if value is not None:
                return value
    return None


def _success_rate(metrics: Mapping[str, Any], prefix: str) -> float | None:
    rate = _first_number(
        metrics,
        (f"{prefix}_success_rate", f"{prefix}_success", f"{prefix}_ok_rate"),
    )
    if rate is None:
        error = _first_number(metrics, (f"{prefix}_error_rate", f"{prefix}_error"))
        if error is not None and 0.0 <= error <= 1.0:
            rate = 1.0 - error
    if rate is None or not (0.0 <= rate <= 1.0):
        return None
    return rate


def recommend_search_strategy(metrics: Mapping[str, Any]) -> dict[str, Any]:
    """依据入参 metrics 保守推荐搜索来源策略；缺失/未知指标不会触发切换。

    metrics 可包含（均可缺省，数值均需为有限数字，rate 取值 0..1）：
      free_available: bool；free_success_rate 或 free_error_rate；
      free_p95_ms 或 free_latency_ms；
      paid_available: bool；paid_provider 或 best_paid_provider（如 "tavily"）；
      paid_success_rate 或 paid_error_rate；paid_p95_ms 或 paid_latency_ms；
      paid_quota_remaining: 剩余额度；
      quality_gain（融合相对单源离线增益，如 nDCG@k 差值），或 fusion_ndcg + single_ndcg；
      latency_budget_ms（默认 6000）、fusion_overhead_ms（默认 1500）；
      min_free_success_rate / min_paid_success_rate（默认 0.95）、
      min_paid_quota（或 min_paid_quota_remaining，默认 50）、min_quality_gain（默认 0.01）。

    返回 strategy: "free" | "multi" | 付费 provider 名 | "keep_default"，
    以及 fusion、fusion_mode、reasons、thresholds、inputs_used。
    只有免费源健康且质量增益/付费额度/组合延迟全部满足时才建议 "multi"；
    免费源不可用或超时且付费源健康、额度充足时才建议具体付费 provider；
    其余情况保持调用方默认策略，不擅自切换。
    """
    if not isinstance(metrics, Mapping):
        metrics = {}
    reasons: list[str] = []

    min_free_success = _first_number(metrics, ("min_free_success_rate",))
    if min_free_success is None or not (0.0 <= min_free_success <= 1.0):
        min_free_success = _STRATEGY_DEFAULTS["min_free_success_rate"]
    min_paid_success = _first_number(metrics, ("min_paid_success_rate",))
    if min_paid_success is None or not (0.0 <= min_paid_success <= 1.0):
        min_paid_success = _STRATEGY_DEFAULTS["min_paid_success_rate"]
    min_quality_gain = _first_number(metrics, ("min_quality_gain",))
    if min_quality_gain is None:
        min_quality_gain = _STRATEGY_DEFAULTS["min_quality_gain"]
    min_paid_quota = _first_number(metrics, ("min_paid_quota", "min_paid_quota_remaining"))
    if min_paid_quota is None or min_paid_quota < 0:
        min_paid_quota = _STRATEGY_DEFAULTS["min_paid_quota_remaining"]
    latency_budget = _first_number(metrics, ("latency_budget_ms",))
    if latency_budget is None or latency_budget <= 0:
        latency_budget = _STRATEGY_DEFAULTS["latency_budget_ms"]
    fusion_overhead = _first_number(metrics, ("fusion_overhead_ms",))
    if fusion_overhead is None or fusion_overhead < 0:
        fusion_overhead = _STRATEGY_DEFAULTS["fusion_overhead_ms"]

    free_available_raw = metrics.get("free_available")
    free_available = free_available_raw if isinstance(free_available_raw, bool) else None
    free_success = _success_rate(metrics, "free")
    free_p95 = _first_number(metrics, ("free_p95_ms", "free_latency_ms"))

    paid_available_raw = metrics.get("paid_available")
    paid_available = paid_available_raw if isinstance(paid_available_raw, bool) else None
    paid_success = _success_rate(metrics, "paid")
    paid_p95 = _first_number(metrics, ("paid_p95_ms", "paid_latency_ms"))
    paid_quota = _first_number(metrics, ("paid_quota_remaining", "paid_quota"))
    raw_paid_provider = metrics.get("paid_provider", metrics.get("best_paid_provider"))
    paid_provider = (
        raw_paid_provider.strip().casefold()
        if isinstance(raw_paid_provider, str) and raw_paid_provider.strip()
        else None
    )
    if paid_provider in _RESERVED_PAID_NAMES:
        paid_provider = None

    quality_gain = _first_number(metrics, ("quality_gain", "fusion_quality_gain", "ndcg_gain", "ndcg_quality_gain"))
    if quality_gain is None:
        fusion_ndcg = _first_number(
            metrics, ("fusion_ndcg", "fusion_ndcg_at_k", "fusion_ndcg_at_5", "fusion_ndcg_at_10")
        )
        single_ndcg = _first_number(
            metrics,
            ("single_ndcg", "single_ndcg_at_k", "single_ndcg_at_5", "single_ndcg_at_10", "best_single_ndcg"),
        )
        if fusion_ndcg is not None and single_ndcg is not None:
            quality_gain = fusion_ndcg - single_ndcg

    free_healthy = False
    if free_available is None:
        reasons.append("未提供 free_available，无法确认免费源状态")
    elif not free_available:
        reasons.append("免费源当前不可用")
    elif free_success is None:
        reasons.append("缺少免费源成功率(free_success_rate/free_error_rate)")
    elif free_success < min_free_success:
        reasons.append(f"免费源成功率 {free_success:.4f} 低于阈值 {min_free_success:.4f}")
    elif free_p95 is None:
        reasons.append("缺少免费源延迟指标(free_p95_ms/free_latency_ms)")
    elif free_p95 > latency_budget:
        reasons.append(f"免费源 p95 延迟 {free_p95:.0f}ms 超过预算 {latency_budget:.0f}ms")
    else:
        free_healthy = True
        reasons.append(
            f"免费源健康: 成功率 {free_success:.4f}≥{min_free_success:.4f}, p95 {free_p95:.0f}ms≤{latency_budget:.0f}ms"
        )

    paid_healthy = False
    if paid_available is None:
        reasons.append("未提供 paid_available，无法确认付费源状态")
    elif not paid_available:
        reasons.append("付费源当前不可用")
    elif paid_provider is None:
        reasons.append("缺少有效付费 provider 名称(paid_provider/best_paid_provider)")
    elif paid_success is None:
        reasons.append("缺少付费源成功率(paid_success_rate/paid_error_rate)")
    elif paid_success < min_paid_success:
        reasons.append(f"付费源成功率 {paid_success:.4f} 低于阈值 {min_paid_success:.4f}")
    elif paid_quota is None:
        reasons.append("缺少付费源剩余额度(paid_quota_remaining)")
    elif paid_quota < min_paid_quota:
        reasons.append(f"付费源剩余额度 {paid_quota:.0f} 低于阈值 {min_paid_quota:.0f}")
    elif paid_p95 is None:
        reasons.append("缺少付费源延迟指标(paid_p95_ms/paid_latency_ms)")
    elif paid_p95 > latency_budget:
        reasons.append(f"付费源 p95 延迟 {paid_p95:.0f}ms 超过预算 {latency_budget:.0f}ms")
    else:
        paid_healthy = True
        reasons.append(
            f"付费源 {paid_provider} 健康: 成功率 {paid_success:.4f}≥{min_paid_success:.4f}, "
            f"剩余额度 {paid_quota:.0f}≥{min_paid_quota:.0f}, "
            f"p95 {paid_p95:.0f}ms≤{latency_budget:.0f}ms"
        )

    gain_ok = False
    if quality_gain is None:
        reasons.append("缺少质量增益证据(fusion_ndcg+single_ndcg 或 quality_gain)，不启用融合")
    elif quality_gain < min_quality_gain:
        reasons.append(f"融合质量增益 {quality_gain:.4f} 低于阈值 {min_quality_gain:.4f}，不启用融合")
    else:
        gain_ok = True
        reasons.append(f"融合质量增益 {quality_gain:.4f}≥{min_quality_gain:.4f}")

    combined_latency_ok = False
    if free_p95 is not None and paid_p95 is not None:
        combined = max(free_p95, paid_p95) + fusion_overhead
        if combined <= latency_budget:
            combined_latency_ok = True
            reasons.append(
                f"融合组合延迟 max({free_p95:.0f},{paid_p95:.0f})+{fusion_overhead:.0f}="
                f"{combined:.0f}ms≤{latency_budget:.0f}ms"
            )
        else:
            reasons.append(f"融合组合延迟 {combined:.0f}ms 超过预算 {latency_budget:.0f}ms")
    else:
        reasons.append("缺少免费/付费延迟，无法确认融合组合延迟")

    strategy = "keep_default"
    fusion = False
    if free_healthy:
        if paid_healthy and gain_ok and combined_latency_ok:
            strategy = "multi"
            fusion = True
            reasons.append("免费源可用且融合增益、付费健康、额度与组合延迟均满足 → 建议 multi 融合")
        else:
            strategy = "free"
            reasons.append("免费源可用，但融合收益/成本条件未全部满足 → 建议仅用免费源")
    elif paid_healthy:
        strategy = paid_provider or "keep_default"
        reasons.append(f"免费源不健康且付费源 {strategy} 满足阈值 → 建议使用付费源")
    else:
        reasons.append("免费与付费条件均不足以安全切换 → 保持现有默认策略")

    inputs_used = {
        "free_available": free_available,
        "free_success_rate": free_success,
        "free_p95_ms": free_p95,
        "paid_available": paid_available,
        "paid_provider": paid_provider,
        "paid_success_rate": paid_success,
        "paid_p95_ms": paid_p95,
        "paid_quota_remaining": paid_quota,
        "quality_gain": quality_gain,
        "latency_budget_ms": latency_budget,
        "fusion_overhead_ms": fusion_overhead,
    }
    thresholds = {
        "min_free_success_rate": min_free_success,
        "min_paid_success_rate": min_paid_success,
        "min_paid_quota_remaining": min_paid_quota,
        "min_quality_gain": min_quality_gain,
        "latency_budget_ms": latency_budget,
        "fusion_overhead_ms": fusion_overhead,
    }
    return {
        "strategy": strategy,
        "fusion": fusion,
        "fusion_mode": "balanced" if fusion else None,
        "reasons": reasons,
        "thresholds": thresholds,
        "inputs_used": inputs_used,
    }
