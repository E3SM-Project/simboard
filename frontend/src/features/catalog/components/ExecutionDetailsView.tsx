import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  ChevronDown,
  CircleHelp,
  Plus,
  Trash2,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import { ExecutionStatusBadge } from '@/components/shared/ExecutionStatusBadge';
import { MarkdownContent } from '@/components/shared/MarkdownContent';
import { Alert } from '@/components/ui/alert';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { Spinner } from '@/components/ui/spinner';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { CommitHashHelp } from '@/features/catalog/components/CommitHashHelp';
import { EditableExternalLinkList } from '@/features/catalog/components/EditableExternalLinkList';
import { ExecutionPathCard } from '@/features/catalog/components/ExecutionPathCard';
import { MarkdownEditorField } from '@/features/catalog/components/MarkdownEditorField';
import { MetadataHistory } from '@/features/catalog/components/MetadataHistory';
import { PerformanceSourceDirectory } from '@/features/catalog/components/PerformanceSourceDirectory';
import {
  areResourceListsEqual,
  createEmptyRowErrors,
  type EditableLinkRow,
  type EditableResourceField,
  formatLinkKindLabel,
  getClientLinkRowErrors,
  hasAnyResourceRowErrors,
  mapLinkSaveValidationErrors,
  normalizeLinkRows,
  normalizeOptionalText,
  type ResourceRowFieldErrors,
  toEditableLinkRows,
} from '@/features/catalog/externalLinkEditing';
import { repositoryBrowserUrl } from '@/lib/catalog/repository';
import { caseDetailsPath } from '@/lib/catalog/urls';
import { cn } from '@/lib/utils';
import type {
  ArtifactIn,
  ArtifactKind,
  ExecutionEditableField,
  ExecutionOut,
  ExecutionStatusValue,
  ExecutionUpdate,
  ExternalLinkKind,
  ExternalLinkOut,
  MetadataChangeOut,
} from '@/types';
import { EXECUTION_EDITABLE_FIELDS } from '@/types';
import { getArtifactsByKind } from '@/types/artifact';
import { formatDate, formatModelDate, getModelDateDuration } from '@/utils/utils';

// -------------------- Types --------------------
interface ExecutionDetailsViewProps {
  execution: ExecutionOut;
  canEdit?: boolean;
  isAuthenticated?: boolean;
  isSaving?: boolean;
  saveError?: ExecutionSaveError | null;
  backHref?: string;
  backLabel?: string;
  paceLink?: {
    href: string;
    label: string;
  } | null;
  onSave?: (payload: ExecutionUpdate) => Promise<boolean> | boolean;
  onClearSaveError?: () => void;
  onLoginToEdit?: () => void;
  isResolvingPace?: boolean;
  showPaceFallbackInfo?: boolean;
  historyEntries?: MetadataChangeOut[];
  historyTotal?: number;
  historyLoading?: boolean;
  historyLoadingMore?: boolean;
  historyLoaded?: boolean;
  historyError?: string | null;
  historyCanLoadMore?: boolean;
  onHistoryLoadMore?: () => void;
  onHistoryOpenChange?: (open: boolean) => void;
}

export interface ExecutionSaveError {
  message: string;
  validationDetails: Array<{
    loc: Array<string | number>;
    msg: string;
  }>;
}

// -------------------- Small UI helpers --------------------
const FieldRow = ({ label, children }: { label: string; children: React.ReactNode }) => (
  <div className="grid grid-cols-12 items-center gap-2">
    <Label className="col-span-3 md:col-span-2 text-xs text-muted-foreground">{label}</Label>
    <div className="col-span-9 min-w-0 md:col-span-10">{children}</div>
  </div>
);

const ReadonlyInput = ({ value, className }: { value?: string | null; className?: string }) => (
  <div
    className={cn(
      'flex min-h-8 min-w-0 items-center truncate rounded-md border border-border/60 bg-muted/35 px-3 py-1.5 text-sm text-foreground/90',
      className,
    )}
    title={value ?? undefined}
  >
    {value || '—'}
  </div>
);

const ReadonlyText = ({ value, className }: { value?: string | null; className?: string }) => (
  <p
    className={cn('min-w-0 truncate text-sm text-foreground/90', className)}
    title={value ?? undefined}
  >
    {value || '—'}
  </p>
);

const UserDisplay = ({
  user,
  fallbackId,
}: {
  user?: { full_name?: string | null; email: string } | null;
  fallbackId?: string | null;
}) => {
  if (user) return <span className="text-sm">by {user.full_name ?? user.email}</span>;
  if (fallbackId) return <span className="text-sm">by {fallbackId}</span>;
  return null;
};

type ResourceKindOption<TKind extends string> = {
  value: TKind;
  label: string;
};

type EditableArtifactRow = {
  kind: ArtifactKind;
  label: string;
  value: string;
};

type ResourceRowErrorsState = {
  artifacts: ResourceRowFieldErrors[];
  links: ResourceRowFieldErrors[];
};

const ARTIFACT_KIND_OPTIONS: ReadonlyArray<ResourceKindOption<ArtifactKind>> = [
  { value: 'output', label: 'Output' },
  { value: 'archive', label: 'Short-Term Archive' },
  { value: 'run_script', label: 'Run Script' },
  { value: 'postprocessing_script', label: 'Post-processing Script' },
];

const toEditableArtifactRows = (execution: ExecutionOut): EditableArtifactRow[] =>
  execution.artifacts.map((artifact) => ({
    kind: artifact.kind,
    label: artifact.label ?? '',
    value: artifact.uri,
  }));

const toInheritedCaseLinks = (execution: ExecutionOut) =>
  execution.links.filter((link) => link.ownerType === 'case');

const groupLinksByKind = (
  links: ExternalLinkOut[],
): Record<ExternalLinkKind, ExternalLinkOut[]> => ({
  diagnostic: links.filter((link) => link.kind === 'diagnostic'),
  performance: links.filter((link) => link.kind === 'performance'),
  docs: links.filter((link) => link.kind === 'docs'),
  other: links.filter((link) => link.kind === 'other'),
});

type ExternalResourceSource = 'execution' | 'case' | 'derived';

const EXTERNAL_RESOURCE_SOURCE_LABELS: Record<ExternalResourceSource, string> = {
  execution: 'Execution',
  case: 'Case',
  derived: 'Derived',
};

