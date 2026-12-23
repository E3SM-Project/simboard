import { api } from '@/api/api';
import type {
  CaseDiagnosticsOut,
  CaseHighlightsOut,
  CompareOut,
} from '@/features/diagnostics/types';

// These calls read the public archives on a cache miss, which can take a few
// seconds per run; allow longer than the default timeout.
const ARCHIVE_TIMEOUT_MS = 60_000;

export const getCaseDiagnosticsRuns = async (caseId: string): Promise<CaseDiagnosticsOut> =>
  (
    await api.get<CaseDiagnosticsOut>(`/cases/${caseId}/diagnostics/runs`, {
      timeout: ARCHIVE_TIMEOUT_MS,
    })
  ).data;

export const getCaseDiagnosticsHighlights = async (caseId: string): Promise<CaseHighlightsOut> =>
  (
    await api.get<CaseHighlightsOut>(`/cases/${caseId}/diagnostics/highlights`, {
      timeout: ARCHIVE_TIMEOUT_MS,
    })
  ).data;

export const compareRuns = async (
  runs: { url: string; label: string }[],
  set: string | null,
  allSets = false,
): Promise<CompareOut> =>
  (
    await api.post<CompareOut>(
      '/diagnostics/compare',
      allSets ? { runs, set, allSets } : { runs, set },
      { timeout: ARCHIVE_TIMEOUT_MS },
    )
  ).data;
