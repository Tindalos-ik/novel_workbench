class WorkbenchError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def conflict() -> WorkbenchError:
    return WorkbenchError(409, "文件已在磁盘上更改，请重新加载后再试。")


def invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(422, detail)
