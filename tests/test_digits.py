"""An id given as a resource path is refused with the number to send (seen live: 'criterion_id must be digits' for
a path Q had read, then a second guess). The path is never parsed silently: its other parts may name another item."""

import unittest

from google_ads_mcp.settings import digits


class DigitsTests(unittest.TestCase):
    def test_a_resource_path_is_refused_with_the_number_to_send(self):
        with self.assertRaisesRegex(ValueError, r"criterion_id must be digits: give 317015921482, the last number"):
            digits("customers/3758854568/adGroupCriteria/204408140284~317015921482", "criterion_id")

    def test_digits_pass_and_anything_else_is_refused_plainly(self):
        self.assertEqual(digits("123-456", "ad_id"), "123456")
        with self.assertRaisesRegex(ValueError, r"^ad_id must be digits\.$"):
            digits("abc", "ad_id")


if __name__ == "__main__":
    unittest.main()
