"""Stage 1b Input Guardrail: keep the assistant on the company's business.

Two checks, cheapest first:

1. **Regex.** A message that names business things (orders, stock, suppliers, cash, process
   steps, simulations, order numbers…) and nothing off-topic is in scope at once. A message
   that matches an off-topic pattern (programming tutorials, homework and exercises, poems,
   recipes, games…) and names no business thing is out of scope at once.
2. **Semantic.** Anything else (neither, or both, e.g. "write Python code for my stock") is
   embedded and compared with two example sets (``IN_SCOPE_EXAMPLES`` and
   ``OUT_OF_SCOPE_EXAMPLES``). It is out of scope when it is clearly closer to the off-topic
   examples (by ``margin``).

Short messages ("why?", "and the second one?", "hi") that match no off-topic pattern are
allowed: they are follow-ups or greetings and need the conversation to be judged. If the
embedding API is not configured or fails, the check falls back to regex only (and the system
prompt still tells the model to stay on topic), so an outage never blocks real questions.

Embedding endpoint: any OpenAI-compatible ``POST {base_url}/embeddings``
(``EMBEDDING_API_KEY``, ``EMBEDDING_BASE_URL``, ``EMBEDDING_MODEL``).
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Literal

import httpx

logger = logging.getLogger(__name__)

Embedder = Callable[[Sequence[str]], list[list[float]]]
Verdict = Literal["in_scope", "out_of_scope"]

SHORT_MESSAGE_CHARS = 12
DEFAULT_MARGIN = 0.04

_IN_SCOPE = re.compile(
    r"(订单|销售|采购|库存|缺货|补货|仓库|供应商|客户|发货|收货|拣货|开票|收款|付款|应收|应付|现金|"
    r"毛利|利润|收入|成本|营收|价格|单价|报价|交期|延误|逾期|积压|卡点|瓶颈|阻塞|卡住|流程|节点|"
    r"人手|员工|人员|产能|负载|模拟|场景|假设|预测|经营|业务|公司|快照|数据|指标|报表|SKU|"
    r"\b(orders?|sales|purchas\w*|inventory|stock\w*|warehouse|suppliers?|customers?|ship\w*|"
    r"invoice\w*|payments?|cash|margin|profit|revenue|costs?|prices?|lead ?time|backlog|overdue|"
    r"bottleneck\w*|blocked|process|steps?|staff\w*|capacity|simulat\w*|scenario|what[- ]if|"
    r"forecast\w*|kpis?|snapshot|business|company)\b|"
    r"\b(SO|PO)[-\s]?\d|\bNW-|\bAW\d)",
    re.IGNORECASE,
)

_OUT_OF_SCOPE = re.compile(
    r"(练习题|习题|作业|考试|面试题|教程|教我|学习.{0,6}(编程|语言|python|java)|编程|写代码|代码|"
    r"写一首|作诗|诗歌|小说|写故事|笑话|菜谱|食谱|怎么做菜|星座|算命|游戏攻略|翻译成|"
    r"\b(python|javascript|typescript|java|c\+\+|rust|golang|sql tutorial|leetcode|"
    r"object[- ]oriented|homework|exercises?|quiz|poem|story|joke|recipe|horoscope|"
    r"translate|write (me )?(a |an )?(code|program|script|essay|song))\b|"
    r"\bOOP\b(?!.{0,20}(model|tracer|模型)))",
    re.IGNORECASE,
)

IN_SCOPE_EXAMPLES: tuple[str, ...] = (
    "目前经营卡点在什么地方？",
    "为什么有订单被阻塞？原因是什么",
    "哪些客户的订单逾期了？",
    "库存不足的 SKU 有哪些，需要补货吗",
    "供应商交期延误会对现金流有什么影响",
    "帮我模拟一下增加一个仓库人员的效果",
    "这个月的毛利和收入是多少",
    "哪个流程节点积压最多",
    "应收账款和应付账款现在是多少",
    "如果采购单提前三天到货会怎样",
    "这个产品的市场价格是多少，和我们的采购价比如何",
    "最近有没有影响供应链的新闻",
    "Where is the bottleneck in order to cash?",
    "Why are these sales orders blocked?",
    "Which suppliers are late on purchase orders?",
    "Simulate adding one warehouse worker for 30 days",
    "What is our cash balance and accounts receivable?",
    "Which items are below their reorder point?",
    "How long will it take to clear the shipping backlog?",
    "Compare gross profit if we expedite the supplier delivery",
)

OUT_OF_SCOPE_EXAMPLES: tuple[str, ...] = (
    "告诉我什么叫做 OOP？我最近在学 Python",
    "给我出几道 Python 练习题",
    "帮我写一个排序算法的代码",
    "解释一下什么是递归",
    "写一首关于秋天的诗",
    "给我讲个笑话",
    "红烧肉怎么做",
    "帮我把这段话翻译成英文",
    "今天的足球比赛谁赢了",
    "推荐几部好看的电影",
    "帮我解这道数学题：x 的平方等于 9",
    "我的星座运势怎么样",
    "What is object-oriented programming? Give me exercises.",
    "Write a Python function that reverses a string",
    "Explain how neural networks work",
    "Write me a short story about a dragon",
    "What is the capital of Australia?",
    "Help me with my history homework essay",
    "Give me a workout plan to lose weight",
    "Who won the last NBA finals?",
)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def openai_embedder(
    api_key: str,
    model: str,
    base_url: str,
    *,
    http_client: httpx.Client | None = None,
    timeout_seconds: float = 8.0,
) -> Embedder:
    """``Embedder`` over an OpenAI-compatible ``/embeddings`` endpoint."""

    url = base_url.rstrip("/")
    if not url.endswith("/embeddings"):
        url = f"{url}/embeddings"
    client = http_client or httpx.Client(timeout=timeout_seconds, follow_redirects=False)

    def embed(texts: Sequence[str]) -> list[list[float]]:
        response = client.post(
            url,
            json={"model": model, "input": list(texts)},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda item: item["index"])
        return [list(map(float, item["embedding"])) for item in data]

    return embed


@dataclass
class TopicGuard:
    """Decide whether a user message is about the company's business."""

    embedder: Embedder | None = None
    margin: float = DEFAULT_MARGIN
    _examples: tuple[list[list[float]], list[list[float]]] | None = field(
        default=None, init=False, repr=False
    )
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def _example_vectors(self, embedder: Embedder) -> tuple[list[list[float]], list[list[float]]]:
        with self._lock:
            if self._examples is None:
                vectors = embedder([*IN_SCOPE_EXAMPLES, *OUT_OF_SCOPE_EXAMPLES])
                split = len(IN_SCOPE_EXAMPLES)
                self._examples = (vectors[:split], vectors[split:])
            return self._examples

    def check(self, text: str) -> dict[str, Any]:
        message = text.strip()
        business = bool(_IN_SCOPE.search(message))
        off_topic = bool(_OUT_OF_SCOPE.search(message))
        if business and not off_topic:
            return _result("in_scope", "regex_business_terms")
        if off_topic and not business:
            return _result("out_of_scope", "regex_off_topic")
        if len(message) <= SHORT_MESSAGE_CHARS:  # follow-ups and greetings need the conversation
            return _result("in_scope", "short_message")
        if self.embedder is None:  # neither or both matched: give the benefit of the doubt
            return _result("in_scope", "regex_only_no_embedding")
        try:
            in_vectors, out_vectors = self._example_vectors(self.embedder)
            (vector,) = self.embedder([message])
        except Exception as exc:  # an embedding outage must not block real questions
            logger.warning("Topic guard embedding failed (%s); falling back to regex only", exc)
            return _result("in_scope", "embedding_unavailable")
        in_score = max(_cosine(vector, v) for v in in_vectors)
        out_score = max(_cosine(vector, v) for v in out_vectors)
        verdict: Verdict = "out_of_scope" if out_score - in_score >= self.margin else "in_scope"
        return _result(
            verdict,
            "semantic",
            in_scope_score=round(in_score, 4),
            off_topic_score=round(out_score, 4),
        )


