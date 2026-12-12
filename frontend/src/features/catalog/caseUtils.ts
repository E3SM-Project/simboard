import { format } from 'date-fns';

import { formatCaseHashLabel, knownExecutionValue } from '@/lib/catalog/executionDiscovery';
import type {
  CaseHashConfigurationOut,
  ExecutionListItemOut,
  ExecutionSummaryOut,
  SimulationCoverageOut,
  SimulationDurationOut,
} from '@/types';
import { compareModelDates, getModelDateDuration } from '@/utils/utils';

export { formatCaseHashLabel, formatExecutionDateRange } from '@/lib/catalog/executionDiscovery';

export const CASE_CONFIGURATION_FIELDS = [
  ['compset_alias', 'Compset Alias'],
  ['compset_long_name', 'Compset Long Name'],
  ['grid_alias', 'Grid Alias'],
  ['grid_long_name', 'Grid Long Name'],
  ['source_code_path', 'Source Code Path'],
  ['git_commit_hash', 'Git Commit Hash'],
  ['git_tag', 'Git Tag'],
] as const;

// Anything other than a full 40/64-hex Git hash is treated as abbreviated.
export const isAbbreviatedCommitHash = (value: string) =>
  !/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(value);

export interface CaseHashConfigurationDifference {
  field: string;
  label: string;
  value: string;
  baselineValue: string;
  baselineHash: string;
}

export const getCaseHashConfigurationDifferences = (
  groups: CaseHashConfigurationOut[],
  baselineHash: string | undefined,
) => {
  const differences = new Map<string, CaseHashConfigurationDifference[]>();
  if (baselineHash === undefined) return differences;
  for (const [field, label] of CASE_CONFIGURATION_FIELDS) {
    const valuesByHash = new Map(
      groups.map(({ caseHash, configuration }) => {
        const metadata = configuration[field];
        const values = [metadata?.source, ...(metadata?.differences ?? [])]
          .map((observation) => knownExecutionValue(observation?.value))
          .filter((value): value is string => value != null);
        return [caseHash, [...new Set(values)]];
      }),
    );
    const baselineValues = valuesByHash.get(baselineHash) ?? [];
    if (baselineValues.length === 0) continue;
    for (const [caseHash, values] of valuesByHash) {
      if (
        caseHash === baselineHash ||
        values.length === 0 ||
        (values.length === baselineValues.length &&
          values.every((value) => baselineValues.includes(value)))
      )
        continue;
      const entries = differences.get(caseHash) ?? [];
      entries.push({
        field,
        label,
        value: values.join(' · '),
        baselineValue: baselineValues.join(' · '),
        baselineHash,
      });
      differences.set(caseHash, entries);
    }
  }

  return differences;
};

export const sortCaseHashGroups = <T extends { caseHash: string; executions: unknown[] }>(
  groups: T[],
): T[] =>
  [...groups].sort(
    (left, right) =>
      right.executions.length - left.executions.length ||
      left.caseHash.localeCompare(right.caseHash),
  );

export const formatExecutionDuration = (execution: ExecutionSummaryOut) => {
  if (
    !execution.simulationStartDate ||
    !execution.simulationEndDate ||
    compareModelDates(execution.simulationStartDate, execution.simulationEndDate) > 0
  )
    return '—';
  try {
    return getModelDateDuration(execution.simulationStartDate, execution.simulationEndDate);
  } catch {
    return '—';
  }
};

export const formatSimulationCoverage = (coverage?: SimulationCoverageOut) => {
  const years = coverage?.years;
  const value =
    years == null
      ? 'Unavailable'
      : new Intl.NumberFormat('en', { maximumFractionDigits: 3 }).format(years);

  return `${value}${coverage?.partial ? ' (partial)' : ''}`;
};

export const formatSimulatedDuration = (duration?: SimulationDurationOut) => {
  let value = duration?.days;
  let unit = 'day';
  if (value != null && value >= 7 && (duration?.calendars.length ?? 0) <= 1) {
    if (duration?.years != null && duration.years >= 1) {
      value = duration.years;
      unit = 'year';
    } else if (duration?.months != null && duration.months >= 1) {
      value = duration.months;
      unit = 'month';
    } else {
      value /= 7;
      unit = 'week';
    }
  }
  const formatted =
    value == null
      ? 'Unavailable'
      : new Intl.NumberFormat('en', {
          style: 'unit',
          unit,
          unitDisplay: 'long',
          maximumFractionDigits: 2,
        }).format(value);

  return `${formatted}${duration?.partial ? ' (partial)' : ''}`;
};

