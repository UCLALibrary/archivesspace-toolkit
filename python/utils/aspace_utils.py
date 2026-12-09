"""
Utility functions and helpers for working with ArchivesSpace.

This module provides utilities for interacting with ArchivesSpace
that can be reused across multiple scripts in the toolkit.
"""

import csv
import re

from asnake.client import ASnakeClient
from MySQLdb import connect
from MySQLdb.cursors import DictCursor
from requests import Response
from utils.aspace_models import Resource
from utils.generic_utils import read_from_cache, write_json_output

# Added to queries that join `archival_object ao` when unpublished and suppressed
# archival objects should be left out. Only the AO's own flags are checked, not
# its ancestors' or the resource's. Fixed text, so safe to put into a query.
PUBLISHED_AO_FILTER = "and ao.publish = 1 and ao.suppressed = 0"


def get_container_refs_from_api(
    aspace_client: ASnakeClient, repo_id: int, resource_id: int
) -> set[str]:
    """Returns a de-duped set of _ref_ top container URIs for the given resource_id,
    obtained via API call.
    This API call can fail via timeout in hosted environments, when
    more than a few thousand containers are associated with the resource.

    The endpoint only returns containers in the published part of the collection:
    nothing for an unpublished or suppressed resource, and nothing linked only to
    unpublished or suppressed archival objects or their descendants. There is no
    option to include them; use `get_container_refs_from_db` for that.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param int repo_id: ASpace repository ID from which to retrieve containers.
    :param int resource_id: ASpace resource ID for target collection.
    :return: A set of container refs.
    """
    url = f"/repositories/{repo_id}/resources/{resource_id}/top_containers"
    container_refs = aspace_client.get(url).json()
    # Extract the ref URIs and de-dup.
    return set(tc["ref"] for tc in container_refs)


def get_container_refs_from_db(
    db_settings: dict, resource_id: int, *, include_unpublished: bool = False
) -> set[str]:
    """Returns a de-duped set of _ref_ top container URIs for the given resource_id,
    obtained via database query.
    This is intended as an alternative for resources with more than a few thousand
    containers, as the API call may time out.

    Only containers linked to the resource's archival objects are found, not any
    linked directly to the resource record.

    :param dict db_settings: A dict with DB connection details.
    :param int resource_id: ASpace resource ID for target collection.
    :param bool include_unpublished: If True, include containers linked only to
        unpublished or suppressed archival objects. If False (the default), only
        containers linked to at least one published, unsuppressed archival object
        are returned.
    :return: A set of container refs.
    """
    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    query = f"""
        select distinct
            concat('/repositories/', r.repo_id, '/top_containers/', tc.id) as container_uri
        from resource r
        inner join archival_object ao on r.id = ao.root_record_id
        inner join instance i on ao.id = i.archival_object_id
        inner join sub_container sc on i.id = sc.instance_id
        inner join top_container_link_rlshp tclr on sc.id = tclr.sub_container_id
        inner join top_container tc on tclr.top_container_id = tc.id
        where r.id = %s
        {"" if include_unpublished else PUBLISHED_AO_FILTER}
        order by container_uri
    """
    # Parameterized query requires tuple of values
    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (resource_id,))
    container_refs = set(row["container_uri"] for row in cursor.fetchall())
    cursor.close()
    mysql_client.close()
    return container_refs


def get_ao_uris_by_external_id_source_from_db(
    db_settings: dict, repo_id: int, source_prefix: str
) -> list[str]:
    """Returns the URIs of archival objects in a repository that have at least one
    External ID whose source starts with source_prefix, obtained via database query.
    This is intended as an alternative to paging through every archival object in
    a repository via the API, which is slow for large repositories.

    Matching uses SQL LIKE, which is case-insensitive under MySQL's default
    collations, so results may include sources that differ only in case. Callers
    should re-check each record's sources before changing anything.

    :param dict db_settings: A dict with DB connection details.
    :param int repo_id: ASpace repository ID to search.
    :param str source_prefix: Leading text of the External ID source to match.
    :return: A list of archival object URIs, ordered by ID.
    """

    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    query = """
        select distinct
            ao.id,
            concat('/repositories/', ao.repo_id, '/archival_objects/', ao.id) as ao_uri
        from external_id ei
        inner join archival_object ao on ei.archival_object_id = ao.id
        where ao.repo_id = %s
        and ei.source like %s
        order by ao.id
    """
    # Parameterized query requires tuple of values
    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (repo_id, f"{source_prefix}%"))
    ao_uris = [row["ao_uri"] for row in cursor.fetchall()]
    cursor.close()
    mysql_client.close()
    return ao_uris


