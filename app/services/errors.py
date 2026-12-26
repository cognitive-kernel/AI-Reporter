"""Domain errors shared by assistant pipeline stages."""


class AssistantError(RuntimeError):
    """Raised when evidence or safety checks cannot support an answer."""


class DomainError(Exception):
    """Transport-neutral domain failure with an API-mappable status and detail."""

    def __init__(self, status_code: int, detail, headers: dict[str, str] | None = None):
        super().__init__(str(detail))
        self.status_code = int(status_code)
        self.detail = detail
        self.headers = headers
