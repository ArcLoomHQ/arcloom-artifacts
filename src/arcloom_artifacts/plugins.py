"""Expose a scoped store and an optional Markdown writer through ArcLoom."""

from dataclasses import asdict
from typing import cast

from arcloom import Plugin, PluginContext
from arcloom.contracts import Argument, Tool, ToolFailure, ToolSpec

from .store import ArtifactStore, Conflict


SERVICE = "artifacts.store@1"
SAVE_MARKDOWN = ToolSpec(
    "save_markdown",
    "Save a Markdown revision. Use base_version=0 for a new document.",
    (
        Argument("artifact_id", str, "Document ID"),
        Argument("base_version", int, "Last version read, or zero to create"),
        Argument("content", str, "Full Markdown content"),
    ),
)


def store_plugin(store: ArtifactStore) -> Plugin:
    """Provide a store whose tenant and actor were selected by the application."""
    def setup(ctx: PluginContext) -> None:
        ctx.provide(SERVICE, store)

    return Plugin("artifact-store", "0.1.0", setup, provides=(SERVICE,))


def _setup_writer(ctx: PluginContext) -> None:
    store = cast(ArtifactStore, ctx.require(SERVICE))

    def execute(arguments, invocation):
        doc = arguments["artifact_id"]
        version = arguments["base_version"]
        content = arguments["content"]
        metadata = {
            "run_id": invocation.run_id,
            "operation_id": invocation.operation_id,
            "source": "save_markdown",
        }
        try:
            if version == 0:
                ref = store.create(doc, content, media_type="text/markdown", **metadata)
            else:
                if store.media_type(doc) != "text/markdown":
                    raise ToolFailure("artifact_type_mismatch")
                ref = store.ref(doc, version)
                ref = store.update(ref, content, **metadata)
        except Conflict as error:
            raise ToolFailure("artifact_conflict") from error
        except (KeyError, PermissionError) as error:
            raise ToolFailure("artifact_unavailable") from error
        except ValueError as error:
            raise ToolFailure("invalid_arguments") from error
        return asdict(ref)

    ctx.add_tool(Tool(SAVE_MARKDOWN, "save-markdown@1", execute, effect="idempotent"))


writer = Plugin("artifact-writer", "0.1.0", _setup_writer, requires=(SERVICE,))
