"""R7.2 need-to-know memory retrieval.

Pipeline: gate -> seeds with absolute and relative relevance floors -> FTS5
keyword step -> expansion (depth by task type, never through the session hub,
fan-out limit) -> relevance-gated rerank with near-duplicate suppression ->
node-level packing under a hard token budget (L1 summaries, top nodes
upgraded to L2 full text; a node is never cut in the middle).
"""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.services.memory.token_estimator import estimate_tokens

SEED_TOP_K = 8
FTS_LIMIT = 8
FTS_TERMS = 3
ABSOLUTE_FLOOR = 0.34
RELATIVE_FLOOR = 0.5
EXPANSION_FLOOR = 0.25
FAN_OUT = 5
L1_CHARS = 200
L2_CHARS = 1500
MAX_L2 = 3
HUB_TYPES = {"Conversation"}

STOPWORDS = set("""
a an the and or but if then so to of in on at by for with from into about as is are was were be been being do does did
have has had this that these those it its i you he she we they me my your our their what which who whom how why when
where can could should would will shall may might must not no yes please just also there here some any all more most
very ok okay thanks thank hi hello hey let lets make show tell give get use using
и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне было вот от меня еще нет
о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до вас нибудь опять уж вам ведь там потом себя
ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе под будет ж
тогда кто этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были куда зачем всех
никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего них какая много разве три
эту моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя такой им более всегда конечно всю между это эта
пожалуйста спасибо привет давай сделай покажи скажи работает сработало заработало понятно ясно отлично супер класс готово
works work worked working fine great good nice cool done perfect awesome got sounds right
""".split())

TRIVIAL = re.compile(
    r"^\s*(hi|hello|hey|thanks|thank you|thx|ok|okay|cool|great|nice|good|yes|no|sure|bye|"
    r"привет|здравствуй(те)?|спасибо|благодарю|ок|окей|хорошо|отлично|супер|да|нет|ага|понял|пока)"
    r"[\s!.,)]*$", re.IGNORECASE,
)
REFERENCE = re.compile(
    r"\b(that file|this file|the file|as before|like before|earlier|previous(ly)?|above|again|last time|remember|"
    r"we (did|discussed|decided)|the error|that error|same (as|error)|continue|"
    r"тот файл|этот файл|как раньше|как прежде|ранее|раньше|выше|снова|опять|прошл\w*|предыдущ\w*|помнишь|"
    r"мы (делали|обсуждали|решили)|ту ошибку|та ошибка|эту ошибку|продолж\w*)\b", re.IGNORECASE,
)
DEEP_TASK = re.compile(
    r"\b(debug|traceback|stack trace|exception|why|architecture|design|depend\w*|refactor|root cause|"
    r"отлад\w*|ошибк\w*|почему|архитектур\w*|зависимост\w*|рефактор\w*|причин\w*)\b", re.IGNORECASE,
)


def terms_of(text: str) -> List[str]:
    words = re.findall(r"[\w][\w.-]{2,}", (text or "").lower())
    return list(dict.fromkeys(w.strip(".-") for w in words if w.strip(".-") not in STOPWORDS and not w.isdigit()))


def gate(prompt: str) -> Tuple[bool, str]:
    """Decide whether memory is needed at all."""
    text = (prompt or "").strip()
    if not text:
        return False, "empty prompt"
    if REFERENCE.search(text):
        return True, "refers to earlier work"
    if TRIVIAL.match(text):
        return False, "greeting or acknowledgement"
    if not terms_of(text):
        return False, "no content words"
    return True, "content prompt"


def depth_for(prompt: str) -> int:
    return 2 if DEEP_TASK.search(prompt or "") else 1


def _attributes(node: Dict[str, Any]) -> Dict[str, Any]:
    raw = node.get("attributes_json")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


def node_text(node: Dict[str, Any]) -> str:
    attrs = _attributes(node)
    return str(node.get("text_content") or attrs.get("summary") or attrs.get("content")
               or attrs.get("result") or attrs.get("command") or "")


def lexical_relevance(query_terms: Sequence[str], node: Dict[str, Any]) -> float:
    if not query_terms:
        return 0.0
    haystack = " ".join((str(node.get("label") or ""), node_text(node))).lower()
    hits = 0.0
    for term in query_terms:
        if term in haystack:
            hits += 1.0
        elif len(term) >= 6 and term[:max(5, len(term) - 3)] in haystack:  # crude stem: Russian endings
            hits += 0.7
    return min(1.0, hits / min(len(query_terms), 4))


