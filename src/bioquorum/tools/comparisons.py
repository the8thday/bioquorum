"""Freeze a researcher-authored method comparison against existing evidence."""

from bioquorum.core import events as ev
from bioquorum.core.comparison import ComparisonSpec, variant_code
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.hashing import code_hash
from bioquorum.core.ids import new_id
from bioquorum.core.refs import ValueRef
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.tools.context import ToolContext
from bioquorum.tools.replay import dependency_chain, external_inputs, recorded_writes
from bioquorum.tools.spec import ToolResult, ToolSpec


def plan_comparison_spec() -> ToolSpec:
    async def plan(spec: ComparisonSpec, ctx: ToolContext) -> ToolResult:
        if ctx.actor is not Actor.USER:
            raise ValueError("Freezing a comparison requires an explicit researcher action")
        history = ctx.store.history(ctx.session_id)
        records = [event.parsed() for event in history]
        claim = next(
            (
                p
                for p in records
                if isinstance(p, ev.ClaimExtracted) and p.claim_id == spec.claim_id
            ),
            None,
        )
        if not claim or not any(
            isinstance(ref, ValueRef) and ref.run_id == spec.run_id and ref.name == spec.metric
            for ref in claim.refs
        ):
            raise ValueError("The conclusion has no matching named-value binding")
        source = next(
            (p for p in records if isinstance(p, ev.RunStarted) and p.run_id == spec.run_id), None
        )
        if not source or code_hash(source.code) != source.code_hash or source.synthetic:
            raise ValueError("The original calculation needs authentic recorded code")
        finished = next(
            (p for p in records if isinstance(p, ev.RunFinished) and p.run_id == spec.run_id), None
        )
        value = (
            next((v for v in finished.values if v.name == spec.metric), None) if finished else None
        )
        if value is None or isinstance(value.value, str) or value.unit != spec.unit:
            raise ValueError("A numeric source measurement with the specified unit is required")
        for variant in spec.variants:
            variant_code(source.code, source.language, variant)
        chain = dependency_chain(history, source)
        frozen = external_inputs(chain, recorded_writes(history))
        plan_id = new_id()
        payload = ev.ComparisonPlanned(
            comparison_id=plan_id,
            spec=spec,
            source=source,
            prefix_run_ids=[p.run_id for p in chain[:-1]],
            frozen_inputs=frozen,
        )
        for obj in [payload, claim, *chain, value]:
            check_recordable_json(obj.model_dump(mode="json"))
        ctx.store.append(
            payload, session_id=ctx.session_id, actor=ctx.actor, causation_id=ctx.requested_event_id
        )
        return ToolResult.text(plan_id)

    return ToolSpec(
        "plan_comparison",
        "Freeze a method comparison for a bound conclusion.",
        plan,
        PermissionClass.WRITE_FS,
        args_model=ComparisonSpec,
    )