export const describeSimulatedDuration = (duration?: SimulationDurationOut) => {
  const details = [
    'Cumulative simulated duration of completed executions. Overlaps and retries count separately; gaps do not count.',
  ];
  if (duration?.partial) {
    details.push(
      `${duration.excludedExecutionCount} execution(s) excluded: unfinished runs, missing or invalid dates, or unsupported calendars.`,
    );
  }
  if (duration?.calendarAssumed) {
    details.push(
      'Calendar unavailable for some executions; uses the stored Gregorian date convention.',
    );
  }
  if ((duration?.calendars.length ?? 0) > 1) {
    details.push(
      'Mixed model calendars; total shown in model days, not equivalent months or years.',
    );
  }

  return details.join(' ');
};

export const getConfigurationBaseline = (groups: CaseHashConfigurationOut[]) =>
  [...groups].sort(
    (left, right) =>
      right.executionIds.length - left.executionIds.length ||
      left.caseHash.localeCompare(right.caseHash),
  )[0];

export const getConfigurationDiffParts = (
  value: string,
  reference: string | null,
): Array<{ text: string; changed: boolean }> => {
  if (value === '') return [];
  if (value === reference) return [{ text: value, changed: false }];
  const tokens = value.split(/([_%./\s-]+)/).filter(Boolean);
  const referenceTokens = (reference ?? '').split(/([_%./\s-]+)/).filter(Boolean);
  // Bound work for unusually large metadata values; keep their text intact.
  if (tokens.length * referenceTokens.length > 100_000) {
    return [{ text: value, changed: true }];
  }
  const lengths = Array.from(
    { length: referenceTokens.length + 1 },
    () => new Uint32Array(tokens.length + 1),
  );
  for (let i = referenceTokens.length - 1; i >= 0; i--) {
    for (let j = tokens.length - 1; j >= 0; j--) {
      lengths[i][j] =
        referenceTokens[i] === tokens[j]
          ? 1 + lengths[i + 1][j + 1]
          : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
    }
  }
  const unchanged = new Set<number>();
  let i = 0;
  let j = 0;
  while (i < referenceTokens.length && j < tokens.length) {
    if (referenceTokens[i] === tokens[j]) {
      unchanged.add(j);
      i++;
      j++;
    } else if (lengths[i + 1][j] >= lengths[i][j + 1]) {
      i++;
    } else {
      j++;
    }
  }
  const parts: Array<{ text: string; changed: boolean }> = [];
  tokens.forEach((text, index) => {
    const changed = !unchanged.has(index);
    const previous = parts.at(-1);
    if (previous?.changed === changed) previous.text += text;
    else parts.push({ text, changed });
  });
  // A deletion has no new token to mark. Highlight the remaining value instead.
  if (parts.every((part) => !part.changed)) return [{ text: value, changed: true }];

  return parts;
};

export interface ExecutionSummaryGroup {
  key: string;
  caseHash: string;
  label: string;
  executions: ExecutionSummaryOut[];
}

export interface ExecutionDateSort {
  key: 'simulation' | 'run' | 'executionId' | 'initialization' | 'machine';
  direction: 'asc' | 'desc';
}

interface ExecutionWithDates {
  summary: ExecutionSummaryOut;
  details?: Partial<
    Pick<ExecutionListItemOut, 'runStartDate' | 'runEndDate' | 'initializationType' | 'machineName'>
  >;
}

export interface ExecutionDateWindow {
  startDate: string | null;
  endDate: string | null;
}

export const formatCaseDate = (value?: string | null) => {
  if (!value) return '—';

  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';

  return format(date, 'yyyy-MM-dd');
};

