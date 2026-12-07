import type { ArtifactIn, ArtifactOut } from '@/types/artifact';
import type { ExternalLinkIn, ExternalLinkOut } from '@/types/link';
import type { Machine } from '@/types/machine';

export interface ExecutionUserPreview {
  id: string;
  email: string;
  role: string;
  full_name?: string | null;
}

export interface MetadataChangeOut {
  id: string;
  entityType: 'case' | 'execution';
  entityId: string;
  fieldName: string;
  oldValue: unknown;
  newValue: unknown;
  editorId: string;
  editor: ExecutionUserPreview;
  changedAt: string;
  reason: string | null;
}

export type CaseSimulationTypeValue = 'production' | 'development' | null;
export type ExecutionStatusValue =
  | 'unknown'
  | 'created'
  | 'queued'
  | 'running'
  | 'failed'
  | 'completed';
export type ComputeType = 'cpu' | 'gpu';

/**
 * Lightweight API response model for a Case with nested execution summaries.
 */
export interface CaseSummaryOut {
  id: string;
  name: string;
  caseGroup: string | null;
  simulationType: CaseSimulationTypeValue;
  diagnosticsTiers: Exclude<CaseSimulationTypeValue, null>[];
  executions: ExecutionSummaryOut[];
  machineNames: string[];
  hpcUsernames: string[];
  links: ExternalLinkOut[];
  createdAt: string;
  updatedAt: string;
}

export interface SourceDirectoryOut {
  id: string;
  kind: 'staging' | 'archive';
  path: string;
}

export interface SimulationCoverageOut {
  years: number | null;
  partial: boolean;
  excludedExecutionCount: number;
}

export interface SimulationDurationOut {
  days: number | null;
  months: number | null;
  years: number | null;
  calendars: string[];
  calendarAssumed: boolean;
  partial: boolean;
  excludedExecutionCount: number;
}

export interface ConfigurationObservationOut {
  value: string;
  executionUuid: string;
  executionId: string;
  runDate: string | null;
}

export interface ConfigurationFieldOut {
  source: ConfigurationObservationOut | null;
  differences: ConfigurationObservationOut[];
  missingExecutionIds: string[];
}

export interface SharedConfigurationFieldOut {
  value: string | null;
  varies: boolean;
  incomplete: boolean;
  hasDifferences?: boolean;
}

export interface CaseHashConfigurationOut {
  key: string;
  caseHash: string | null;
  executionIds: string[];
  configuration: Record<string, ConfigurationFieldOut>;
  coverage: SimulationCoverageOut;
  simulatedDuration?: SimulationDurationOut;
}

export interface CaseDetailOut extends CaseSummaryOut {
  configurationGroups?: CaseHashConfigurationOut[];
  sharedConfiguration?: Record<string, SharedConfigurationFieldOut>;
  simulationCoverage?: SimulationCoverageOut;
  simulatedDuration?: SimulationDurationOut;
  latestExecution?: CaseListItemOut['latestExecution'];
  sourceDirectories?: SourceDirectoryOut[];
  performanceSourceDirectory?: SourceDirectoryOut | null;
  artifacts: CaseExecutionArtifactOut[];
  description: string | null;
  keyFeatures: string | null;
  knownIssues: string | null;
  notesMarkdown: string | null;
}

/** An execution-owned artifact returned with a case-detail response. */
export interface CaseExecutionArtifactOut extends ArtifactOut {
  executionUuid: string;
  executionId: string;
}

export interface CaseListItemOut {
  id: string;
  name: string;
  caseGroup: string | null;
  simulationType: CaseSimulationTypeValue;
  machineId: string;
  machineName: string;
  hpcUsername: string;
  executionCount: number;
  /** True when the case links case-level (zppy-based) diagnostics. */
  hasDiagnostics: boolean;
  createdAt: string;
  updatedAt: string;
  /**
   * Optional lightweight execution aggregate. Older API responses do not include it;
   * the Cases view deliberately handles its absence rather than substituting record
   * audit timestamps for run activity.
   */
  latestExecution?: {
    executionId: string;
    status: ExecutionStatusValue;
    runStartDate: string | null;
    runEndDate: string | null;
  } | null;
}

export interface PageOut<T> {
  items: T[];
  total: number;
  page: number;
  pageSize: number;
}

export type CasePageOut = PageOut<CaseListItemOut>;
export type MetadataHistoryPageOut = PageOut<MetadataChangeOut>;

export interface FilterOptionOut {
  value: string;
  label: string;
}

export interface CatalogOverviewOut {
  totalCases: number;
  totalExecutions: number;
  latestSubmission: string | null;
  machineCounts: Record<string, number>;
  recentCases: CaseListItemOut[];
}

export interface CaseFilterOptionsOut {
  names: string[];
  caseGroups: string[];
  hpcUsernames: string[];
  machineIds: string[];
  machines: FilterOptionOut[];
  statuses: ExecutionStatusValue[];
  campaigns: string[];
  initializationTypes: string[];
  compilers: string[];
  gitTags: string[];
  createdByIds: string[];
  creators: FilterOptionOut[];
}

export const CASE_EDITABLE_FIELDS = [
  'caseGroup',
  'simulationType',
  'description',
  'keyFeatures',
  'knownIssues',
  'notesMarkdown',
] as const;

export type CaseEditableField = (typeof CASE_EDITABLE_FIELDS)[number];

export type CaseUpdate = Partial<
  Record<Exclude<CaseEditableField, 'simulationType'>, string | null>
