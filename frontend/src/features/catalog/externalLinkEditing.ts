import type { ResourceRowFieldErrors } from '@/features/catalog/resourceEditing';
import type {
  ExternalLinkIn,
  ExternalLinkKind,
  ExternalLinkOut,
  ExternalLinkOwnerType,
} from '@/types';

export type EditableLinkRow = {
  kind: ExternalLinkKind;
  label: string;
  value: string;
};

export const EXTERNAL_LINK_KIND_OPTIONS: ReadonlyArray<{
  value: ExternalLinkKind;
  label: string;
}> = [
  { value: 'diagnostic', label: 'Diagnostic' },
  { value: 'performance', label: 'Performance' },
  { value: 'docs', label: 'Docs' },
  { value: 'other', label: 'Other' },
];

export const formatLinkKindLabel = (kind: ExternalLinkKind): string =>
  EXTERNAL_LINK_KIND_OPTIONS.find((option) => option.value === kind)?.label ?? kind;

export const normalizeOptionalText = (value: string): string | null => {
  const trimmed = value.trim();
  return trimmed || null;
};

export const toEditableLinkRows = (
  links: ExternalLinkOut[],
  ownerType?: ExternalLinkOwnerType,
): EditableLinkRow[] =>
  links
    .filter((link) => ownerType == null || link.ownerType === ownerType)
    .map((link) => ({
      kind: link.kind,
      label: link.label ?? '',
      value: link.url,
    }));

export const normalizeLinkRows = (rows: EditableLinkRow[]): ExternalLinkIn[] =>
  rows.map((row) => ({
    kind: row.kind,
    url: row.value.trim(),
    label: normalizeOptionalText(row.label),
  }));

export const getClientLinkRowErrors = (linkRows: EditableLinkRow[]): ResourceRowFieldErrors[] =>
  linkRows.map((row) => (row.value.trim().length === 0 ? { value: 'Link URL is required.' } : {}));

export const areResourceListsEqual = (left: unknown, right: unknown): boolean =>
  JSON.stringify(left) === JSON.stringify(right);