def get_ao_external_ids_by_source_from_db(
    db_settings: dict, repo_id: int, source_prefix: str
) -> list[dict]:
    """Returns one row per External ID, on archival objects in a repository, whose
    source starts with source_prefix, with enough archival object context for a
    report. Obtained via a single database query, as a fast alternative to
    fetching each archival object via the API.

    Matching uses SQL LIKE, which is case-insensitive under MySQL's default
    collations, so results may include sources that differ only in case. Callers
    should re-check each row's source.
    :param dict db_settings: A dict with DB connection details.
    :param int repo_id: ASpace repository ID to search.
    :param str source_prefix: Leading text of the External ID source to match.
    :return: A list of dicts with keys ao_uri, ao_ref_id, ao_title, level,
        resource_uri, source, removed_value; ordered by archival object ID.
    """
    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    query = """
        select
            concat('/repositories/', ao.repo_id, '/archival_objects/', ao.id) as ao_uri,
            ao.ref_id as ao_ref_id,
            coalesce(ao.title, ao.display_string) as ao_title,
            ev.value as level,
            concat('/repositories/', ao.repo_id, '/resources/', ao.root_record_id)
                as resource_uri,
            ei.source,
            ei.external_id as removed_value
        from external_id ei
        inner join archival_object ao on ei.archival_object_id = ao.id
        left join enumeration_value ev on ao.level_id = ev.id
        where ao.repo_id = %s
        and ei.source like %s
        order by ao.id, ei.id
    """
    # Parameterized query requires tuple of values
    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (repo_id, f"{source_prefix}%"))
    rows = list(cursor.fetchall())
    cursor.close()
    mysql_client.close()
    return rows


def get_ao_refs_for_top_container_from_db(
    db_settings: dict,
    top_container_id: int,
    *,
    include_unpublished: bool = False,
) -> list[str]:
    """Return de-duped archival object refs linked to the given top container ID
    via a database query.

    :param dict db_settings: A dict with DB connection details.
    :param int top_container_id: ASpace top container ID.
    :param bool include_unpublished: If True, include unpublished and suppressed
        archival objects. If False (the default), only published, unsuppressed ones
        are returned.
    :return: A list of archival object refs.
    """
    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    # This adapts the query used in `_get_container_refs_from_db` to return
    # the set of archival object refs linked to the given top container.
    query = f"""
        select distinct
            concat('/repositories/', r.repo_id, '/archival_objects/', ao.id) as ao_uri
        from resource r
        inner join archival_object ao on r.id = ao.root_record_id
        inner join instance i on ao.id = i.archival_object_id
        inner join sub_container sc on i.id = sc.instance_id
        inner join top_container_link_rlshp tclr on sc.id = tclr.sub_container_id
        inner join top_container tc on tclr.top_container_id = tc.id
        where tc.id = %s
        {"" if include_unpublished else PUBLISHED_AO_FILTER}
        order by ao_uri
    """

    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (top_container_id,))
    ao_refs = [row["ao_uri"] for row in cursor.fetchall()]
    cursor.close()
    mysql_client.close()
    return ao_refs


def get_ao_titles_for_top_container_from_db(
    db_settings: dict,
    top_container_id: int,
    *,
    include_unpublished: bool = False,
) -> list[str]:
    """Return de-duped archival object titles linked to the given top container ID
    via a database query.

    :param dict db_settings: A dict with DB connection details.
    :param int top_container_id: ASpace top container ID.
    :param bool include_unpublished: If True, include unpublished and suppressed
        archival objects. If False (the default), only published, unsuppressed ones
        are returned.
    :return: A list of archival object titles.
    """
    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    # Same join structure as `get_ao_refs_for_top_container_from_db`,
    # selecting title instead of building a ref URI.
    query = f"""
        select distinct
            ao.title as ao_title
        from resource r
        inner join archival_object ao on r.id = ao.root_record_id
        inner join instance i on ao.id = i.archival_object_id
        inner join sub_container sc on i.id = sc.instance_id
        inner join top_container_link_rlshp tclr on sc.id = tclr.sub_container_id
        inner join top_container tc on tclr.top_container_id = tc.id
        where tc.id = %s
        {"" if include_unpublished else PUBLISHED_AO_FILTER}
        order by ao_title
    """

    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (top_container_id,))
    ao_titles = [row["ao_title"] or "" for row in cursor.fetchall()]
    cursor.close()
    mysql_client.close()
    return ao_titles