const ExternalResourceSourceBadge = ({ source }: { source: ExternalResourceSource }) => (
  <span className="rounded-full border border-border/70 px-2 py-0.5 text-[11px] uppercase tracking-wide text-muted-foreground">
    {EXTERNAL_RESOURCE_SOURCE_LABELS[source]}
  </span>
);

const ExternalResourceLinkRow = ({
  href,
  label,
  source,
  auxiliary,
}: {
  href: string;
  label: string;
  source: ExternalResourceSource;
  auxiliary?: React.ReactNode;
}) => (
  <li className="flex flex-wrap items-start justify-between gap-3 px-4 py-3 text-sm">
    <div className="min-w-0 flex-1">
      <a
        className="font-medium text-blue-600 hover:underline"
        href={href}
        target="_blank"
        rel="noreferrer"
        title={href}
      >
        {label}
      </a>
      {label !== href ? (
        <div className="mt-0.5 break-all text-xs text-muted-foreground">{href}</div>
      ) : null}
    </div>
    <div className="flex shrink-0 items-center gap-2">
      <ExternalResourceSourceBadge source={source} />
      {auxiliary}
    </div>
  </li>
);

const ExternalResourceLegend = () => (
  <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
    <div className="flex items-center gap-2">
      <ExternalResourceSourceBadge source="execution" />
      <span>saved on this execution</span>
    </div>
    <div className="flex items-center gap-2">
      <ExternalResourceSourceBadge source="case" />
      <span>inherited from case</span>
    </div>
    <div className="flex items-center gap-2">
      <ExternalResourceSourceBadge source="derived" />
      <span>generated for convenience</span>
    </div>
  </div>
);

