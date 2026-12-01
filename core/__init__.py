"""CORE: 다국어 그룹 채팅에서 질문, 할 일, 결정을 추출해 참여자별 카드로 제공하는 핵심 패키지."""

from core.extractor import Item, Item3, Result, Result3
from core.live_card import extract, make_card

__version__ = "1.0.0"

__all__ = [
    "Item",
    "Item3",
    "Result",
    "Result3",
    "__version__",
    "extract",
    "make_card",
]
