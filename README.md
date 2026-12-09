# archivesspace-toolkit
An environment for local development and testing of tools to update UCLA's ArchivesSpace records.

## Local Setup
To support both AMD and ARM architectures, we need to build the main ArchivesSpace container image locally. **Do this only when decided by team, so all developers have the same version.**

To do this, first clone the ArchivesSpace repo: https://github.com/archivesspace/archivesspace/. Navigate to the main `archivesspace` directory and build the image, tagging it as `archivesspace-local`:

`docker build . -t archivesspace-local`

Then, navigate back to this repo's main directory (`archivesspace-toolkit`).

### Dev container

This project comes with a basic dev container definition, in `.devcontainer/devcontainer.json`. It's known to work with VS Code,
and may work with other IDEs like PyCharm.  For VS Code, it also installs the Python, Black (formatter), and Flake8 (linter)
extensions.

The project's directory is available within the container at `/home/aspace/app`.

### Rebuilding the dev container

VS Code builds its own container from the base image. This container may not always get rebuilt when the base image is rebuilt
(e.g., if packages are changed via `requirements.txt`).

If needed, rebuild the dev container by:
1. Close VS Code and wait several seconds for the dev container to shut down (check via `docker ps`).
2. Delete the dev container.
   1. `docker images | grep vsc-archivesspace-toolkit` # vsc-archivesspace-toolkit-LONG_HEX_STRING-uid
   2. `docker image rm -f vsc-archivesspace-toolkit-LONG_HEX_STRING-uid`
3. Start VS Code as usual.

The system takes 30-60 seconds to start up.  The database should be available quickly, but ArchivesSpace is not fully up until
you see the below message in the `as_aspace` container logs:
```
Welcome to ArchivesSpace!
You can now point your browser to http://localhost:8080
```

The staff interface will be available at http://localhost:8080, and the public interface will be at http://localhost:8081. Log in with username and password `admin`,
or your own credentials if using a copy of the production database (see Loading data, below).

## Running code

Running code from a VS Code terminal within the dev container should just work, e.g.: `python some_script.py` (whatever the specific program is).

Otherwise, run a program via docker compose.  From the project directory:

```
# Start the system
$ docker compose up -d

# Open a shell in the container
$ docker compose exec python bash

# Open a Python shell in the container
$ docker compose exec python python
```

### Log and output files

