"""Redacted adapter diagnostics and observed facts."""


class AdapterError(Exception):
    def __init__(self, code: str, detail: str, facts: dict | None = None):
        self.code = code
        self.detail = detail
        self.facts = dict(facts or {})
        super().__init__(f"{code}: {detail}")
