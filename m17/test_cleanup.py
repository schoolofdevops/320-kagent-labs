"""Offline cleanup guard contract; does not delete Kubernetes resources."""

import unittest

from test_policy import policy


class CleanupTests(unittest.TestCase):
    def test_cleanup_only_accepts_owned_namespace_and_matching_uid(self):
        self.assertTrue(policy.cleanup_allowed("m17-example", "123", "123", True))
        self.assertFalse(policy.cleanup_allowed("m17-example", "123", "456", True))
        self.assertFalse(policy.cleanup_allowed("default", "123", "123", True))
        self.assertFalse(policy.cleanup_allowed("m17-example", "123", "123", False))
