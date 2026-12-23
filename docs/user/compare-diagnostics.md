# Compare Diagnostics

Compare E3SM Diags or MPAS-Analysis plots side by side, for example a historical
run against a pre-industrial control or one case at two periods. The viewer
follows the comparison conventions of [IICE](https://github.com/E3SM-Project/IICE).
To compare execution metadata instead, [use the Cases catalog](index.md#find-and-compare-executions).

## Quickstart

1. Open **Diagnostics** in the top menu and choose **Browse SimBoard**.
2. Search for a case and select a diagnostic set. Add another set from the same
   tool and analysis type, either from the same case or from another case.
3. Review **Selected sets**, then choose **Compare**. SimBoard checks for plots
   shared by the selected sets before opening the viewer.
4. Pick a plot in the viewer. Use **Copy link** to share the current view.

## From case pages

A case with E3SM Diags output shows a **Quick Look** under its Case Metadata:
annual-mean maps of precipitation, surface air temperature, cloud forcing, and
sea level pressure, followed by the CMIP6 comparison figures where the set has
them. The plots come from one set, named under the heading: a
model-vs-observations set if the case has one, otherwise a model-vs-model set.
**All diagnostics** jumps to the case's full list.

On a case page, find the **Diagnostics** card and choose **Add** on a set. Sets
are grouped by time range. Filter by **Tool** or **Analysis** to find compatible
sets. The counts reflect the other active filter; unavailable options are
disabled. MPAS-Analysis sets are grouped by climatology years if available,
otherwise by time-series years.

Selections stay in the comparison tray as you browse other cases. Choose
**Expand** to review or remove sets, then **Compare**. If you selected sets from
different tools or analysis types, choose a compatible group. Resource links
still open the original archives; **View in Diagnostics**, when available,
expands the matching section on the case page.

![A case's diagnostic sets, with two sets in the comparison tray](images/diagnostics-case-runs.png)

## From the Diagnostics workspace

**Browse SimBoard** shows cases with discovered sets. Use **Load more cases**
to continue searching. A general zppy output directory is not a selectable set.

**Add by URL** accepts public E3SM Diags `.../viewer/` pages and MPAS-Analysis
output directories hosted on `portal.nersc.gov` or `web.lcrc.anl.gov`. You can
supply labels or open examples shipped with IICE. For an older MPAS-Analysis set
whose address lacks a case name, use a label starting with `!` followed by the
case name, for example `!ECwISC30to60E2r1.CRYO1850.N2dependent yrs 1-10`.

Use **Selected sets** to edit or remove sets, or **View Case** to open a linked
case. The workspace and case-page tray share selections. Workspace state survives
refreshes, but an explicit shared URL takes precedence over local selections.

## The comparison

![Two sets compared, each with its reference beneath](images/diagnostics-compare.png)

| Control | What it does |
| --- | --- |
| Diagnostic category | Switches between shared diagnostic categories, or **Ocean** and **Sea ice** for MPAS-Analysis. |
| Variable list | Shows variables and what they are compared against. Type to filter or use the arrow keys to step through them. |
| Season, Region | Filters plots that support these options. MPAS-Analysis regions include depths and transects. |
| Panel | For E3SM Diags, shows **Test**, **Reference**, or **Difference**. Difference means each model minus its own reference, not one selected simulation minus another. Published color scales stay unchanged. |
| Copy link | Copies a URL with the selected sets and plot settings. Long links are intentional. |

To change the comparison, select **Edit sets**, then **Apply changes** to keep
your edits or **Cancel** to keep the original selection.

## Troubleshooting

- **No shared plots:** Compare sets from the same tool and analysis type. The
  viewer only offers plots published by every selected set.
- **Missing or unreadable set:** Retry discovery or the comparison check. Failed
  checks preserve your selections. Use **Open** to check the original output.
- **Looking for plots the viewer doesn’t show:** Use **Open** for E3SM Diags
  tables, Taylor diagrams, CMIP6 summaries, or tropical subseasonal plots.
- **No diagnostics link on a case:** See [Configure zppy Diagnostics for
  SimBoard](diagnostics.md) for publishing and linkage checks.
