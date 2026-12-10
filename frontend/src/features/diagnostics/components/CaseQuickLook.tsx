import { useQuery } from '@tanstack/react-query';
import { ExternalLink } from 'lucide-react';
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';

import { Alert } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { LoadingState } from '@/components/ui/loading-state';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { getCaseDiagnosticsHighlights } from '@/features/diagnostics/api';
import { imageUrl } from '@/features/diagnostics/compareState';
import { PanelImage } from '@/features/diagnostics/components/PanelImage';
import { diagnosticsId, highlightSource } from '@/features/diagnostics/discoveryState';
import {
  highlightDetail,
  highlightPanels,
  selectedHighlight,
} from '@/features/diagnostics/highlightsState';

/** A few headline plots from one of the case's E3SM Diags runs. */
export const CaseQuickLook = ({ caseId }: { caseId: string }) => {
  const query = useQuery({
    queryKey: ['diagnostics', 'case-highlights', caseId],
    queryFn: () => getCaseDiagnosticsHighlights(caseId),
    staleTime: 10 * 60_000,
  });
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const location = useLocation();

  const data = query.data;
  const plots = data?.plots ?? [];
  const plot = selectedHighlight(plots, selectedKey);
  const unread = query.isError || (!!data?.error && data.error !== 'url_not_allowed');

  return (
    <Card data-case-quick-look>
      <CardContent className="space-y-3 p-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold text-foreground">Quick Look</h2>
            <p className="mt-1 break-words text-xs text-muted-foreground">
              {data?.run ? highlightSource(data.run) : 'Headline plots from E3SM Diags'}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button asChild variant="outline" size="sm">
              <Link
                to={{
                  pathname: location.pathname,
                  search: location.search,
                  hash: `#${diagnosticsId(caseId)}`,
                }}
                state={location.state}
              >
                All diagnostics
              </Link>
            </Button>
            {data?.run ? (
              <Button asChild variant="outline" size="sm">
                <a href={data.run.url} target="_blank" rel="noreferrer">
                  E3SM Diags viewer
                  <ExternalLink className="h-4 w-4" aria-hidden="true" />
                </a>
              </Button>
            ) : null}
          </div>
        </div>

        {query.isLoading ? (
          // About the height of the plots, so the sections below do not jump.
          <LoadingState
            kind="section"
            className="min-h-80"
            label="Reading the diagnostics archive…"
          />
        ) : null}

        {query.isSuccess && !plot && !unread ? (
          <p className="text-sm text-muted-foreground" data-quick-look-empty>
            This case has no E3SM Diags plots to show here.
          </p>
        ) : null}

        {unread && !plot ? (
          <Alert variant="error" className="flex flex-wrap items-center gap-2">
            <p>The quick look could not be read from the diagnostics archive.</p>
            <Button
              variant="outline"
              size="sm"
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              {query.isFetching ? 'Retrying…' : 'Try again'}
            </Button>
          </Alert>
        ) : null}

        {data?.imageBaseUrl && plot ? (
          <Tabs value={plot.key} onValueChange={setSelectedKey}>
            <TabsList
              aria-label="Quick look plots"
              className="h-auto w-full flex-wrap justify-start gap-1"
            >
              {plots.map((option) => (
                <TabsTrigger key={option.key} value={option.key}>
                  {option.title}
                </TabsTrigger>
              ))}
            </TabsList>
            {plots.map((option) => {
              const src = imageUrl(data.imageBaseUrl!, option.path);
              const panels = highlightPanels(option, data);
              const detail = highlightDetail(option);
              return (
                <TabsContent key={option.key} value={option.key} className="mt-3 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                    <span className="font-mono">{detail || option.reference}</span>
                    <a
                      href={src}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded text-blue-600 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      Open full image
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                      <span className="sr-only"> for {option.title}</span>
                    </a>
                  </div>
                  {panels.length ? (
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                      {panels.map(({ view, label, panel }) => (
                        <figure
                          key={view}
                          className="overflow-hidden rounded-xl border border-border bg-card"
                        >
                          <figcaption className="border-b border-border px-3 py-1.5 text-xs font-medium text-foreground">
                            {label}
                          </figcaption>
                          <PanelImage
                            src={src}
                            alt={`${option.title}, ${label}`}
                            panel={panel}
                            width={data.imageWidth}
                            loading="eager"
                          />
                        </figure>
                      ))}
                    </div>
                  ) : (
                    <figure className="mx-auto max-w-3xl overflow-hidden rounded-xl border border-border bg-card">
                      <PanelImage src={src} alt={option.title} width={null} loading="eager" />
                    </figure>
                  )}
                </TabsContent>
              );
            })}
          </Tabs>
        ) : null}
      </CardContent>
    </Card>
  );
};
