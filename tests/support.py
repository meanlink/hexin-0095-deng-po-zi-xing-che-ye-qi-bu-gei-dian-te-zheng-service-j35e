"""Work with the seeded night patrol state in isolated SQLite databases."""
from tempfile import TemporaryDirectory
import unittest

from domain import seed
from runtime.errors import BusinessError
from runtime.storage import connect


class PatrolTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.conn = connect(scratch.name + "/trail.sqlite3")
        self.addCleanup(self.conn.close)
        self.conn.execute("BEGIN")
        seed.seed(self.conn)

    def reject(self, code, handler, data, role="admin"):
        with self.assertRaises(BusinessError) as failure:
            handler(self.conn, data, role)
        self.assertEqual(failure.exception.code, code)

    def sample(self, **changes):
        return {**seed.fixture("survey-round.json")[0], **changes}
