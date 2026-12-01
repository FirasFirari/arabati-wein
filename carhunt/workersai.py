"""Cloudflare Workers AI as a scoring provider: a second FREE-TIER lane.

Added 2026-11-24 as a candidate beside Gemini (carhunt/gemini.py), whose free
tier stalls on 503 "high demand" spells. UNBENCHMARKED until
`openai_backlog.py --provider workersai --benchmark N` and
`audit_verdicts.py` say otherwise; it must not write a row before that.

Facts read off developers.cloudflare.com/workers-ai/platform/pricing on
2026-11-24, not assumed:

  * 10,000 Neurons a day are free on every account, reset 00:00 UTC. On the
    Workers Free plan a request past the allowance fails; on Workers Paid it
    bills at $0.011 per 1,000 Neurons. The `--budget` meter is in dollars, so
    `--budget 0.11` is exactly one day's free allowance.
  * @cf/google/gemma-4-26b-a4b-it: 9,091 Neurons per M input tokens and
    27,273 per M output ($0.100 / $0.300). Reads images.
  * Some catalogue models need a paid billing method and answer 403 on the
    free plan. Gemma 4 26B was not on that list on the day above.

The wire format is OpenAI Chat Completions at
`/accounts/<account_id>/ai/v1`, so this is the Gemini client pointed at
another base URL with its own `workersai:` config block.

Token: a Cloudflare API token with the "Workers AI" permission, in
CLOUDFLARE_AI_TOKEN or site/cloudflare_ai_token.txt (git-ignored). The Pages
deploy token in site/cloudflare_token.txt does NOT work here (tested: 10000
"Authentication error").
"""
from pathlib import Path

from .gemini import GeminiClient

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / "site" / "cloudflare_ai_token.txt"


def WorkersAIClient(cfg: dict) -> GeminiClient:
    account = ((cfg.get("cloudflare") or {}).get("account_id") or "").strip()
    token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else None
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1"
    return GeminiClient(cfg, section="workersai", env_key="CLOUDFLARE_AI_TOKEN",
                        key=token, base_url=base if account else None)
