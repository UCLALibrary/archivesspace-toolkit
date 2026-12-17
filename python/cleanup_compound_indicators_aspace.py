import argparse
import asnake.logging as logging
import copy
import re

from collections import defaultdict
from pathlib import Path
from asnake.client import ASnakeClient

from utils import start_run, write_dicts_to_csv
from utils.aspace_utils import (
    get_container_refs_from_db,
    get_records_linked_to_top_container_from_db,
    get_top_container_id,
)

# Written to the run's output folder if any compound container is skipped.
SKIPPED_REPORT_FILENAME = "skipped_compound_containers.csv"

# Logger available globally within this module.
# Configuration is done by start_run(), which is called by main().
# Made available globally so that tests can use the same logger with their own configuration.
logger = logging.get_logger(Path(__file__).stem)


def _get_args() -> argparse.Namespace:
    """Get command-line arguments for this program."""
    parser = argparse.ArgumentParser(
        description="Cleanup compound indicators in ArchivesSpace."
    )
    parser.add_argument(
        "-c",
        "--config_file",
        type=str,
        required=True,
        help=(
            "Path to YAML config file with ArchivesSpace credentials, "
            "including database connection settings."
        ),
    )
    parser.add_argument(
        "--repo_id",
        type=int,
        required=False,
        default=2,
        help="ArchivesSpace repository ID to target. Defaults to 2.",
    )
    parser.add_argument(
        "-r",
        "--resource_id",
        type=int,
        required=True,
        help="ArchivesSpace resource ID to process.",
    )
    parser.add_argument(
        "--dry_run",
        action="store_true",
        help="Log intended actions without updating ArchivesSpace.",
    )
    parser.add_argument(
        "--exclude_unpublished",
        action="store_true",
        help=(
            "Only replace compound containers whose linked archival objects are all "
            "published. Others are left in place and listed in the skipped "
            "containers report. By default, unpublished archival objects are "
            "relinked too."
        ),
    )
    return parser.parse_args()


def _expand_range(indicator: str) -> list[str]:
    """Expand a numeric range into individual values, if possible.
        E.g. "38-42" -> ["38", "39", "40", "41", "42"].

    :param str indicator: A single indicator segment to expand.
    :return: A list of individual indicator values.
    :raises ValueError: If the range cannot be expanded and requires manual review.
    """
    left, right = indicator.split("-")
    if left.isdigit() and right.isdigit():
        start, end = int(left), int(right)
        if start > end:
            # Start of range cannot be greater than end of range.
            raise ValueError(f"Start {start} > end {end}")
        return [f"{n}" for n in range(int(left), int(right) + 1)]
    # Anything else is not a valid numeric range.
    raise ValueError("Not a valid numeric range")


def _is_compound_indicator(indicator: str) -> bool:
    """Check if an indicator is compound (contains commas, ranges, or conjunctions).

    :param str indicator: The indicator to check.
    :return: True if the indicator is compound, False otherwise.
    """
    compound_indicator_pattern = r",|\d+\s*-\s*\d+|&|\band\b"
    return bool(re.search(compound_indicator_pattern, indicator))