export const getExecutionDateWindow = (executions: ExecutionSummaryOut[]): ExecutionDateWindow => {
  if (executions.length === 0) {
    return { startDate: null, endDate: null };
  }

  let earliestExecution: ExecutionSummaryOut | null = null;
  let latestExecution: ExecutionSummaryOut | null = null;

  for (const execution of executions) {
    if (
      earliestExecution == null ||
      compareModelDates(execution.simulationStartDate, earliestExecution.simulationStartDate) < 0
    ) {
      earliestExecution = execution;
    }

    const simulationEndDate = execution.simulationEndDate ?? execution.simulationStartDate;
    const latestEndDate =
      latestExecution?.simulationEndDate ?? latestExecution?.simulationStartDate ?? null;

    if (
      latestExecution == null ||
      compareModelDates(simulationEndDate, latestEndDate ?? simulationEndDate) > 0
    ) {
      latestExecution = execution;
    }
  }

  return {
    startDate: earliestExecution?.simulationStartDate ?? null,
    endDate: latestExecution?.simulationEndDate ?? latestExecution?.simulationStartDate ?? null,
  };
};

export const sortExecutionSummaries = (executions: ExecutionSummaryOut[]) =>
  [...executions].sort((left, right) =>
    compareModelDates(right.simulationStartDate, left.simulationStartDate),
  );

export const sortCaseExecutions = <T extends ExecutionWithDates>(
  executions: T[],
  sort: ExecutionDateSort,
): T[] =>
  [...executions].sort((left, right) => {
    let comparison: number;
    if (sort.key === 'simulation') {
      comparison = compareModelDates(
        left.summary.simulationStartDate,
        right.summary.simulationStartDate,
      );
    } else if (sort.key === 'run') {
      const leftTime = getExecutionRunTime(left);
      const rightTime = getExecutionRunTime(right);
      if (leftTime == null || rightTime == null) {
        if (leftTime != null) return -1;
        if (rightTime != null) return 1;
        comparison = 0;
      } else {
        comparison = leftTime - rightTime;
      }
    } else {
      const field = sort.key === 'initialization' ? 'initializationType' : 'machineName';
      const leftValue =
        sort.key === 'executionId'
          ? left.summary.executionId
          : knownExecutionValue(left.details?.[field]);
      const rightValue =
        sort.key === 'executionId'
          ? right.summary.executionId
          : knownExecutionValue(right.details?.[field]);
      if (leftValue == null && rightValue != null) return 1;
      if (leftValue != null && rightValue == null) return -1;
      comparison = (leftValue ?? '').localeCompare(rightValue ?? '');
    }

    return (
      comparison * (sort.direction === 'asc' ? 1 : -1) ||
      left.summary.id.localeCompare(right.summary.id)
    );
  });

const getExecutionRunTime = ({ details }: ExecutionWithDates): number | null => {
  const date = details?.runEndDate ?? details?.runStartDate;
  const timestamp = date ? new Date(date).getTime() : NaN;

  return Number.isNaN(timestamp) ? null : timestamp;
};

export const groupExecutionSummaries = (
  executions: ExecutionSummaryOut[],
): ExecutionSummaryGroup[] => {
  const groups = new Map<
    string,
    ExecutionSummaryGroup & {
      latestExecutionStartDate: string;
    }
  >();

  for (const execution of sortExecutionSummaries(executions)) {
    const key = execution.caseHash;
    const latestExecutionStartDate = execution.simulationStartDate;
    const existingGroup = groups.get(key);

    if (existingGroup) {
      existingGroup.executions.push(execution);
      if (compareModelDates(latestExecutionStartDate, existingGroup.latestExecutionStartDate) > 0) {
        existingGroup.latestExecutionStartDate = latestExecutionStartDate;
      }
      continue;
    }

    groups.set(key, {
      key,
      caseHash: execution.caseHash,
      label: formatCaseHashLabel(execution.caseHash),
      executions: [execution],
      latestExecutionStartDate,
    });
  }

  return [...groups.values()]
    .sort((left, right) => {
      if (left.latestExecutionStartDate !== right.latestExecutionStartDate) {
        return compareModelDates(right.latestExecutionStartDate, left.latestExecutionStartDate);
      }

      if (left.executions.length !== right.executions.length) {
        return right.executions.length - left.executions.length;
      }

      return left.label.localeCompare(right.label);
    })
    .map((group) => ({
      key: group.key,
      caseHash: group.caseHash,
      label: group.label,
      executions: group.executions,
    }));
};
