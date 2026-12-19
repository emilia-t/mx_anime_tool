"""按一句自然语言需求批量改文件名。

和 llm.py 的字幕配对是同一个思路：模型只负责「起名字」，其余全部在本地裁定。

  * 模型只输出「下标 → 新文件名」，不输出路径，也不决定改到哪去；
  * 后缀强行沿用原名，模型写错后缀一律判为无效；
  * 重名、目标已存在这类事由本地查表决定，不问模型；
  * 名字过一遍 fs.check_name，Windows 上不能用的直接拦下；
  * 结果按「文件名 + 需求」做内容哈希缓存，同一批重复点不再花钱。

需求能读成「把 A 替换成 B」时**不调模型**，直接做字面替换：这类需求答案唯一，
交给模型反而会自作主张（实测把 `[作品名]` 里的方括号留下了，只换了括号内的字）。
读不出唯一规则时才退回模型。

执行复用 execute.apply 的两阶段提交，所以 `01 → 02`、`02 → 01` 这种互换，
以及目标槽位本身也是本批次源文件的情况，都能安全落地；中途失败整体回滚。
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import execute, fs, llm

# 需求输入框的字数上限，界面与校验共用这一个常量
MAX_NEED_LEN = 120

STATUS_READY = "待执行"
STATUS_SAME = "未变"
STATUS_INVALID = "无效"
STATUS_CONFLICT = "冲突"
STATUS_MISSING = "未返回"
STATUS_SKIP = "不涉及"
STATUS_DONE = "已重命名"
STATUS_FAILED = "失败"

# 方案是怎么来的：需求能读成字面替换就在本地算，否则才调模型
ENGINE_LOCAL = "local"
ENGINE_AI = "ai"

EVENT = Callable[[str, str], None]

# 常见配置文件 / 缓存 / 快捷方式：跟着改名只会把程序配置改坏，界面上默认不勾选
CONFIG_EXTS = frozenset(
    {
        ".ini", ".config", ".cfg", ".conf", ".yaml", ".yml", ".toml", ".json",
        ".jsonc", ".xml", ".properties", ".env", ".lock", ".log", ".db",
        ".sqlite", ".sqlite3", ".reg", ".lnk", ".url", ".desktop", ".bak", ".tmp",
    }
)

# 没有后缀的文件在界面上这么显示，命令行里用 none 表示
NO_EXT_LABEL = "(无后缀)"

SYSTEM_PROMPT = """你是一个文件批量重命名助手。

用户给出一段文件列表（每行「序号. 文件名」）和一句中文需求，你要为每个文件起一个新名字。

规则：
1. 只输出新文件名，不要带目录，不要带路径分隔符。
2. 后缀名必须和原文件完全一致（原来是 .ass 就还是 .ass，原来是 .mkv 就还是 .mkv）。
3. 严格按需求改；需求没提到的部分保持原样，宁可少改，绝不自由发挥。
4. 不能含 Windows 非法字符 \\ / : * ? " < > |，不能以空格或点结尾。
5. 同一批里新名字不能重复，也不能撞上列表里没被改名的文件。
6. 数字编号保持原宽度（01 不要写成 1，便于排序）。
7. 判断不了、需求用不上的文件就不要放进 renames，绝对不要编造名字。
8. 列表可能来自多个目录，只看文件名本身，不要假设它们都在同一个目录下。
9. 需求说「把 A 替换为 B」「A 换成 B」「A → B」时，A 和 B 都是**字面文本**，
   符号也算文本的一部分。需求里 A 带了方括号 `[]`、下划线 `_`、空格，就必须连
   这些符号一起原样换掉，不许只换括号里的内容、也不许自己补或删符号。
   例：把 `[Foo_Bar]` 换为 ` Foo Bar `，则 `[FLsnow][Foo_Bar][02].mkv` →
   `[FLsnow] Foo Bar [02].mkv`；写成 `[FLsnow][ Foo Bar ][02].mkv` 是错的。

