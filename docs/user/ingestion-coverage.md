# Ingestion Coverage

SimBoard normally receives E3SM performance metadata through automated ingestion
from supported HPC environments. Use the Cases page to check whether a case is
already available before submitting an archive manually.

## Automated HPC ingestion

SimBoard scans current performance output and historical archives separately.
Schedules and archive date ranges vary by site. Search **Cases** by case name
and machine to check what’s already in the catalog. For scheduler details and
archive date bounds, see [Set Up Ingestion Operations](../operations/setup-ingestion-operations.md).

## E3SM v3 historical data

SimBoard includes a targeted E3SM v3 historical-data ingestion process for
Chrysalis archives. This targeted backfill covers a selected set of simulations,
not every v3 case, and new data may not appear immediately.

## Manual case upload

If automated ingestion hasn’t collected your case, see [Upload a Performance
Archive](manual-upload.md).

## Questions about coverage

For a missing case, a requested archive range, or questions about ingestion
status, contact the SimBoard administrator: [Tom Vo](mailto:vo13@llnl.gov).