def get_records_linked_to_top_container_from_db(
    db_settings: dict, top_container_id: int
) -> list[dict]:
    """Return every record linked to the given top container through an instance,
    via a database query.

    Unlike `get_ao_refs_for_top_container_from_db`, this does NOT filter on
    publish/suppressed status, and also returns resources and accessions linked
    directly to the container. It's meant for checking what deleting the container
    would affect: ASpace deletes every instance linked to a top container when the
    container is deleted.

    :param dict db_settings: A dict with DB connection details.
    :param int top_container_id: ASpace top container ID.
    :return: A list of dicts with keys `uri`, `record_type` ("archival_object",
        "resource" or "accession"), `publish` and `suppressed`, ordered by record type
        and URI. `publish` and `suppressed` are True or False for archival objects,
        and None for other records.
    """
    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )

    # Each instance belongs to exactly one archival object, resource or accession,
    # so exactly one of the three ID columns is set in each row.
    query = """
        select distinct
            tc.repo_id,
            i.archival_object_id,
            i.resource_id,
            i.accession_id,
            ao.publish,
            ao.suppressed
        from top_container tc
        inner join top_container_link_rlshp tclr on tc.id = tclr.top_container_id
        inner join sub_container sc on tclr.sub_container_id = sc.id
        inner join instance i on sc.instance_id = i.id
        left join archival_object ao on i.archival_object_id = ao.id
        where tc.id = %s
    """

    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, (top_container_id,))
    rows = cursor.fetchall()
    cursor.close()
    mysql_client.close()

    records = []
    for row in rows:
        if row["archival_object_id"] is not None:
            record_type, record_id = "archival_object", row["archival_object_id"]
        elif row["resource_id"] is not None:
            record_type, record_id = "resource", row["resource_id"]
        else:
            record_type, record_id = "accession", row["accession_id"]
        is_ao = record_type == "archival_object"
        records.append(
            {
                # URIs use the plural: archival_objects, resources, accessions.
                "uri": f"/repositories/{row['repo_id']}/{record_type}s/{record_id}",
                "record_type": record_type,
                # Flags are only fetched for archival objects. The publish column
                # allows NULL; count that as unpublished.
                "publish": row["publish"] == 1 if is_ao else None,
                "suppressed": row["suppressed"] == 1 if is_ao else None,
            }
        )
    return sorted(records, key=lambda record: (record["record_type"], record["uri"]))


def get_containers_from_container_refs(
    aspace_client: ASnakeClient,
    container_refs: set[str],
    *,
    include_unpublished: bool = False,
) -> list[dict]:
    """Returns a list of full container dicts for the given refs.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param set[str] container_refs: A set of top container ref URIs.
    :param bool include_unpublished: If False (the default), leave out containers whose
        `is_linked_to_published_record` is false. ASpace works this out from the
        linked records and their ancestors, so it can be false for a container
        linked to a published archival object in an unpublished series or resource.
    :return: A list of container dicts.
    """
    containers = []
    for ref in container_refs:
        tc_json: dict = aspace_client.get(ref).json()
        if not include_unpublished and not tc_json.get("is_linked_to_published_record"):
            # Skip containers that are not linked to a published resource.
            continue
        containers.append(tc_json)
    return containers


def get_resource_by_uri(aspace_client: ASnakeClient, uri: str) -> dict | None:
    """Fetch a full ASpace resource record by its URI (ref), e.g.
    "/repositories/2/resources/123".

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param str uri: The resource's ASpace URI.
    :return: Full resource dict, or None if the URI could not be resolved.
    """
    response = aspace_client.get(uri)
    if response.status_code != 200:
        return None
    return response.json()