def relevance(query_terms: Sequence[str], node: Dict[str, Any]) -> float:
    lexical = lexical_relevance(query_terms, node)
    vector = max(0.0, float(node.get("vector_score") or 0.0))
    # Lexical overlap with content words is the precise signal; the vector score
    # only helps when it is strong (paraphrases), and never alone below the floor.
    return max(lexical, 0.55 * lexical + 0.45 * vector, vector * 0.8 if vector >= 0.6 else 0.0)


def tie_break(node: Dict[str, Any], now: Optional[float] = None) -> float:
    now = now or time.time()
    last = node.get("last_used_at")
    age = 0.0
    if last:
        try:
            age = max(0.0, now - datetime.fromisoformat(str(last).replace("Z", "+00:00")).timestamp())
        except (TypeError, ValueError, OverflowError):
            age = 0.0
    freshness = math.exp(-age / 86400.0)
    importance = min(1.0, float(node.get("score_importance") or 1.0))
    usage = min(1.0, math.log1p(int(node.get("usage_count") or 1)) / 5.0)
    return 0.5 * freshness + 0.3 * importance + 0.2 * usage


def _shingles(text: str) -> set:
    return set(re.findall(r"\w+", text.lower()))


def select(candidates: Iterable[Dict[str, Any]], query_terms: Sequence[str],
           absolute_floor: float = ABSOLUTE_FLOOR, relative_floor: float = RELATIVE_FLOOR) -> List[Dict[str, Any]]:
    """Relevance gates; freshness, importance and usage only break ties. Near-duplicates are dropped."""
    scored = []
    for node in candidates:
        if node.get("node_type") in HUB_TYPES:
            continue
        rel = relevance(query_terms, node)
        floor = absolute_floor if node.get("_seed", True) else max(EXPANSION_FLOOR, absolute_floor * 0.75)
        if rel < floor:
            continue
        node["relevance"] = round(rel, 3)
        node["final_score"] = rel + 0.1 * tie_break(node)
        scored.append(node)
    if not scored:
        return []
    best = max(n["relevance"] for n in scored)
    scored = [n for n in scored if n["relevance"] >= relative_floor * best]
    scored.sort(key=lambda n: (-n["final_score"], str(n.get("id"))))
    picked, seen = [], []
    for node in scored:
        words = _shingles(f"{node.get('label')} {node_text(node)[:400]}")
        if any(words and len(words & other) / max(1, len(words | other)) > 0.8 for other in seen):
            continue
        seen.append(words)
        picked.append(node)
    return picked


def _one_line(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + " …"


def render(node: Dict[str, Any], level: int) -> str:
    label = _one_line(node.get("label") or "Untitled memory", 160)
    head = f"- [{str(node.get('node_type') or 'MEMORY').upper()}] {label}"
    if level <= 0:
        return head
    body = node_text(node)
    body = _one_line(body, L1_CHARS if level == 1 else L2_CHARS)
    if not body or body == label:
        return head
    return f"{head}\n  {body}"


HEADER = ("### RELEVANT KNOWLEDGE GRAPH NODES:\n"
          "(Only memory that matched this request. Ask memory_search for more if needed.)")


def pack(nodes: Sequence[Dict[str, Any]], budget_tokens: int) -> Tuple[str, List[Dict[str, Any]], int]:
    """Pack whole nodes by score under a hard token budget; never cut a node."""
    if not nodes or budget_tokens <= 0:
        return "", [], 0
    used = estimate_tokens(HEADER)
    if used >= budget_tokens:
        return "", [], 0
    chosen: List[Tuple[Dict[str, Any], int]] = []
    for node in nodes:
        for level in (1, 0):
            cost = estimate_tokens(render(node, level)) + 1
            if used + cost <= budget_tokens:
                chosen.append((node, level))
                used += cost
                break
    # Upgrade the strongest nodes to full text while the budget allows.
    upgraded = 0
    for index, (node, level) in enumerate(chosen):
        if upgraded >= MAX_L2 or level != 1:
            continue
        stored = int(node.get("token_count") or 0)
        if stored and stored > (budget_tokens - used) * 3 + L2_CHARS:
            continue  # per-node count from index time: far too big to consider
        extra = estimate_tokens(render(node, 2)) - estimate_tokens(render(node, 1))
        if extra > 0 and used + extra <= budget_tokens:
            chosen[index] = (node, 2)
            used += extra
            upgraded += 1
    if not chosen:
        return "", [], 0
    lines = [render(node, level) for node, level in chosen]
    for node, level in chosen:
        node["disclosure_level"] = level
    text = HEADER + "\n" + "\n".join(lines)
    return text, [node for node, _ in chosen], estimate_tokens(text)
