import type { QueryClient } from '@tanstack/react-query';

import { compareRuns } from '@/features/diagnostics/api';
import { type CompareRun, MAX_COMPARED_RUNS } from '@/features/diagnostics/compareState';
import type { CompareOut, SetDetailOut } from '@/features/diagnostics/types';

const COMPLETE_STALE_MS = 10 * 60_000;
// Match the default backend partial-catalog TTL.
const INCOMPLETE_STALE_MS = 45_000;

export interface ComparisonGroup {
  id: string;
  title: string;
  runs: CompareRun[];
  plots: Set<string>;
  details: SetDetailOut[];
  incomplete: boolean;
}

export const allSetsQueryKey = (run: CompareRun) =>
  ['diagnostics', 'compare-all-sets', run] as const;
export const comparisonGroupsQueryKey = (runs: CompareRun[]) =>
  ['diagnostics', 'comparison-groups', runs] as const;

export const comparisonStaleTime = (data?: CompareOut) =>
  isIncomplete(data) ? INCOMPLETE_STALE_MS : COMPLETE_STALE_MS;

export const comparisonGroupsStaleTime = (groups?: ComparisonGroup[]) =>
  groups?.some((group) => group.incomplete) ? INCOMPLETE_STALE_MS : COMPLETE_STALE_MS;

export const comparisonGroupId = (runs: CompareRun[]) =>
  JSON.stringify(runs.map((run) => [run.url, run.label]).sort());

/**
 * Partition selections by a shared plot intersection, not tool metadata.
 *
 * Sends one compare request per run (every set in detail), not one per run
 * per set.
 */
export const loadComparisonGroups = async (
  client: QueryClient,
  runs: CompareRun[],
): Promise<ComparisonGroup[]> => {
  const catalogs = await Promise.all(
    runs.map(async (run) => {
      const allSetsKey = allSetsQueryKey(run);
      const read = (set: string | null, allSets = false) =>
        client.fetchQuery({
          queryKey: allSets ? allSetsKey : ['diagnostics', 'compare', [run], set],
          queryFn: () => compareRuns([run], set, allSets),
          staleTime: (query) => comparisonStaleTime(query.state.data),
          retry: false,
        });
      const summary = await read(null, true);
      const summaryAt = client.getQueryState(allSetsKey)?.dataUpdatedAt;
      let incomplete = isIncomplete(summary);
      // Seed a per-set entry the compare view reads, unless a newer response
      // is already there, so opening a set after grouping does not ask again.
      const seed = (set: string | null, detail: SetDetailOut) => {
        const key = ['diagnostics', 'compare', [run], set];
        const existing = client.getQueryState(key)?.dataUpdatedAt ?? 0;
        if (existing >= (summaryAt ?? 0) && client.getQueryData(key)) return;
        client.setQueryData(
          key,
          { ...summary, set: detail, details: undefined },
          {
            updatedAt: summaryAt,
          },
        );
      };
      let details: SetDetailOut[];
      if (summary.details) {
        details = summary.details;
        details.forEach((detail) => seed(detail.name, detail));
        // The view asks for the default set as `null` on a link without one.
        if (summary.set) seed(null, summary.set);
      } else {
        // A backend that predates allSets omits details; read each set, and
        // keep those separately fetched responses as they are.
        const perSet = await Promise.all(
          summary.sets.map((set) => (set.name === summary.set?.name ? summary : read(set.name))),
        );
        incomplete ||= perSet.some(isIncomplete);
        details = perSet.flatMap((detail) => (detail.set ? [detail.set] : []));
      }
      const plots = new Set(
        summary.runs.some((item) => item.error)
          ? []
          : details.flatMap((detail) =>
              detail.groups.flatMap((group) =>
                group.plots.map((plot) => JSON.stringify([detail.name, plot.key])),
              ),
            ),
      );
      const tool = summary.runs[0]?.tool;
      const title =
        tool === 'mpas_analysis'
          ? 'MPAS-Analysis'
          : tool === 'e3sm_diags'
            ? `E3SM Diags${run.url.includes('model_vs_model') ? ' · Model vs. Model' : run.url.includes('model_vs_obs') ? ' · Model vs. Observations' : ''}`
            : 'Diagnostic sets';

      return {
        run,
        plots,
        title,
        details,
        incomplete,
      };
    }),
  );
  const groups: ComparisonGroup[] = [];
  for (const catalog of catalogs) {
    const group = groups.find(
      (item) =>
        item.runs.length < MAX_COMPARED_RUNS &&
        [...item.plots].some((key) => catalog.plots.has(key)),
    );
    if (group) {
      group.runs.push(catalog.run);
      group.plots = new Set([...group.plots].filter((key) => catalog.plots.has(key)));
      group.id = comparisonGroupId(group.runs);
      group.incomplete ||= catalog.incomplete;
      if (group.title !== catalog.title) group.title = 'Compatible diagnostic sets';
    } else {
      groups.push({
        id: comparisonGroupId([catalog.run]),
        title: catalog.title,
        runs: [catalog.run],
        plots: catalog.plots,
        details: catalog.details,
        incomplete: catalog.incomplete,
      });
    }
  }

  return groups;
};

const isIncomplete = (data?: CompareOut) =>
  data?.runs.some((run) => Boolean(run.error) || run.partial) ?? false;
