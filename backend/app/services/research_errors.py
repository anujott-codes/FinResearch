class ResearchUnavailable(Exception):
    pass


class InvalidResearchOutput(ResearchUnavailable):
    pass


class ResearchNotFound(Exception):
    pass


class ResearchRouteMismatch(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
