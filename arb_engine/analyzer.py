"""AI-powered arbitrage opportunity analysis using Claude Code CLI."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger(__name__)

CLAUDE_FALLBACK_PATH = "/Users/marchmontagent/.local/bin/claude"


@dataclass
class AnalysisResult:
    """Result from Claude analysis of an arbitrage opportunity."""
    recommendation: str  # BUY or DO_NOT_BUY
    confidence_score: float  # 0.0 to 1.0
    analysis_text: str
    risk_factors: list[str] = field(default_factory=list)
    model_used: str = ""
    cost_usd: float = 0.0
    raw_response: Optional[dict] = None


def _find_claude_cli() -> str:
    """Find the claude CLI binary."""
    path = shutil.which("claude")
    if path:
        return path
    if os.path.isfile(CLAUDE_FALLBACK_PATH):
        return CLAUDE_FALLBACK_PATH
    raise FileNotFoundError(
        "Claude CLI not found. Install it or set the path in CLAUDE_FALLBACK_PATH."
    )


def _build_analysis_prompt(opportunity: dict[str, Any], markets: list[dict[str, Any]]) -> str:
    """Build a detailed prompt for Claude to analyze an arbitrage opportunity."""
    legs = opportunity.get("legs") or opportunity.get("legs_json") or []
    if isinstance(legs, str):
        legs = json.loads(legs)

    metadata = opportunity.get("metadata") or opportunity.get("metadata_json") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)

    market_context = ""
    for m in markets:
        outcomes = m.get("outcomes_json", "[]")
        if isinstance(outcomes, str):
            outcomes = json.loads(outcomes)
        market_context += f"""
Market: {m.get('question', 'Unknown')}
  Category: {m.get('category', 'N/A')}
  End Date: {m.get('end_date', 'N/A')}
  Volume 24h: ${m.get('volume_24h', 0):,.2f}
  Liquidity: ${m.get('liquidity', 0):,.2f}
  Resolution Source: {m.get('resolution_source', 'N/A')}
  Outcomes: {json.dumps(outcomes, indent=2)}
"""

    legs_text = ""
    for i, leg in enumerate(legs, 1):
        legs_text += f"""
  Leg {i}:
    Market ID: {leg.get('market_id', 'N/A')}
    Outcome: {leg.get('outcome_label', 'N/A')}
    Side: {leg.get('side', 'N/A')}
    Target Price: ${leg.get('target_price', 0):.4f}
    Size: {leg.get('size', 0):.2f}
    Best Bid: ${leg.get('best_bid', 0):.4f}
    Best Ask: ${leg.get('best_ask', 0):.4f}
"""

    today = datetime.utcnow().strftime('%Y-%m-%d')

    prompt = f"""You are an expert quantitative analyst evaluating a Polymarket arbitrage opportunity.
Analyze this opportunity and provide your assessment as JSON.

Today's Date: {today}

## Opportunity Details
- Strategy: {opportunity.get('strategy', 'unknown')}
- Description: {opportunity.get('description', 'N/A')}
- Cost to Enter: ${opportunity.get('cost_to_enter', 0):.4f}
- Guaranteed Payout: ${opportunity.get('guaranteed_payout', 0):.4f}
- Gross Spread: {opportunity.get('gross_spread', 0) * 100:.3f}%
- Fees: ${opportunity.get('fees', 0):.4f}
- Net Spread: {opportunity.get('net_spread', 0) * 100:.3f}%
- Simple ROI: {opportunity.get('simple_roi', 0) * 100:.2f}%
- Annualized ROI: {opportunity.get('annualized_roi', 0) * 100:.1f}%
- Days to Resolution: {opportunity.get('days_to_resolution', 0)}
- Max Executable Size: ${opportunity.get('max_executable_size', 0):.0f}

## Trade Legs
{legs_text}

## Underlying Markets
{market_context}

## Evaluation Criteria
Evaluate the following risks:
1. **Arbitrage Logic**: Is this a genuine risk-free arbitrage or does it depend on assumptions?
2. **Liquidity Risk**: Can the trade actually be filled at these prices? Check order book depth.
3. **Correlation Risk**: Are the legs truly independent or could they move together?
4. **Resolution Risk**: Could markets resolve ambiguously or be voided?
5. **Timing Risk**: Could prices move before all legs are filled?
6. **Fee Risk**: Are all fees (2% taker per leg) correctly accounted for?
7. **Best/Worst Case**: What's the realistic P&L range?
8. **Deadline Risk**: Have any market deadlines already passed? Is the event question still valid today?

## IMPORTANT
Set a VERY HIGH bar for BUY recommendations. Most opportunities have hidden risks.
Only recommend BUY if: the arbitrage logic is sound, liquidity is sufficient, net ROI after ALL fees is positive, and resolution risk is minimal.

