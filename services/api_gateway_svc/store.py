"""Gateway state store protocol and implementations (Postgres + in-memory)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.contracts.enums import ProposalStatus
from forex_core.db.models import (
    AccountModel,
    AgentRunModel,
    ApprovalModel,
    AuditLogModel,
    CandleModel,
    ConfigVersionModel,
    CycleModel,
    EconomicEventModel,
    EquitySnapshotModel,
    FillModel,
    ImprovementProposalModel,
    OrderModel,
    PerformanceReviewModel,
    PositionModel,
    ProposalModel,
    RiskDecisionModel,
    UserModel,
)
from forex_core.settings import Settings
from services.api_gateway_svc.auth import AuthenticatedUser, hash_password, verify_password


class GatewayStore(Protocol):
    """Data access contract for api-gateway-svc."""

    async def authenticate_user(self, username: str, password: str) -> AuthenticatedUser | None: ...
    async def list_accounts(self) -> list[dict[str, Any]]: ...
    async def get_equity_curve(self, account_id: str, limit: int = 200) -> list[dict[str, Any]]: ...
    async def list_positions(self, status_filter: str | None = None) -> list[dict[str, Any]]: ...
    async def list_orders(self, limit: int = 100) -> list[dict[str, Any]]: ...
    async def list_fills(self, limit: int = 100) -> list[dict[str, Any]]: ...
    async def list_candles(
        self, pair: str, timeframe: str, limit: int = 200
    ) -> list[dict[str, Any]]: ...
    async def list_news_events(self, limit: int = 100) -> list[dict[str, Any]]: ...
    async def list_cycles(self, limit: int = 50) -> list[dict[str, Any]]: ...
    async def get_cycle_detail(self, run_id: str) -> dict[str, Any] | None: ...
    async def list_pending_approvals(self) -> list[dict[str, Any]]: ...
    async def resolve_approval(
        self, approval_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None: ...
    async def list_reviews(self, limit: int = 20) -> list[dict[str, Any]]: ...
    async def list_proposals(self, status_filter: str | None = None) -> list[dict[str, Any]]: ...
    async def resolve_proposal(
        self, proposal_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None: ...
    async def get_active_config(self) -> dict[str, Any]: ...
    async def list_config_versions(self) -> list[dict[str, Any]]: ...
    async def update_risk_config(
        self, risk_params: dict[str, Any], actor: str
    ) -> dict[str, Any]: ...
    async def rollback_config(self, version_id: str, actor: str) -> dict[str, Any] | None: ...
    async def set_system_halted(self, halted: bool, reason: str, actor: str) -> dict[str, Any]: ...
    async def record_audit(
        self, actor: str, action: str, target: str | None, details: dict[str, Any]
    ) -> None: ...


class InMemoryGatewayStore:
    """Thread-safe in-memory store seeded with configured defaults for tests and local dev."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        pairs_cfg = load_pairs_config(settings.config_dir)
        risk_cfg = load_risk_config(settings.config_dir)
        now = datetime.now(UTC)

        self.users: dict[str, tuple[str, str]] = {
            "admin": (hash_password("admin-dev-pass"), "admin"),
            "viewer": (hash_password("viewer-dev-pass"), "viewer"),
        }
        self.halted = False
        self.accounts: list[dict[str, Any]] = [
            {
                "account_id": settings.default_account_id,
                "broker_type": settings.active_broker.value,
                "mode": settings.autonomy_mode.value,
                "base_currency": "USD",
                "balance": "10000.00",
                "equity": "10000.00",
                "halted": False,
                "status": "active",
                "updated_at": now.isoformat(),
            }
        ]
        self.equity_curve: list[dict[str, Any]] = [
            {
                "ts": (now - timedelta(hours=4 * i)).isoformat(),
                "account_id": settings.default_account_id,
                "balance": "10000.00",
                "equity": "10000.00",
                "margin_used": "0.00",
                "drawdown_pct": "0.00",
            }
            for i in range(6, -1, -1)
        ]
        self.positions: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.fills: list[dict[str, Any]] = []
        self.candles: list[dict[str, Any]] = []
        self.news_events: list[dict[str, Any]] = []
        self.cycles: dict[str, dict[str, Any]] = {}
        self.approvals: dict[str, dict[str, Any]] = {}
        self.reviews: list[dict[str, Any]] = []
        self.proposals: dict[str, dict[str, Any]] = {}
        self.audit_logs: list[dict[str, Any]] = []
        self.config_versions: list[dict[str, Any]] = [
            {
                "version_id": risk_cfg.version,
                "scope": "bundle",
                "risk_params": risk_cfg.model_dump(mode="json"),
                "pairs_enabled": [p.symbol for p in pairs_cfg.enabled_pairs()],
                "status": "active",
                "approved_by": "system",
                "promoted_at": now.isoformat(),
                "created_at": now.isoformat(),
            }
        ]

    async def authenticate_user(self, username: str, password: str) -> AuthenticatedUser | None:
        rec = self.users.get(username)
        if rec is None:
            return None
        pw_hash, role = rec
        if not verify_password(password, pw_hash):
            return None
        return AuthenticatedUser(username=username, role=role)

    async def list_accounts(self) -> list[dict[str, Any]]:
        return list(self.accounts)

    async def get_equity_curve(self, account_id: str, limit: int = 200) -> list[dict[str, Any]]:
        pts = [p for p in self.equity_curve if p["account_id"] == account_id]
        return pts[-limit:]

    async def list_positions(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        if status_filter is None:
            return list(self.positions)
        return [p for p in self.positions if p.get("status") == status_filter]

    async def list_orders(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.orders[-limit:]

    async def list_fills(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.fills[-limit:]

    async def list_candles(
        self, pair: str, timeframe: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        matched = [
            c for c in self.candles if c.get("pair") == pair and c.get("timeframe") == timeframe
        ]
        return matched[-limit:]

    async def list_news_events(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.news_events[-limit:]

    async def list_cycles(self, limit: int = 50) -> list[dict[str, Any]]:
        items = list(self.cycles.values())
        return items[-limit:]

    async def get_cycle_detail(self, run_id: str) -> dict[str, Any] | None:
        return self.cycles.get(run_id)

    async def list_pending_approvals(self) -> list[dict[str, Any]]:
        return [a for a in self.approvals.values() if a.get("status") == "pending"]

    async def resolve_approval(
        self, approval_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None:
        item = self.approvals.get(approval_id)
        if item is None:
            return None
        item["status"] = "approved" if approved else "rejected"
        item["resolved_by"] = actor
        item["resolved_at"] = datetime.now(UTC).isoformat()
        await self.record_audit(actor, f"approval.{item['status']}", approval_id, {})
        return item

    async def list_reviews(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.reviews[-limit:]

    async def list_proposals(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        vals = list(self.proposals.values())
        if status_filter is None:
            return vals
        return [p for p in vals if p.get("status") == status_filter]

    async def resolve_proposal(
        self, proposal_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None:
        prop = self.proposals.get(proposal_id)
        if prop is None:
            return None
        now = datetime.now(UTC)
        if approved:
            prop["status"] = ProposalStatus.PROMOTED.value
            prop["reviewed_by"] = actor
            active = await self.get_active_config()
            new_risk = dict(active["risk_params"])
            if prop.get("target_scope") == "risk_config":
                new_risk.update(prop.get("diff_patch", {}))
            new_ver = f"v1.0.{len(self.config_versions)}"
            new_risk["version"] = new_ver
            for cv in self.config_versions:
                if cv["status"] == "active":
                    cv["status"] = "superseded"
            self.config_versions.append(
                {
                    "version_id": new_ver,
                    "scope": prop.get("target_scope", "bundle"),
                    "risk_params": new_risk,
                    "status": "active",
                    "approved_by": actor,
                    "promoted_at": now.isoformat(),
                    "created_at": now.isoformat(),
                }
            )
            prop["promoted_version"] = new_ver
        else:
            prop["status"] = ProposalStatus.REJECTED.value
            prop["reviewed_by"] = actor
        await self.record_audit(actor, f"proposal.{prop['status']}", proposal_id, {})
        return prop

    async def get_active_config(self) -> dict[str, Any]:
        for cv in reversed(self.config_versions):
            if cv["status"] == "active":
                return cv
        return self.config_versions[-1]

    async def list_config_versions(self) -> list[dict[str, Any]]:
        return list(reversed(self.config_versions))

    async def update_risk_config(self, risk_params: dict[str, Any], actor: str) -> dict[str, Any]:
        from forex_core.contracts.risk_config import RiskConfig

        active = await self.get_active_config()
        merged = dict(active["risk_params"])
        merged.update(risk_params)
        new_ver = f"v1.0.{len(self.config_versions)}"
        merged["version"] = new_ver
        validated = RiskConfig.model_validate(merged)

        now = datetime.now(UTC)
        for cv in self.config_versions:
            if cv["status"] == "active":
                cv["status"] = "superseded"
        new_entry: dict[str, Any] = {
            "version_id": new_ver,
            "scope": "risk_config",
            "risk_params": validated.model_dump(mode="json"),
            "status": "active",
            "approved_by": actor,
            "promoted_at": now.isoformat(),
            "created_at": now.isoformat(),
        }
        self.config_versions.append(new_entry)
        await self.record_audit(actor, "config.update_risk", new_ver, {})
        return new_entry

    async def rollback_config(self, version_id: str, actor: str) -> dict[str, Any] | None:
        target = next((cv for cv in self.config_versions if cv["version_id"] == version_id), None)
        if target is None:
            return None
        for cv in self.config_versions:
            if cv["status"] == "active":
                cv["status"] = "superseded"
        target["status"] = "active"
        target["approved_by"] = actor
        target["promoted_at"] = datetime.now(UTC).isoformat()
        await self.record_audit(actor, "config.rollback", version_id, {})
        return target

    async def set_system_halted(self, halted: bool, reason: str, actor: str) -> dict[str, Any]:
        self.halted = halted
        for acc in self.accounts:
            acc["halted"] = halted
            acc["status"] = "halted" if halted else "active"
            acc["updated_at"] = datetime.now(UTC).isoformat()
        await self.record_audit(
            actor,
            "system.halt" if halted else "system.resume",
            self._settings.default_account_id,
            {"reason": reason},
        )
        return {"halted": halted, "reason": reason, "actor": actor}

    async def record_audit(
        self, actor: str, action: str, target: str | None, details: dict[str, Any]
    ) -> None:
        self.audit_logs.append(
            {
                "id": uuid4().hex,
                "actor": actor,
                "action": action,
                "target": target,
                "details": details,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )


def _serialize_val(val: Any) -> Any:
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, datetime):
        return val.isoformat()
    return val


class PostgresGatewayStore:
    """Production PostgreSQL-backed store using SQLAlchemy 2.0 async sessions."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._sf = session_factory
        self._settings = settings

    async def authenticate_user(self, username: str, password: str) -> AuthenticatedUser | None:
        async with self._sf() as session:
            row = (
                await session.execute(select(UserModel).where(UserModel.username == username))
            ).scalar_one_or_none()
            if row is None or not row.active:
                return None
            if not verify_password(password, row.password_hash):
                return None
            return AuthenticatedUser(username=row.username, role=row.role)

    async def list_accounts(self) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (await session.execute(select(AccountModel))).scalars().all()
            return [
                {
                    "account_id": r.account_id,
                    "broker_type": r.broker_type,
                    "mode": r.mode,
                    "base_currency": r.base_currency,
                    "balance": str(r.balance),
                    "equity": str(r.equity),
                    "halted": r.halted,
                    "status": r.status,
                    "updated_at": r.updated_at.isoformat(),
                }
                for r in rows
            ]

    async def get_equity_curve(self, account_id: str, limit: int = 200) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(EquitySnapshotModel)
                        .where(EquitySnapshotModel.account_id == account_id)
                        .order_by(EquitySnapshotModel.ts.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "ts": r.ts.isoformat(),
                    "account_id": r.account_id,
                    "balance": str(r.balance),
                    "equity": str(r.equity),
                    "margin_used": str(r.margin_used),
                    "drawdown_pct": str(r.drawdown_pct),
                }
                for r in reversed(rows)
            ]

    async def list_positions(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        async with self._sf() as session:
            stmt = select(PositionModel).order_by(PositionModel.opened_at.desc())
            if status_filter is not None:
                stmt = stmt.where(PositionModel.status == status_filter)
            rows = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "position_id": str(r.id),
                    "broker_position_id": r.broker_position_id,
                    "account_id": r.account_id,
                    "pair": r.pair,
                    "side": r.side,
                    "units": str(r.units),
                    "entry_price": str(r.entry_price),
                    "sl": _serialize_val(r.sl),
                    "tp": _serialize_val(r.tp),
                    "realized_pnl": str(r.realized_pnl),
                    "swap_total": str(r.swap_total),
                    "status": r.status,
                    "opened_at": r.opened_at.isoformat(),
                    "closed_at": _serialize_val(r.closed_at),
                }
                for r in rows
            ]

    async def list_orders(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(OrderModel).order_by(OrderModel.created_at.desc()).limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "idempotency_key": r.idempotency_key,
                    "account_id": r.account_id,
                    "pair": r.pair,
                    "side": r.side,
                    "order_type": r.order_type,
                    "units": str(r.units),
                    "sl": str(r.sl),
                    "tp": str(r.tp),
                    "state": r.state,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    async def list_fills(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(FillModel).order_by(FillModel.filled_at.desc()).limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "order_id": str(r.order_id),
                    "fill_price": str(r.fill_price),
                    "spread_pips": str(r.spread_pips),
                    "slippage_pips": str(r.slippage_pips),
                    "commission": str(r.commission),
                    "swap": str(r.swap),
                    "filled_at": r.filled_at.isoformat(),
                }
                for r in rows
            ]

    async def list_candles(
        self, pair: str, timeframe: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(CandleModel)
                        .where(CandleModel.pair == pair, CandleModel.timeframe == timeframe)
                        .order_by(CandleModel.ts.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "ts": r.ts.isoformat(),
                    "pair": r.pair,
                    "timeframe": r.timeframe,
                    "open": float(r.open),
                    "high": float(r.high),
                    "low": float(r.low),
                    "close": float(r.close),
                    "volume": r.volume,
                    "spread_pips": float(r.spread_pips),
                    "indicators": r.indicators,
                }
                for r in reversed(rows)
            ]

    async def list_news_events(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(EconomicEventModel)
                        .order_by(EconomicEventModel.scheduled_at.asc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "event_uid": r.event_uid,
                    "currency": r.currency,
                    "title": r.title,
                    "impact": r.impact,
                    "scheduled_at": r.scheduled_at.isoformat(),
                    "actual": r.actual,
                    "forecast": r.forecast,
                    "previous": r.previous,
                }
                for r in rows
            ]

    async def list_cycles(self, limit: int = 50) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(CycleModel).order_by(CycleModel.started_at.desc()).limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "run_id": r.run_id,
                    "account_id": r.account_id,
                    "pair": r.pair,
                    "timeframe": r.timeframe,
                    "config_version": r.config_version,
                    "status": r.status,
                    "started_at": r.started_at.isoformat(),
                    "completed_at": _serialize_val(r.completed_at),
                }
                for r in rows
            ]

    async def get_cycle_detail(self, run_id: str) -> dict[str, Any] | None:
        async with self._sf() as session:
            cyc = (
                await session.execute(select(CycleModel).where(CycleModel.run_id == run_id))
            ).scalar_one_or_none()
            if cyc is None:
                return None
            runs = (
                (await session.execute(select(AgentRunModel).where(AgentRunModel.run_id == run_id)))
                .scalars()
                .all()
            )
            props = (
                (await session.execute(select(ProposalModel).where(ProposalModel.run_id == run_id)))
                .scalars()
                .all()
            )
            prop_ids = [p.id for p in props]
            decisions = (
                (
                    await session.execute(
                        select(RiskDecisionModel).where(RiskDecisionModel.proposal_id.in_(prop_ids))
                    )
                )
                .scalars()
                .all()
                if prop_ids
                else []
            )
            return {
                "run_id": cyc.run_id,
                "pair": cyc.pair,
                "timeframe": cyc.timeframe,
                "status": cyc.status,
                "config_version": cyc.config_version,
                "market_snapshot": cyc.market_snapshot,
                "agent_runs": [
                    {
                        "agent_name": r.agent_name,
                        "provider": r.provider,
                        "model_used": r.model_used,
                        "output_json": r.output_json,
                        "cost_usd": str(r.cost_usd),
                        "latency_ms": r.latency_ms,
                        "status": r.status,
                    }
                    for r in runs
                ],
                "proposals": [
                    {
                        "id": str(p.id),
                        "action": p.action,
                        "direction": p.direction,
                        "rationale": p.rationale,
                        "dissent_notes": p.dissent_notes,
                    }
                    for p in props
                ],
                "risk_decisions": [
                    {
                        "id": str(d.id),
                        "decision": d.decision,
                        "approved_units": str(d.approved_units),
                        "rule_checks": d.rule_checks,
                        "rejection_reason": d.rejection_reason,
                    }
                    for d in decisions
                ],
            }

    async def list_pending_approvals(self) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(ApprovalModel).where(ApprovalModel.status == "pending")
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "kind": r.kind,
                    "ref_id": r.ref_id,
                    "status": r.status,
                    "requested_at": r.requested_at.isoformat(),
                    "expires_at": r.expires_at.isoformat(),
                }
                for r in rows
            ]

    async def resolve_approval(
        self, approval_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None:
        async with self._sf() as session:
            row = (
                await session.execute(select(ApprovalModel).where(ApprovalModel.id == approval_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = "approved" if approved else "rejected"
            row.resolved_by = actor
            row.resolved_at = datetime.now(UTC)
            await session.commit()
            return {
                "id": str(row.id),
                "status": row.status,
                "resolved_by": row.resolved_by,
                "resolved_at": _serialize_val(row.resolved_at),
            }

    async def list_reviews(self, limit: int = 20) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(PerformanceReviewModel)
                        .order_by(PerformanceReviewModel.period_end.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "period_type": r.period_type,
                    "period_start": r.period_start.isoformat(),
                    "period_end": r.period_end.isoformat(),
                    "metrics": r.metrics,
                    "attribution": r.attribution,
                    "calibration": r.calibration,
                    "summary_md": r.summary_md,
                }
                for r in rows
            ]

    async def list_proposals(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        async with self._sf() as session:
            stmt = select(ImprovementProposalModel).order_by(
                ImprovementProposalModel.created_at.desc()
            )
            if status_filter is not None:
                stmt = stmt.where(ImprovementProposalModel.status == status_filter)
            rows = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "proposal_id": str(r.id),
                    "target_scope": r.target_scope,
                    "hypothesis": r.hypothesis,
                    "diff_patch": r.diff_patch,
                    "backtest_metrics": r.backtest_metrics,
                    "status": r.status,
                    "reviewed_by": r.reviewed_by,
                    "promoted_version": r.promoted_version,
                }
                for r in rows
            ]

    async def resolve_proposal(
        self, proposal_id: str, approved: bool, actor: str
    ) -> dict[str, Any] | None:
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(ImprovementProposalModel).where(
                        ImprovementProposalModel.id == proposal_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = (
                ProposalStatus.APPROVED.value if approved else ProposalStatus.REJECTED.value
            )
            row.reviewed_by = actor
            await session.commit()
            return {
                "proposal_id": str(row.id),
                "status": row.status,
                "reviewed_by": row.reviewed_by,
            }

    async def get_active_config(self) -> dict[str, Any]:
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(ConfigVersionModel)
                    .where(ConfigVersionModel.status == "active")
                    .order_by(ConfigVersionModel.created_at.desc())
                )
            ).scalar_one_or_none()
            if row is not None:
                return {
                    "version_id": row.version_id,
                    "scope": row.scope,
                    "risk_params": row.risk_params,
                    "status": row.status,
                    "approved_by": row.approved_by,
                }
        risk_cfg = load_risk_config(self._settings.config_dir)
        return {
            "version_id": risk_cfg.version,
            "scope": "bundle",
            "risk_params": risk_cfg.model_dump(mode="json"),
            "status": "active",
            "approved_by": "default_yaml",
        }

    async def list_config_versions(self) -> list[dict[str, Any]]:
        async with self._sf() as session:
            rows = (
                (
                    await session.execute(
                        select(ConfigVersionModel).order_by(ConfigVersionModel.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            return [
                {
                    "version_id": r.version_id,
                    "scope": r.scope,
                    "risk_params": r.risk_params,
                    "status": r.status,
                    "approved_by": r.approved_by,
                }
                for r in rows
            ]

    async def seed_default_admin(self, username: str, password: str) -> None:
        async with self._sf() as session:
            existing = (
                await session.execute(select(UserModel).where(UserModel.username == username))
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    UserModel(
                        username=username,
                        password_hash=hash_password(password),
                        role="admin",
                        active=True,
                    )
                )
                await session.commit()

    async def update_risk_config(self, risk_params: dict[str, Any], actor: str) -> dict[str, Any]:
        from forex_core.contracts.risk_config import RiskConfig

        active = await self.get_active_config()
        merged = dict(active["risk_params"])
        merged.update(risk_params)
        versions = await self.list_config_versions()
        new_ver = f"v1.0.{len(versions) + 1}"
        merged["version"] = new_ver
        validated = RiskConfig.model_validate(merged)

        now = datetime.now(UTC)
        async with self._sf() as session:
            rows = (await session.execute(select(ConfigVersionModel))).scalars().all()
            for r in rows:
                if r.status == "active":
                    r.status = "superseded"
            session.add(
                ConfigVersionModel(
                    version_id=new_ver,
                    scope="risk_config",
                    risk_params=validated.model_dump(mode="json"),
                    status="active",
                    approved_by=actor,
                    promoted_at=now,
                )
            )
            session.add(
                AuditLogModel(
                    actor=actor,
                    action="config.update_risk",
                    target=new_ver,
                    details={},
                )
            )
            await session.commit()
        return {
            "version_id": new_ver,
            "scope": "risk_config",
            "risk_params": validated.model_dump(mode="json"),
            "status": "active",
            "approved_by": actor,
        }

    async def rollback_config(self, version_id: str, actor: str) -> dict[str, Any] | None:
        async with self._sf() as session:
            rows = (await session.execute(select(ConfigVersionModel))).scalars().all()
            target = next((r for r in rows if r.version_id == version_id), None)
            if target is None:
                return None
            for r in rows:
                if r.status == "active":
                    r.status = "superseded"
            target.status = "active"
            target.approved_by = actor
            target.promoted_at = datetime.now(UTC)
            await session.commit()
            return {"version_id": target.version_id, "status": target.status, "approved_by": actor}

    async def set_system_halted(self, halted: bool, reason: str, actor: str) -> dict[str, Any]:
        async with self._sf() as session:
            accounts = (await session.execute(select(AccountModel))).scalars().all()
            for acc in accounts:
                acc.halted = halted
                acc.status = "halted" if halted else "active"
            session.add(
                AuditLogModel(
                    actor=actor,
                    action="system.halt" if halted else "system.resume",
                    target=self._settings.default_account_id,
                    details={"reason": reason},
                )
            )
            await session.commit()
        return {"halted": halted, "reason": reason, "actor": actor}

    async def record_audit(
        self, actor: str, action: str, target: str | None, details: dict[str, Any]
    ) -> None:
        async with self._sf() as session:
            session.add(AuditLogModel(actor=actor, action=action, target=target, details=details))
            await session.commit()
