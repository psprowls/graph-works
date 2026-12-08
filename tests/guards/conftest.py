"""Tests that read trees outside any one package unit's inputs live here.

A gate unit's hash covers only its own inputs and dependency closure, so such a
test inside a package suite gets a stale green. The `guards` unit hashes
everything these tests may read. Design: work item
`bug-gate-reuses-a-unit-pass-although` in the graph-works workspace.
"""
