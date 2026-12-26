"""The names this project had before DMK that are still recognised when something old is read.

Data that already exists keeps the name it was written with where changing it would break a digest,
a lineage shared with other beings, or somebody's history. Nothing here is ever written: the four
readers named in tests/test_retired_name.py are the only modules that may import this one.
"""

# Tool names in the transcripts of past sessions (portable_capture).
RECALL_TOOLS = frozenset({'hmk_recall', 'mcp__hmk__hmk_recall', 'mcp__hmk__dmk_recall'})
# Lineage in books.source_path (legacy_native_sync, same_being_sync).
NATIVE_SYNC = 'hmk-native-sync:v1:'
SNAPSHOT = 'hmk-snapshot:'
# Learning artifacts, whose ID is a digest of their bytes, this name included (codex_projection).
NATIVE_ARTIFACT = 'hmk.native-learning-artifact/v1'