const ExternalResourceGroup = ({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) => {
  return (
    <div className="border-t first:border-t-0">
      <div className="bg-muted/20 px-4 py-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
        {title}
      </div>
      <ul className="divide-y">{children}</ul>
    </div>
  );
};

const normalizeArtifactRows = (rows: EditableArtifactRow[]): ArtifactIn[] =>
  rows.map((row) => ({
    kind: row.kind,
    uri: row.value.trim(),
    label: normalizeOptionalText(row.label),
  }));

const getClientResourceRowErrors = (
  artifactRows: EditableArtifactRow[],
  linkRows: EditableLinkRow[],
): ResourceRowErrorsState => ({
  artifacts: artifactRows.map((row) =>
    row.value.trim().length === 0 ? { value: 'Artifact URI is required.' } : {},
  ),
  links: getClientLinkRowErrors(linkRows),
});

const normalizeValidationLoc = (loc: Array<string | number>): Array<string | number> =>
  loc[0] === 'body' ? loc.slice(1) : loc;

const toEditableField = (field: string): EditableResourceField | null => {
  if (field === 'url' || field === 'uri') {
    return 'value';
  }

  if (field === 'kind' || field === 'label') {
    return field;
  }

  return null;
};

const toValidationPathLabel = (loc: Array<string | number>): string => {
  const normalizedLoc = normalizeValidationLoc(loc);
  if (normalizedLoc.length === 0) {
    return 'Validation error';
  }

  return normalizedLoc
    .map((segment) => (typeof segment === 'number' ? `${segment + 1}` : segment))
    .join(' > ');
};

const mapSaveValidationErrors = (
  validationDetails: ExecutionSaveError['validationDetails'],
  artifactCount: number,
  linkCount: number,
) => {
  const linkMappings = mapLinkSaveValidationErrors(
    validationDetails.filter((detail) => normalizeValidationLoc(detail.loc)[0] === 'links'),
    linkCount,
  );
  const rowErrors: ResourceRowErrorsState = {
    artifacts: createEmptyRowErrors(artifactCount),
    links: linkMappings.rowErrors,
  };
  const unmappedMessages = [...linkMappings.unmappedMessages];

  for (const detail of validationDetails) {
    const loc = normalizeValidationLoc(detail.loc);
    const [resourceName, rowIndex, fieldName] = loc;

    if (
      resourceName === 'artifacts' &&
      typeof rowIndex === 'number' &&
      rowIndex >= 0 &&
      rowIndex < artifactCount &&
      typeof fieldName === 'string'
    ) {
      const field = toEditableField(fieldName);
      if (field) {
        rowErrors.artifacts[rowIndex] = {
          ...rowErrors.artifacts[rowIndex],
          [field]: detail.msg,
        };
        continue;
      }
    }

    if (resourceName !== 'links') {
      unmappedMessages.push(`${toValidationPathLabel(detail.loc)}: ${detail.msg}`);
    }
  }

  return {
    rowErrors,
    unmappedMessages,
    hasMappedLinkValueError: linkMappings.hasMappedLinkValueError,
  };
};

const mergeRowFieldErrors = (
  primary: ResourceRowFieldErrors,
  secondary: ResourceRowFieldErrors,
): ResourceRowFieldErrors => ({
  ...primary,
  ...secondary,
});

const hasAnyRowErrors = (rowErrors: ResourceRowErrorsState): boolean =>
  hasAnyResourceRowErrors([...rowErrors.artifacts, ...rowErrors.links]);

const EditableResourceList = <TKind extends string>({
  title,
  description,
  items,
  kindOptions,
  valueLabel,
  valuePlaceholder,
  addLabel,
  onAdd,
  onKindChange,
  onLabelChange,
  onValueChange,
  onRemove,
  rowErrors,
}: {
  title: string;
  description?: string;
  items: Array<{ kind: TKind; label: string; value: string }>;
  kindOptions: ReadonlyArray<ResourceKindOption<TKind>>;
  valueLabel: string;
  valuePlaceholder: string;
  addLabel: string;
  onAdd: () => void;
  onKindChange: (index: number, kind: TKind) => void;
  onLabelChange: (index: number, value: string) => void;
  onValueChange: (index: number, value: string) => void;
  onRemove: (index: number) => void;
  rowErrors?: ResourceRowFieldErrors[];
}) => (
  <div className="space-y-3">
    <div className="flex items-start justify-between gap-3">
      <div>
        <Label className="text-sm font-medium">{title}</Label>
        {description ? <p className="mt-1 text-xs text-muted-foreground">{description}</p> : null}
      </div>
      <Button type="button" variant="outline" size="sm" onClick={onAdd}>
        <Plus className="mr-1 h-4 w-4" />
        {addLabel}
      </Button>
    </div>

    {items.length === 0 ? (
      <div className="rounded-md border border-dashed px-3 py-4 text-sm text-muted-foreground">
        No entries yet.
      </div>
    ) : (
      <div className="space-y-3">
        {items.map((item, index) => (
          <div key={`${item.kind}-${index}`} className="rounded-md border p-3">
            <div className="grid gap-3 md:grid-cols-[160px_minmax(0,1fr)_minmax(0,1.4fr)_auto] md:items-start">
              <div className="space-y-1">
                <Label className="mb-1 block text-xs text-muted-foreground">Kind</Label>
                <Select
                  value={item.kind}
                  onValueChange={(value: TKind) => onKindChange(index, value)}
                >
                  <SelectTrigger className="h-9 text-sm">
                    <SelectValue placeholder="Select kind" />
                  </SelectTrigger>
                  <SelectContent>
                    {kindOptions.map((option) => (
                      <SelectItem key={option.value} value={option.value}>
                        {option.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <div className="min-h-4" aria-hidden="true" />
              </div>
              <div className="space-y-1">
                <Label className="mb-1 block text-xs text-muted-foreground">Label</Label>
                <Input
                  value={item.label}
                  onChange={(event) => onLabelChange(index, event.target.value)}
                  placeholder="Optional label"
                  className={cn(
                    'h-9 text-sm',
                    rowErrors?.[index]?.label ? 'border-red-300 focus-visible:ring-red-600' : '',
                  )}
                />
                {rowErrors?.[index]?.label ? (
                  <p className="min-h-4 text-xs leading-4 text-red-600">{rowErrors[index].label}</p>
                ) : (
                  <div className="min-h-4" aria-hidden="true" />
                )}
              </div>
              <div className="space-y-1">
                <Label className="mb-1 block text-xs text-muted-foreground">{valueLabel}</Label>
                <Input
                  value={item.value}
                  onChange={(event) => onValueChange(index, event.target.value)}
                  placeholder={valuePlaceholder}
                  className={cn(
                    'h-9 text-sm',
                    rowErrors?.[index]?.value ? 'border-red-300 focus-visible:ring-red-600' : '',
                  )}
                />
                {rowErrors?.[index]?.value ? (
                  <p className="min-h-4 text-xs leading-4 text-red-600">{rowErrors[index].value}</p>
                ) : (
                  <div className="min-h-4" aria-hidden="true" />
                )}
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                onClick={() => onRemove(index)}
                aria-label={`Remove ${title} item ${index + 1}`}
                className="mt-6 self-start"
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>
          </div>
        ))}
      </div>
    )}
  </div>
);

const EDITABLE_FIELDS = EXECUTION_EDITABLE_FIELDS;

type EditableField = ExecutionEditableField;
type EditableFormState = Record<EditableField, string>;

const SINGLE_LINE_FIELDS: ReadonlySet<EditableField> = new Set([
  'status',
  'campaign',
  'experimentType',
]);

const STATUS_OPTIONS: ReadonlyArray<{
  value: ExecutionStatusValue;
  label: string;
}> = [
  { value: 'unknown', label: 'Unknown' },
  { value: 'created', label: 'Created' },
  { value: 'queued', label: 'Queued' },
  { value: 'running', label: 'Running' },
  { value: 'failed', label: 'Failed' },
  { value: 'completed', label: 'Completed' },
];

const toEditableFormState = (execution: ExecutionOut): EditableFormState => ({
  status: execution.status,
  description: execution.description ?? '',
  campaign: execution.campaign ?? '',
  experimentType: execution.experimentType ?? '',
  keyFeatures: execution.keyFeatures ?? '',
  knownIssues: execution.knownIssues ?? '',
  notesMarkdown: execution.notesMarkdown ?? '',
});

const normalizeEditableValue = (field: EditableField, value: string): string | null => {
  const trimmed = value.trim();

  if (!trimmed) {
    return null;
  }

  return SINGLE_LINE_FIELDS.has(field) ? trimmed : value;
};

const buildUpdatePayload = (
  execution: ExecutionOut,
  formState: EditableFormState,
  artifactRows: EditableArtifactRow[],
  linkRows: EditableLinkRow[],
): ExecutionUpdate => {
  const payload: ExecutionUpdate = {};
  const mutablePayload = payload as Record<string, string | null>;

  for (const field of EDITABLE_FIELDS) {
    const nextValue = normalizeEditableValue(field, formState[field]);
    const currentValue = execution[field] ?? null;

    if (nextValue !== currentValue) {
      mutablePayload[field] = nextValue;
    }
  }

  const nextArtifacts = normalizeArtifactRows(artifactRows);
  const currentArtifacts = normalizeArtifactRows(toEditableArtifactRows(execution));
  if (!areResourceListsEqual(nextArtifacts, currentArtifacts)) {
    payload.artifacts = nextArtifacts;
  }

  const nextLinks = normalizeLinkRows(linkRows);
  const currentLinks = normalizeLinkRows(toEditableLinkRows(execution.links, 'execution'));
  if (!areResourceListsEqual(nextLinks, currentLinks)) {
    payload.links = nextLinks;
  }

  return payload;
};

// -------------------- View Component --------------------
export const ExecutionDetailsView = ({
  execution,
  canEdit = false,
  isAuthenticated = false,
  isSaving = false,
  saveError = null,
  backHref = '/cases',
  backLabel = 'Back to Cases',
  paceLink = null,
  onSave,
  onClearSaveError,
  onLoginToEdit,
  isResolvingPace = false,
  showPaceFallbackInfo = false,
  historyEntries = [],
  historyTotal = 0,
  historyLoading = false,
  historyLoadingMore = false,
  historyLoaded = false,
  historyError = null,
  historyCanLoadMore = false,
  onHistoryLoadMore,
  onHistoryOpenChange,
}: ExecutionDetailsViewProps) => {
  const repositoryHref = repositoryBrowserUrl(execution.gitRepositorySource);
  const [activeTab, setActiveTab] = useState('summary');
  const [isEditing, setIsEditing] = useState(false);
  const [isAdvancedMetadataOpen, setIsAdvancedMetadataOpen] = useState(false);
  const [formState, setFormState] = useState<EditableFormState>(() =>
    toEditableFormState(execution),
  );
  const [artifactRows, setArtifactRows] = useState<EditableArtifactRow[]>(() =>
    toEditableArtifactRows(execution),
  );
  const [linkRows, setLinkRows] = useState<EditableLinkRow[]>(() =>
    toEditableLinkRows(execution.links, 'execution'),
  );
  const [serverRowErrors, setServerRowErrors] = useState<ResourceRowErrorsState>({
    artifacts: [],
    links: [],
  });
  const [saveSummaryMessage, setSaveSummaryMessage] = useState<string | null>(null);
  const [editReason, setEditReason] = useState('');
  const inheritedCaseLinks = toInheritedCaseLinks(execution);
  const executionOwnedLinks = execution.links.filter((link) => link.ownerType === 'execution');
  const groupedExecutionOwnedLinks = groupLinksByKind(executionOwnedLinks);
  const groupedInheritedCaseLinks = groupLinksByKind(inheritedCaseLinks);
  const externalResourceKinds: ExternalLinkKind[] = ['diagnostic', 'performance', 'docs', 'other'];
  const hasExternalResources =
    externalResourceKinds.some(
      (kind) =>
        groupedExecutionOwnedLinks[kind].length > 0 || groupedInheritedCaseLinks[kind].length > 0,
    ) || Boolean(paceLink);
  const outputArtifacts = getArtifactsByKind(
    execution.artifacts,
    execution.groupedArtifacts,
    'output',
  ).map((artifact) => ({
    url: artifact.uri,
    label: artifact.label?.trim() || artifact.uri,
  }));
  const archiveArtifacts = getArtifactsByKind(
    execution.artifacts,
    execution.groupedArtifacts,
    'archive',
  ).map((artifact) => ({
    url: artifact.uri,
    label: artifact.label?.trim() || artifact.uri,
  }));
  const runScriptArtifacts = getArtifactsByKind(
    execution.artifacts,
    execution.groupedArtifacts,
    'run_script',
  ).map((artifact) => ({
    url: artifact.uri,
    label: artifact.label?.trim() || artifact.uri,
  }));
  const postprocessingScriptArtifacts = getArtifactsByKind(
    execution.artifacts,
    execution.groupedArtifacts,
    'postprocessing_script',
  ).map((artifact) => ({
    url: artifact.uri,
    label: artifact.label?.trim() || artifact.uri,
  }));

  // Temporary local-only comments
  const [newComment, setNewComment] = useState('');
  const [comments, setComments] = useState<
    { id: string; author: string; date: string; text: string }[]
  >([
    {
      id: 'c1',
      author: 'Jane Doe',
      date: '2024-02-15T13:45:00Z',
      text: 'The sea-ice diagnostics will be added later.',
    },
  ]);

  useEffect(() => {
    setFormState(toEditableFormState(execution));
    setArtifactRows(toEditableArtifactRows(execution));
    setLinkRows(toEditableLinkRows(execution.links, 'execution'));
    setEditReason('');
    setIsEditing(false);
  }, [execution]);

  useEffect(() => {
    if (!canEdit) {
      setFormState(toEditableFormState(execution));
      setArtifactRows(toEditableArtifactRows(execution));
      setLinkRows(toEditableLinkRows(execution.links, 'execution'));
      setEditReason('');
      setIsEditing(false);
    }
  }, [canEdit, execution]);

  useEffect(() => {
    if (!saveError) {
      setServerRowErrors({
        artifacts: createEmptyRowErrors(artifactRows.length),
        links: createEmptyRowErrors(linkRows.length),
      });
      setSaveSummaryMessage(null);
      return;
    }

    const mappedErrors = mapSaveValidationErrors(
      saveError.validationDetails,
      artifactRows.length,
      linkRows.length,
    );

    setServerRowErrors(mappedErrors.rowErrors);

    if (mappedErrors.unmappedMessages.length > 0) {
      setSaveSummaryMessage(mappedErrors.unmappedMessages.join(' '));
      return;
    }

    if (mappedErrors.hasMappedLinkValueError) {
      setSaveSummaryMessage('One or more links need a full URL including https://.');
      return;
    }

    if (hasAnyRowErrors(mappedErrors.rowErrors)) {
      setSaveSummaryMessage('Fix highlighted resource rows before saving.');
      return;
    }

    setSaveSummaryMessage(saveError.message);
  }, [artifactRows.length, linkRows.length, saveError]);

  const clientRowErrors = getClientResourceRowErrors(artifactRows, linkRows);
  const combinedRowErrors: ResourceRowErrorsState = {
    artifacts: artifactRows.map((_, index) =>
      mergeRowFieldErrors(
        clientRowErrors.artifacts[index] ?? {},
        serverRowErrors.artifacts[index] ?? {},
      ),
    ),
    links: linkRows.map((_, index) =>
      mergeRowFieldErrors(clientRowErrors.links[index] ?? {}, serverRowErrors.links[index] ?? {}),
    ),
  };
  const hasClientResourceErrors = hasAnyRowErrors(clientRowErrors);
  const summaryErrorMessage = saveSummaryMessage
    ? saveSummaryMessage
    : hasClientResourceErrors
      ? 'Fix highlighted resource rows before saving.'
      : null;

  const updateField = (field: EditableField, value: string) => {
    onClearSaveError?.();
    setFormState((current) => ({
      ...current,
      [field]: value,
    }));
  };

  const handleCancelEdit = () => {
    onClearSaveError?.();
    setFormState(toEditableFormState(execution));
    setArtifactRows(toEditableArtifactRows(execution));
    setLinkRows(toEditableLinkRows(execution.links, 'execution'));
    setEditReason('');
    setIsEditing(false);
  };

  const handleSave = async () => {
    if (!onSave) return;
    if (hasClientResourceErrors) {
      return;
    }

    const payload = buildUpdatePayload(execution, formState, artifactRows, linkRows);

    if (Object.keys(payload).length === 0) {
      onClearSaveError?.();
      setIsEditing(false);
      return;
    }
    const normalizedReason = editReason.trim();
    if (normalizedReason) {
      payload.editReason = normalizedReason;
    }

    const saved = await onSave(payload);

    if (saved) {
      setEditReason('');
      setIsEditing(false);
    }
  };

  const hasUnsavedChanges =
    Object.keys(buildUpdatePayload(execution, formState, artifactRows, linkRows)).length > 0;
  const editAccessMessage = isAuthenticated
    ? 'Read-only. Editing requires SimBoard admin access or verified E3SM GitHub organization membership.'
    : 'Log in with GitHub to edit execution metadata.';

  const addComment = () => {
    if (!newComment.trim()) return;
    setComments((prev) => [
      ...prev,
      {
        id: `c${prev.length + 1}`,
        author: 'You',
        date: new Date().toISOString(),
        text: newComment.trim(),
      },
    ]);
    setNewComment('');
  };

  const updateArtifactRow = (index: number, updates: Partial<EditableArtifactRow>) => {
    onClearSaveError?.();
    setArtifactRows((current) =>
      current.map((row, rowIndex) => (rowIndex === index ? { ...row, ...updates } : row)),
    );
  };

  const updateLinkRow = (index: number, updates: Partial<EditableLinkRow>) => {
    onClearSaveError?.();
    setLinkRows((current) =>
      current.map((row, rowIndex) => (rowIndex === index ? { ...row, ...updates } : row)),
    );
  };

  const addArtifactRow = () => {
    onClearSaveError?.();
    setArtifactRows((current) => [...current, { kind: 'output', label: '', value: '' }]);
  };

  const addLinkRow = () => {
    onClearSaveError?.();
    setLinkRows((current) => [...current, { kind: 'diagnostic', label: '', value: '' }]);
  };

  const removeArtifactRow = (index: number) => {
    onClearSaveError?.();
    setArtifactRows((current) => current.filter((_, rowIndex) => rowIndex !== index));
  };

  const removeLinkRow = (index: number) => {
    onClearSaveError?.();
    setLinkRows((current) => current.filter((_, rowIndex) => rowIndex !== index));
  };

  return (
    <div className="mx-auto w-full max-w-7xl space-y-6 px-6 py-8">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <Button variant="outline" size="sm" asChild className="mb-3">
            <Link to={backHref}>
              <ArrowLeft className="h-4 w-4" />
              {backLabel}
            </Link>
          </Button>
          <h1 className="text-2xl font-semibold tracking-tight">{execution.executionId}</h1>
          <Link
            to={caseDetailsPath({
              machineName: execution.machine.name,
              hpcUsername: execution.hpcUsername,
              caseName: execution.caseName,
            })}
            className="mt-1 inline-flex items-center gap-1 text-sm text-muted-foreground transition hover:text-blue-600 hover:underline"
          >
            <span>Case: {execution.caseName}</span>
            <ArrowUpRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          </Link>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <span>Status:</span>
            <ExecutionStatusBadge status={execution.status} />
            {execution.gitTag && (
              <>
                <span>•</span>
                <span>Version/Tag:</span>
                <code className="rounded bg-muted px-2 py-0.5 text-xs">{execution.gitTag}</code>
              </>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {!isEditing &&
            (canEdit ? (
              <Button onClick={() => setIsEditing(true)}>Edit</Button>
            ) : !isAuthenticated ? (
              <Button variant="outline" onClick={onLoginToEdit}>
                Log In to Edit
              </Button>
            ) : (
              <TooltipProvider delayDuration={150}>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <span tabIndex={0}>
                      <Button disabled>Edit</Button>
                    </span>
                  </TooltipTrigger>
                  <TooltipContent>{editAccessMessage}</TooltipContent>
                </Tooltip>
              </TooltipProvider>
            ))}
          {canEdit && isEditing && (
            <>
              <Button variant="outline" onClick={handleCancelEdit} disabled={isSaving}>
                Cancel
              </Button>
              <Button
                onClick={handleSave}
                disabled={isSaving || !hasUnsavedChanges || hasClientResourceErrors}
              >
                {isSaving ? 'Saving…' : 'Save Changes'}
              </Button>
            </>
          )}
        </div>
      </div>

      {/* Tabs */}
      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="w-full justify-start overflow-x-auto">
          <TabsTrigger value="summary">Summary</TabsTrigger>
          <TabsTrigger value="outputs">Outputs & Logs</TabsTrigger>
        </TabsList>

        {/* SUMMARY TAB */}
        <TabsContent value="summary" className="space-y-6">
          <div className="grid grid-cols-1">
            <div className="min-w-0 space-y-6">
              <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <Card>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-base">Configuration</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <FieldRow label="Case Name">
                      <ReadonlyInput value={execution.caseName} />
                    </FieldRow>
                    {execution.caseGroup && (
                      <FieldRow label="Case Group">
                        <ReadonlyInput value={execution.caseGroup} />
                      </FieldRow>
                    )}
                    <FieldRow label="Case Hash">
                      <ReadonlyInput
                        value={execution.caseHash ?? undefined}
                        className="font-mono"
                      />
                    </FieldRow>
                    <FieldRow label="Model Version">
                      <ReadonlyInput value={execution.gitTag ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Compset Long Name">
                      <ReadonlyInput value={execution.compsetLongName ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Compset Alias">
                      <ReadonlyInput value={execution.compsetAlias ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Grid Alias">
                      <ReadonlyInput value={execution.gridAlias ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Grid Long Name">
                      <ReadonlyInput value={execution.gridLongName ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Initialization Type">
                      <ReadonlyInput value={execution.initializationType ?? undefined} />
                    </FieldRow>
                    <FieldRow label="Compiler">
                      <ReadonlyInput value={execution.compiler ?? undefined} />
                    </FieldRow>
                    {(isEditing || execution.description) && (
                      <div className="pt-2">
                        {isEditing ? (
                          <MarkdownEditorField
                            label="Description"
                            value={formState.description}
                            onChange={(value) => updateField('description', value)}
                            placeholder="Add description..."
                          />
                        ) : (
                          <>
                            <Label className="mb-1 block text-xs text-muted-foreground">
                              Description
                            </Label>
                            <MarkdownContent content={execution.description} />
                          </>
                        )}
                      </div>
                    )}
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-base">Model Setup</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <FieldRow label="Status">
                      {isEditing ? (
                        <Select
                          value={formState.status}
                          onValueChange={(value: ExecutionStatusValue) =>
                            updateField('status', value)
                          }
                        >
                          <SelectTrigger className="h-8 text-sm">
                            <SelectValue placeholder="Select status" />
                          </SelectTrigger>
                          <SelectContent>
                            {STATUS_OPTIONS.map((option) => (
                              <SelectItem key={option.value} value={option.value}>
                                {option.label}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      ) : (
                        <ExecutionStatusBadge status={execution.status} />
                      )}
                    </FieldRow>
                    <FieldRow label="Campaign ID">
                      {isEditing ? (
                        <Input
                          value={formState.campaign}
                          onChange={(event) => updateField('campaign', event.target.value)}
                          className="h-8 text-sm"
                        />
                      ) : (
                        <ReadonlyInput value={execution.campaign} />
                      )}
                    </FieldRow>
                    <FieldRow label="Experiment Type ID">
                      {isEditing ? (
                        <Input
                          value={formState.experimentType}
                          onChange={(event) => updateField('experimentType', event.target.value)}
                          className="h-8 text-sm"
                        />
                      ) : (
                        <ReadonlyInput value={execution.experimentType} />
                      )}
                    </FieldRow>
                    <FieldRow label="Machine">
                      <ReadonlyInput value={execution.machine.name} />
                    </FieldRow>
                  </CardContent>
                </Card>
              </div>

              <Card>
                <CardHeader className="pb-2">
                  <CardTitle className="text-base">Compare Setup</CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  <p className="text-sm text-muted-foreground">
                    Use case details to select executions from one Case Hash subgroup, then open
                    compare for side-by-side review.
                  </p>
                  <Button variant="outline" asChild>
                    <Link
                      to={caseDetailsPath({
                        machineName: execution.machine.name,
                        hpcUsername: execution.hpcUsername,
                        caseName: execution.caseName,
                      })}
                    >
                      Open Case Details
                    </Link>
                  </Button>
                </CardContent>
              </Card>

              <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <Card>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-base">Timeline</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-2">
                    <FieldRow label="Simulation Start Date">
                      <span className="text-sm">
                        {execution.simulationStartDate
                          ? formatModelDate(execution.simulationStartDate)
                          : '—'}
                      </span>
                    </FieldRow>
                    <FieldRow label="Simulation End Date">
                      <span className="text-sm">
                        {execution.simulationEndDate
                          ? formatModelDate(execution.simulationEndDate)
                          : '—'}
                      </span>
                    </FieldRow>
                    <FieldRow label="Total Duration">
                      <span className="text-sm">
                        {execution.simulationStartDate && execution.simulationEndDate
                          ? getModelDateDuration(
                              execution.simulationStartDate,
                              execution.simulationEndDate,
                            )
                          : '—'}
                      </span>
                    </FieldRow>
                    {execution.runStartDate && (
                      <FieldRow label="Run Start Date">
                        <span className="text-sm">{formatDate(execution.runStartDate)}</span>
                      </FieldRow>
                    )}
                    {execution.runEndDate && (
                      <FieldRow label="Run End Date">
                        <span className="text-sm">{formatDate(execution.runEndDate)}</span>
                      </FieldRow>
                    )}
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-base">Provenance</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-2">
                    <PerformanceSourceDirectory directory={execution.performanceSourceDirectory} />
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Created:
                      </Label>
                      <span className="text-sm">
                        {execution.createdAt ? formatDate(execution.createdAt) : '—'}
                      </span>
                      <UserDisplay
                        user={execution.createdByUser}
                        fallbackId={execution.createdBy}
                      />
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Last edited:
                      </Label>
                      <span className="text-sm">
                        {execution.updatedAt ? formatDate(execution.updatedAt) : '—'}
                      </span>
                      <UserDisplay
                        user={execution.lastUpdatedByUser}
                        fallbackId={execution.lastUpdatedBy}
                      />
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Execution UUID:
                      </Label>
                      <ReadonlyInput value={execution.id} />
                      {execution.id && (
                        <Button
                          variant="outline"
                          size="sm"
                          type="button"
                          onClick={() => navigator.clipboard.writeText(execution.id)}
                          title="Copy full Execution ID"
                        >
                          Copy
                        </Button>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Git Repository:
                      </Label>
                      {repositoryHref ? (
                        <a
                          href={repositoryHref}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="block min-w-0 truncate text-sm text-blue-600 hover:underline"
                          title={execution.gitRepositorySource ?? undefined}
                        >
                          {execution.gitRepositorySource}
                        </a>
                      ) : (
                        <ReadonlyText value={execution.gitRepositorySource} />
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Git Branch:
                      </Label>
                      <ReadonlyText value={execution.gitBranch} />
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Git Tag:
                      </Label>
                      <ReadonlyText value={execution.gitTag} />
                    </div>
                    <div className="flex items-center gap-2">
                      <div className="flex min-w-[100px] items-center text-xs text-muted-foreground">
                        <Label className="text-xs text-muted-foreground">Git Commit Hash</Label>
                        <CommitHashHelp hash={execution.gitCommitHash} />:
                      </div>
                      <ReadonlyInput value={execution.gitCommitHash} />
                      {execution.gitCommitHash && (
                        <>
                          <Button
                            variant="outline"
                            size="sm"
                            type="button"
                            onClick={() =>
                              navigator.clipboard.writeText(execution.gitCommitHash ?? '')
                            }
                            title="Copy full Git Commit Hash"
                          >
                            Copy
                          </Button>
                        </>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        Source Code Path:
                      </Label>
                      <ReadonlyInput value={execution.sourceCodePath} />
                      {execution.sourceCodePath && (
                        <Button
                          variant="outline"
                          size="sm"
                          type="button"
                          onClick={() =>
                            navigator.clipboard.writeText(execution.sourceCodePath ?? '')
                          }
                          title="Copy full Source Code Path"
                        >
                          Copy
                        </Button>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <Label className="min-w-[100px] text-xs text-muted-foreground">
                        HPC Username:
                      </Label>
                      <ReadonlyText value={execution.hpcUsername} />
                    </div>
                  </CardContent>
                </Card>
              </div>

              {(isEditing || execution.keyFeatures || execution.knownIssues) && (
                <Card>
                  <CardHeader className="pb-2">
                    <CardTitle className="text-base">Scientific Metadata</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    {(isEditing || execution.keyFeatures) && (
                      <div>
                        {isEditing ? (
                          <MarkdownEditorField
                            label="Key Features"
                            value={formState.keyFeatures}
                            onChange={(value) => updateField('keyFeatures', value)}
                            placeholder="Add key features..."
                          />
                        ) : (
                          <>
                            <Label className="mb-1 block text-xs text-muted-foreground">
                              Key Features
                            </Label>
                            <MarkdownContent content={execution.keyFeatures} />
                          </>
                        )}
                      </div>
                    )}
                    {(isEditing || execution.knownIssues) && (
                      <div>
                        {isEditing ? (
                          <MarkdownEditorField
                            label="Known Issues"
                            value={formState.knownIssues}
                            onChange={(value) => updateField('knownIssues', value)}
                            placeholder="Add known issues..."
                          />
                        ) : (
                          <>
                            <Label className="mb-1 block text-xs text-muted-foreground">
                              Known Issues
                            </Label>
                            <MarkdownContent content={execution.knownIssues} />
                          </>
                        )}
                      </div>
                    )}
                  </CardContent>
                </Card>
              )}

              {execution.extra && Object.keys(execution.extra).length > 0 && (
                <Collapsible open={isAdvancedMetadataOpen} onOpenChange={setIsAdvancedMetadataOpen}>
                  <Card>
                    <CardHeader className="pb-2">
                      <CollapsibleTrigger className="flex w-full items-center justify-between [&[data-state=open]>svg]:rotate-180">
                        <CardTitle className="text-base">Advanced Metadata</CardTitle>
                        <ChevronDown className="h-4 w-4 text-muted-foreground transition-transform duration-200" />
                      </CollapsibleTrigger>
                    </CardHeader>
                    <CollapsibleContent>
                      <CardContent>
                        {isAdvancedMetadataOpen && (
                          <pre className="max-h-[400px] overflow-auto rounded-md bg-muted p-4 text-xs">
                            {JSON.stringify(execution.extra, null, 2)}
                          </pre>
                        )}
                      </CardContent>
                    </CollapsibleContent>
                  </Card>
                </Collapsible>
              )}

              <Card>
                <CardHeader className="pb-2">
                  <div className="flex items-center justify-between">
                    <CardTitle className="text-base">External Resources</CardTitle>
                  </div>
                </CardHeader>
                <CardContent>
                  {isEditing ? (
                    <div className="space-y-4">
                      <EditableExternalLinkList
                        title="Execution-specific external links"
                        description="Add, relabel, or remove links saved directly on this execution."
                        items={linkRows}
                        valueLabel="URL"
                        valuePlaceholder="https://example.com/resource"
                        addLabel="Add link"
                        onAdd={addLinkRow}
                        onKindChange={(index, kind) => updateLinkRow(index, { kind })}
                        onLabelChange={(index, value) => updateLinkRow(index, { label: value })}
                        onValueChange={(index, value) => updateLinkRow(index, { value })}
                        onRemove={removeLinkRow}
                        rowErrors={combinedRowErrors.links}
                      />
                      {inheritedCaseLinks.length ? (
                        <div className="rounded-md border bg-muted/20 px-3 py-3 text-sm">
                          <div className="font-medium">Inherited case links</div>
                          <div className="mt-1 text-muted-foreground">
                            These links come from the case. They stay visible here but are not
                            changed by execution save.
                          </div>
                          <ul className="mt-3 space-y-2">
                            {inheritedCaseLinks.map((link) => (
                              <li
                                key={link.id}
                                className="flex flex-wrap items-center gap-2 text-sm"
                              >
                                <span className="rounded-full border border-border/70 px-2 py-0.5 text-xs text-muted-foreground">
                                  {formatLinkKindLabel(link.kind)}
                                </span>
                                <a
                                  className="min-w-0 truncate text-blue-600 hover:underline"
                                  href={link.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  title={link.url}
                                >
                                  {link.label || link.url}
                                </a>
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {paceLink ? (
                        <div className="rounded-md border bg-muted/20 px-3 py-3 text-sm">
                          <div className="font-medium">PACE helper link</div>
                          <div className="mt-1 text-muted-foreground">
                            This derived link is shown for convenience and is not saved with the
                            execution.
                          </div>
                          <a
                            className="mt-2 inline-flex items-center gap-1 text-blue-600 hover:underline"
                            href={paceLink.href}
                            target="_blank"
                            rel="noreferrer"
                          >
                            {paceLink.label}
                          </a>
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <>
                      <div className="space-y-4">
                        <ExternalResourceLegend />
                        {hasExternalResources ? (
                          <div className="overflow-hidden rounded-lg border">
                            {externalResourceKinds.map((kind) => {
                              const executionLinksForKind = groupedExecutionOwnedLinks[kind];
                              const caseLinksForKind = groupedInheritedCaseLinks[kind];
                              const showDerivedPaceLink =
                                kind === 'performance' && Boolean(paceLink);

                              if (
                                executionLinksForKind.length === 0 &&
                                caseLinksForKind.length === 0 &&
                                !showDerivedPaceLink
                              ) {
                                return null;
                              }

                              return (
                                <ExternalResourceGroup key={kind} title={formatLinkKindLabel(kind)}>
                                  {executionLinksForKind.map((link) => (
                                    <ExternalResourceLinkRow
                                      key={link.id}
                                      href={link.url}
                                      label={link.label || link.url}
                                      source="execution"
                                    />
                                  ))}
                                  {caseLinksForKind.map((link) => (
                                    <ExternalResourceLinkRow
                                      key={link.id}
                                      href={link.url}
                                      label={link.label || link.url}
                                      source="case"
                                    />
                                  ))}
                                  {showDerivedPaceLink && paceLink ? (
                                    <ExternalResourceLinkRow
                                      href={paceLink.href}
                                      label={paceLink.label}
                                      source="derived"
                                      auxiliary={
                                        <>
                                          {isResolvingPace ? (
                                            <>
                                              <Spinner className="size-3 text-muted-foreground" />
                                              <TooltipProvider delayDuration={150}>
                                                <Tooltip>
                                                  <TooltipTrigger asChild>
                                                    <button
                                                      type="button"
                                                      aria-label="PACE link resolution status"
                                                      className="text-muted-foreground hover:text-foreground"
                                                    >
                                                      <CircleHelp className="size-3" />
                                                    </button>
                                                  </TooltipTrigger>
                                                  <TooltipContent>
                                                    Checking for a direct PACE experiment link
                                                  </TooltipContent>
                                                </Tooltip>
                                              </TooltipProvider>
                                            </>
                                          ) : null}
                                          {!isResolvingPace && showPaceFallbackInfo ? (
                                            <TooltipProvider delayDuration={150}>
                                              <Tooltip>
                                                <TooltipTrigger asChild>
                                                  <button
                                                    type="button"
                                                    aria-label="PACE link fallback information"
                                                    className="text-muted-foreground hover:text-foreground"
                                                  >
                                                    <CircleHelp className="size-3" />
                                                  </button>
                                                </TooltipTrigger>
                                                <TooltipContent>
                                                  Direct PACE experiment link not found. Search
                                                  results may still contain this execution.
                                                </TooltipContent>
                                              </Tooltip>
                                            </TooltipProvider>
                                          ) : null}
                                        </>
                                      }
                                    />
                                  ) : null}
                                </ExternalResourceGroup>
                              );
                            })}
                          </div>
                        ) : (
                          <div className="rounded-lg border border-dashed px-4 py-6 text-sm text-muted-foreground">
                            No external resources available yet.
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </CardContent>
              </Card>

              <Card>
                <CardHeader className="pb-2">
                  <CardTitle className="text-base">Notes</CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  {isEditing ? (
                    <MarkdownEditorField
                      label="Notes"
                      value={formState.notesMarkdown}
                      onChange={(value) => updateField('notesMarkdown', value)}
                      placeholder="Add notes..."
                      minHeightClassName="min-h-[160px]"
                    />
                  ) : (
                    <MarkdownContent content={execution.notesMarkdown} className="min-h-[160px]" />
                  )}
                  {!canEdit && (
                    <p className="text-xs text-muted-foreground">
                      {isAuthenticated
                        ? 'You are signed in, but this execution is read-only. Editing requires SimBoard admin access or verified E3SM GitHub organization membership.'
                        : 'Log in with GitHub to edit execution metadata. This page stays read-only while signed out.'}
                    </p>
                  )}
                  {canEdit && isEditing && (
                    <div className="space-y-3">
                      <div>
                        <Label htmlFor="execution-edit-reason" className="mb-1 block text-xs">
                          Edit reason (optional)
                        </Label>
                        <Textarea
                          id="execution-edit-reason"
                          value={editReason}
                          onChange={(event) => setEditReason(event.target.value)}
                          placeholder="Why are these metadata changes needed?"
                          className="min-h-20"
                        />
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        <div className="text-xs text-muted-foreground">
                          Save updates metadata, notes, artifacts, and external links together.
                        </div>
                        <div className="flex items-center gap-2">
                          <Button variant="outline" onClick={handleCancelEdit} disabled={isSaving}>
                            Cancel
                          </Button>
                          <Button
                            onClick={handleSave}
                            disabled={isSaving || !hasUnsavedChanges || hasClientResourceErrors}
                          >
                            {isSaving ? 'Saving…' : 'Save Changes'}
                          </Button>
                        </div>
                      </div>
                    </div>
                  )}
                  {isEditing && summaryErrorMessage ? (
                    <Alert variant="error">
                      <div className="flex items-start gap-2">
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                        <div>
                          <p className="font-medium">Save blocked</p>
                          <p className="mt-1">{summaryErrorMessage}</p>
                        </div>
                      </div>
                    </Alert>
                  ) : null}
                </CardContent>
              </Card>

              <MetadataHistory
                entries={historyEntries}
                total={historyTotal}
                loading={historyLoading}
                loadingMore={historyLoadingMore}
                loaded={historyLoaded}
                error={historyError}
                canLoadMore={historyCanLoadMore}
                onLoadMore={onHistoryLoadMore}
                onOpenChange={onHistoryOpenChange}
              />

              <div>
                <h3 className="mb-2 text-sm font-semibold tracking-tight">Comments</h3>
                <div className="space-y-4">
                  {comments.map((c) => (
                    <div
                      key={c.id}
                      className="flex gap-3 rounded px-2 py-4 transition-all"
                      style={{ marginBottom: '16px', marginTop: '16px' }}
                    >
                      <Avatar className="mt-1 h-8 w-8">
                        <AvatarFallback>
                          {c.author
                            .split(' ')
                            .map((n) => n[0])
                            .join('')
                            .slice(0, 2)}
                        </AvatarFallback>
                      </Avatar>
                      <div className="flex-1">
                        <div className="mb-1 flex items-center gap-2 text-xs text-muted-foreground">
                          <span className="font-medium text-foreground">{c.author}</span>
                          <span>•</span>
                          <span>{formatDate(c.date)}</span>
                        </div>
                        <p className="text-sm leading-relaxed">{c.text}</p>
                      </div>
                    </div>
                  ))}
                  <Separator />
                  <div className="flex items-start gap-2">
                    <Textarea
                      placeholder="Comments editing coming later ..."
                      className="min-h-[80px]"
                      value={newComment}
                      onChange={(e) => setNewComment(e.target.value)}
                      readOnly
                    />
                    <Button onClick={addComment} className="shrink-0" disabled>
                      Post
                    </Button>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    Comments are out of scope for this v1 metadata editor.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </TabsContent>

        {/* OUTPUTS TAB */}
        <TabsContent value="outputs" className="space-y-6">
          {isEditing ? (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">Artifacts</CardTitle>
              </CardHeader>
              <CardContent>
                <EditableResourceList
                  title="Saved Artifacts"
                  description="Manage output, archive, run script, and post-processing artifact paths or URIs."
                  items={artifactRows}
                  kindOptions={ARTIFACT_KIND_OPTIONS}
                  valueLabel="Path or URI"
                  valuePlaceholder="/path/to/resource or s3://bucket/object"
                  addLabel="Add artifact"
                  onAdd={addArtifactRow}
                  onKindChange={(index, kind) => updateArtifactRow(index, { kind })}
                  onLabelChange={(index, value) => updateArtifactRow(index, { label: value })}
                  onValueChange={(index, value) => updateArtifactRow(index, { value })}
                  onRemove={removeArtifactRow}
                  rowErrors={combinedRowErrors.artifacts}
                />
              </CardContent>
            </Card>
          ) : (
            <>
              <ExecutionPathCard
                kind="output"
                title="Output Paths"
                description="These are the primary output files generated by the execution."
                paths={outputArtifacts}
                emptyText="No output paths available."
              />
              <ExecutionPathCard
                kind="archive"
                title="Short-Term Archive Paths"
                description="These paths contain short-term archived data files from the execution."
                paths={archiveArtifacts}
                emptyText="No short-term archive artifacts available."
              />
              <ExecutionPathCard
                kind="run_script"
                title="Run Script Paths"
                description="Scripts used to run the execution."
                paths={runScriptArtifacts}
                emptyText="No run script artifacts available."
              />
              <ExecutionPathCard
                kind="postprocessing_script"
                title="Post-processing Script Paths"
                description="Scripts used after the main run to transform or analyze outputs."
                paths={postprocessingScriptArtifacts}
                emptyText="No post-processing script artifacts available."
              />
            </>
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
};
