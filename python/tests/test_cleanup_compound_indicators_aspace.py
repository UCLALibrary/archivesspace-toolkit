import copy
import unittest

from cleanup_compound_indicators_aspace import (
    _parse_compound_indicator,
    _is_compound_indicator,
    _replace_top_container_in_instances,
)

COMPOUND_URI = "/repositories/2/top_containers/10"
BOX_2_URI = "/repositories/2/top_containers/2"
AO_URI = "/repositories/2/archival_objects/100"


class TestParseCompoundIndicator(unittest.TestCase):
    """Test the `_parse_compound_indicator` function."""

    def setUp(self):
        # Tuples of (input string, expected output list)
        self.valid_test_cases = [
            ("29, 32a, 37, 41, 48", ["29", "32a", "37", "41", "48"]),
            ("1,2,3", ["1", "2", "3"]),
            ("38-42", ["38", "39", "40", "41", "42"]),
            ("200 - 203", ["200", "201", "202", "203"]),
            ("1, 3, 3, 5-7", ["1", "3", "5", "6", "7"]),
            ("[1-3]", ["1", "2", "3"]),
            ("[542-543, 554-556 & 762]", ["542", "543", "554", "555", "556", "762"]),
            ("1 & 2, 3-5, 7 and 8", ["1", "2", "3", "4", "5", "7", "8"]),
            ("[1, 3-5], [7-9]", ["1", "3", "4", "5", "7", "8", "9"]),
        ]

        # Only need inputs because we expect a ValueError to be raised
        self.invalid_test_inputs = [
            "38a-42a",
            "Foo-Bar",
            "3-5 and Oversize Box 8",
        ]

    def test_valid_compound_indicators(self):
        for input, expected in self.valid_test_cases:
            with self.subTest(input=input):
                self.assertEqual(_parse_compound_indicator(input), expected)

    def test_invalid_compound_indicators(self):
        for input in self.invalid_test_inputs:
            with self.subTest(input=input):
                # Invalid indicators should raise a ValueError.
                self.assertRaises(ValueError, _parse_compound_indicator, input)


class TestIsCompoundIndicator(unittest.TestCase):
    """Test the `_is_compound_indicator` function."""

    def setUp(self):
        self.test_cases = [
            ("29, 32a, 37, 41, 48", True),
            ("1,2,3", True),
            ("38-42", True),
            ("200 - 203", True),
            ("1, 3, 3, 5-7", True),
            ("[1-3]", True),
            ("1 & 2, 3-5, 7 and 8", True),
            ("Foo-Bar", False),
        ]

    def test_is_compound_indicator(self):
        for input, expected in self.test_cases:
            with self.subTest(input=input):
                self.assertEqual(_is_compound_indicator(input), expected)


def _container_instance(tc_uri: str, folder: str = "", instance_type="mixed_materials"):
    """Return an archival object instance linked to the given top container."""
    sub_container: dict = {"top_container": {"ref": tc_uri}}
    if folder:
        sub_container.update({"type_2": "folder", "indicator_2": folder})
    return {"instance_type": instance_type, "sub_container": sub_container}


class TestReplaceTopContainerInInstances(unittest.TestCase):
    """Test the `_replace_top_container_in_instances` function."""

    def test_other_fields_copied(self):
        instance = _container_instance(COMPOUND_URI, "7", instance_type="text")
        instance["sub_container"].update({"type_3": "item", "indicator_3": "a"})
        instance["is_representative"] = False
        new_instances = _replace_top_container_in_instances(
            [instance], COMPOUND_URI, ["/new/1"]
        )
        expected = copy.deepcopy(instance)
        expected["sub_container"]["top_container"] = {"ref": "/new/1"}
        self.assertEqual(new_instances, [expected])

    def test_existing_identical_instance_not_duplicated(self):
        # The AO is already in folder 7 of box 2, so relinking box "1-2", folder 7,
        # should only add box 1.
        instances = [
            _container_instance(BOX_2_URI, "7"),
            _container_instance(COMPOUND_URI, "7"),
        ]
        new_instances = _replace_top_container_in_instances(
            instances, COMPOUND_URI, ["/new/1", BOX_2_URI]
        )
        self.assertEqual(
            new_instances,
            [_container_instance(BOX_2_URI, "7"), _container_instance("/new/1", "7")],
        )

    def test_input_not_changed(self):
        # This tests that the new instances are copies, and the caller's instances
        # are left as they were.
        # Without the copy, every new instance would be the same dict, linked to
        # whichever new box was set last.
        instances = [_container_instance(COMPOUND_URI, "7")]
        original = copy.deepcopy(instances)
        new_instances = _replace_top_container_in_instances(
            instances, COMPOUND_URI, ["/new/1", "/new/2"]
        )
        self.assertEqual(
            new_instances,
            [_container_instance("/new/1", "7"), _container_instance("/new/2", "7")],
        )
        # Fails if the function edits the instance dicts in place.
        self.assertEqual(instances, original)

    def test_unchanged_if_not_linked_to_compound_container(self):
        # If no instance is linked to the compound container, the instances should be
        # returned as they were.
        instances = [_container_instance(BOX_2_URI)]
        self.assertEqual(
            _replace_top_container_in_instances(instances, COMPOUND_URI, ["/new/1"]),
            instances,
        )
