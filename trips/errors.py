class TripError(Exception):
    def __init__(self, status, code, detail, **extra):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra
