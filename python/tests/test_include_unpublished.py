"""Tests for the include_unpublished option of the shared top container functions,
and of the scripts that use them. Database calls are mocked, so these check which
queries are sent and how results are used, not the SQL itself."""

import unittest
from unittest.mock import MagicMock, patch

from cleanup_compound_indicators_aspace import _get_unsafe_link_problems
from merge_duplicate_containers_aspace import _add_ao_refs_to_tcs
from reconcile_containers_bibs import (
    _get_linked_to_published,
    _prepare_aspace_missing_report_rows,
)
from tests.test_aspace_models import make_response
from utils.aspace_utils import (
    PUBLISHED_AO_FILTER,
    get_ao_refs_for_top_container_from_db,
    get_ao_titles_for_top_container_from_db,
    get_aspace_containers,
    get_container_refs_from_db,
    get_containers_from_container_refs,
    get_records_linked_to_top_container_from_db,
)


def _mock_connect(rows: list[dict]) -> MagicMock:
    """Return a mock of MySQLdb.connect whose cursor returns the given rows."""
    cursor = MagicMock()
    cursor.fetchall.return_value = rows
    connect = MagicMock()
    connect.return_value.cursor.return_value = cursor
    return connect


def _executed_query(connect: MagicMock) -> str:
    """Return the SQL passed to cursor.execute() on the mock connection."""
    cursor = connect.return_value.cursor.return_value
    return cursor.execute.call_args.args[0]


class TestPublishFilterInQueries(unittest.TestCase):
    """The AO publish filter is in each query only when unpublished are excluded."""

    def test_queries(self):
        cases = [
            (get_container_refs_from_db, {"container_uri": "/tc/1"}),
            (get_ao_refs_for_top_container_from_db, {"ao_uri": "/ao/1"}),
            (get_ao_titles_for_top_container_from_db, {"ao_title": "Letters"}),
        ]
        for function, row in cases:
            for include_unpublished in (True, False):
                with self.subTest(
                    function=function.__name__, include_unpublished=include_unpublished
                ):
                    connect = _mock_connect([row])
                    with patch("utils.aspace_utils.connect", connect):
                        function({}, 1, include_unpublished=include_unpublished)
                    query = _executed_query(connect)
                    if include_unpublished:
                        self.assertNotIn("ao.publish", query)
                        self.assertNotIn("ao.suppressed", query)
                    else:
                        self.assertIn(PUBLISHED_AO_FILTER, query)


def _instance_row(
    repo_id=2,
    ao_id=None,
    resource_id=None,
    accession_id=None,
    publish=None,
    suppressed=None,
) -> dict:
    """Return a row as the linked-records query returns it."""
    return {
        "repo_id": repo_id,
        "archival_object_id": ao_id,
        "resource_id": resource_id,
        "accession_id": accession_id,
        "publish": publish,
        "suppressed": suppressed,
    }


class TestGetRecordsLinkedToTopContainer(unittest.TestCase):
    """Tests for get_records_linked_to_top_container_from_db()."""

    def test_records_built_from_rows(self):
        # Tests that get_records_linked_to_top_container_from_db correctly builds
        # records from database rows.
        connect = _mock_connect(
            [
                _instance_row(ao_id=4, publish=1, suppressed=1),
                _instance_row(ao_id=5, publish=None, suppressed=0),
                _instance_row(resource_id=6),
                _instance_row(accession_id=3),
            ]
        )
        with patch("utils.aspace_utils.connect", connect):
            records = get_records_linked_to_top_container_from_db({}, 9)
        # Sorted by record type, then URI. Only archival objects have flags.
        self.assertEqual(
            records,
            [
                {
                    "uri": "/repositories/2/accessions/3",
                    "record_type": "accession",
                    "publish": None,
                    "suppressed": None,
                },
                {
                    "uri": "/repositories/2/archival_objects/4",
                    "record_type": "archival_object",
                    "publish": True,
                    "suppressed": True,
                },
                {
                    "uri": "/repositories/2/archival_objects/5",
                    "record_type": "archival_object",
                    "publish": False,
                    "suppressed": False,
                },
                {
                    "uri": "/repositories/2/resources/6",
                    "record_type": "resource",
                    "publish": None,
                    "suppressed": None,
                },
            ],
        )
        self.assertNotIn(PUBLISHED_AO_FILTER, _executed_query(connect))
        cursor = connect.return_value.cursor.return_value
        self.assertEqual(cursor.execute.call_args.args[1], (9,))


