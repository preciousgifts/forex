"""Performance Analyst replay sandbox for validating candidate ImprovementProposals."""

from collections.abc import Mapping, Sequence

from forex_core.contracts.agents import ImprovementProposal
from forex_core.contracts.market import Candle, EconomicEvent, PairSpec
from forex_core.contracts.risk_config import RiskConfig
from forex_core.replay import (
    HistoricalReplayEngine,
    SignalStrategy,
    compare_vs_baseline,
)


async def evaluate_proposal_in_sandbox(
    proposal: ImprovementProposal,
    base_risk_config: RiskConfig,
    pair_specs: Mapping[str, PairSpec],
    candles_by_pair: Mapping[str, Sequence[Candle]],
    strategy: SignalStrategy,
    events: Sequence[EconomicEvent] = (),
) -> ImprovementProposal:
    """Backtest a candidate ImprovementProposal against the active RiskConfig."""
    merged = base_risk_config.model_dump(mode="python")
    if proposal.target_scope == "risk_config":
        merged.update(proposal.diff_patch)
    candidate_cfg = RiskConfig.model_validate({**merged, "version": f"cand:{proposal.proposal_id}"})

    baseline_report = await HistoricalReplayEngine(pair_specs, base_risk_config).run(
        candles_by_pair=candles_by_pair,
        strategy=strategy,
        strategy_name="active_config",
        events=events,
    )
    candidate_report = await HistoricalReplayEngine(pair_specs, candidate_cfg).run(
        candles_by_pair=candles_by_pair,
        strategy=strategy,
        strategy_name=f"proposal:{proposal.proposal_id}",
        events=events,
    )
    comparison = compare_vs_baseline(candidate_report, baseline_report)
    return proposal.model_copy(
        update={
            "backtest_metrics": {
                "candidate": candidate_report.metrics,
                "baseline": baseline_report.metrics,
                "comparison": comparison,
            }
        }
    )
