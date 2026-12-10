type EditableResourceField = 'kind' | 'label' | 'value';

export type ResourceRowFieldErrors = Partial<Record<EditableResourceField, string>>;

export type ValidationDetail = {
  loc: Array<string | number>;
  msg: string;
};

type ResourceName = 'links' | 'artifacts';

export const createEmptyRowErrors = (count: number): ResourceRowFieldErrors[] =>
  Array.from({ length: count }, () => ({}));

export const mergeRowFieldErrors = (
  primary: ResourceRowFieldErrors,
  secondary: ResourceRowFieldErrors,
): ResourceRowFieldErrors => ({ ...primary, ...secondary });

export const hasAnyResourceRowErrors = (rowErrors: ResourceRowFieldErrors[]): boolean =>
  rowErrors.some((row) => Object.keys(row).length > 0);

export const mapResourceValidationErrors = (
  validationDetails: ValidationDetail[],
  resource: ResourceName,
  rowCount: number,
) => {
  const rowErrors = createEmptyRowErrors(rowCount);
  const unmappedMessages: string[] = [];
  let hasMappedValueError = false;

  for (const detail of validationDetails) {
    const loc = normalizeValidationLoc(detail.loc);
    const [resourceName, rowIndex, fieldName] = loc;

    if (
      resourceName === resource &&
      typeof rowIndex === 'number' &&
      rowIndex >= 0 &&
      rowIndex < rowCount &&
      typeof fieldName === 'string'
    ) {
      const field = toEditableField(fieldName);
      if (field) {
        rowErrors[rowIndex] = { ...rowErrors[rowIndex], [field]: detail.msg };
        hasMappedValueError ||= field === 'value';
        continue;
      }
    }

    unmappedMessages.push(`${toValidationPathLabel(loc)}: ${detail.msg}`);
  }

  return { rowErrors, unmappedMessages, hasMappedValueError };
};

export const mapExecutionResourceValidationErrors = (
  validationDetails: ValidationDetail[],
  artifactCount: number,
  linkCount: number,
) => {
  const linkDetails: ValidationDetail[] = [];
  const otherDetails: ValidationDetail[] = [];
  for (const detail of validationDetails) {
    if (normalizeValidationLoc(detail.loc)[0] === 'links') linkDetails.push(detail);
    else otherDetails.push(detail);
  }

  const links = mapResourceValidationErrors(linkDetails, 'links', linkCount);
  const artifacts = mapResourceValidationErrors(otherDetails, 'artifacts', artifactCount);

  return {
    rowErrors: { artifacts: artifacts.rowErrors, links: links.rowErrors },
    // Keep unmapped link errors ahead of other errors in the execution summary.
    unmappedMessages: [...links.unmappedMessages, ...artifacts.unmappedMessages],
    hasMappedLinkValueError: links.hasMappedValueError,
  };
};

const normalizeValidationLoc = (loc: ValidationDetail['loc']): ValidationDetail['loc'] =>
  loc[0] === 'body' ? loc.slice(1) : loc;

const toEditableField = (field: string): EditableResourceField | null => {
  if (field === 'url' || field === 'uri') return 'value';
  if (field === 'kind' || field === 'label') return field;

  return null;
};

const toValidationPathLabel = (loc: ValidationDetail['loc']): string =>
  loc.length === 0
    ? 'Validation error'
    : loc.map((segment) => (typeof segment === 'number' ? segment + 1 : segment)).join(' > ');
