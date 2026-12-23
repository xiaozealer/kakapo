import os


class ModelParams:
    def __init__(self):
        self.sr = int(os.environ.get("VS_FAKE_DF_SR", "48000"))
