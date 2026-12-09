class FramemarkError(Exception):
    pass


class InvalidSignatureError(FramemarkError):
    pass


class BrokenChainError(FramemarkError):
    pass


class QRDecodeError(FramemarkError):
    pass