def _parse_compound_indicator(indicator: str) -> list[str]:
    """Parse a compound indicator into its individual values.

    For example:
    - Comma-separated lists: "29, 32a, 37" -> ["29", "32a", "37"]
    - Numeric ranges: "38-42" -> ["38", "39", "40", "41", "42"]
    - Numeric ranges with spaces: "10 - 12" -> ["10", "11", "12"]
    - Mixed: "1-3, 5a" -> ["1", "2", "3", "5a"]

    :param str indicator: The compound indicator to parse.
    :return: A flat list of individual indicator values.
    :raises ValueError: If the indicator cannot be parsed safely.
    """
    # Normalize "&" and " and " (case-insensitive) to commas.
    cleaned_indicator = re.sub(r"&|\band\b", ",", indicator, flags=re.IGNORECASE)
    # Split on commas first to handle mixed cases, then expand any ranges in each part.
    parts = [
        part.strip() for part in cleaned_indicator.split(",") if part.strip()
    ]  # `if part.strip()` filters out any empty segments

    expanded: list[str] = []
    for part in parts:
        # Remove leading and trailing square brackets.
        # Any other square brackets will need to be reviewed manually.
        part = part.strip("[]")
        # Match numeric ranges, e.g. 1-3
        if re.match(r"^\d+\s*-\s*\d+$", part):
            # Remove any spaces around the dash for consistent processing
            part = part.replace(" ", "")
            try:
                expanded_range = _expand_range(part)
                expanded.extend(expanded_range)
            except ValueError as err:
                # Re-raise a ValueError if a range part cannot be expanded,
                # so caller can log a warning and skip this indicator.
                raise ValueError(f"Cannot expand range '{part}': {err}")
        # Individual indicators must be alphanumeric, like 1, 2, or 3a
        elif part.isalnum():
            expanded.append(part)
        # Everything else cannot be parsed safely and requires manual review.
        else:
            raise ValueError(f"Unexpected indicator format: '{indicator}'")
    # Return a deduplicated list of individual indicators, preserving order.
    return list(dict.fromkeys(expanded))


def _get_all_top_containers(
    aspace_client: ASnakeClient,
    resource_uri: str,
    resource_id: int,
    db_config: dict,
) -> tuple[list[dict], set[str], dict[str, list[dict]]]:
    """Fetch all top containers linked to the given resource.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param str resource_uri: The URI of the resource to process.
    :param int resource_id: The ID of the resource to process.
    :param dict db_config: DB connection settings.
    :return: A tuple of:
        - all_tcs: full dictionaries for every top container linked to the resource.
        - existing_indicators: set of all existing indicator strings for the resource.
            Used for quick checks if an indicator already exists.
        - tcs_by_indicator: dict with indicators as keys,
            and lists of TCs with that indicator as values, for duplicate checks.
    """
    # Always get every container, published or not, so that an existing container
    # is reused rather than duplicated. Whether a compound container is replaced is
    # decided separately, in _cleanup_compound_tc().
    container_refs = get_container_refs_from_db(
        db_config, resource_id, exclude_unpublished=False
    )

    logger.info(
        f"Fetched {len(container_refs)} container ref{'s' if len(container_refs) > 1 else ''} "
        f"from {resource_uri}"
    )

    all_tcs: list[dict] = []
    for ref in container_refs:
        try:
            tc = aspace_client.get(ref).json()
        except Exception as err:
            logger.error(f"Error fetching top container {ref}: {err}. Skipping.")
            continue
        all_tcs.append(tc)

    existing_indicators: set[str] = {tc.get("indicator", "") for tc in all_tcs}

    # Group top containers by indicator to surface duplicates and make lookups quicker.
    tcs_by_indicator: defaultdict[str, list[dict]] = defaultdict(list)
    for tc in all_tcs:
        indicator = tc.get("indicator", "")
        tcs_by_indicator[indicator].append(tc)

    return all_tcs, existing_indicators, tcs_by_indicator


def _build_new_top_container(compound_tc: dict, new_indicator: str) -> dict:
    """Build a new top container using `new_indicator`,
    while copying all other fields from `compound_tc`.

    :param dict compound_tc: The source top container record with a compound indicator.
    :param str new_indicator: The indicator value for the new top container.
    :return: The new top container record.
    """
    new_tc = copy.deepcopy(compound_tc)
    new_tc["indicator"] = new_indicator
    return new_tc