def update_external_ids(
    resource: dict,
    ids_to_add: list[tuple[str, str]],
    sources_to_remove: set[str],
) -> list[dict]:
    """Update a resource's repeatable external_ids subrecord in place.

    A resource may legitimately have more than one external_id entry for the
    same source (e.g. more than one MMS ID or OCLC number linked to a single
    collection), so entries are matched on the (source, value) pair, not on
    source alone. For each (source, value) pair in ids_to_add, an entry is
    appended only if that exact pair doesn't already exist.

    Any existing entry whose source is in sources_to_remove is dropped
    entirely. Entries with any other source, and any (source, value) pairs
    already present, are left as-is.

    Mutates resource in place. Returns a list of change records for logging,
    each a dict with keys: source, action ("added" | "removed"), before,
    after, resource_identifier, resource_uri.

    :param dict resource: ASpace resource dict to update.
    :param list[tuple[str, str]] ids_to_add: (source, external_id value) pairs
        to ensure are present. May include more than one pair for the same
        source.
    :param set[str] sources_to_remove: Source values whose entries should be
        removed entirely.
    :return: List of change record dicts describing what was added/removed,
        including the resource identifier and URI for logging.
    """
    external_ids = resource.get("external_ids", [])
    changes: list[dict] = []

    # Drop entries for any source being fully removed (e.g. legacy AT source)
    # before checking what's already present, so a removed source doesn't
    # block re-adding a value under a different source.
    kept_ids = []
    for eid in external_ids:
        if eid.get("source") in sources_to_remove:
            changes.append(
                {
                    "source": eid.get("source"),
                    "action": "removed",
                    "before": eid.get("external_id"),
                    "after": None,
                }
            )
        else:
            kept_ids.append(eid)

    existing_pairs = {(eid.get("source"), eid.get("external_id")) for eid in kept_ids}

    for source, value in ids_to_add:
        if (source, value) in existing_pairs:
            # Already present (e.g. a second CSV row repeating a pair already
            # added by an earlier row this run) - nothing to do.
            continue
        kept_ids.append(
            {
                "jsonmodel_type": "external_id",
                "source": source,
                "external_id": value,
            }
        )
        changes.append(
            {"source": source, "action": "added", "before": None, "after": value}
        )
        existing_pairs.add((source, value))

    resource["external_ids"] = kept_ids

    # Add resource identifier and URI to each change record for logging.
    for change in changes:
        # Use resource title if available, otherwise fallback to URI.
        change["resource_identifier"] = resource.get("title") or resource.get("uri")
        change["resource_uri"] = resource.get("uri")

    return changes


def get_aspace_containers(
    aspace_client: ASnakeClient,
    repo_id: int,
    resource_id: int,
    use_db: bool,
    use_cache: bool,
    *,
    include_unpublished: bool = False,
    logger=None,
) -> list[dict]:
    """Returns full container data for all top containers linked to the given resource,
    using a cache file if available.

    The API can't list containers in the unpublished part of a collection (see
    `get_container_refs_from_api`), so if include_unpublished is True, container refs
    always come from the database, whatever use_db is.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param int repo_id: ASpace repository ID.
    :param int resource_id: ASpace resource ID for target collection.
    :param bool use_db: If True, get container refs from DB instead of API.
    :param bool use_cache: If True, read from cache file if available.
    :param bool include_unpublished: If True, include containers linked only to
        unpublished or suppressed records. If False (the default), only include
        containers linked to a published record. Each setting has its own cache file.
    :param logger: Optional logger.
    :return: A list of container dicts.
    :raises ValueError: If the database is needed but has no settings in the config.
    """
    containers = None
    # A cache from one setting must never be read for the other. Published-only
    # data keeps the name it had before include_unpublished existed.
    if include_unpublished:
        aspace_cache_file = f"aspace_data_{resource_id}_with_unpublished.json"
    else:
        aspace_cache_file = f"aspace_data_{resource_id}.json"
    if use_cache:
        containers = read_from_cache(aspace_cache_file)
    if not containers:
        if use_db or include_unpublished:
            if include_unpublished and not use_db and logger:
                logger.info(
                    "Getting top containers from the database, since the API "
                    "can't include unpublished or suppressed records"
                )
            db_settings = aspace_client.config.get("database")
            if not db_settings:
                raise ValueError(
                    "Database connection settings (`database` in the config file) "
                    "are required to get top containers from the database."
                )
            container_refs = get_container_refs_from_db(
                db_settings, resource_id, include_unpublished=include_unpublished
            )
        else:
            container_refs = get_container_refs_from_api(
                aspace_client, repo_id, resource_id
            )
        containers = get_containers_from_container_refs(
            aspace_client, container_refs, include_unpublished=include_unpublished
        )
        write_json_output(containers, aspace_cache_file, write_cache=True)
    return containers