Scripts write logs to `logs/` and other files to `output/`, relative to the directory they're run from. In the toolkit's containers, that's `/home/aspace/app`, so:
- In the dev container, or via `docker compose exec`, the folders are `python/logs/` and `python/output/` in your copy of this repository, since `./python` is mounted at `/home/aspace/app`.
- On the support server, via `run_aspace_script.sh`, the folders are `~/aspace-data/logs/` and `~/aspace-data/output/` (or under `$ASPACE_DATA_DIR`, if set). The wrapper script mounts these into the container. See [Running scripts on the support server](#running-scripts-on-the-support-server-ucla-only).

The scripts which update ArchivesSpace data for a single collection (`add_alma_barcodes_to_archivesspace.py`, `cleanup_compound_indicators_aspace.py`, `merge_duplicate_containers_aspace.py`, `migrate_alma_barcodes_and_metadata_to_archivesspace.py`, and `migrate_alma_metadata_to_archivesspace.py`) name each run's log file and output folder after the script, the ArchivesSpace resource ID, and the time the run started:

```
logs/merge_duplicate_containers_aspace_resource_1415_20261023_093000.log
output/merge_duplicate_containers_aspace_resource_1415_20261023_093000/
```

- The first line of the log records the command line and every parameter the script used, including defaults.
- The output folder is only created if the run writes a file, so it won't exist for runs which only produce a log.
- Cache files used by `--use_cache` (`alma_data_{holdings_id}.json`, and `aspace_data_{resource_id}_with_unpublished.json` or, with `--exclude_unpublished`, `aspace_data_{resource_id}.json`) are kept in `output/cache/` instead, so later runs can reuse them.

Other scripts write output files directly in `output/`.

## Running tests

Several scripts have tests.  To run tests:
```
$ docker compose exec python python -m unittest
```

## Loading Data

1. Retrieve the latest production database dump, named `ucla.sql.gz`, from [Box](https://ucla.app.box.com/folder/279154148440) (ask a teammate if you need access).  Move the file to your `archivesspace-toolkit` project directory.
2. Start your local system, if not already up: `docker compose up -d`, and wait for the application to be ready.
3. Run the following to load the data.  Since database storage is persisted via volume on the host, this will use about 2.7 GB of local storage on your computer.  This will take several minutes, depending on computer:
```
gunzip -dc ucla.sql.gz | docker compose exec -T db mysql -D ucla -u root -p123456

# This unzips the database dump to STDOUT, pipes it to mysql running on the db service, loading the data
# into the ucla database. The mysql user must be root; password 123456 and the MYSQL_DATABASE name
# come from .docker-compose_db.env.
```
4. Ignore the warning: `mysql: [Warning] Using a password on the command line interface can be insecure.`
5. Quick verification of data load: 
```
docker compose exec db mysql -D ucla -u as -pas123 -e 'select count(*) from repository;'
+----------+
| count(*) |
+----------+
|        3 |
+----------+
```
6. This process is repeatable: the import drops existing tables (official ones, at least), so all official content is replaced by this import. (Tables you may have created manually will remain, along with their contents.)
7. If you do want to start fresh:
  * Stop the system with `docker compose down`
  * Remove the database storage: `docker volume rm archivesspace-toolkit_db`
  * Start the system as usual

### Resetting Admin Password

After a database refresh from production, the initial local `admin/admin` account/password will no longer work.

To set the admin password to be the same as the production password for your own user, run this after changing `YOUR_ASPACE_USERNAME` to the appropriate value:
```
docker compose exec db mysql -D ucla -u as -pas123 \
-e 'update auth_db as t1, (select * from auth_db where username = "YOUR_ASPACE_USERNAME") as t2 set t1.pwhash = t2.pwhash where t1.username = "admin";'
```

## API configuration files

There is a default ArchivesSnake configuration file in `python/.archivessnake.yml`.  This supports access from the running `python` container to the running `archivesspace` container, using default (and non-secret) credentials. One secret value in this file is omitted from the repository: the `alma_api_key` for the Alma API. This is required to run the barcoding script, so contact a teammate if you need this value.

For other configurations, copy `python/.archivessnake.yml` to `python/.archivessnake_secret_DEV.yml` or `python/.archivessnake_secret_TEST.yml`, and edit the `baseurl`, `username`, `password`, `database.password` and `alma_config.alma_api_key` fields as appropriate.  These files must be in the `python` directory to be available within the container.

These are excluded from the repository, so contact a teammate if you need specific credentials.

Config files used with `run_aspace_script.sh` (see [Running scripts on the support server](#running-scripts-on-the-support-server-ucla-only)) also need a `db_tunnel` section, which tells that script how to reach the hosted database for the same environment. For production:
```
db_tunnel:
  database_server: aspace-hosting-production-db-shared-p1.lyrtech.org
  bastion_server: aspace-hosting-production-bastion.lyrtech.org
  bastion_user: ucla-kohler
  bastion_key_file: ~/.ssh/id_aspace_ssh
```

For test:
```
db_tunnel:
  database_server: aspace-hosting-production-db-shared-s1.lyrtech.org # s1 instead of p1
  bastion_server: aspace-hosting-production-bastion.lyrtech.org # same as production
  bastion_user: ucladev-kohler
  bastion_key_file: ~/.ssh/id_aspace_ssh_TEST
```

## Updating Barcodes
### General process

Adding barcodes from Alma to ArchivesSpace requires collaboration between DIIT and the Library Special Collections team. Links to the tables mentioned below are availabe in this confluence page: https://uclalibrary.atlassian.net/wiki/x/QQCnIw

The process is as follows:
1. LSC identifies collections to be barcoded and updates the "Airtable list of archival collections" table with Alma and ArchivesSpace identifiers.
2. For each collection, DIIT tests the barcoding script using a local copy of the ArchivesSpace database, or using the test environment without updating ArchivesSpace (i.e. using the `--dry_run` flag). This is to determine which configuration profile to use, if a new profile is needed, or if the data needs to be cleaned up before running the script in the test environment.
3. After the script runs successfully in the local environment, DIIT runs the script in the test environment to update the ArchivesSpace records.
4. If the script matches more than 80% of the items from each source, DIIT runs the script in the production environment.
5. If any items are unmatched in the production environment, or if the test environment did not meet the 80% threshold, DIIT creates a Jira ticket in the LSC project for future cleanup.
6. DIIT fills out the "Completed barcode transfer form" (linked in the confluence page), which updates the "Airtable list of status of the collections run" table. This is done even if the script did not run in the production environment.

### Using the barcoding script
To add barcodes from Alma to ArchivesSpace, use the script `python/add_alma_barcodes_to_archivesspace.py`. 

The script takes the following required arguments:
- `--bib_id`: The Alma bib ID for the collection
- `--holdings_id`: The Alma holdings ID for the collection
- `--resource_id`: The ArchivesSpace resource ID for the collection
- `--profile`: The configuration profile to use to match Alma items to ArchivesSpace top containers. Three profiles are currently available: `indicator_only_matching.py`, `indicator_type_matching.py`, and `series_description_matching.py`.
- `--config_file`: A YAML file containing configuration information used by the script, as described in the "API configuration files" section above.

The script also takes the following optional arguments:
- `--use_db`: If set, the script will get ArchivesSpace top container information from the database instead of the API. This is useful when the API times out. It only matters with `--exclude_unpublished`: otherwise the database is always used (see [Unpublished and suppressed records](#unpublished-and-suppressed-records)).
- `--exclude_unpublished`: If set, top containers linked only to unpublished or suppressed records are left out. By default they are included.
- `--dry_run`: If set, the script will not make any changes to ArchivesSpace.
- `--print_output`: If set, the script will print the output to the console in addition to writing it to the log file.
- `--use_cache`: If set, the script will use cached Alma and ArchivesSpace data instead of making API calls. This is useful for speeding up the script when testing.

### Example usage

With all containers running, run the script from the main project directory:
```bash
docker compose exec python python add_alma_barcodes_to_archivesspace.py \
    --bib_id 123456789 \
    --holdings_id 987654321 \
    --resource_id 1234 \
    --profile config.indicator_type_matching \
    --config_file .archivessnake_secret_DEV.yml \
    --dry_run \
    --use_cache \
    --print_output
``` 

### Configuration Profiles
Each profile uses a different method to match Alma items to ArchivesSpace top containers. In all cases, the script uses the description field in Alma and the indicator field in ArchivesSpace to generate "keys" that are matched between the two systems.

The profiles are as follows:
- `indicator_type_matching.py`: Matches ArchivesSpace indicator and type to the description field in Alma.
  - Alma descriptions that work with this profile are formatted like "box.001", "folder.002", etc. The script parses the description into a "type" and "indicator" (before and after the period, respectively) and matches these to the corresponding fields of the ArchivesSpace top container.
  - Normalization is applied to the Alma indicator to remove leading zeroes and trailing " RESTRICTED" text.
  - e.g. Alma description "box.001 RESTRICTED" will match ASpace top container with indicator "1" and type "box".
- `indicator_only_matching.py`: Matches ArchivesSpace indicator to the second part of the description field in Alma.
  - As with indicator_type_matching.py, Alma descriptions that work with this profile are formatted like "box.001". The script matches the second part of the description to the ArchivesSpace top container indicator.
  - Normalization is applied to the Alma indicator to remove leading zeroes and trailing " RESTRICTED" text.
  - e.g. Alma description "box.001 RESTRICTED" will match ASpace top container with indicator "1", regardless of type.
- `series_description_matching.py`: Parses ArchivesSpace indicator into "series" and "indicator", and matches both to the description field in Alma.
  - Alma descriptions that work with this profile are formatted like "ser.P box.0011". The script parses the description into a series and indicator value.
  - ArchivesSpace indicators are different from the other profiles, as they are formatted like "123XYZ" or "XYZ-123". The script parses the indicator into a series and indicator (alphabetic and numerical, respectively), which are matched against the corresponding Alma data.
  - Normalization is applied to the Alma indicator to uppercase the series, remove leading zeroes, and remove trailing " RESTRICTED" text.
  - e.g. Alma description "ser.P box.0011 RESTRICTED" will match ASpace top container with indicator "11P" or "P-11".

### Determining the correct profile

When barcoding a new collection, it is useful to first look at sample records in Alma and ArchivesSpace. If Alma descriptions are formatted like "box.001", then `indicator_type_matching.py` is a good place to start. If after a test run you find that there are a lot of records with matching indicators but different types (e.g. Alma has "box.001" through "box.100", while ArchivesSpace has folders 1-100 and no boxes in this range), then `indicator_only_matching.py` is likely the correct profile.

If Alma descriptions are formatted like "ser.P box.0011" and ArchivesSpace indicators are formatted like "123XYZ" or "XYZ-123", then `series_description_matching.py` is likely the correct profile.

When determining which profile to use for a new collection, it easiest and safest to run the script locally using a copy of the ArchivesSpace database, with or without the `--dry_run` flag.

We have only barcoded a few collections so far, so the profiles may need to be adjusted as we encounter new data.

### Evaluating the script output

After running the script, you will see several output files (see [Log and output files](#log-and-output-files)):
- `logs/add_alma_barcodes_to_archivesspace_resource_{resource_id}_{timestamp}.log`: The main log file.
- `output/add_alma_barcodes_to_archivesspace_resource_{resource_id}_{timestamp}/unhandled_add_alma_barcodes_to_archivesspace.json`: A JSON file containing Alma items that were not matched to ArchivesSpace top containers.
- `output/cache/aspace_data_{resource_id}_with_unpublished.json` (or `aspace_data_{resource_id}.json` with `--exclude_unpublished`): A JSON file containing the ArchivesSpace top container data for the resource. This file is used as a data source for the script if the `--use_cache` flag is set.
- `output/cache/alma_data_{holdings_id}.json`: A JSON file containing the Alma item data for the collection. This file is used as a data source for the script if the `--use_cache` flag is set.

The first two of these files are important for evaluating the script output. The log file ends with a summary statement describing the total number of Alma and ArchivesSpace records processed, the number of matches and non-matches, and the number of items with duplicate keys. If more than 80% of the items from each source are matched, the configuration profile is likely correct and the data is clean enough to run the script in the production environment.

The unhandled items file contains five types of potential issues:
- `unmatched_alma_items`: Alma items that were not matched to ArchivesSpace top containers. 
- `unmatched_aspace_containers`: ArchivesSpace top containers that were not matched to Alma items. 
- `top_containers_with_barcode`: ArchivesSpace top containers that already had a barcode before running the script.
- `items_with_duplicate_keys`: Alma items that have the same key as another item in the collection. For example, "box.001" and "box.1" would be considered duplicates when using the `indicator_type_matching.py` profile. 
- `top_containers_with_duplicate_keys`: ArchivesSpace top containers that have the same key as another top container in the collection. For example, "11P" and "P-11" would be considered duplicates when using the `series_description_matching.py` profile.

### Updating barcodes in hosted ArchivesSpace (Test and Production)

UCLA has two hosted ArchivesSpace instances: test (https://uclalsc-test.lyrasistechnology.org/) and production (https://uclalsc-staff.lyrasistechnology.org/). 

To use the script to update barcodes in the test or production ArchivesSpace instances, run it from the support server, `p-u-asrunner01.library.ucla.edu`, using the toolkit's Docker image, with the appropriate configuration file: `.archivessnake_secret_TEST.yml` for test and `.archivessnake_secret_PROD.yml` for production. As with the local setup, logs and reports are written to `logs/` and `output/`, relative to the container's working directory.
Ask a teammate if you need help accessing the support server. 

Alternatively, you can run the script against the test instance from your local machine by setting up a tunneled connection. See the "Connecting to remote instances (UCLA only)" section below for more information. You will need to create a new API configuration file (copy of `.archivessnake.yml`), with an updated `baseurl` of `https://uclalsc-test.lyrasistechnology.org:9000/api` and other credentials as appropriate - ask a teammate if you need these.

### Getting counts of containers by resource ID

The Airtable data provided by LSC can be extended with counts of the containers related to each `Rec ID` using `get_container_counts.py`, in order to get a sense of which collections are largest, and thus which to prioritize for the barcoding process.

The script accepts two arguments:
1. `--file_name`: path to the CSV export of LSC's Airtable data
2. `--config_file`: path to the YAML configuration file, which includes database credentials for the target ArchivesSpace instance

With a `bash` session open in the `python` container, run `python get_container_counts.py --file_name {{PATH_TO_LSC_DATA}} --config_file {{PATH_TO_CONFIG_YAML}}`.

### Undoing barcoding

The `add_alma_barcodes_to_archivesspace.py` script includes a utility which can remove barcodes that have been applied to a collection in ArchivesSpace. The utility uses a log file from a previous barcoding process to target only those containers which had barcodes applied to them. Alternatively, the utility can delete barcodes from *all* of a resource's containers; this should of course be used sparingly and with caution.

To "undo" barcodes recorded in a log file, use the following CLI flags as additional arguments for a typical command, as described above under *Example Usage*:

1. `--undo_barcoding`: activates the utility
2. `--use_log` {LOG_PATH}: provides the path to the relevant log file (e.g. `logs/add_alma_barcodes_to_archivesspace_resource_{resource_id}_{timestamp}.log`), which should include event messages in the format "Added barcode to top container {TOP_CONTAINER_REF}"

With `--use_log`, every container listed in the log is included, published or not, whatever `--exclude_unpublished` is set to.

Note that `--use_log` cannot be used without `--undo_barcoding`. However, if `--undo_barcoding` is used without `--use_log`, the utility will prompt twice for confirmation before deleting all barcodes related to the provided `resource_id`.

The utility also accepts the `--dry_run` flag, for mock usage before running it live.

## Migrating Alma Metadata to ArchivesSpace
### General process
This script migrates additional metadata from Alma item records to the corresponding ArchivesSpace Top Container records for a given collection. It is intended to be run after barcodes have been successfully transferred using add_alma_barcodes_to_archivesspace.py, and uses the same matching profiles and authentication setup.

For each matched Alma item / ASpace Top Container pair, the script updates:

- ILS Holding ID and ILS Item ID, carried over from the Alma item record
- Container Profile, derived from the VolEquiv value in Alma Internal Note 1
- Internal Note, appended with a timestamped record of the migration. ArchivesSpace limits this field to 255 characters; if appending would exceed that, the oldest notes from previous migrations (lines starting with "Metadata updated") are removed as needed. Other content is never removed: if the note still wouldn't fit, the Internal Note is left unchanged and a warning is logged, and the container's other fields are still updated.
- Location (SRLF items only), updated to the corresponding ASpace Location record based on the Alma location name

Location updates are conditional: only items at specified SRLF locations (srar2/SLF-S PERF, srbi2/SLF-S BIOMEDSC, sryr2/SLF-S YRLSC, sryr7/SLF-S UAR) will have their ASpace location updated. All other metadata fields are updated unconditionally for every matched container.

### Using the migration script
To migrate metadata from Alma to ArchivesSpace, use the script `migrate_alma_metadata_to_archivesspace.py`.
The script takes the following required arguments:

- `--bib_id`: The Alma bib MMS ID for the collection
- `--holdings_id`: The Alma holdings ID for the collection
- `--resource_id`: The ArchivesSpace resource ID for the collection
- `--profile`: The configuration profile to use to match Alma items to ArchivesSpace top containers (same profiles as the barcoding script; see Configuration Profiles)
- `--config_file`: A YAML file containing configuration information, as described in the "API configuration files" section above. **Database settings are required**, even without `--use_db` (see [Database requirement](#database-requirement)).

The script also takes the following optional arguments:

- `--repo_id`: The ASpace repository ID (default: 2)
- `--use_db`: If set, the script will get the list of ArchivesSpace top containers from the database instead of the API. Recommended for large collections where the API may time out. This only affects how containers are retrieved, and only with `--exclude_unpublished`: otherwise the database is always used (see [Unpublished and suppressed records](#unpublished-and-suppressed-records)). The database is always used to check for false duplicates.
- `--exclude_unpublished`: If set, top containers linked only to unpublished or suppressed records are left out. By default they are included.
- `--dry_run`: If set, the script will not make any changes to ArchivesSpace. Log output will be in a more human-readable format for easier review.
- `--print_output`: If set, the script will print log output to the console in addition to writing it to the log file.
- `--use_cache`: If set, the script will use cached Alma and ASpace data from a previous run instead of making API calls.

#### Example usage
With all containers running, run the script from the main project directory:

```
docker compose exec python python migrate_alma_metadata_to_archivesspace.py \
    --bib_id 9969119863606533 \
    --holdings_id 22531983170006533 \
    --resource_id 1415 \
    --profile config.indicator_type_matching \
    --config_file .archivessnake_secret_DEV.yml \
    --dry_run \
    --print_output
```

### Configuration profiles
This script uses the same matching profiles as the barcoding script. See [Configuration Profiles](#configuration-profiles) and [Determining the correct profile](#determining-the-correct-profile) above.

### Evaluating the script output
After running the script, you will see the following output files (see [Log and output files](#log-and-output-files)):

- `logs/migrate_alma_metadata_to_archivesspace_resource_{resource_id}_{timestamp}.log`: The main log file, ending with a summary of totals, matches, and skipped items.
- `output/migrate_alma_metadata_to_archivesspace_resource_{resource_id}_{timestamp}/unhandled_migrate_alma_metadata_to_archivesspace.json`: A JSON file containing any unmatched or duplicate items. Contains the same categories as the barcoding script's unhandled output, except `top_containers_with_barcode` (not applicable here).

The log summary also includes counts of containers skipped for location update (non-SRLF items) and container profile update (missing or unrecognized VolEquiv).

The unhandled data file also includes:
- `false_duplicate_containers`: top containers excluded from matching as "false duplicates" (see [False duplicate top containers](#false-duplicate-top-containers)).
- `tcs_with_barcode_mismatch`: matched top containers that already have a barcode different from the matched Alma item's. These are not updated, since the mismatch suggests a bad match.

This script does not write barcodes: a matched container's existing barcode (or lack of one) is left unchanged. To add barcodes and migrate metadata together, see [Adding barcodes and migrating metadata in one step](#adding-barcodes-and-migrating-metadata-in-one-step).

### Running the migration script against hosted ArchivesSpace (Test and Production)
The process is the same as for the barcoding script. See [Updating barcodes in hosted ArchivesSpace (Test and Production)](#updating-barcodes-in-hosted-archivesspace-test-and-production) above.

## Adding barcodes and migrating metadata in one step

`migrate_alma_barcodes_and_metadata_to_archivesspace.py` does the work of `add_alma_barcodes_to_archivesspace.py` and `migrate_alma_metadata_to_archivesspace.py` in a single pass: Alma and ASpace data are fetched and matched once, and each matched top container is updated once. It takes the same arguments as the migration script (see [Using the migration script](#using-the-migration-script)), and likewise requires database settings (see [Database requirement](#database-requirement)). The two original scripts can still be run separately.

For each matched top container:
- If it has no barcode, the Alma barcode is added, and metadata is migrated.
- If it already has the same barcode as the Alma item, metadata is migrated.
- If it already has a different barcode, it is skipped and listed under `tcs_with_barcode_mismatch` in the unhandled data file.

Output is `logs/migrate_alma_barcodes_and_metadata_to_archivesspace_resource_{resource_id}_{timestamp}.log` and `unhandled_migrate_alma_barcodes_and_metadata_to_archivesspace.json`, in that run's output folder (see [Log and output files](#log-and-output-files)). Barcodes added by a live run can be removed with `add_alma_barcodes_to_archivesspace.py --undo_barcoding --use_log {LOG_PATH}`; this does not undo the metadata changes.

# Finding duplicate indicators
 
`find_duplicate_indicators.py` reports top containers which share the same indicator and type as another top container in the same collection (for example, two containers which are both "Box 1"). The script only reads data: it does not make any changes to ArchivesSpace.
 
Indicator and type are compared exactly as stored in ArchivesSpace, with no normalization, so indicators "1" and "01" are not treated as duplicates of each other.
 
### Using the duplicate indicator script
 
The script takes the following required argument:
- `--config_file`: A YAML file containing configuration information, as described in the "API configuration files" section above. **Database settings are required**, even without `--use_db` (see [Database requirement](#database-requirement)).
The script also takes the following optional arguments:
- `--collection_id`: The ArchivesSpace resource ID of a single collection to check. If not set, all collections are checked. This cannot be combined with `--start_collection_id` or `--end_collection_id`.
- `--start_collection_id`: If set, only collections with a resource ID greater than or equal to this value are checked.
- `--end_collection_id`: If set, only collections with a resource ID less than or equal to this value are checked.
- `--use_db`: If set, the script will get the list of top containers for each collection from the database instead of the API. Recommended for large collections where the API may time out; see [Using the database for large collections](#using-the-database-for-large-collections).
The script only checks collections in repository 2.
 
Example usage from the support server (see [Running scripts on the support server](#running-scripts-on-the-support-server-ucla-only)):
```bash
./run_aspace_script.sh find_duplicate_indicators.py \
    --config_file secrets/.archivessnake_secret_PROD.yml \
    --collection_id 1234 \
    --use_db
```

### Duplicate indicator output
 
The script outputs a CSV report (`duplicate_indicators_{collections}.csv`) with information on duplicate indicators and a log (`logs/find_duplicate_indicators_{timestamp}.log`) file with detailed information about the script's run.

The report has one row for each top container in a group of duplicates, including false duplicates, with these columns:
- `collection`: The title of the collection.
- `indicator` and `type`: The values shared by the containers in the group.
- `container_uri`: The ArchivesSpace URI of the top container, e.g. `/repositories/2/top_containers/123`.
- `locations`: The names of the container's locations, separated by semicolons.
- `false_duplicate`: "Yes" if the container is a false duplicate, otherwise empty (see [False duplicate top containers](#false-duplicate-top-containers)).
- `note`: For a false duplicate, the reason it was identified as one.
- `real_containers_in_group`: The number of containers in the group which are not false duplicates. If this is 1 or 0, the group contains no real duplicates.
- `tc_link`: A link to the top container, built from the `baseurl` in the configuration file.


## Unpublished and suppressed records

By default, these scripts include top containers and archival objects whether they are published or not, and whether they are suppressed or not:
- `reconcile_containers_bibs.py`
- `add_alma_barcodes_to_archivesspace.py`, `migrate_alma_metadata_to_archivesspace.py`, and `migrate_alma_barcodes_and_metadata_to_archivesspace.py`
- `cleanup_compound_indicators_aspace.py`
- `merge_duplicate_containers_aspace.py`

Each takes an `--exclude_unpublished` flag, which leaves out top containers linked only to unpublished or suppressed archival objects, and those archival objects. (`cleanup_compound_indicators_aspace.py` instead leaves compound boxes linked to unpublished archival objects in place: see [Compound boxes that are left in place](#compound-boxes-that-are-left-in-place).) Other scripts, such as `find_duplicate_indicators.py` and `get_container_counts.py`, still only count containers linked to at least one published, unsuppressed archival object.

What including them changes, for each script:
- `reconcile_containers_bibs.py` matches boxes holding only unpublished material to their Alma items, instead of reporting the items as missing. Its ASpace report has a `Linked to Published Record` column (`Yes` / `No`), taken from ArchivesSpace's own calculation, which also counts a record as unpublished if a series or collection above it is.
- The Alma migration scripts can match and update boxes holding only unpublished material, and work on unpublished collections. Placeholder boxes for backlog or accession material can now be matched too, if no other box has the same indicator (see [False duplicate top containers](#false-duplicate-top-containers)).
- `merge_duplicate_containers_aspace.py` merges boxes holding only unpublished material, and counts unpublished and suppressed archival objects when choosing which box to keep.
- `cleanup_compound_indicators_aspace.py` relinks unpublished archival objects to the new boxes. It never deletes a compound box that is still linked to anything it can't relink; see below.

The ArchivesSpace API can't list top containers in the unpublished part of a collection: `/repositories/:repo_id/resources/:id/top_containers` returns nothing for an unpublished or suppressed resource, and nothing linked only to unpublished or suppressed archival objects or their descendants. So the database is always used to list containers unless `--exclude_unpublished` is set, and the migration scripts' `--use_db` only matters with that flag.

The database only finds containers linked to a collection's archival objects, not containers linked directly to the collection record, which the API does find. `reconcile_containers_bibs.py`, `merge_duplicate_containers_aspace.py` and `cleanup_compound_indicators_aspace.py` always use the database, so they never include those containers. The Alma migration scripts only include them when run with `--exclude_unpublished` and without `--use_db`.

### What counts as unpublished

ArchivesSpace treats an archival object as unpublished if it, or any series or collection above it, is unpublished or suppressed. This only matters with `--exclude_unpublished`: by default, nothing is left out.

With `--exclude_unpublished`, the Alma migration scripts use ArchivesSpace's own calculation (each top container's `is_linked_to_published_record`). `reconcile_containers_bibs.py`, `merge_duplicate_containers_aspace.py` and `cleanup_compound_indicators_aspace.py` check only each record's own Publish and Suppressed settings. So with that flag, those three still include a published archival object in an unpublished series or collection, and the boxes linked to it. `find_duplicate_indicators.py` and `get_container_counts.py` work the same way when run with `--use_db`.

### Compound boxes that are left in place

ArchivesSpace deletes every instance still linked to a top container when the container is deleted, and won't let the API update a suppressed record. So `cleanup_compound_indicators_aspace.py` checks each compound box before changing anything, and leaves it in place, with all its links, if it is linked to:
- a suppressed archival object;
- a resource or accession record (it only relinks archival objects);
- an unpublished archival object, when run with `--exclude_unpublished`;

or if any of its indicators already belongs to more than one box. It also leaves the box in place if a new box can't be created, or any archival object can't be relinked. Each skipped box is listed in `skipped_compound_containers.csv`, in the run's output folder, with the reason and the records involved. Boxes created before a failure are listed there too, since they are left unlinked.

When it relinks an archival object, only the instance linked to the compound box is replaced, by one instance per new box. Its other instances, and the instance's folder-level fields (e.g. "Folder 3"), are kept.

## False duplicate top containers

A "false duplicate" is a top container that shares an indicator (e.g. "Box 1") with a real container, but is a placeholder for backlog or accession material. A top container is treated as one if the title of a **directly linked archival object** (usually a File) or of **that archival object's immediate parent** (usually a Series) contains either of these words:

- `backlog`, as a whole word in any capitalization ("Backlog material" matches; "backlogged" does not).
- `accession`, as a whole word in any capitalization, anywhere in the title. "Accession LSC-2021-005" and "papers from accession 12" match; "deaccessioned", "Accessions", and "accessioning" do not.

Grandparents and higher ancestors, and linked accession records, are not checked. The terms are defined in `FALSE_DUPLICATE_TERMS` in `utils/aspace_utils.py`. Only containers that share a matching key with another container are checked. The reason given in logs and reports names the record and title that matched, e.g. `Parent AO title contains 'accession': Accession LSC-2021-005`.

- `find_duplicate_indicators.py` includes false duplicates in its CSV, with `false_duplicate`, `note`, and `real_containers_in_group` columns.
- `migrate_alma_metadata_to_archivesspace.py` and `migrate_alma_barcodes_and_metadata_to_archivesspace.py` exclude them before matching, so they don't block their real counterpart from matching, and never receive Alma data.
- `merge_duplicate_containers_aspace.py` never merges them; remaining real duplicates in the group are merged if there are at least two.

Linked archival objects and their parents are always checked in the database, published or not (placeholders are usually unpublished). The API has no endpoint for the archival objects linked to a top container, and a top container's `series` field lists only top-level series, so there is no API-only option.

### Database requirement

Because of the false duplicate check, these scripts require database connection settings (the `database` section of the config file, see [API configuration files](#api-configuration-files)), and stop with an error if they are missing:
- `find_duplicate_indicators.py`
- `merge_duplicate_containers_aspace.py`
- `migrate_alma_metadata_to_archivesspace.py`
- `migrate_alma_barcodes_and_metadata_to_archivesspace.py`

`--use_db`, where available, still only controls how the list of top containers is retrieved.

`add_alma_barcodes_to_archivesspace.py` also needs database settings, unless run with `--exclude_unpublished` and without `--use_db`: see [Unpublished and suppressed records](#unpublished-and-suppressed-records). `cleanup_compound_indicators_aspace.py` and `reconcile_containers_bibs.py` always need them.

When running against hosted ArchivesSpace, a database tunnel must be open; see [Accessing hosted databases](#accessing-hosted-databases-ucla-only). `run_aspace_script.sh` opens one automatically.

## Updating External IDs for ArchivesSpace Resources
The script `update_aspace_external_ids.py` is used to update the External ID field for ArchivesSpace resources in bulk. The script removes any existing Archivists Toolkit external IDs (values with source "Archivists Toolkit Database::RESOURCE") and adds new MMS ID (Alma bib ID) and OCLC identifiers based on an input CSV file. 

The script takes the following required arguments:
- `--config_file`: A YAML file containing configuration information, as described in the "API configuration files" section above
- `--input_csv`: A CSV file containing mappings between ArchivesSpace resource IDs and new external IDs. The CSV file should have the following columns: `Name`, `ASpace URI`, `MMS ID`, `OCLC ID`.

The script also takes the following optional arguments:
- `--dry_run`: If set, the script will not make any changes to ArchivesSpace.
- `--print_output`: If set, the script will print summary info to the console in addition to writing it to the log file.

The script produces a log file in `logs/` and up to three output files in `output/`:
- `output/changes_update_aspace_external_ids.csv`: A CSV file containing the changes made to ArchivesSpace resources, including the resource ID, old external IDs, and new external IDs.
- `output/no_updates_needed_update_aspace_external_ids.csv`: A CSV file containing resources that already had the correct external IDs and did not need to be updated.
- `output/errors_update_aspace_external_ids.csv`: A CSV file containing any errors encountered during the update process, including resources that could not be found or updated.

## Rebuilding Solr Index

TBD - all I know for now is this is a long-running process (14 hours so far....)

## Using APIs

All API access is handled by the main application service, `archivesspace`, on port 8089.  This can be reached from the python container.
`curl` example, for now:
```
# Open bash session on python container
docker compose exec python bash

# Authenticate
curl -s -F password="admin" "http://archivesspace:8089/users/admin/login"

# Use the session key for all other API requests
curl -H "X-ArchivesSpace-Session: your_session_key" "http://archivesspace:8089/repositories"
```

## Connecting to remote instances (UCLA only)

It's possible to access data "live" in the hosted test instance, from the development environment. This requires extra
setup, because the APIs are IP-restricted and must be accessed via HTTPS/TLS.  General notes are in our [internal documentation](https://uclalibrary.atlassian.net/wiki/x/1gOWGg).  For this specific application:

1. Add `127.0.0.1       uclalsc-test.lyrasistechnology.org` to your local `/etc/hosts`
2. Create a tunnel from local machine through our jump server. Local port is arbitrary, I've used `9000`:

   `ssh -NT -L 0.0.0.0:9000:uclalsc-test.lyrasistechnology.org:443 jump`
3. Connect from local machine, or from within Docker, using `https://uclalsc-test.lyrasistechnology.org:9000/api` and appropriate credentials.

## Accessing hosted databases (UCLA only)

When running against hosted systems (UCLA's test and production ArchivesSpace instances), some APIs can time out (for example, getting top containers for a resource, where some of our resources have thousands of containers). An alternative is to read data from the database, manipulate it as needed, then call APIs as usual to update data.

The hosted databases are IP-restricted, and must be accessed via tunneled connections.  To set up the connections, run one of the following on the support server we use, `p-u-exlsupport01.library.ucla.edu`:
```
# Connect to TEST database
ssh -i ~/.ssh/id_aspace_ssh_TEST -NT -L \
3306:aspace-hosting-production-db-shared-s1.lyrtech.org:3306 \
ucladev-kohler@aspace-hosting-production-bastion.lyrtech.org

# Connect to PROD database
ssh -i ~/.ssh/id_aspace_ssh -NT -L \
3306:aspace-hosting-production-db-shared-p1.lyrtech.org:3306 \
ucla-kohler@aspace-hosting-production-bastion.lyrtech.org
```
This tunnel runs in the foreground, so you'll need to open a second connection to run programs which need it.

## Running scripts on the support server (UCLA only)

For running scripts against hosted Test/Production ArchivesSpace outside of local development, a stand-alone image is published to Docker Hub as `uclalibrary/archivesspace-toolkit`. This is intended for use on the support server, `p-u-asrunner01.library.ucla.edu`, which is already on the allowed IP list for the hosted systems and doesn't require the tunnel setup described above.

### Setup

1. Pull the image: `docker pull uclalibrary/archivesspace-toolkit:latest`
2. Copy `docker-compose_scripts.yml` and `run_aspace_script.sh` onto the server, in the same directory, and make sure the script is executable (`chmod +x run_aspace_script.sh`).
3. By default, config, log, and output files are read from and written to subdirectories under `~/aspace-data` (i.e. within your own home directory on the server). Place your `.archivessnake_secret_*.yml` file(s) (see [API configuration files](#api-configuration-files) above) in `~/aspace-data/secrets/`.

### Usage

Always invoke scripts through the wrapper script, not `docker compose` directly.  The wrapper script sets up the environment and mounts the appropriate directories for config, log, and output files.

```
./run_aspace_script.sh <script_name.py> [script args...]
```

For example:

```
./run_aspace_script.sh migrate_alma_metadata_to_archivesspace.py \
    --bib_id 9969119863606533 \
    --holdings_id 22531983170006533 \
    --resource_id 1415 \
    --profile config.indicator_type_matching \
    --config_file secrets/.archivessnake_secret_PROD.yml \
    --dry_run --print_output
```

Be sure to separate argument values with spaces, not equal signs, when using the wrapper script. For example, use `--config_file secrets/.archivessnake_secret_PROD.yml` rather than `--config_file=secrets/.archivessnake_secret_PROD.yml`.

Note two differences from running locally via the dev container:
- Do not include `python` before the script name - the wrapper adds this automatically.
- `--config_file` needs a `secrets/` prefix, since config files are mounted into a `secrets/` subdirectory rather than the working directory root.

Log and output files (see [Evaluating the script output](#evaluating-the-script-output) above) appear in `~/aspace-data/logs/` and `~/aspace-data/output/` in real time as the script runs. Use `tail -f ~/aspace-data/logs/*.log` from a second terminal to monitor a run in progress. The script prints the names of its log file and output folder when it starts.

### Caveats

- The wrapper script assumes it's being run on `p-u-asrunner01`. Directories default to `~/aspace-data`, i.e. within the invoking user's home directory. Running the wrapper script anywhere else (a laptop, another server) will create an `aspace-data` directory in that machine's home directory instead. To override the location, set `ASPACE_DATA_DIR` before running: `export ASPACE_DATA_DIR=/path/you/want`.
- `docker-compose_scripts.yml` is intended for running scripts with `run_aspace_script.sh` only, not for running `docker compose` commands directly. The compose file relies on environment variables (`ASPACE_UID`, `ASPACE_GID`, `ASPACE_DATA_DIR`) that `run_aspace_script.sh` sets automatically. Running `docker compose` directly without those set will produce warnings about unset variables and cause the container to run as `root` rather than your own user.