def _create_top_container(
    aspace_client: ASnakeClient, repo_id: int, tc_body: dict, dry_run: bool
) -> str | None:
    """Create a new top container in ArchivesSpace.

    Returns the new TC URI on success (or a placeholder URI if dry_run is True),
    or None if the API call fails.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param int repo_id: ASpace repository ID.
    :param dict tc_body: JSONModel body for the new top container.
    :param bool dry_run: If True, log the intended action without making the API call.
    """
    if not dry_run:
        try:
            response = aspace_client.post(
                f"/repositories/{repo_id}/top_containers", json=tc_body
            )
        except Exception as err:
            logger.error(f"Error creating top container: {err}.")
            return None
        if response.status_code != 200:
            # ASnake's own logging leaves out the response body, which has the reason.
            logger.error(
                f"Error creating top container: "
                f"HTTP {response.status_code}: {response.text}"
            )
            return None
        new_uri = f"/repositories/{repo_id}/top_containers/{response.json()['id']}"
    else:
        new_uri = f"/repositories/{repo_id}/top_containers/{{NEW_TC_ID}}"
    logger.info(
        f"{'DRY RUN: Would create' if dry_run else 'Created'} new top container {new_uri}"
    )
    return new_uri


def _instance_key(instance: dict) -> tuple:
    """Return the fields that make two instances "the same" for relinking purposes:
    instance type, top container, and the folder-level (child and grandchild)
    container fields.

    :param dict instance: An instance from an archival object's `instances` list.
    :return: A hashable tuple of the instance's identifying fields.
    """
    sub_container = instance.get("sub_container", {})
    return (
        instance.get("instance_type", ""),
        sub_container.get("top_container", {}).get("ref", ""),
        sub_container.get("type_2", ""),
        sub_container.get("indicator_2", ""),
        sub_container.get("barcode_2", ""),
        sub_container.get("type_3", ""),
        sub_container.get("indicator_3", ""),
    )


def _replace_top_container_in_instances(
    instances: list[dict], original_tc_uri: str, new_tc_uris: list[str]
) -> list[dict]:
    """Return a new `instances` list in which each instance linked to `original_tc_uri`
    is replaced by one copy per URI in `new_tc_uris`.

    Everything else is kept: instances linked to other top containers or to digital
    objects, and every other field of a replaced instance, including the instance
    type and the folder-level sub_container fields (e.g. `type_2`, `indicator_2`).
    A copy is left out if the archival object already has the same instance (see
    `_instance_key`), so reusing an existing box doesn't link it twice.

    :param list[dict] instances: The archival object's current instances.
    :param str original_tc_uri: URI of the compound top container being replaced.
    :param list[str] new_tc_uris: URIs of the individual top containers to link instead.
    :return: The new list of instances. The input list is not changed.
    """
    seen = {
        _instance_key(instance)
        for instance in instances
        if instance.get("sub_container", {}).get("top_container", {}).get("ref")
        != original_tc_uri
    }
    new_instances: list[dict] = []
    for instance in instances:
        sub_container = instance.get("sub_container", {})
        if sub_container.get("top_container", {}).get("ref") != original_tc_uri:
            new_instances.append(instance)
            continue
        for new_tc_uri in new_tc_uris:
            new_instance = copy.deepcopy(instance)
            new_instance["sub_container"]["top_container"] = {"ref": new_tc_uri}
            key = _instance_key(new_instance)
            if key in seen:
                continue
            seen.add(key)
            new_instances.append(new_instance)
    return new_instances


def _update_archival_object(
    aspace_client: ASnakeClient,
    ao_ref: str,
    ao_body: dict,
    dry_run: bool,
) -> bool:
    """Update an archival object in ArchivesSpace.

    NOTE: The ASpace API uses POST to update archival objects,
    not PUT or PATCH as other APIs might.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param str ao_ref: The URI of the archival object to update.
    :param dict ao_body: The body of the archival object.
    :param bool dry_run: If True, log the intended updates without updating.
    :return: True if the update succeeded (always True in a dry run), False otherwise.
    """
    if not dry_run:
        try:
            response = aspace_client.post(ao_ref, json=ao_body)
        except Exception as err:
            logger.error(f"Error updating archival object {ao_ref}: {err}.")
            return False
        if response.status_code != 200:
            logger.error(
                f"Error updating archival object {ao_ref}: "
                f"HTTP {response.status_code}: {response.text}"
            )
            return False
    logger.info(
        f"{'DRY RUN: Would update' if dry_run else 'Updated'} "
        f"instance(s) on archival object {ao_ref}"
    )
    return True


