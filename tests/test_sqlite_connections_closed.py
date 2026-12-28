"""tests/conftest.py closes every sqlite connection a test opens, so the collector finds none.

An unclosed connection is a ResourceWarning at collection time (`unclosed database`), and a
full run with warnings shown buried its failures under about 2,000 of them. The module
fixture keeps what each test opened and checks it only once the tests' own teardown has run.
"""

import sqlite3

import pytest
from fakes import SqliteD1

from cyris.adapters.store.local_d1 import LocalD1Client

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def opened():
    connections: list[sqlite3.Connection] = []
    yield connections
    assert connections, "no test opened a connection, so nothing was checked"
    still_open = []
    for conn in connections:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue
        still_open.append(conn)
    for conn in still_open:
        conn.close()
    assert not still_open, f"{len(still_open)} connections were left open after their test"


def test_the_fake_d1_connection_is_closed_after_the_test(opened):
    opened.append(SqliteD1()._conn)


def test_a_local_d1_connection_is_closed_after_the_test(opened, tmp_path):
    opened.append(LocalD1Client(tmp_path / "cyris.sqlite3")._conn)


def test_a_connection_a_test_opens_itself_is_closed_after_the_test(opened):
    opened.append(sqlite3.connect(":memory:"))
