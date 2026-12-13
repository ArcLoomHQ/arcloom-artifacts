"""Run one document event per process, using an installed ArcLoom plugin."""

import argparse
from pathlib import Path

from arcloom import Profile, Stage
from arcloom.contracts import Reply, Task, ToolCall
from arcloom_artifacts import ArtifactRef, ArtifactStore, CHECKPOINT_TYPES, store_plugin
from arcloom_durable import Event, Store, Worker, Workflow


class WriteReport:
    name = "write-report@1"

    def __init__(self, artifacts):
        self.artifacts = artifacts

    def step(self, session, stage):
        previous = stage.data
        if previous is None:
            version = 0
            body = "# 运行报告\n"
        else:
            version = previous.version
            body = self.artifacts.read_text(previous)
            if session.event["payload"]["action"] == "approve":
                return Reply(f"{previous.artifact_id} v{version} {previous.sha256}")
            body += session.event["payload"]["addition"]

        observation = session.call_tool(ToolCall("save_markdown", {
            "artifact_id": session.task.task_id, "base_version": version, "content": body,
        }))
        if observation.failure:
            return Reply(observation.failure.code, "failed")
        ref = ArtifactRef(**observation.result)
        return Stage("review", ref, wait_for="document.action")


def open_report(directory):
    artifacts = ArtifactStore(directory / "artifacts.sqlite", tenant_id="lab", actor="writer")
    profile = Profile(
        "report", strategy=WriteReport(artifacts), plugins=(store_plugin(artifacts), "artifact-writer"),
    )
    flow = Workflow(
        profile, "1", "document.start", lambda event: Task(event.correlation_id, "生成报告"),
        signals=("document.action",), checkpoint_types=CHECKPOINT_TYPES,
        repeatable_tools=("save_markdown",),
    )
    queue = Store(directory / "workflow.sqlite", "lab", "editor", flow)
    return artifacts, queue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "data", "conclusion", "approve", "history"])
    parser.add_argument("--directory", type=Path, default=Path("results/report"))
    args = parser.parse_args()
    artifacts, queue = open_report(args.directory)
    if args.action == "history":
        for item in artifacts.history("report"):
            print(f"v{item.ref.version}", artifacts.read_text(item.ref).strip().replace("\n", " / "))
        return
    events = {
        "start": (1, ""),
        "data": (2, "共执行 3 次查询。\n"),
        "conclusion": (3, "所有查询均已完成。\n"),
        "approve": (4, ""),
    }
    number, addition = events[args.action]
    kind = "document.start" if number == 1 else "document.action"
    event = Event("lab", "editor", args.action, kind, f"2026-01-01T00:0{number}:00Z",
                  "report", {"action": args.action, "addition": addition})
    queue.submit(event)
    result = Worker(queue).run_once()
    if not result:
        print("idle")
    elif result.checkpoint:
        print(result.status, result.checkpoint.stage.data.version, result.tool_calls)
    else:
        print(result.status, result.answer)


if __name__ == "__main__":
    main()
