import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["HALLPASS_MODE"] = "mock"
os.environ.pop("XAI_API_KEY", None)


@pytest.fixture
def hp(tmp_path):
    from hallpass.broker import build_in_process
    from hallpass.ntfy import MockApprover

    h = build_in_process(db_path=str(tmp_path / "r.db"), approver=MockApprover(buzz_seconds=0))
    h.start()
    yield h
    h.receipts.close()