def _relink_archival_objects(
    aspace_client: ASnakeClient,
    original_tc_uri: str,
    new_tc_uris: list[str],
    ao_refs: list[str],
    dry_run: bool,
) -> list[str]:
    """Relink each archival object in `ao_refs` from `original_tc_uri`
    to the individual top containers in `new_tc_uris`.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param str original_tc_uri: URI of the compound top container being replaced.
    :param list[str] new_tc_uris: URIs of individual top containers to link.
    :param list[str] ao_refs: URIs of the archival objects linked to the original TC.
    :param bool dry_run: If True, log the intended updates without POSTing.
    :return: URIs of archival objects that could not be fetched or updated.
        Empty if every archival object was relinked.
    """
    if ao_refs:
        logger.info(
            f"Found {len(ao_refs)} archival object{'s' if len(ao_refs) > 1 else ''} "
            f"linked to compound top container {original_tc_uri}"
        )

    failed_refs: list[str] = []
    for ao_ref in ao_refs:
        try:
            response = aspace_client.get(ao_ref)
        except Exception as err:
            logger.error(f"Error fetching archival object {ao_ref}: {err}.")
            failed_refs.append(ao_ref)
            continue
        if response.status_code != 200:
            logger.error(
                f"Error fetching archival object {ao_ref}: "
                f"HTTP {response.status_code}: {response.text}"
            )
            failed_refs.append(ao_ref)
            continue
        archival_object = response.json()

        original_instances = archival_object.get("instances", [])
        new_instances = _replace_top_container_in_instances(
            original_instances, original_tc_uri, new_tc_uris
        )

        archival_object["instances"] = new_instances
        if not _update_archival_object(aspace_client, ao_ref, archival_object, dry_run):
            failed_refs.append(ao_ref)
            continue
        logger.info(
            f"{'DRY RUN: Would relink' if dry_run else 'Relinked'} "
            f"archival object {ao_ref} from {original_tc_uri} to {new_tc_uris}"
        )
    return failed_refs


def _delete_top_container(
    aspace_client: ASnakeClient, tc_uri: str, dry_run: bool
) -> bool:
    """Delete the given top container.

    NOTE: ArchivesSpace deletes every instance still linked to a top container
    when the container is deleted, so only call this once nothing is linked to it.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param str tc_uri: The URI of the top container to delete.
    :param bool dry_run: If True, log the intended deletion without making the API call.
    :return: True if the deletion succeeded (always True in a dry run), False otherwise.
    """
    if not dry_run:
        try:
            response = aspace_client.delete(tc_uri)
        except Exception as err:
            logger.error(f"Error deleting top container {tc_uri}: {err}.")
            return False
        if response.status_code != 200:
            logger.error(
                f"Error deleting top container {tc_uri}: "
                f"HTTP {response.status_code}: {response.text}"
            )
            return False
    logger.info(
        f"{'DRY RUN: Would delete' if dry_run else 'Deleted'} "
        f"compound top container {tc_uri}"
    )
    return True


