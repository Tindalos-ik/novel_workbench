"""Native CLI integration: protocol drivers are independent of HTTP and storage."""


class DriverError(RuntimeError):
    """Optional provider failure classification; message is never passed through."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
