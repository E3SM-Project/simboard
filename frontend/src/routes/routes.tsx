import type { ReactNode } from 'react';
import { useRoutes } from 'react-router-dom';

import { AuthCallback } from '@/auth/AuthCallback';
import { ProtectedRoute } from '@/auth/ProtectedRoute';
import { aboutRoutes } from '@/features/about/routes';
import { catalogRoutes } from '@/features/catalog/routes';
import { CaseQuickLook } from '@/features/diagnostics/components/CaseQuickLook';
import {
  DiagnosticsResourceLink,
  DiagnosticsRunsCard,
} from '@/features/diagnostics/components/DiagnosticsRunsCard';
import { diagnosticsRoutes } from '@/features/diagnostics/routes';
import { homeRoutes } from '@/features/home/routes';
import { operationsRoutes } from '@/features/operations/routes';
import { uploadRoutes } from '@/features/upload/routes';
import type { Machine } from '@/types/machine';
import type { Site } from '@/types/site';

interface RoutesProps {
  machines: Machine[];
  sites: Site[];
  renderCaseCompareSection?: (options: { caseId: string; onClose: () => void }) => ReactNode;
  selectedCaseExecutionIdsByCase: Record<string, string[]>;
  setSelectedCaseExecutionIdsForCase: (caseId: string, ids: string[]) => void;
}

export const AppRoutes = (props: RoutesProps) => {
  const routes = [
    ...homeRoutes(props),
    ...aboutRoutes(),
    ...catalogRoutes({
      ...props,
      renderCaseDiagnostics: ({ caseId, caseName, directories }) => (
        <DiagnosticsRunsCard
          key={caseId}
          caseId={caseId}
          caseName={caseName}
          directories={directories}
        />
      ),
      renderDiagnosticsResource: (options) => <DiagnosticsResourceLink {...options} />,
      renderCaseQuickLook: ({ caseId }) => <CaseQuickLook key={caseId} caseId={caseId} />,
    }),
    ...diagnosticsRoutes(),

    {
      element: <ProtectedRoute />,
      children: [...uploadRoutes(props), ...operationsRoutes(props)],
    },

    {
      path: '/auth/callback',
      element: <AuthCallback />,
    },

    {
      path: '*',
      element: <div className="p-8">404 - Page not found</div>,
    },
  ];

  return useRoutes(routes);
};