def _get_unsafe_link_problems(
    linked_records: list[dict], exclude_unpublished: bool
) -> tuple[str, str] | None:
    """Check whether any record linked to a compound top container would lose its link
    if the container were replaced, because the script can't or won't relink it.
    ArchivesSpace deletes every instance still linked to a top container when the
    container is deleted.

    :param list[dict] linked_records: Records linked to the compound top container,
        from `get_records_linked_to_top_container_from_db`.
    :param bool exclude_unpublished: If True, unpublished archival objects
        won't be relinked, so they count as a problem.
    :return: None if every linked record can be relinked, otherwise a tuple of
        (reason, details) for the skipped-containers report.
    """
    problems: list[tuple[str, str, list[str]]] = [
        (
            "Linked to resource or accession records, which this script doesn't relink",
            "Resources/accessions",
            [r["uri"] for r in linked_records if r["record_type"] != "archival_object"],
        ),
        (
            # The API returns 409 "Can't update an object that has been suppressed".
            "Linked to suppressed archival objects, which ArchivesSpace doesn't "
            "allow to be updated",
            "Suppressed",
            [
                r["uri"]
                for r in linked_records
                if r["record_type"] == "archival_object" and r["suppressed"]
            ],
        ),
    ]
    if exclude_unpublished:
        problems.append(
            (
                "Linked to unpublished archival objects, which --exclude_unpublished "
                "leaves out",
                "Unpublished",
                [
                    r["uri"]
                    for r in linked_records
                    if r["record_type"] == "archival_object" and not r["publish"]
                ],
            )
        )
    found = [(reason, label, uris) for reason, label, uris in problems if uris]
    if not found:
        return None
    return (
        "; ".join(reason for reason, _, _ in found),
        "; ".join(f"{label}: {', '.join(uris)}" for _, label, uris in found),
    )


def _skip_compound_tc(compound_tc: dict, reason: str, details: str = "") -> dict:
    """Log that a compound top container is being left in place for manual review,
    and return a row for the skipped-containers report.

    :param dict compound_tc: The compound top container being skipped.
    :param str reason: Why it was skipped.
    :param str details: Optional details, e.g. the records involved.
    :return: A report row dict.
    """
    uri = compound_tc.get("uri", "")
    logger.warning(
        f"Skipping compound top container {uri}: {reason}"
        f"{f' ({details})' if details else ''}. Manual review required."
    )
    return {
        "Top Container URI": uri,
        "Indicator": compound_tc.get("indicator", ""),
        "Reason": reason,
        "Details": details,
    }