# "FALSE DUPLICATE" TOP CONTAINERS
#
# A false duplicate is a top container that shares a key (e.g. "Box 1") with a real
# container, but is really a placeholder linked to backlog or accession material.
# False duplicates should be reported, but never merged or given migrated Alma data.
#
# A container is a false duplicate if the title of a directly linked archival object
# (usually a File), or of that AO's immediate parent (usually a Series), contains
# one of these terms as a whole word, in any capitalization.

FALSE_DUPLICATE_TERMS: dict[str, re.Pattern] = {
    "backlog": re.compile(r"\bbacklog\b", re.IGNORECASE),
    # Matches "Accession", "accession", "ACCESSION" anywhere in a title, but not
    # "deaccession", "accessions", "accessioned", "accessioning", etc.
    "accession": re.compile(r"\baccession\b", re.IGNORECASE),
}


def get_false_duplicate_reason(linked_titles: list[tuple[str, str]]) -> str | None:
    """Returns the reason a top container is a false duplicate, based on the titles
    of its linked AOs and their parents, or None if it is not a false duplicate.

    :param list[tuple[str, str]] linked_titles: (source, title) pairs, where source
        describes where the title came from (e.g. "Linked AO", "Parent AO").
    :return: Reason string naming the source, term, and matched title, or None.
    """
    for term, pattern in FALSE_DUPLICATE_TERMS.items():
        for source, title in linked_titles:
            if title and pattern.search(title):
                return f"{source} title contains '{term}': {title}"
    return None


def get_linked_titles_for_top_containers_from_db(
    db_settings: dict, top_container_ids: list[int]
) -> dict[int, list[tuple[str, str]]]:
    """Returns titles of the archival objects directly linked to the given top
    containers, and of each of those AOs' immediate parents, via a single database query.

    Unlike other queries in this module, this does NOT filter on publish/suppressed
    status: placeholder AOs for backlog and accession material are usually unpublished,
    and must still be detected.

    :param dict db_settings: A dict with DB connection details.
    :param list[int] top_container_ids: ASpace top container IDs.
    :return: Dict mapping top container ID to a list of (source, title) pairs,
        where source is "Linked AO" or "Parent AO". Every requested ID is present,
        possibly with an empty list.
    """
    titles: dict[int, list[tuple[str, str]]] = {
        tc_id: [] for tc_id in top_container_ids
    }
    if not top_container_ids:
        return titles

    mysql_client = connect(
        host=db_settings.get("host"),
        database=db_settings.get("database"),
        user=db_settings.get("user"),
        password=db_settings.get("password"),
    )
    # One placeholder per ID, for a safe parameterized IN clause.
    placeholders = ", ".join(["%s"] * len(top_container_ids))
    query = f"""
        select distinct tclr.top_container_id as tc_id,
            'Linked AO' as source, ao.title as title
        from top_container_link_rlshp tclr
        inner join sub_container sc on tclr.sub_container_id = sc.id
        inner join instance i on sc.instance_id = i.id
        inner join archival_object ao on i.archival_object_id = ao.id
        where tclr.top_container_id in ({placeholders})
        union
        select distinct tclr.top_container_id as tc_id,
            'Parent AO' as source, parent.title as title
        from top_container_link_rlshp tclr
        inner join sub_container sc on tclr.sub_container_id = sc.id
        inner join instance i on sc.instance_id = i.id
        inner join archival_object ao on i.archival_object_id = ao.id
        inner join archival_object parent on ao.parent_id = parent.id
        where tclr.top_container_id in ({placeholders})
        order by tc_id, source, title
    """
    cursor = mysql_client.cursor(DictCursor)
    cursor.execute(query, tuple(top_container_ids) * 2)
    for row in cursor.fetchall():
        titles[int(row["tc_id"])].append((row["source"], row["title"]))
    cursor.close()
    mysql_client.close()
    return titles


def get_top_container_id(top_container_uri: str) -> int:
    """Returns the numeric ID from a top container URI,
    e.g. /repositories/2/top_containers/123 -> 123.

    :param str top_container_uri: Top container URI.
    :return: Top container ID.
    """
    return int(top_container_uri.rstrip("/").split("/")[-1])


def get_required_db_settings(config: dict) -> dict:
    """Returns the database settings from a loaded config file, or raises an error
    if they are missing. For use by scripts that need the database for correct results.

    :param dict config: Loaded YAML config.
    :return: Database settings dict.
    :raises ValueError: If the config has no `database` settings.
    """
    db_settings = config.get("database")
    if not db_settings:
        raise ValueError(
            "Database connection settings (`database` in the config file) are required."
        )
    return db_settings


