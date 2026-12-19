"""Fixtures for the ADR-0137 lifecycle-event tests.

No fixtures here: pytest binds them to the first node it builds for this directory, so
tests of a second node (a file of ``tests/`` named between two files of this one) get
none. They are in ``tests/_directory_fixtures.py``.
"""
