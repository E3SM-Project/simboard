import type { SortingState } from '@tanstack/react-table';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { useCaseFilterOptions } from '@/lib/catalog/hooks/useCaseFilterOptions';

export interface CaseExecutionFilters {
  hpcUsername: string;
  machineName: string;
  campaign: string;
  initializationType: string;
  compiler: string;
  gitTag: string;
}

export const createEmptyExecutionFilters = (): CaseExecutionFilters => ({
  hpcUsername: '',
  machineName: '',
  campaign: '',
  initializationType: '',
  compiler: '',
  gitTag: '',
});

const CASE_SORT_FIELDS: Record<string, string> = {
  latestRun: 'latest_run_activity',
  name: 'name',
  hpcUsers: 'hpc_username',
  machines: 'machine_name',
  executionCount: 'execution_count',
  caseGroup: 'case_group',
};

const DEFAULT_SORTING: SortingState = [{ id: 'latestRun', desc: true }];
const DEFAULT_PAGE_SIZE = 25;
const PAGE_SIZE_OPTIONS = [10, 25, 50, 100];
const CASE_SEARCH_PARAM_KEYS = [
  'search',
  'caseGroup',
  'machine',
  'machineId',
  'hpcUsername',
  'campaign',
  'initializationType',
  'compiler',
  'gitTag',
  'simulationType',
  'sortBy',
  'sortOrder',
  'page',
  'pageSize',
] as const;

interface CaseSearchState {
  caseNameFilter: string;
  caseGroupFilter: string;
  simulationType: 'production' | 'development' | '';
  executionFilters: CaseExecutionFilters;
  legacyMachineId: string;
  sorting: SortingState;
  pagination: { pageIndex: number; pageSize: number };
}

const getTextParam = (params: URLSearchParams, key: string): string =>
  params.get(key)?.trim() ?? '';

const parsePositiveInteger = (value: string | null, fallback: number): number => {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : fallback;
};

const parseCaseSearchState = (params: URLSearchParams): CaseSearchState => {
  const sortBy = params.get('sortBy');
  const sortOrder = params.get('sortOrder');
  const pageSize = parsePositiveInteger(params.get('pageSize'), DEFAULT_PAGE_SIZE);

  return {
    caseNameFilter: getTextParam(params, 'search'),
    caseGroupFilter: getTextParam(params, 'caseGroup'),
    simulationType:
      params.get('simulationType') === 'production'
        ? 'production'
        : params.get('simulationType') === 'development'
          ? 'development'
          : '',
    executionFilters: {
      hpcUsername: getTextParam(params, 'hpcUsername'),
      machineName: getTextParam(params, 'machine'),
      campaign: getTextParam(params, 'campaign'),
      initializationType: getTextParam(params, 'initializationType'),
      compiler: getTextParam(params, 'compiler'),
      gitTag: getTextParam(params, 'gitTag'),
    },
    legacyMachineId: getTextParam(params, 'machineId'),
    sorting:
      sortBy &&
      Object.prototype.hasOwnProperty.call(CASE_SORT_FIELDS, sortBy) &&
      (sortOrder === 'asc' || sortOrder === 'desc')
        ? [{ id: sortBy, desc: sortOrder === 'desc' }]
        : DEFAULT_SORTING,
    pagination: {
      pageIndex: parsePositiveInteger(params.get('page'), 1) - 1,
      pageSize: PAGE_SIZE_OPTIONS.includes(pageSize) ? pageSize : DEFAULT_PAGE_SIZE,
    },
  };
};

const serializeCaseSearchState = ({
  caseNameFilter,
  caseGroupFilter,
  simulationType,
  executionFilters,
  legacyMachineId,
  sorting,
  pagination,
}: CaseSearchState): URLSearchParams => {
  const params = new URLSearchParams();
  const search = caseNameFilter.trim();

  if (search) params.set('search', search);
  if (caseGroupFilter) params.set('caseGroup', caseGroupFilter);
  if (simulationType) params.set('simulationType', simulationType);

  if (executionFilters.machineName) params.set('machine', executionFilters.machineName);
  else if (legacyMachineId) params.set('machineId', legacyMachineId);

  (Object.entries(executionFilters) as [keyof CaseExecutionFilters, string][]).forEach(
    ([key, value]) => {
      if (key !== 'machineName' && value) params.set(key, value);
    },
  );

  const primarySort = sorting[0];
  if (primarySort && !(primarySort.id === 'latestRun' && primarySort.desc)) {
    params.set('sortBy', primarySort.id);
    params.set('sortOrder', primarySort.desc ? 'desc' : 'asc');
  }
  if (pagination.pageIndex > 0) params.set('page', String(pagination.pageIndex + 1));
  if (pagination.pageSize !== DEFAULT_PAGE_SIZE)
    params.set('pageSize', String(pagination.pageSize));

  return params;
};