def _mock_client(containers: list[dict], database: dict | None = None) -> MagicMock:
    """Return a mock ASnakeClient that returns the given containers by URI."""
    by_uri = {tc["uri"]: tc for tc in containers}
    client = MagicMock()
    client.get.side_effect = lambda path, params=None: make_response(
        200, json_data=by_uri[path]
    )
    client.config = {"database": database} if database else {}
    return client


PUBLISHED_TC = {"uri": "/tc/1", "is_linked_to_published_record": True}
UNPUBLISHED_TC = {"uri": "/tc/2", "is_linked_to_published_record": False}


class TestGetContainersFromContainerRefs(unittest.TestCase):
    """Tests for get_containers_from_container_refs()."""

    def test_unpublished_kept_when_included(self):
        client = _mock_client([PUBLISHED_TC, UNPUBLISHED_TC])
        containers = get_containers_from_container_refs(
            client, {"/tc/1", "/tc/2"}, include_unpublished=True
        )
        self.assertCountEqual(containers, [PUBLISHED_TC, UNPUBLISHED_TC])

    def test_unpublished_dropped_when_excluded(self):
        client = _mock_client([PUBLISHED_TC, UNPUBLISHED_TC])
        containers = get_containers_from_container_refs(
            client, {"/tc/1", "/tc/2"}, include_unpublished=False
        )
        self.assertEqual(containers, [PUBLISHED_TC])


@patch("utils.aspace_utils.write_json_output")
@patch("utils.aspace_utils.read_from_cache", return_value=None)
@patch("utils.aspace_utils.get_container_refs_from_api", return_value={"/tc/1"})
@patch("utils.aspace_utils.get_container_refs_from_db", return_value={"/tc/1", "/tc/2"})
class TestGetAspaceContainers(unittest.TestCase):
    """Tests for get_aspace_containers(). The arguments after self are the mocks,
    in reverse order of the decorators."""

    def test_include_unpublished_uses_database_even_without_use_db(
        self, from_db, from_api, read_cache, write_cache
    ):
        client = _mock_client([PUBLISHED_TC, UNPUBLISHED_TC], database={"host": "db"})
        containers = get_aspace_containers(
            client, 2, 5, use_db=False, use_cache=False, include_unpublished=True
        )
        self.assertCountEqual(containers, [PUBLISHED_TC, UNPUBLISHED_TC])
        from_db.assert_called_once_with({"host": "db"}, 5, include_unpublished=True)
        from_api.assert_not_called()
        self.assertEqual(
            write_cache.call_args.args[1], "aspace_data_5_with_unpublished.json"
        )

    def test_exclude_unpublished_uses_api_without_use_db(
        self, from_db, from_api, read_cache, write_cache
    ):
        client = _mock_client([PUBLISHED_TC, UNPUBLISHED_TC])
        containers = get_aspace_containers(
            client, 2, 5, use_db=False, use_cache=False, include_unpublished=False
        )
        self.assertEqual(containers, [PUBLISHED_TC])
        from_api.assert_called_once_with(client, 2, 5)
        from_db.assert_not_called()
        self.assertEqual(write_cache.call_args.args[1], "aspace_data_5.json")

    def test_exclude_unpublished_with_use_db(
        self, from_db, from_api, read_cache, write_cache
    ):
        client = _mock_client([PUBLISHED_TC, UNPUBLISHED_TC], database={"host": "db"})
        get_aspace_containers(
            client, 2, 5, use_db=True, use_cache=False, include_unpublished=False
        )
        from_db.assert_called_once_with({"host": "db"}, 5, include_unpublished=False)

    def test_missing_database_settings(
        self, from_db, from_api, read_cache, write_cache
    ):
        client = _mock_client([PUBLISHED_TC])
        with self.assertRaises(ValueError):
            get_aspace_containers(
                client, 2, 5, use_db=False, use_cache=False, include_unpublished=True
            )


