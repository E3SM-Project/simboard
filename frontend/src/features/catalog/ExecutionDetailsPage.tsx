import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useLocation, useParams } from 'react-router-dom';

import { resolvePaceExecution, updateExecution } from '@/api/catalog';
import { useAuth } from '@/auth/hooks/useAuth';
import { LoadingState } from '@/components/ui/loading-state';
import { ExecutionDetailsView } from '@/features/catalog/components/ExecutionDetailsView';
import { type DetailSaveError, getDetailSaveError } from '@/features/catalog/detailSaveErrors';
import { useMetadataHistory } from '@/features/catalog/hooks/useMetadataHistory';
import { useReadableExecution } from '@/lib/catalog/hooks/useReadableExecution';
import { invalidateCatalog } from '@/lib/catalog/invalidateCatalog';
import type { ExecutionOut, ExecutionUpdate } from '@/types';

export const ExecutionDetailsPage = () => {
  const queryClient = useQueryClient();
  const {
    caseName,
    executionId: routeExecutionId,
    hpcUsername,
    machine: machineName,
  } = useParams<{
    caseName: string;
    executionId: string;
    hpcUsername: string;
    machine: string;
  }>();
  const location = useLocation();
  const readableIdentity =
    machineName && hpcUsername && caseName && routeExecutionId
      ? { machineName, hpcUsername, caseName, executionId: routeExecutionId }
      : null;
  const { data: fetchedExecution, loading, error } = useReadableExecution(readableIdentity);
  const executionUuid = fetchedExecution?.id;
  const [isHistoryOpen, setIsHistoryOpen] = useState(false);
  const history = useMetadataHistory('execution', executionUuid ?? '', isHistoryOpen);
  const { user, isAuthenticated, loading: authLoading, loginWithGithub } = useAuth();
  const [execution, setExecution] = useState<ExecutionOut | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<DetailSaveError | null>(null);
  const [paceExperimentId, setPaceExperimentId] = useState<string | null>(null);
  const [isResolvingPace, setIsResolvingPace] = useState(false);
  const [paceResolutionAttempted, setPaceResolutionAttempted] = useState(false);

  const state = location.state as { from?: string } | null;
  const backHref = typeof state?.from === 'string' ? state.from : '/cases';
  const normalizedBackHref = backHref.split(/[?#]/)[0];
  const backLabel = normalizedBackHref.startsWith('/cases/')
    ? 'Back to Case'
    : normalizedBackHref === '/cases'
      ? 'Back to Cases'
      : 'Back to Cases';
  const canEdit = !authLoading && user?.can_edit_managed_content === true;
  const currentExecution = execution?.id === executionUuid ? execution : null;
  const executionId = currentExecution?.executionId?.trim() ?? '';

  useEffect(() => {
    if (fetchedExecution) {
      setExecution(fetchedExecution);
      setSaveError(null);
      return;
    }

    if (!loading && !error) {
      setExecution(null);
    }
  }, [error, fetchedExecution, loading]);

  useEffect(() => {
    if (!executionId) {
      setPaceExperimentId(null);
      setIsResolvingPace(false);
      setPaceResolutionAttempted(false);
      return;
    }

    let cancelled = false;
    setPaceExperimentId(null);
    setIsResolvingPace(true);
    setPaceResolutionAttempted(false);

    resolvePaceExecution(executionId)
      .then((result) => {
        if (!cancelled) {
          setPaceExperimentId(result.experimentId?.trim() || null);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPaceExperimentId(null);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIsResolvingPace(false);
          setPaceResolutionAttempted(true);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [executionId]);

  const handleSave = async (payload: ExecutionUpdate): Promise<boolean> => {
    if (!executionUuid) return false;

    setIsSaving(true);
    setSaveError(null);

    try {
      const updatedExecution = await updateExecution(executionUuid, payload);
      setExecution(updatedExecution);
      await invalidateCatalog(queryClient);
      await history.reset();
      return true;
    } catch (saveErr) {
      setSaveError(getDetailSaveError(saveErr, 'execution'));
      return false;
    } finally {
      setIsSaving(false);
    }
  };

  if (!readableIdentity) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="text-center text-muted-foreground">Invalid execution identity</div>
      </div>
    );
  }

  if (loading || (execution !== null && currentExecution === null)) {
    return <LoadingState kind="page" label="Loading execution details" />;
  }

  if (error) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="text-center text-red-600">Error: {error}</div>
      </div>
    );
  }

  if (!currentExecution) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="text-center text-muted-foreground">Execution not found</div>
      </div>
    );
  }

  const paceLink = executionId
    ? paceExperimentId
      ? {
          href: `https://pace.ornl.gov/exp-details/${encodeURIComponent(paceExperimentId)}`,
          label: 'Open in PACE',
        }
      : {
          href: `https://pace.ornl.gov/search/${encodeURIComponent(executionId)}`,
          label: 'Search in PACE',
        }
    : null;

  return (
    <ExecutionDetailsView
      execution={currentExecution}
      backHref={backHref}
      backLabel={backLabel}
      paceLink={paceLink}
      isResolvingPace={isResolvingPace}
      showPaceFallbackInfo={paceResolutionAttempted && !paceExperimentId}
      canEdit={canEdit}
      isAuthenticated={isAuthenticated}
      isSaving={isSaving}
      saveError={saveError}
      onSave={handleSave}
      onClearSaveError={() => setSaveError(null)}
      onLoginToEdit={loginWithGithub}
      historyEntries={history.data}
      historyTotal={history.total}
      historyLoading={history.loading}
      historyLoadingMore={history.isFetchingNextPage}
      historyLoaded={history.loaded}
      historyError={history.error}
      historyCanLoadMore={history.hasNextPage}
      onHistoryLoadMore={() => void history.fetchNextPage()}
      onHistoryOpenChange={setIsHistoryOpen}
    />
  );
};
