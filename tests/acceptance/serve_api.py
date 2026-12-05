"""Start the real FastAPI app for the acceptance run on a dedicated DB/port (never the demo DB).

  CM_ACC_DB=data/acceptance_mock.db CM_ACC_LLM=mock CM_ACC_PORT=8100 python tests/acceptance/serve_api.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from cortexmem.api import create_app  # noqa: E402
from cortexmem.service import build_service  # noqa: E402
from tests.acceptance.providers import RuleLLM, TracingLLM  # noqa: E402

db = os.environ["CM_ACC_DB"]
assert "acceptance" in Path(db).name, "refusing to run acceptance tests against a non-acceptance database"
if os.environ.get("CM_ACC_LLM", "mock") == "mock":
    inner = RuleLLM()
else:
    from cortexmem.llm import GroqLLM
    inner = GroqLLM()
llm = TracingLLM(inner, os.environ["CM_ACC_TRACE"], os.environ.get("CM_ACC_FAIL_FLAG"))
uvicorn.run(create_app(build_service(db, llm=llm)), host="127.0.0.1", port=int(os.environ.get("CM_ACC_PORT", 8100)),
            log_level="warning")
