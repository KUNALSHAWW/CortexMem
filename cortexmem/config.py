"""Runtime settings, read once from the environment / .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


LLM_MODEL = os.getenv("CORTEXMEM_LLM_MODEL", "openai/gpt-oss-20b")
LLM_TIMEOUT_S = _f("CORTEXMEM_LLM_TIMEOUT_S", 30)
DB_PATH = os.getenv("CORTEXMEM_DB_PATH", str(ROOT / "data" / "cortexmem.db"))
EMBEDDINGS = os.getenv("CORTEXMEM_EMBEDDINGS", "fastembed")  # "fastembed" | "lexical"
EMBED_MODEL = os.getenv("CORTEXMEM_EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
API_URL = os.getenv("CORTEXMEM_API_URL", "http://127.0.0.1:8000")

# Retrieval knobs (calibrated on the replay, see README)
RECALL_K = int(os.getenv("CORTEXMEM_RECALL_K", 5))
RECALL_THRESHOLD = _f("CORTEXMEM_RECALL_THRESHOLD", 0.20)  # replay: relevant >=0.25, unrelated <=0.12
RECALL_THRESHOLD_LEXICAL = _f("CORTEXMEM_RECALL_THRESHOLD_LEXICAL", 0.12)
RECALL_CHAR_BUDGET = int(os.getenv("CORTEXMEM_RECALL_CHAR_BUDGET", 1200))
RECALL_MAX_PREFS = int(os.getenv("CORTEXMEM_RECALL_MAX_PREFS", 5))  # general prefs always, scoped only if relevant

# Reconciliation / policy knobs
DUPLICATE_SIM = _f("CORTEXMEM_DUPLICATE_SIM", 0.90)
RULE_BLOCK_SIM = _f("CORTEXMEM_RULE_BLOCK_SIM", 0.55)
MIN_CONFIDENCE = _f("CORTEXMEM_MIN_CONFIDENCE", 0.6)
MAX_EXISTING_IN_PROMPT = int(os.getenv("CORTEXMEM_MAX_EXISTING_IN_PROMPT", 40))