> & {
  simulationType?: CaseSimulationTypeValue;
  links?: ExternalLinkIn[];
  editReason?: string | null;
};

/**
 * Lightweight execution summary for case-level nesting.
 * Does NOT include heavy relationships (machine, artifacts, links).
 */
export interface ExecutionSummaryOut {
  id: string;
  executionId: string;
  caseHash: string | null;
  computeType: ComputeType | null;
  status: string;
  simulationStartDate: string;
  simulationEndDate: string | null;
}

/**
 * Request payload for creating a new execution.
 * Equivalent to FastAPI ExecutionCreate schema.
 */
export interface ExecutionCreate {
  // Configuration
  // ~~~~~~~~~~~~~~
  caseId: string; // UUID
  executionId: string;
  caseHash?: string | null;
  description: string | null;
  compsetLongName: string;
  compsetAlias: string | null;
  gridAlias: string | null;
  gridLongName: string;

  // Model setup/context
  // ~~~~~~~~~~~~~~~~~~~
  status: ExecutionStatusValue;
  campaign?: string | null;
  experimentType?: string | null;
  initializationType: string;

  // Model timeline
  // ~~~~~~~~~~~~~~
  simulationStartDate: string; // ISO date (YYYY-MM-DD)
  simulationEndDate?: string | null; // ISO date (YYYY-MM-DD)
  runStartDate?: string | null;
  runEndDate?: string | null;
  compiler?: string | null;
  computeType?: ComputeType | null;

  // Metadata & audit
  // ~~~~~~~~~~~~~~~~~
  keyFeatures?: string | null;
  knownIssues?: string | null;
  notesMarkdown?: string | null;

  // Version control
  // ~~~~~~~~~~~~~~~
  gitRepositorySource?: string | null;
  gitBranch?: string | null;
  gitTag?: string | null;
  gitCommitHash?: string | null;
  sourceCodePath?: string | null;

  // Provenance & submission
  // ~~~~~~~~~~~~~~~~~~~~~~~
  createdBy?: string | null;
  lastUpdatedBy?: string | null;

  // Miscellaneous
  // ~~~~~~~~~~~~~~~~~
  extra?: Record<string, unknown>;

  // Relationships
  // ~~~~~~~~~~~~~~
  artifacts: ArtifactIn[];
  links: ExternalLinkIn[];
}

export const EXECUTION_EDITABLE_FIELDS = [
  'status',
  'description',
  'campaign',
  'experimentType',
  'keyFeatures',
  'knownIssues',
  'notesMarkdown',
] as const;

export type ExecutionEditableField = (typeof EXECUTION_EDITABLE_FIELDS)[number];

export interface ExecutionUpdate extends Partial<Pick<ExecutionCreate, ExecutionEditableField>> {
  artifacts?: ArtifactIn[];
  links?: ExternalLinkIn[];
  editReason?: string | null;
}

// UI-only create form shape. Extends API create payload with optional identity
// selectors and local path fields used during manual creation/import flows.
export interface ExecutionCreateForm extends ExecutionCreate {
  machineId?: string;
  hpcUsername?: string | null;
  outputPath?: string | null;
  archivePaths?: string[] | null;
  runScriptPaths?: string[] | null;
  postprocessingScriptPaths?: string[] | null;
}

/**
 * API response model for an execution (from FastAPI / DB).
 * Equivalent to FastAPI ExecutionOut schema.
 */
export interface ExecutionOut extends ExecutionCreate {
  // Configuration
  // ~~~~~~~~~~~~~~
  id: string;
  caseName: string;
  caseGroup: string | null;
  computeType: ComputeType | null;

  // Provenance & submission
  // ~~~~~~~~~~~~~~~~~~~~~~~
  machineId: string;
  hpcUsername: string;
  createdAt: string; // Server-managed field
  updatedAt: string; // Server-managed field
  createdByUser?: ExecutionUserPreview | null;
  lastUpdatedByUser?: ExecutionUserPreview | null;

  // Relationships
  // ~~~~~~~~~~~~~~
  artifacts: ArtifactOut[];
  sourceDirectories?: SourceDirectoryOut[];
  performanceSourceDirectory?: SourceDirectoryOut | null;
  links: ExternalLinkOut[]; // merged execution-owned + case-owned links, with ownerType metadata
  machine: Machine;

  // Computed fields
  // ~~~~~~~~~~~~~~~
  groupedArtifacts: Record<string, ArtifactOut[]>;
  groupedLinks: Record<string, ExternalLinkOut[]>;
}

export interface ExecutionListItemOut {
  id: string;
  caseId: string;
  caseName: string;
  caseGroup: string | null;
  executionId: string;
  caseHash: string | null;
  status: ExecutionStatusValue;
  campaign: string | null;
  experimentType: string | null;
  compsetLongName: string;
  compsetAlias: string | null;
  gridAlias: string | null;
  gridLongName: string;
  initializationType: string;
  simulationStartDate: string;
  simulationEndDate: string | null;
  runStartDate: string | null;
  runEndDate: string | null;
  compiler: string | null;
  computeType: ComputeType | null;
  gitBranch: string | null;
  gitTag: string | null;
  gitCommitHash: string | null;
  sourceCodePath: string | null;
  machineId: string;
  machineName: string;
  hpcUsername: string;
  createdBy: string | null;
  lastUpdatedBy: string | null;
  createdAt: string;
  updatedAt: string;
}

export type ExecutionPageOut = PageOut<ExecutionListItemOut>;