def find_false_duplicates(
    db_settings: dict, top_containers: list[dict]
) -> dict[str, str]:
    """Checks the given top containers for false duplicate status, using the database.

    The database is required: the API has no endpoint for the archival objects linked
    to a top container (the container's `series` field lists only top-level series).

    :param dict db_settings: A dict with DB connection details.
    :param list[dict] top_containers: Top container dicts (only `uri` is used).
    :return: Dict mapping URI to reason, for false duplicates only.
    """
    tc_uris = {
        get_top_container_id(tc.get("uri", "")): tc.get("uri") for tc in top_containers
    }
    titles_by_id = get_linked_titles_for_top_containers_from_db(
        db_settings, list(tc_uris.keys())
    )
    false_duplicates: dict[str, str] = {}
    for tc_id, titles in titles_by_id.items():
        reason = get_false_duplicate_reason(titles)
        if reason:
            uri = tc_uris.get(tc_id)
            # URI will always be present. Type checker doesn't know this, so add a guard here.
            if uri is None:
                raise ValueError(f"Expected URI for top container ID {tc_id}.")
            false_duplicates[uri] = reason
    return false_duplicates


def _get_uri_from_duplicate_entry(entry: dict | tuple) -> str:
    """Matching profiles report duplicate containers either as full dicts
    or as tuples whose first element is the URI; return the URI either way."""
    # URI will always be present in the entry, whether it's a dict or a tuple.
    if isinstance(entry, dict):
        # URI will always be present in the dict - see matching profiles in `config/`.
        # For consistency, use .get() anyway and add a guard for the type checker.
        uri = entry.get("uri")
        if uri is None:
            raise ValueError("Expected 'uri' key in duplicate entry dict.")
        return uri
    return entry[0]


def exclude_false_duplicates(
    db_settings: dict,
    top_containers: list[dict],
    get_aspace_match_data,
    logger=None,
) -> tuple[list[dict], list[dict]]:
    """Removes false duplicates from a list of top containers before matching.

    Only containers that share a matching key with another container (according to
    the given profile's `get_aspace_match_data`) are checked, which keeps lookups
    to a minimum. A placeholder whose key is unique is not a false duplicate,
    and is left in place.

    :param dict db_settings: A dict with DB connection details.
    :param list[dict] top_containers: Full top container dicts.
    :param get_aspace_match_data: The matching profile's get_aspace_match_data function.
    :param logger: Optional logger.
    :return: Tuple of (containers to use for matching,
        excluded false duplicates as report dicts with uri, type, indicator, reason).
    """
    # Dry pass through the profile, without logging, just to find duplicate keys.
    _, duplicate_entries = get_aspace_match_data(top_containers, None)
    duplicate_uris = {_get_uri_from_duplicate_entry(e) for e in duplicate_entries}
    if not duplicate_uris:
        return top_containers, []

    candidates = [tc for tc in top_containers if tc.get("uri") in duplicate_uris]
    false_duplicates = find_false_duplicates(db_settings, candidates)

    kept = []
    excluded = []
    for tc in top_containers:
        uri = tc.get("uri")
        reason = false_duplicates.get(uri) if uri else None
        if reason:
            if logger:
                logger.info(
                    f"Excluding false duplicate top container {uri} "
                    f"({tc.get('type')} {tc.get('indicator')}): {reason}"
                )
            excluded.append(
                {
                    "uri": uri,
                    "type": tc.get("type"),
                    "indicator": tc.get("indicator"),
                    "reason": reason,
                }
            )
        else:
            kept.append(tc)
    return kept, excluded


# Resources and their MARCXML exports


# Default name of the CSV column holding resource IDs, for
# read_resource_ids_from_csv().
RESOURCE_ID_CSV_COLUMN = "resource_id"


