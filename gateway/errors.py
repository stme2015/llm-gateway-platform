from fastapi.responses import JSONResponse


class GatewayError(Exception):
    """The request is over, and the caller gets this error."""

    def __init__(self, status: int, message: str, code: str, headers: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.headers = status, message, code, headers
        self.waited = 0.0  # seconds spent waiting for providers before it failed


def error(status: int, message: str, code: str, headers: dict | None = None) -> JSONResponse:
    # OpenAI error format, so OpenAI clients can parse it.
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": "gateway_error", "code": code}},
        headers=headers,
    )