def _cleanup_compound_tc(
    aspace_client: ASnakeClient,
    repo_id: int,
    compound_tc: dict,
    existing_indicators: set[str],
    tcs_by_indicator: dict[str, list[dict]],
    db_config: dict,
    dry_run: bool,
    exclude_unpublished: bool = False,
) -> dict | None:
    """Replace one compound top container with individual top containers:
    reuse or create one container per indicator, relink the archival objects,
    then delete the compound container.

    Every check that doesn't need a write is done before anything is changed, so that
    a problem leaves the compound container and its links as they were. The compound
    container is only deleted if every archival object was relinked.

    A compound container is skipped if it's linked to a record that can't be relinked:
    a suppressed archival object, a resource or accession, or (if exclude_unpublished
    is True) an unpublished archival object.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param int repo_id: Target ASpace repository ID.
    :param dict compound_tc: The top container with a compound indicator.
    :param set[str] existing_indicators: Indicators already used in the resource.
        Updated in place as containers are created.
    :param dict[str, list[dict]] tcs_by_indicator: Top containers by indicator.
        Updated in place as containers are created.
    :param dict db_config: DB connection settings.
    :param bool dry_run: If True, log all intended changes without making API writes.
    :param bool exclude_unpublished: If True, skip compound containers linked to
        any unpublished archival object. If False (the default), relink those
        archival objects too.
    :return: None if the compound container was replaced, otherwise a report row
        (see `_skip_compound_tc`) explaining why it was left in place.
    """
    compound_uri = compound_tc.get("uri", "")
    compound_indicator = compound_tc.get("indicator", "")

    try:
        individual_indicators = _parse_compound_indicator(compound_indicator)
    except ValueError as err:
        return _skip_compound_tc(
            compound_tc, "Cannot safely parse compound indicator", str(err)
        )
    if not individual_indicators:
        return _skip_compound_tc(
            compound_tc, "Compound indicator has no individual indicators"
        )
    logger.info(
        f"Parsed compound indicator for {compound_uri}: "
        f"'{compound_indicator}' -> {individual_indicators}"
    )

    # An indicator that already has more than one container can't be reused safely.
    ambiguous_indicators = {
        indicator: [tc.get("uri", "") for tc in tcs_by_indicator[indicator]]
        for indicator in individual_indicators
        if len(tcs_by_indicator.get(indicator, [])) > 1
    }
    if ambiguous_indicators:
        return _skip_compound_tc(
            compound_tc,
            "More than one existing top container has an indicator from this "
            "compound indicator",
            "; ".join(
                f"'{indicator}': {', '.join(uris)}"
                for indicator, uris in ambiguous_indicators.items()
            ),
        )

    # There is no good way to retrieve all AOs linked to a TC via the API,
    # so we use a database query instead. It returns every linked record,
    # whatever its status, so that nothing is unlinked without a check.
    linked_records = get_records_linked_to_top_container_from_db(
        db_config, get_top_container_id(compound_uri)
    )
    link_problems = _get_unsafe_link_problems(linked_records, exclude_unpublished)
    if link_problems:
        reason, details = link_problems
        return _skip_compound_tc(compound_tc, reason, details)
    ao_refs = [
        record["uri"]
        for record in linked_records
        if record["record_type"] == "archival_object"
    ]

    # URIs of the reused or new individual top containers,
    # in the order of the indicators.
    individual_uris: list[str] = []
    created_uris: list[str] = []
    for indicator in individual_indicators:
        if indicator in existing_indicators:
            existing_uri = tcs_by_indicator[indicator][0].get("uri", "")
            individual_uris.append(existing_uri)
            logger.info(
                f"Top container with indicator '{indicator}' already exists at "
                f"{existing_uri}. It will be reused."
            )
            continue
        # Otherwise, build a new top container for the indicator,
        # with the same type and container profile as the compound TC,
        # then post it to ArchivesSpace.
        new_body = _build_new_top_container(compound_tc, indicator)
        new_uri = _create_top_container(aspace_client, repo_id, new_body, dry_run)
        if not new_uri:
            # Containers already created for this compound container are left
            # in place, unlinked: report them so they can be reviewed.
            return _skip_compound_tc(
                compound_tc,
                f"Could not create a top container for indicator '{indicator}'",
                (
                    f"Created but not linked: {', '.join(created_uris)}"
                    if created_uris
                    else ""
                ),
            )
        individual_uris.append(new_uri)
        created_uris.append(new_uri)
        existing_indicators.add(indicator)
        tcs_by_indicator.setdefault(indicator, []).append(
            {"uri": new_uri, "indicator": indicator}
        )

    failed_refs = _relink_archival_objects(
        aspace_client, compound_uri, individual_uris, ao_refs, dry_run
    )
    if failed_refs:
        # Deleting the compound container now would delete these AOs' instances.
        return _skip_compound_tc(
            compound_tc,
            "Could not relink some archival objects, so the compound container "
            "was not deleted",
            ", ".join(failed_refs),
        )

    if not _delete_top_container(aspace_client, compound_uri, dry_run):
        return _skip_compound_tc(
            compound_tc,
            "All archival objects were relinked, but the compound container "
            "could not be deleted",
        )
    return None


def _print_summary(summary: dict, dry_run: bool) -> None:
    """Add summary info to the log and print a friendly message to the console.

    :param dict summary: Dict containing summary info for the run.
    :param bool dry_run: If True, print a dry run report.
    """
    title = "DRY RUN SUMMARY" if dry_run else "SUMMARY"
    lines = [f"{'*' * 5} {title} {'*' * 5}"]
    lines.extend(f"{label}: {count}" for label, count in summary.items())
    lines.append(f"{'*' * len(lines[0])}")
    for line in lines:
        print(line)
        logger.info(line)


