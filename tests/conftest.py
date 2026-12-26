"""For every test: the chat model takes one request at a time, and nothing of this computer is found or changed: no chat
model (a test that needs a model folder makes its own), no shared model cache of the home folder, and the environment is
as it was when the test ends (entering a workspace sets where models are kept)."""
import os
from unittest import mock

import pytest

from kakapo import llm


@pytest.fixture(autouse=True)
def one_request_at_a_time():
    nowhere = {"KAKAPO_LLM_PATH": "/nonexistent/kakapo-test-chat-model", "HF_HOME": "/nonexistent/kakapo-test-hf",
               "XDG_CACHE_HOME": "/nonexistent/kakapo-test-cache",
               # A developer's own hooks never run in the tests. Tests that need hooks set their own folder.
               "KAKAPO_CONFIG_HOME": "/nonexistent/kakapo-test-config",
               # Installed runtimes are read from here: none, unless a test makes its own folder.
               "KAKAPO_RUNTIMES": "/nonexistent/kakapo-test-runtimes",
               # The models someone uses in place here are neither listed nor protected in a test.
               "KAKAPO_LOCAL_MODELS": "/nonexistent/kakapo-test-local-models"}
    with mock.patch.object(llm, "slots", lambda default=1: 1), mock.patch.dict("os.environ", nowhere):
        for name in ("KAKAPO_MODELS", "HF_HUB_CACHE", "TORCH_HOME"):  # this shell's own, if any
            os.environ.pop(name, None)
        yield


@pytest.fixture
def optional_speech_catalogue(tmp_path, monkeypatch):
    """Exercise the opt-in catalogue with a stand-in or an explicitly supplied worker."""
    from kakapo import models
    from tests.helpers import optional_worker_fixture

    if not models.package_available("speech"):
        monkeypatch.setenv("KAKAPO_PACKAGES", optional_worker_fixture(tmp_path))