class TestMergeCountsAoRefs(unittest.TestCase):
    """merge_duplicate_containers_aspace counts linked AOs from the database."""

    def test_refs_added_without_api_calls(self):
        tcs = [{"uri": "/repositories/2/top_containers/7"}]
        with patch(
            "merge_duplicate_containers_aspace.get_ao_refs_for_top_container_from_db",
            return_value=["/ao/1", "/ao/2"],
        ) as get_refs:
            result = _add_ao_refs_to_tcs({}, tcs, include_unpublished=True)
        self.assertEqual(result[0]["_related_aos_temp"], ["/ao/1", "/ao/2"])
        get_refs.assert_called_once_with({}, 7, include_unpublished=True)


class TestReconcileReport(unittest.TestCase):
    """reconcile_containers_bibs reports whether each container is linked to a
    published record, and passes include_unpublished to the title lookup."""

    def test_linked_to_published_values(self):
        self.assertEqual(
            _get_linked_to_published({"is_linked_to_published_record": True}), "Yes"
        )
        self.assertEqual(
            _get_linked_to_published({"is_linked_to_published_record": False}), "No"
        )
        # Stand-in dicts for duplicates that couldn't be looked up have no value.
        self.assertEqual(_get_linked_to_published({"uri": "/tc/1"}), "")

    def test_report_row(self):
        tc = {
            "uri": "/repositories/2/top_containers/7",
            "indicator": "3",
            "type": "box",
            "is_linked_to_published_record": False,
        }
        for include_unpublished in (True, False):
            with self.subTest(include_unpublished=include_unpublished):
                with patch(
                    "reconcile_containers_bibs.get_ao_titles_for_top_container_from_db",
                    return_value=["Draft", "Notes"],
                ) as get_titles:
                    rows = _prepare_aspace_missing_report_rows(
                        [tc], "LSC-1", "Papers", {}, include_unpublished
                    )
                get_titles.assert_called_once_with(
                    {}, 7, include_unpublished=include_unpublished
                )
                self.assertEqual(rows[0]["Linked Archival Objects"], "Draft; Notes")
                self.assertEqual(rows[0]["Linked to Published Record"], "No")


def _linked_record(
    uri: str = "/repositories/2/archival_objects/1",
    record_type: str = "archival_object",
    publish: bool = True,
    suppressed: bool = False,
) -> dict:
    """Return a record as returned by get_records_linked_to_top_container_from_db."""
    return {
        "uri": uri,
        "record_type": record_type,
        "publish": publish,
        "suppressed": suppressed,
    }


class TestCleanupLinkChecks(unittest.TestCase):
    """cleanup_compound_indicators_aspace leaves a compound container in place if any
    record linked to it would lose its link."""

    def test_published_aos_are_fine(self):
        records = [
            _linked_record(),
            _linked_record("/repositories/2/archival_objects/2"),
        ]
        self.assertIsNone(_get_unsafe_link_problems(records, include_unpublished=False))

    def test_unpublished_only_a_problem_when_excluded(self):
        records = [_linked_record(publish=False)]
        self.assertIsNone(_get_unsafe_link_problems(records, include_unpublished=True))
        self.assertIsNotNone(
            _get_unsafe_link_problems(records, include_unpublished=False)
        )

    def test_suppressed_always_a_problem(self):
        records = [_linked_record(suppressed=True)]
        self.assertIsNotNone(
            _get_unsafe_link_problems(records, include_unpublished=True)
        )

    def test_all_problems_reported(self):
        accession = "/repositories/2/accessions/7"
        suppressed_ao = "/repositories/2/archival_objects/8"
        records = [
            _linked_record(accession, record_type="accession"),
            _linked_record(suppressed_ao, suppressed=True),
            _linked_record(),
        ]
        problems = _get_unsafe_link_problems(records, include_unpublished=True)
        assert problems is not None
        reason, details = problems
        self.assertIn("resource or accession", reason)
        self.assertIn("suppressed", reason)
        self.assertEqual(
            details, f"Resources/accessions: {accession}; Suppressed: {suppressed_ao}"
        )


if __name__ == "__main__":
    unittest.main()