export const useCaseSearchParams = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const [initialSearchState] = useState(() => parseCaseSearchState(searchParams));
  const isApplyingUrlState = useRef(false);

  const [caseNameFilter, setCaseNameFilter] = useState(initialSearchState.caseNameFilter);
  const [debouncedCaseName, setDebouncedCaseName] = useState(initialSearchState.caseNameFilter);
  const [caseGroupFilter, setCaseGroupFilter] = useState(initialSearchState.caseGroupFilter);
  const [simulationType, setSimulationType] = useState(initialSearchState.simulationType);
  const [executionFilters, setExecutionFilters] = useState<CaseExecutionFilters>(
    initialSearchState.executionFilters,
  );
  const [legacyMachineId, setLegacyMachineId] = useState(initialSearchState.legacyMachineId);
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(() =>
    [
      initialSearchState.executionFilters.campaign,
      initialSearchState.executionFilters.initializationType,
      initialSearchState.executionFilters.compiler,
      initialSearchState.executionFilters.gitTag,
    ].some(Boolean),
  );
  const requiresMachineLookup = Boolean(executionFilters.machineName || legacyMachineId);
  const { data: allFilterOptions } = useCaseFilterOptions({}, requiresMachineLookup);
  const allMachineOptions = useMemo(() => allFilterOptions?.machines ?? [], [allFilterOptions]);
  const selectedMachineId =
    allMachineOptions.find((option) => option.label === executionFilters.machineName)?.value ||
    legacyMachineId ||
    undefined;
  const [sorting, setSorting] = useState<SortingState>(initialSearchState.sorting);
  const [pagination, setPagination] = useState(initialSearchState.pagination);
  const canonicalSearchParams = useMemo(
    () =>
      serializeCaseSearchState({
        caseNameFilter: debouncedCaseName,
        caseGroupFilter,
        simulationType,
        executionFilters,
        legacyMachineId,
        sorting,
        pagination,
      }),
    [
      caseGroupFilter,
      debouncedCaseName,
      executionFilters,
      legacyMachineId,
      pagination,
      simulationType,
      sorting,
    ],
  );

  useEffect(() => {
    const next = parseCaseSearchState(searchParams);
    const canonicalParams = serializeCaseSearchState(next);
    const normalizedParams = new URLSearchParams(searchParams);
    CASE_SEARCH_PARAM_KEYS.forEach((key) => normalizedParams.delete(key));
    canonicalParams.forEach((value, key) => normalizedParams.set(key, value));

    isApplyingUrlState.current = true;
    setCaseNameFilter(next.caseNameFilter);
    setDebouncedCaseName(next.caseNameFilter);
    setCaseGroupFilter(next.caseGroupFilter);
    setSimulationType(next.simulationType);
    setExecutionFilters(next.executionFilters);
    setLegacyMachineId(next.legacyMachineId);
    setSorting(next.sorting);
    setPagination(next.pagination);
    setShowAdvancedFilters(
      [
        next.executionFilters.campaign,
        next.executionFilters.initializationType,
        next.executionFilters.compiler,
        next.executionFilters.gitTag,
      ].some(Boolean),
    );

    if (normalizedParams.toString() !== searchParams.toString()) {
      setSearchParams(normalizedParams, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    if (!legacyMachineId || executionFilters.machineName) return;

    const legacyMachine = allMachineOptions.find((option) => option.value === legacyMachineId);
    if (!legacyMachine) return;

    setExecutionFilters((current) => ({ ...current, machineName: legacyMachine.label }));
    setLegacyMachineId('');
  }, [allMachineOptions, executionFilters.machineName, legacyMachineId]);

  useEffect(() => {
    const timeout = window.setTimeout(() => setDebouncedCaseName(caseNameFilter.trim()), 300);
    return () => window.clearTimeout(timeout);
  }, [caseNameFilter]);

  useEffect(() => {
    if (isApplyingUrlState.current) {
      isApplyingUrlState.current = false;
      return;
    }

    setSearchParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        CASE_SEARCH_PARAM_KEYS.forEach((key) => next.delete(key));
        canonicalSearchParams.forEach((value, key) => next.set(key, value));
        return next.toString() === previous.toString() ? previous : next;
      },
      { replace: true },
    );
  }, [canonicalSearchParams, setSearchParams]);
  const primarySort = sorting[0];
  const sortOrder: 'asc' | 'desc' = primarySort?.desc === false ? 'asc' : 'desc';

  return {
    caseNameFilter,
    setCaseNameFilter,
    debouncedCaseName,
    caseGroupFilter,
    setCaseGroupFilter,
    simulationType,
    setSimulationType,
    executionFilters,
    setExecutionFilters,
    legacyMachineId,
    setLegacyMachineId,
    showAdvancedFilters,
    setShowAdvancedFilters,
    selectedMachineId,
    sorting,
    setSorting,
    pagination,
    setPagination,
    canonicalSearchParams,
    sortBy: primarySort ? CASE_SORT_FIELDS[primarySort.id] : 'latest_run_activity',
    sortOrder,
  };
};
