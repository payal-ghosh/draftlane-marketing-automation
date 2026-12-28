import unittest

from tests.evaluate import ROOT, as_markdown, evaluate


class EvaluationTests(unittest.TestCase):
    def test_every_case_ends_as_expected_and_the_table_is_current(self):
        rows = evaluate()
        for row in rows:
            self.assertEqual(row["result"], row["expected"], row["name"])
            self.assertEqual(row["files"], int(row["result"] == "exported"), row["name"])
            self.assertEqual(row["unapproved"], 0)
        self.assertEqual((ROOT / "docs/EVALUATION.md").read_text(encoding="utf-8"), as_markdown(rows))


if __name__ == "__main__":
    unittest.main()
