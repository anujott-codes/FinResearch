from typing import Literal, TypedDict


class UnsupportedResearchItem(TypedDict):
    kind: Literal["company", "metric"]
    label: str


class ResearchUnavailable(Exception):
    pass


class ResearchProviderRejected(ResearchUnavailable):
    pass


class InvalidResearchOutput(ResearchUnavailable):
    pass


class ResearchNotFound(Exception):
    pass


class ResearchRouteMismatch(Exception):
    def __init__(
        self,
        code: str,
        *,
        unsupported_items: list[UnsupportedResearchItem] | None = None,
    ) -> None:
        self.code = code
        self.unsupported_items = unsupported_items
