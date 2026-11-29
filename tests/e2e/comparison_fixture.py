"""A recorded calculation and scripted kernel for offline comparison tests."""

from pathlib import Path

from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, ClaimKind, Classification
from bioquorum.core.hashing import code_hash, run_key
from bioquorum.core.ids import new_id
from bioquorum.core.messages import Message
from bioquorum.core.refs import NamedValue, ValueRef
from bioquorum.runtime import FakeKernel, Script
from bioquorum.runtime.values import value_output


class RecordedKernel(FakeKernel):
    environment = "fixture"
    synthetic = False

    @property
    def isolation(self):
        return "bwrap"


def comparison_fixture(root: Path, *, unit: str | None = "counts"):
    async def factory(_):
        kernel = RecordedKernel()
        for setting in (4, 5):
            kernel.on(
                f"cutoff = {setting}",
                Script(outputs=[value_output("effect", setting, unit=unit)]),
            )
        return kernel

    controls = ResearchControls(
        init_project(root, classification=Classification.PUBLIC), kernel_factory=factory
    )
    sid = controls.new_session("Paired contrasts")
    cid, rid = new_id(), new_id()
    code = f'cutoff = 4\nbq.value("effect", cutoff, unit={unit!r})'
    source = controls.ws.cas().put_bytes(b"A\n")
    controls.store.append_chain(
        [
            ev.RunStarted(
                run_id=rid,
                kernel_id=new_id(),
                code=code,
                code_hash=code_hash(code),
                inputs=[source],
                input_paths=["samples.txt"],
                environment="fixture",
            ),
            ev.RunFinished(
                run_id=rid,
                run_key=run_key(code_hash(code), None, [source.content_hash]),
                values=[NamedValue(name="effect", value=4, unit=unit)],
            ),
        ],
        session_id=sid,
        actor=Actor.SYSTEM,
    )
    answer = controls.store.append(
        ev.AssistantMessage(message=Message.assistant("Effect {{effect}}.")),
        session_id=sid,
        actor=Actor.AGENT,
    )
    controls.store.append(
        ev.ClaimExtracted(
            claim_id=cid,
            source_event_id=answer.id,
            text="Effect {{effect}}.",
            kind=ClaimKind.NUMERIC,
            refs=[ValueRef(name="effect", run_id=rid)],
        ),
        session_id=sid,
        actor=Actor.REVIEWER,
    )
    return controls, sid, cid, rid, code