def _result(verdict: Verdict, method: str, **scores: float) -> dict[str, Any]:
    return {"name": "topic_scope", "verdict": verdict, "method": method, **scores}


def off_topic_reply(text: str) -> str:
    if re.search(r"[一-鿿]", text):
        return (
            "我是这家公司的经营分析助手，只回答和公司经营相关的问题：订单、库存、供应商、现金、"
            "流程卡点，以及“如果……会怎样”的模拟。这个问题超出了范围，换一个经营方面的问题试试？"
        )
    return (
        "I'm this company's operations assistant, so I only answer questions about the business: "
        "orders, stock, suppliers, cash, process bottlenecks and what-if simulations. That "
        "question is outside that scope; try asking about the business instead."
    )


def load_topic_guard_from_env(environ: Mapping[str, str] | None = None) -> TopicGuard:
    """Regex-only unless ``EMBEDDING_API_KEY`` and ``EMBEDDING_MODEL`` are set."""

    env = os.environ if environ is None else environ
    key = env.get("EMBEDDING_API_KEY", "").strip()
    model = env.get("EMBEDDING_MODEL", "").strip()
    base_url = env.get("EMBEDDING_BASE_URL", "").strip() or "https://api.openai.com/v1"
    raw_margin = env.get("TOPIC_GUARD_MARGIN", "").strip()
    margin = float(raw_margin) if raw_margin else DEFAULT_MARGIN
    embedder = openai_embedder(key, model, base_url) if key and model else None
    return TopicGuard(embedder=embedder, margin=margin)
