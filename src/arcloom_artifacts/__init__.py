"""Versioned artifacts for ArcLoom."""

from .backends import BlobBackend, FileBackend, S3Backend
from .merge import Conflict
from .plugins import SERVICE, store_plugin, writer
from .store import ArtifactRef, ArtifactStore, Revision

CHECKPOINT_TYPES = (ArtifactRef,)

__all__ = [
    "ArtifactRef", "ArtifactStore", "BlobBackend", "CHECKPOINT_TYPES", "Conflict",
    "FileBackend", "Revision", "S3Backend", "SERVICE", "store_plugin", "writer",
]