def _cleanup_compound_indicators(
    aspace_client: ASnakeClient,
    repo_id: int,
    resource_id: int,
    db_config: dict,
    dry_run: bool,
    exclude_unpublished: bool = False,
) -> list[dict]:
    """Cleanup compound box indicators for the given resource.

    :param ASnakeClient aspace_client: An authenticated ASnakeClient instance.
    :param int repo_id: Target ASpace repository ID.
    :param int resource_id: ASpace resource ID for the target collection.
    :param dict db_config: DB connection settings.
    :param bool dry_run: If True, log all intended changes without making API writes.
    :param bool exclude_unpublished: If True, compound containers linked to
        unpublished archival objects are skipped. If False (the default), they're
        replaced, and those archival objects relinked.
    :return: Report rows for compound containers that were left in place
        for manual review (see `_skip_compound_tc`).
    """
    if dry_run:
        logger.info("DRY RUN--NO UPDATES WILL BE MADE")

    resource_uri = f"/repositories/{repo_id}/resources/{resource_id}"
    logger.info(f"Processing resource at {resource_uri}")

    all_tcs, existing_indicators, tcs_by_indicator = _get_all_top_containers(
        aspace_client, resource_uri, resource_id, db_config
    )

    compound_tcs = [
        tc
        for tc in all_tcs
        if tc.get("type", "") == "box"  # only concerned with boxes for now
        and _is_compound_indicator(tc.get("indicator", ""))
    ]
    logger.info(
        f"Found {len(compound_tcs)} top container{'s' if len(compound_tcs) > 1 else ''} "
        f"with compound indicators at {resource_uri}"
    )

    skipped_rows: list[dict] = []
    for compound_tc in compound_tcs:
        skipped_row = _cleanup_compound_tc(
            aspace_client,
            repo_id,
            compound_tc,
            existing_indicators,
            tcs_by_indicator,
            db_config,
            dry_run,
            exclude_unpublished,
        )
        if skipped_row:
            skipped_rows.append(skipped_row)

    _print_summary(
        {
            "Compound containers found": len(compound_tcs),
            (
                "Compound containers that would be replaced"
                if dry_run
                else "Compound containers replaced"
            ): len(compound_tcs)
            - len(skipped_rows),
            "Compound containers skipped for manual review": len(skipped_rows),
        },
        dry_run,
    )
    if skipped_rows:
        report_path = write_dicts_to_csv(SKIPPED_REPORT_FILENAME, skipped_rows)
        print(f"Skipped compound containers written to {report_path}")
    return skipped_rows


def main() -> None:
    """Within a given ArchivesSpace resource (i.e. collection),
    cleanup top containers that have a compound box indicator,
    meaning the indicator contains either a comma-separated list or a hyphenated numeric range.

    Summary of steps provided by LSC:
        1. Get all top containers for a given resource (i.e. collection).
        2. Find containers with compound indicators.
        3. Split each compound indicator into individual values.
        4. For each value, reuse a matching existing container if found,
            or create a new one with copied metadata.
        5. For each archival object linked to the compound container,
            add new instances linked to each single-box container.
        6. Remove archival object links to the original compound container.
        7. Delete the original compound container.

    A compound container that can't be replaced safely is left in place, with its
    links, and listed in skipped_compound_containers.csv for manual review.
    """
    args = _get_args()
    start_run(script_name=Path(__file__).stem, args=args)

    aspace_client = ASnakeClient(config_file=args.config_file)
    db_config = aspace_client.config.get("database")
    if not db_config:
        raise ValueError("DB connection settings are required.")

    _cleanup_compound_indicators(
        aspace_client=aspace_client,
        repo_id=args.repo_id,
        resource_id=args.resource_id,
        db_config=db_config,
        dry_run=args.dry_run,
        exclude_unpublished=args.exclude_unpublished,
    )


if __name__ == "__main__":
    main()