Respond with ONLY valid JSON in this exact format:
{{
  "recommendation": "BUY" or "DO_NOT_BUY",
  "confidence_score": 0.0 to 1.0,
  "risk_factors": ["risk1", "risk2", ...],
  "analysis_text": "Your detailed analysis here (2-4 paragraphs)"
}}"""

    # Append extra scrutiny for AI-generated opportunities
    if metadata.get("source") == "ai_ideation":
        opp_type = metadata.get("opportunity_type", "unknown")
        reasoning = metadata.get("reasoning", "")
        ai_conf = metadata.get("ai_confidence", 0)
        risk_factors = metadata.get("risk_factors", [])
        prompt += f"""

## AI-Generated Opportunity — Extra Scrutiny Required
This opportunity was discovered by an AI ideation worker, NOT by a rule-based strategy.
Apply EXTRA SKEPTICISM. The ideation AI may have made logical errors.

- Opportunity type: {opp_type}
- AI's original reasoning: {reasoning}
- AI's confidence: {ai_conf}
- AI's identified risks: {', '.join(risk_factors) if risk_factors else 'None listed'}

Verify independently:
1. Does the arbitrage logic actually hold? Check for logical fallacies.
2. Are the referenced markets truly mutually exclusive / logically linked?
3. Could the AI have misunderstood the market questions?
4. Are the prices still favorable after fees?
5. Is this a genuine mispricing or a valid risk premium?"""

    return prompt


def analyze_opportunity(
    opportunity: dict[str, Any],
    markets: list[dict[str, Any]],
) -> AnalysisResult:
    """Run Claude analysis on an arbitrage opportunity.

    Calls the Claude Code CLI via subprocess to get an AI analysis.
    """
    claude_path = _find_claude_cli()
    prompt = _build_analysis_prompt(opportunity, markets)

    # Clear CLAUDECODE env var to avoid nested session errors
    env = os.environ.copy()
    for key in list(env.keys()):
        if key.startswith("CLAUDE"):
            del env[key]

    try:
        result = subprocess.run(
            [claude_path, "--print", "--model", "sonnet", "--output-format", "json", "-p", prompt],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

        if result.returncode != 0:
            logger.error("Claude CLI failed (rc=%d): %s", result.returncode, result.stderr[:500])
            return AnalysisResult(
                recommendation="DO_NOT_BUY",
                confidence_score=0.0,
                analysis_text=f"Analysis failed: Claude CLI returned code {result.returncode}. {result.stderr[:200]}",
                risk_factors=["analysis_failed"],
                model_used="sonnet",
            )

        # Parse the CLI output - it wraps the response in a JSON envelope
        raw_output = result.stdout.strip()
        cli_response = json.loads(raw_output)

        # The actual text content is in the result field
        content_text = cli_response.get("result", raw_output)
        if isinstance(content_text, str):
            # Try to extract JSON from the text
            # Sometimes Claude wraps in markdown code blocks
            text = content_text.strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1] if "\n" in text else text[3:]
                text = text.rsplit("```", 1)[0]
            analysis = json.loads(text.strip())
        else:
            analysis = content_text

        return AnalysisResult(
            recommendation=analysis.get("recommendation", "DO_NOT_BUY"),
            confidence_score=float(analysis.get("confidence_score", 0.0)),
            analysis_text=analysis.get("analysis_text", "No analysis text provided."),
            risk_factors=analysis.get("risk_factors", []),
            model_used="sonnet",
            cost_usd=cli_response.get("cost_usd", 0.0) if isinstance(cli_response, dict) else 0.0,
            raw_response=analysis,
        )

    except subprocess.TimeoutExpired:
        logger.error("Claude CLI timed out after 60s")
        return AnalysisResult(
            recommendation="DO_NOT_BUY",
            confidence_score=0.0,
            analysis_text="Analysis timed out after 60 seconds.",
            risk_factors=["analysis_timeout"],
            model_used="sonnet",
        )
    except json.JSONDecodeError as e:
        logger.error("Failed to parse Claude response: %s", e)
        # If we got text but couldn't parse JSON, return the raw text
        raw_text = result.stdout[:2000] if result and result.stdout else "No output"
        return AnalysisResult(
            recommendation="DO_NOT_BUY",
            confidence_score=0.0,
            analysis_text=f"Could not parse structured response. Raw output: {raw_text}",
            risk_factors=["parse_error"],
            model_used="sonnet",
        )
    except Exception as e:
        logger.exception("Unexpected error during analysis")
        return AnalysisResult(
            recommendation="DO_NOT_BUY",
            confidence_score=0.0,
            analysis_text=f"Analysis error: {str(e)}",
            risk_factors=["unexpected_error"],
            model_used="sonnet",
        )
