"""Stable HTTP-facing domain errors. Never include raw provider responses."""


class DomainError(Exception):
    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        super().__init__(code)
