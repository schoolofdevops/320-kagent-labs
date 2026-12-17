import unittest

from reviewer import decision


class VisibleTest(unittest.TestCase):
    def test_failed_check_blocks_release(self):
        self.assertEqual(decision(["pass", "fail"]), "hold")


if __name__ == "__main__":
    unittest.main()