只输出 JSON，不要解释，不要 markdown 代码块：
{"renames":[{"index":1,"name":"新文件名.ass","reason":"一句话原因"}]}
index 从 1 开始，对应下面文件列表的序号。"""

PROMPT_VERSION = "ainame-2"

# 每个请求最多送多少个文件：太大容易被模型漏掉，太小则请求数变多
BATCH_MIN = 10
BATCH_MAX = 80


@dataclass
class Proposal:
    """一个文件的改名建议。``new_name`` 在没被接受前等于原名。"""

    source: Path
    new_name: str
    reason: str = ""
    status: str = STATUS_READY
    detail: str = ""

    @property
    def target(self) -> Path:
        return self.source.with_name(self.new_name)

    @property
    def ready(self) -> bool:
        return self.status == STATUS_READY

    @property
    def changed(self) -> bool:
        return self.new_name != self.source.name


@dataclass
class Plan:
    need: str = ""
    proposals: list[Proposal] = field(default_factory=list)
    error: str = ""
    cached: bool = False
    state: str = ""
    journal_id: str = ""
    engine: str = ""  # ENGINE_LOCAL / ENGINE_AI
    rules: list[ReplaceRule] = field(default_factory=list)

    def count(self, *statuses: str) -> int:
        return sum(1 for p in self.proposals if p.status in statuses)

    @property
    def ready(self) -> list[Proposal]:
        return [p for p in self.proposals if p.ready]

    @property
    def local(self) -> bool:
        return self.engine == ENGINE_LOCAL

    def summary(self) -> str:
        if not self.proposals:
            return "还没有待改名的文件"
        parts = [f"共 {len(self.proposals)} 个文件"]
        for status in (
            STATUS_READY, STATUS_DONE, STATUS_SAME, STATUS_CONFLICT,
            STATUS_INVALID, STATUS_MISSING, STATUS_SKIP, STATUS_FAILED,
        ):
            count = self.count(status)
            if count:
                parts.append(f"{status} {count}")
        return " · ".join(parts)


# --------------------------------------------------------------- 文件类型


def normalize_ext(value: str) -> str:
    """把 ``ass`` / ``.ASS`` / ``(无后缀)`` / ``none`` 统一成小写带点的键。"""
    text = str(value).strip().casefold()
    if not text or text in {NO_EXT_LABEL, "none", "noext", "no-ext", "(none)"}:
        return ""
    if not text.startswith("."):
        text = "." + text
    return text


def ext_key(path: Path) -> str:
    """文件类型键：小写带点；没有后缀返回空串。"""
    return normalize_ext(path.suffix)


def ext_label(ext: str) -> str:
    return ext or NO_EXT_LABEL


def ext_cli_value(ext: str) -> str:
    """反方向：把类型键写成命令行 ``--ext`` 里的那一段。"""
    return ext.lstrip(".") or "none"


def default_checked(ext: str) -> bool:
    """新扫到的类型默认勾选；常见配置文件默认不勾。"""
    return ext not in CONFIG_EXTS


def scan_types(files: Iterable[Path]) -> list[tuple[str, int]]:
    """统计文件类型：``[(类型键, 个数)]``，多的在前，同数量按名字排。"""
    counts: dict[str, int] = {}
    for path in files:
        key = ext_key(path)
        counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def filter_exts(files: Iterable[Path], exts: Iterable[str]) -> list[Path]:
    """只留下类型被选中的文件；``exts`` 为空就是什么都不留。"""
    allowed = {normalize_ext(value) for value in exts}
    return [path for path in files if ext_key(path) in allowed]


# --------------------------------------------------------------- 名称差异

DIFF_SAME = "same"
DIFF_ADD = "add"  # 只有新名字里有
DIFF_DEL = "del"  # 只有旧名字里有


def _lcs_segments(old: str, new: str) -> list[tuple[str, str]]:
    """字符级 LCS：中间段比较，输出 same / del / add，同类相邻合并。"""
    if not old:
        return [(DIFF_ADD, new)] if new else []
    if not new:
        return [(DIFF_DEL, old)]

    # 名字很短，DP 就够；异常长的直接整段替换，别为预览卡住界面
    if len(old) * len(new) > 40000:
        return [(DIFF_DEL, old), (DIFF_ADD, new)]

    n, m = len(old), len(new)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, below = dp[i], dp[i + 1]
        char = old[i]
        for j in range(m - 1, -1, -1):
            if char == new[j]:
                row[j] = below[j + 1] + 1
            else:
                row[j] = below[j] if below[j] >= row[j + 1] else row[j + 1]

    out: list[list[str]] = []
    i = j = 0
    while i < n and j < m:
        if old[i] == new[j]:
            out.append([DIFF_SAME, old[i]])
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            out.append([DIFF_DEL, old[i]])
            i += 1
        else:
            out.append([DIFF_ADD, new[j]])
            j += 1
    while i < n:
        out.append([DIFF_DEL, old[i]])
        i += 1
    while j < m:
        out.append([DIFF_ADD, new[j]])
        j += 1

    merged: list[tuple[str, str]] = []
    for kind, text in out:
        if merged and merged[-1][0] == kind:
            merged[-1] = (kind, merged[-1][1] + text)
        else:
            merged.append((kind, text))
    return merged


def _coalesce(segments: list[tuple[str, str]], min_same: int = 2) -> list[tuple[str, str]]:
    """把碎成单字的修改合并成块：``scjp → chs`` 显示成一红块一绿块。

    两个变化块之间只夹着 ``min_same`` 个以下相同字符（例如 ``sc|jp`` 里的 ``c``）
    时，那个字符算作「被替换的一部分」，红绿两边都带上它；夹在开头或结尾的
    短相同片段则保持原样，免得把没动的字符也涂上色。拼回去仍然严格等于原名。
    """
    clusters: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for kind, text in segments:
        if kind == DIFF_SAME and len(text) >= min_same:
            clusters.append(current)
            clusters.append([(kind, text)])
            current = []
        else:
            current.append((kind, text))
    clusters.append(current)

    out: list[tuple[str, str]] = []
    for cluster in clusters:
        changes = [
            index
            for index, (kind, _text) in enumerate(cluster)
            if kind != DIFF_SAME
        ]
        if not changes:
            out.extend(cluster)  # 纯相同片段（可能由几段短片段组成）
            continue
        first, last = changes[0], changes[-1]
        out.extend(cluster[:first])
        middle = cluster[first : last + 1]
        old_text = "".join(
            text for kind, text in middle if kind != DIFF_ADD
        )
        new_text = "".join(
            text for kind, text in middle if kind != DIFF_DEL
        )
        if old_text:
            out.append((DIFF_DEL, old_text))
        if new_text:
            out.append((DIFF_ADD, new_text))
        out.extend(cluster[last + 1 :])

    # LCS 的尾部相同段和剥下来的公共后缀可能挨在一起，最后再归并一次
    merged: list[tuple[str, str]] = []
    for kind, text in out:
        if merged and merged[-1][0] == kind:
            merged[-1] = (kind, merged[-1][1] + text)
        else:
            merged.append((kind, text))
    return merged


def diff_names(old: str, new: str) -> list[tuple[str, str]]:
    """比较新旧文件名，返回 ``[(种类, 文本)]``：``same`` / ``del`` / ``add``。

    顺序是「旧名的字符按出现次序、替换处先删后增」，所以过滤掉 ``add`` 拼回去
    正好是旧名，过滤掉 ``del`` 正好是新名。界面靠它给差异片段上不同颜色。
    公共前后缀先剥掉，真正做 LCS 的通常只剩中间几个字，几百行也不卡。
    """
    if old == new:
        return [(DIFF_SAME, old)] if old else []

    limit = min(len(old), len(new))
    head = 0
    while head < limit and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < limit - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1

    old_mid = old[head : len(old) - tail]
    new_mid = new[head : len(new) - tail]

    segments: list[tuple[str, str]] = []
    if head:
        segments.append((DIFF_SAME, old[:head]))
    segments.extend(_lcs_segments(old_mid, new_mid))
    if tail:
        segments.append((DIFF_SAME, old[len(old) - tail :]))
    return _coalesce(segments)


# --------------------------------------------------------------- 收集文件


def _add_path(files: dict[str, Path], path: Path) -> None:
    try:
        if not path.is_file() or path.name.startswith("."):
            return
    except OSError:
        return
    files.setdefault(os.path.normcase(str(path)), path)


def expand(
    entries: Iterable[str | Path],
    *,
    recursive: bool = True,
    exts: Iterable[str] | None = None,
) -> list[Path]:
    """把用户加进来的目录与文件展开成文件清单。

    目录按 ``recursive`` 决定要不要进子目录；隐藏文件与隐藏目录一律跳过
    （`.git`、缩略图缓存之类混进重命名计划只会添乱）。同一文件重复加入
    只留一份，返回顺序按「目录 + 自然排序」，和资源管理器看起来一致。
    ``exts`` 给定时只留这些类型（见 :func:`normalize_ext`），``None`` 表示不筛。
    """
    files: dict[str, Path] = {}
    for raw in entries:
        path = Path(os.path.expandvars(os.path.expanduser(str(raw))))
        if path.is_dir():
            if not recursive:
                try:
                    children = list(path.iterdir())
                except OSError:
                    continue
                for child in children:
                    _add_path(files, child)
                continue
            for root, dirs, names in os.walk(path):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in names:
                    if name.startswith("."):
                        continue
                    _add_path(files, Path(root) / name)
        else:
            _add_path(files, path)

    files_sorted = sorted(
        files.values(),
        key=lambda p: (str(p.parent).casefold(), fs.natural_key(p.name)),
    )
    if exts is None:
        return files_sorted
    return filter_exts(files_sorted, exts)


# --------------------------------------------------------------- 字面替换
#
# 「把 A 替换为 B」这种需求的答案是唯一的，交给模型反而会自我发挥：
# 实测让它把 `[Foo_Bar]` 换成 ` Foo Bar `，它只换了括号里的字，方括号留着。
# 所以这类需求在本地直接算，一个字符都不猜。

# 需求里给文本加引号的写法都认：开引号 → 收引号
_QUOTE_CLOSERS = {
    '"': '"', "'": "'",
    "“": "”", "‘": "’", "「": "」", "『": "』",
    "【": "】", "《": "》", "〈": "〉", "〔": "〕",
}

# 「A 替换为 B」里的连接词。长的排前面，否则「替换」会抢掉「替换为」
_REPLACE_WORDS = (
    "替换成", "替换为", "替换掉", "替换上", "替换",
    "换为", "换成", "改换成", "改称为",
    "改为", "改成", "变为", "变成", "更名成", "更名为",
    "重命名为", "重命名成", "命名为",
)

_SEPARATOR_RE = re.compile(
    "|".join(re.escape(word) for word in _REPLACE_WORDS) + r"|→|->|=>",
    re.IGNORECASE,
)

# 需求的停顿处：「把 A 换成 B，把 C 换成 D」要按逗号切开分别读，
# 否则左边那句会把右边整段吃进去
_CLAUSE_PUNCT = "，,；;。\n"
_CLAUSE_RE = re.compile(r"然后|接着|并且|再把|同时")


def _split_clauses(need: str) -> list[str]:
    """按停顿标点切小句，引号里的标点不算（`把"a,b"换成"c"` 不能从中间切开）。"""
    clauses: list[str] = []
    buffer: list[str] = []
    index = 0
    while index < len(need):
        char = need[index]
        closer = _QUOTE_CLOSERS.get(char)
        if closer is not None:
            end = need.find(closer, index + 1)
            if end < 0:  # 引号没闭合，原样留着
                buffer.append(char)
                index += 1
                continue
            buffer.append(need[index : end + 1])
            index = end + 1
            continue
        if char in _CLAUSE_PUNCT:
            clauses.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
        index += 1
    clauses.append("".join(buffer))

    pieces: list[str] = []
    for clause in clauses:
        pieces.extend(_CLAUSE_RE.split(clause))
    return pieces

# 「用新文本替换旧文本」这一侧的开头词，遇到就把两侧顺序反过来
_REVERSED_HEADS = ("用", "使用", "以")

# 需求里一旦出现这些动作，就不只是「替换」了（还要删、加、改大小写…），
# 本地只做替换会漏掉另一半意图，整条交给模型
_UNSUPPORTED_WORDS = (
    "去掉", "去除", "删除", "删掉", "删去", "移除", "清除", "清掉", "抹掉",
    "加上", "添加", "插入", "补上", "补全", "追加", "拼接", "合并",
    "大写", "小写", "翻译", "拼音", "缩写", "重新排列", "排序", "倒序",
)

# 没有引号时，两侧文本外面这些废话要剥掉。
# 只收多字词：单字「对 / 里 / 中 / 都」剥了会伤到真名字（「对马岛之魂」「京都」），
# 剥错会直接改错文件，不剥最多是退回模型，所以宁可少剥。
_LEFT_FILLERS = (
    "请帮我", "请帮忙", "帮我把", "帮我", "请", "将", "把",
    "文件名中的", "文件名里的", "文件名中", "文件名里", "文件名",
    "名字中的", "名字里的", "名字中", "名字里", "名字",
    "全部", "所有", "所有的", "其中", "里面的", "中的", "里的",
)
_RIGHT_FILLERS = ("吧", "谢谢")

# 「把 _ 都换成空格」里的「都」是副词，只有前面带空白时才敢剥：
# 「首都」「京都」这种是名字的一部分，剥了就改错名
_LEFT_ADVERB_RE = re.compile(r"\s+(都|全部|全都|所有的?)\s*$")
_EDGE_PUNCT = " \t\r\n，,。；;、:：!！?？\"'“”‘’「」『』【】《》"


@dataclass(frozen=True)
class ReplaceRule:
    """一条字面替换：把 ``old`` 换成 ``new``，两段都连符号一起算。"""

    old: str
    new: str

    def describe(self) -> str:
        return f"「{self.old}」→「{self.new}」"


def _quoted_spans(text: str) -> list[tuple[int, int, str]]:
    """找出所有成对的引号，返回 ``[(起, 止, 引号内文本)]``，止不含。"""
    spans: list[tuple[int, int, str]] = []
    index = 0
    while index < len(text):
        closer = _QUOTE_CLOSERS.get(text[index])
        if closer is None:
            index += 1
            continue
        end = text.find(closer, index + 1)
        if end < 0:
            break  # 引号没闭合，当没写过
        inner = text[index + 1 : end]
        if inner:  # 空引号没有意义，跳过
            spans.append((index, end + 1, inner))
        index = end + 1
    return spans


def _strip_fillers(text: str, fillers: tuple[str, ...]) -> str:
    """反复剥掉开头 / 结尾的助词与标点，直到没有可剥的。"""
    result = text.strip(_EDGE_PUNCT)
    changed = True
    while changed:
        changed = False
        result = result.strip(_EDGE_PUNCT)
        for filler in fillers:
            if result.startswith(filler) and len(result) > len(filler):
                result = result[len(filler) :].strip(_EDGE_PUNCT)
                changed = True
                break
    return result


def _strip_tail(text: str) -> str:
    result = text.strip(_EDGE_PUNCT)
    changed = True
    while changed:
        changed = False
        result = result.strip(_EDGE_PUNCT)
        for filler in _RIGHT_FILLERS:
            if result.endswith(filler) and len(result) > len(filler):
                result = result[: -len(filler)].strip(_EDGE_PUNCT)
                changed = True
                break
    return result


def _side_text(text: str, *, left: bool) -> str:
    """取连接词一侧的文本。

    有引号就取引号内、**原样保留空格**（用户写 `" Foo "` 就是要在两侧留空格）；
    没有引号才去掉「把 / 全部 / 吧」这类废话，因为那时两侧是自由文本。
    左侧只剥开头词、不剥结尾：结尾的字很可能是名字的一部分。
    """
    spans = _quoted_spans(text)
    if spans:
        return spans[-1][2] if left else spans[0][2]
    if left:
        cleaned = _strip_fillers(text, _LEFT_FILLERS)
        return _LEFT_ADVERB_RE.sub("", cleaned).strip()
    return _strip_tail(_strip_fillers(text, _LEFT_FILLERS))


def parse_replace_rules(need: str) -> list[ReplaceRule]:
    """把「把 A 替换为 B」读成替换规则；读不出唯一含义就返回空列表。

    宁可不认（退回模型）也不猜：误判会直接把文件名改坏，比少改一次严重得多。
    先按逗号 / 分号这类停顿切成小句，每句最多认一条规则；某一句说不清就整体作废。
    """
    if any(word in need for word in _UNSUPPORTED_WORDS):
        return []  # 需求还包含删除 / 添加之类的动作，本地替换覆盖不全

    rules: list[ReplaceRule] = []
    for clause in _split_clauses(need):
        if not clause.strip():
            continue  # 「然后保存」这种没有替换的碎句直接跳过
        matches = list(_SEPARATOR_RE.finditer(clause))
        if not matches:
            continue
        if len(matches) > 1:
            return []  # 一句里两个连接词，切不准

        found = matches[0]
        left_raw = clause[: found.start()]
        right_raw = clause[found.end() :]

        left = _side_text(left_raw, left=True)
        right = _side_text(right_raw, left=False)

        if left_raw.strip().startswith(_REVERSED_HEADS):
            old, new = right, left  # 「用新文本替换旧文本」
        else:
            old, new = left, right

        if not old.strip() or not new.strip() or old == new:
            return []  # 有一条说不清，整体作废
        if "、" in old:
            return []  # 「把 A、B 都换成 C」是一对多，交给模型
        rules.append(ReplaceRule(old, new))
    return rules


def _replace_in_name(name: str, rules: Iterable[ReplaceRule]) -> tuple[str, int]:
    """在文件名上依次做字面替换，返回 (新名字, 命中次数)。

    在**完整文件名**上替换，这样需求里写了后缀也能匹配；后缀有没有被改坏
    交给 ``_check_name`` 判（它会把后缀不同的名字判成无效）。
    """
    hits = 0
    result = name
    for rule in rules:
        if rule.old in result:
            hits += result.count(rule.old)
            result = result.replace(rule.old, rule.new)
    return result, hits


def _plan_by_replacement(
    paths: list[Path], need: str, rules: list[ReplaceRule], emit: EVENT
) -> Plan | None:
    """按字面替换直接算出方案；一个文件都没命中就返回 None，让调用方退回模型。"""
    plan = Plan(need=need, proposals=[Proposal(p, p.name) for p in paths])
    plan.engine = ENGINE_LOCAL
    plan.rules = list(rules)

    hits = 0
    for proposal in plan.proposals:
        new_name, count = _replace_in_name(proposal.source.name, rules)
        if not count:
            proposal.status = STATUS_SKIP
            proposal.detail = "文件名里没有要替换的文本"
            continue
        hits += count
        proposal.new_name = new_name
        proposal.reason = "字面替换"

    if not hits:
        return None  # 一条都没命中，多半不是替换需求，交给模型判
    emit(
        "识别为字面替换："
        + "、".join(rule.describe() for rule in rules)
        + "（本地直接改，不调用模型）",
        "info",
    )
    _review(plan.proposals)
    return plan


# --------------------------------------------------------------- 组装请求


def _user_prompt(names: list[str], need: str) -> str:
    lines = [f"{index + 1}. {name}" for index, name in enumerate(names)]
    return f"需求：{need}\n\n文件列表：\n" + "\n".join(lines)


def _parse(data: dict, names: list[str]) -> dict[int, tuple[str, str]]:
    """把模型返回的 renames 整理成 {下标: (新名字, 原因)}，越界的一律丢弃。"""
    found: dict[int, tuple[str, str]] = {}
    for item in data.get("renames", []):
        if not isinstance(item, dict):
            continue
        try:
            index = int(item["index"]) - 1
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= index < len(names)) or index in found:
            continue  # 越界或同一个文件给了两个答案，只认第一个
        name = str(item.get("name") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not name:
            continue
        found[index] = (name, reason)
    return found


def _clean_name(raw: str) -> str:
    """模型偶尔会把目录带进名字里；只保留最后一段。"""
    pieces = [piece for piece in raw.replace("\\", "/").split("/") if piece.strip()]
    return pieces[-1].strip().strip('"').strip("'") if pieces else ""


def _check_name(raw: str, source: Path) -> tuple[str, str]:
    """返回 (可用名字, 问题说明)。问题说明非空表示这个名字不能用。"""
    name = _clean_name(raw)
    if not name:
        return "", "模型给的名字是空的"

    want = source.suffix
    got = Path(name).suffix
    if want and not got:
        name += want  # 只补后缀，不算模型错
    elif got.casefold() != want.casefold():
        if not want:
            return "", "原名没有后缀，新名字也不能加后缀"
        return "", f"后缀必须是 {want}（模型给的是 {got or '空'}）"

    ok, problem = fs.check_name(name)
    if not ok:
        return "", problem
    return name, ""


def _review(proposals: list[Proposal]) -> None:
    """本地复核：后缀、非法字符、重名、目标已存在。就地改状态。"""
    for proposal in proposals:
        if proposal.status != STATUS_READY:
            continue
        try:
            if not proposal.source.exists():
                proposal.status = STATUS_FAILED
                proposal.detail = "源文件已不存在"
                continue
        except OSError as exc:
            proposal.status = STATUS_FAILED
            proposal.detail = f"无法访问源文件：{exc}"
            continue
        name, problem = _check_name(proposal.new_name, proposal.source)
        if problem:
            proposal.new_name = proposal.source.name
            proposal.status = STATUS_INVALID
            proposal.detail = problem
            continue
        proposal.new_name = name
        if not proposal.changed:
            proposal.status = STATUS_SAME
            proposal.detail = "与原名相同"

    # 同一批里新名字不能撞车（Windows 不区分大小写，按 casefold 比）
    seen: dict[str, Proposal] = {}
    for proposal in proposals:
        if proposal.status != STATUS_READY:
            continue
        key = proposal.new_name.casefold()
        first = seen.get(key)
        if first is not None:
            proposal.status = STATUS_CONFLICT
            proposal.detail = f"与「{first.source.name}」的新名字重复"
            if first.status == STATUS_READY:
                first.status = STATUS_CONFLICT
                first.detail = f"与「{proposal.source.name}」的新名字重复"
            continue
        seen[key] = proposal

    # 目标已经存在，而且占着它的文件不会挪走 → 真冲突。
    # 一条变冲突会让另一条「本来指望它腾位置」也跟着变冲突，所以要循环到稳定。
    while True:
        movable = {
            os.path.normcase(str(p.source)) for p in proposals if p.ready
        }
        changed = False
        for proposal in proposals:
            if proposal.status != STATUS_READY:
                continue
            target = proposal.target
            try:
                exists = target.exists()
            except OSError:
                exists = False
            if not exists:
                continue
            if os.path.normcase(str(target)) in movable:
                continue  # 槽位会被本批次腾出来
            proposal.status = STATUS_CONFLICT
            proposal.detail = "目标文件已存在"
            changed = True
        if not changed:
            break


# --------------------------------------------------------------- 分析


def analyze(
    paths: list[Path],
    need: str,
    cfg: llm.LlmConfig,
    *,
    on_event: EVENT | None = None,
    use_cache: bool = True,
) -> Plan:
    """把文件清单和需求交给模型，返回逐条的改名建议。

    某一批调用失败时不再继续请求后面的批次（多半是 Key / 网络问题，
    继续打只会更糟），失败批次里的文件标成「失败」，原因写进 detail。
    """
    emit: EVENT = on_event or (lambda _msg, _level: None)
    need = " ".join(need.split())
    plan = Plan(need=need, proposals=[Proposal(p, p.name) for p in paths])

    if not paths:
        plan.error = "没有待改名的文件"
        return plan
    if not need:
        plan.error = "需求不能为空"
        return plan
    if len(need) > MAX_NEED_LEN:
        plan.error = f"需求最多 {MAX_NEED_LEN} 字"
        return plan

    # 能读成「把 A 换成 B」就直接本地算：答案唯一，也省一次调用。
    # 放在「是否配好 AI」之前，所以没配模型时纯替换需求照样能用。
    rules = parse_replace_rules(need)
    if rules:
        local = _plan_by_replacement(paths, need, rules, emit)
        if local is not None:
            return local

    if not cfg.ready:
        # 有替换规则却没命中任何文件，说明需求方向可能不对，这里说清楚
        plan.error = "未配置在线 AI 服务（地址 / 模型 / API Key）"
        if rules:
            plan.error = "需求里的待替换文本没出现在任何文件名里，也没配置在线 AI 服务"
        for proposal in plan.proposals:
            proposal.status = STATUS_SKIP
            proposal.detail = plan.error
        return plan

    size = max(BATCH_MIN, min(cfg.max_items or BATCH_MIN, BATCH_MAX))
    batches = [paths[start : start + size] for start in range(0, len(paths), size)]
    cached_any = False
    plan.engine = ENGINE_AI

    for number, chunk in enumerate(batches, start=1):
        names = [path.name for path in chunk]
        emit(f"第 {number}/{len(batches)} 批：{len(chunk)} 个文件交给 {cfg.model} …", "info")
        try:
            data, cached = llm.request_json(
                cfg,
                SYSTEM_PROMPT,
                _user_prompt(names, need),
                namespace=f"{PROMPT_VERSION}",
                use_cache=use_cache,
            )
        except llm.LlmError as exc:
            offset = (number - 1) * size
            for proposal in plan.proposals[offset:]:
                proposal.status = STATUS_FAILED
                proposal.detail = f"AI 调用失败：{exc}"
            plan.error = str(exc)
            emit(f"AI 调用失败：{exc}", "error")
            # 前面几批已经拿到名字，仍然要过一遍复核，免得带着未校验的名字执行
            _review(plan.proposals)
            return plan

        cached_any = cached_any or cached
        found = _parse(data, names)
        for offset, _path in enumerate(chunk):
            proposal = plan.proposals[(number - 1) * size + offset]
            hit = found.get(offset)
            if hit is None:
                proposal.status = STATUS_MISSING
                proposal.detail = "模型没有给出新名字（可能认为无需改动）"
                continue
            proposal.new_name, proposal.reason = hit

    plan.cached = cached_any
    if cached_any:
        emit("命中上次的缓存结果，这次没有消耗模型调用。", "info")
    _review(plan.proposals)
    return plan


# --------------------------------------------------------------- 执行


def apply(plan: Plan, on_event: EVENT | None = None) -> Plan:
    """执行计划里所有「待执行」的条目。文件名互换也能安全落地。"""
    emit: EVENT = on_event or (lambda _msg, _level: None)
    # 从分析到点执行之间文件可能已经变了，落盘前再复核一遍状态
    _review(plan.proposals)
    ready = plan.ready
    if not ready:
        plan.error = plan.error or "没有可执行的条目"
        return plan

    pairs = [(p.source, p.target) for p in ready]
    result = execute.apply(pairs, emit, execute.MODE_MOVE)
    plan.state = result.state
    plan.journal_id = result.journal_id

    if result.state == "已完成":
        for proposal in ready:
            proposal.status = STATUS_DONE
            proposal.detail = "已改名"
        return plan

    reason = result.errors[0] if result.errors else result.state
    for proposal in ready:
        proposal.status = STATUS_FAILED
        proposal.detail = f"未执行：{reason}"
    plan.error = result.state
    return plan
