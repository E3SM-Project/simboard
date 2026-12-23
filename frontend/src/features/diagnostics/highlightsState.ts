import type { CaseHighlightsOut, HighlightOut, PanelOut, PanelView } from './types';

export interface HighlightPanel {
  view: PanelView;
  label: string;
  panel: PanelOut;
}

const PANEL_ORDER: PanelView[] = ['test', 'ref', 'diff'];

/** The plot to show: the chosen one while it is still offered, else the first. */
export const selectedHighlight = (plots: HighlightOut[], key: string | null): HighlightOut | null =>
  plots.find((plot) => plot.key === key) ?? plots[0] ?? null;

/** ``PRECT · ANN · global``: what a plot shows, in the archive's own terms. */
export const highlightDetail = (plot: HighlightOut): string =>
  [plot.variable, plot.season, plot.region].filter(Boolean).join(' · ');

/**
 * The panels to cut from a plot's image, in reading order. Empty means the
 * image is shown whole: a summary figure, or a layout the backend cannot crop.
 */
export const highlightPanels = (
  plot: HighlightOut,
  data: Pick<CaseHighlightsOut, 'panels' | 'imageWidth'>,
): HighlightPanel[] => {
  if (!plot.composite || !data.imageWidth) return [];
  const labels: Record<PanelView, string> = {
    test: 'Model',
    ref: plot.reference ? `Reference · ${plot.reference}` : 'Reference',
    diff: 'Model − reference',
  };
  return PANEL_ORDER.flatMap((view) => {
    const panel = data.panels[view];
    return panel ? [{ view, label: labels[view], panel }] : [];
  });
};