def read_resource_ids_from_csv(
    csv_path: str, column: str = RESOURCE_ID_CSV_COLUMN
) -> list[int]:
    """Read ASpace resource IDs from one column of a CSV file.

    Values must be integer resource IDs (e.g. "1234"), not URIs. Leading and trailing whitespace
    is ignored. Duplicate IDs are returned as-is, in file order.

    :param str csv_path: Path to the CSV file.
    :param str column: Name of the column holding resource IDs.
    :return: List of resource IDs.
    :raises ValueError: If the column is missing, or any value in it is blank or not an integer.
        The message lists every bad row, so they can all be fixed at once.
    """
    with open(csv_path, "r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if column not in (reader.fieldnames or []):
            raise ValueError(
                f"Input CSV has no '{column}' column. "
                f"Found columns: {reader.fieldnames}"
            )

        resource_ids = []
        bad_rows = []
        for row in reader:
            value = row.get(column, "").strip()
            # isascii() also rules out non-ASCII digits, which int() accepts.
            if value.isascii() and value.isdigit():
                resource_ids.append(int(value))
            else:
                # line_num is the file line just read, so it stays accurate
                # when the reader skips blank lines.
                bad_rows.append(f"line {reader.line_num}: {value!r}")

    if bad_rows:
        raise ValueError(
            f"Input CSV has blank or non-integer values in '{column}': "
            + "; ".join(bad_rows)
        )
    return resource_ids


def get_resource_marcxml_response(
    aspace_client: ASnakeClient,
    resource_id: int,
    repo_id: int = 2,
    include_unpublished_marc: bool = False,
) -> Response:
    """Request a resource's MARCXML export from ASpace, and return the raw response.

    Calls ASpace's MARC 21 export endpoint,
    GET /repositories/:repo_id/resources/marc21/:id.xml. Store the response on a
    Resource as marcxml_response; Resource.marcxml and Resource.marcxml_error then
    interpret it.

    include_unpublished_marc is passed as the endpoint's parameter of the same name,
    whose ASpace default is false. It controls unpublished content within the export,
    such as notes and linked agents, not which resources can be exported.

    Network errors (e.g. a dropped connection) are not caught here, since they would
    affect every resource, not just this one.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param int resource_id: The ID of the resource to export.
    :param int repo_id: The ArchivesSpace repository ID. Defaults to 2.
    :param bool include_unpublished_marc: Whether to include unpublished content
        in the export.
    :return: The export endpoint's response, whatever its status.
    """
    return aspace_client.get(
        f"/repositories/{repo_id}/resources/marc21/{resource_id}.xml",
        params={"include_unpublished_marc": str(include_unpublished_marc).lower()},
    )


def get_resource(
    aspace_client: ASnakeClient,
    resource_id: int,
    repo_id: int = 2,
    include_marcxml: bool = False,
    include_unpublished_marc: bool = False,
) -> Resource:
    """Fetch a resource record, and optionally its MARCXML export, as a Resource.

    If the record can't be fetched, the Resource has no data (its found property is
    False) and its MARCXML export isn't requested. Problems are reported through the
    Resource's error property rather than raised, so a batch can carry on; nothing is
    logged here.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param int resource_id: The ID of the resource to fetch.
    :param int repo_id: The ArchivesSpace repository ID. Defaults to 2.
    :param bool include_marcxml: Whether to also fetch the MARCXML export.
    :param bool include_unpublished_marc: Passed to get_resource_marcxml_response().
    :return: A Resource for the given ID.
    """
    resource = Resource(resource_id=resource_id, repo_id=repo_id)
    data = get_resource_by_uri(aspace_client, resource.uri)
    if data is not None:
        resource.data = data
    if include_marcxml and resource.found:
        resource.marcxml_response = get_resource_marcxml_response(
            aspace_client, resource_id, repo_id, include_unpublished_marc
        )
    return resource


def get_resources(
    aspace_client: ASnakeClient,
    resource_ids: list[int],
    repo_id: int = 2,
    include_marcxml: bool = False,
    include_unpublished_marc: bool = False,
) -> list[Resource]:
    """Fetch several resources with get_resource().

    A resource that can't be fetched, or whose export fails or is malformed, gets an
    error in its Resource; the rest of the list is still processed. Calling scripts
    should log or report errors from the results.

    :param ASnakeClient aspace_client: ASnakeClient instance.
    :param list[int] resource_ids: IDs of the resources to fetch.
    :param int repo_id: The ArchivesSpace repository ID. Defaults to 2.
    :param bool include_marcxml: Whether to also fetch each MARCXML export.
    :param bool include_unpublished_marc: Passed to get_resource_marcxml_response().
    :return: One Resource per resource ID, in input order.
    """
    return [
        get_resource(
            aspace_client,
            resource_id,
            repo_id,
            include_marcxml,
            include_unpublished_marc,
        )
        for resource_id in resource_ids
    ]
