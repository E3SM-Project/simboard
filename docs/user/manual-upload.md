# Upload a Performance Archive

Check **Cases** and [ingestion coverage](ingestion-coverage.md) before uploading
an archive that SimBoard might already have collected.

1. Sign in with GitHub and open **Upload**.
2. Under **Machine**, select the machine that produced the archive. Enter the
   **HPC Username** if you want to supply it as provenance.
3. Under **Performance Archive**, select a `.tar.gz`, `.tgz`, or `.zip` file no
   larger than 50 MB. Package either a case directory containing one or more
   execution directories, or one execution directory (`<execution_id>/...`)
   directly. See **Archive Layout** on the upload page for the required files.
4. Choose **Upload archive**. After a successful upload, follow the case or
   execution links in the results.

## If validation fails

If any execution directory is incomplete or invalid, SimBoard rejects the
entire archive without ingesting any executions. Check the reported issues for
each execution, fix the missing files or layout, then repackage and upload the
corrected archive.
