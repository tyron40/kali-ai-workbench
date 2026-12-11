"""Read the same OpenAI settings as the original CLI without making a key mandatory."""
import os
from pathlib import Path

def environment_profile():
    file_values = {}
    path = Path(__file__).resolve().parents[2] / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() in {"OPENAI_API_KEY", "LLM_MODEL"}:
                file_values[name.strip()] = value.split(" #", 1)[0].strip().strip("'\"")
    key = os.getenv("OPENAI_API_KEY", file_values.get("OPENAI_API_KEY", "")).strip()
    if not key or key == "sk-your-actual-api-key-here":
        return None
    model = os.getenv("LLM_MODEL", file_values.get("LLM_MODEL", "gpt-4o")).strip()
    return key, model or "gpt-4o"
